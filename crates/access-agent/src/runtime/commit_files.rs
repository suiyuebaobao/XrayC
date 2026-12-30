//! 为配置事务提供互斥、私有文件落盘、正式文件原位写入与读回校验。
//! 只允许缓存、限速计划、恢复记录使用同目录原子替换。正式配置可能是另一
//! 容器的单文件挂载源，必须保留原 inode。磁盘错误一律返回上层决定回滚。

use std::fs::{self, File, OpenOptions};
use std::io::{self, Seek, Write};
#[cfg(unix)]
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};

use anyhow::{ensure, Context, Result};
use tempfile::{Builder, NamedTempFile};

use crate::config::AgentSettings;

fn parent(path: &Path) -> &Path {
    path.parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."))
}

fn sync_directory(path: &Path) -> Result<()> {
    File::open(path)?
        .sync_all()
        .context("sync configuration directory")
}

fn options() -> OpenOptions {
    let mut opts = OpenOptions::new();
    opts.read(true).write(true);
    #[cfg(unix)]
    opts.mode(0o600).custom_flags(libc::O_NOFOLLOW);
    opts
}

/// 目录固定在持久状态卷中，实例锁覆盖从启动检查到退出的整个生命周期。
pub(super) fn transaction_dir(settings: &AgentSettings) -> Result<PathBuf> {
    let state = &settings.agent_state_path;
    let mut name = state.file_name().context("invalid state path")?.to_owned();
    name.push(".transaction");
    let dir = state.with_file_name(name);
    let mut builder = fs::DirBuilder::new();
    #[cfg(unix)]
    builder.mode(0o700);
    builder.recursive(true).create(&dir)?;
    let metadata = fs::symlink_metadata(&dir)?;
    ensure!(metadata.is_dir(), "invalid transaction directory");
    #[cfg(unix)]
    {
        // 恢复记录持有节点凭据，绝不采用其他用户控制的事务目录。
        // SAFETY: geteuid 无参数，只读当前进程的有效用户编号。
        ensure!(
            metadata.uid() == unsafe { libc::geteuid() } && metadata.mode() & 0o077 == 0,
            "transaction directory must be private and owned by agent"
        );
    }
    sync_directory(parent(&dir))?;
    Ok(dir)
}

/// 拒绝点段、链接或重复挂载导致三个事务目标实际指向同一文件。
pub(super) fn check_layout(settings: &AgentSettings, directory: &Path) -> Result<()> {
    let tx = directory.canonicalize()?;
    let mut names = std::collections::HashSet::new();
    #[cfg(unix)]
    let mut ids = std::collections::HashSet::new();
    for path in [
        &settings.xray_config_path,
        &settings.agent_state_path,
        &settings.rate_limiter_plan_path,
    ] {
        let normalized = parent(path)
            .canonicalize()?
            .join(path.file_name().context("invalid runtime path")?);
        ensure!(
            !normalized.starts_with(&tx) && names.insert(normalized),
            "overlapping runtime files"
        );
        #[cfg(unix)]
        if let Ok(m) = fs::symlink_metadata(path) {
            ensure!(
                m.is_file() && ids.insert((m.dev(), m.ino())),
                "unsafe or duplicate runtime file"
            );
        }
    }
    Ok(())
}

pub(super) fn acquire_lock(dir: &Path, name: &str) -> Result<File> {
    let guard = options().create(true).open(dir.join(name))?;
    ensure!(guard.metadata()?.is_file(), "invalid configuration lock");
    guard
        .try_lock()
        .context("another configuration writer is active")?;
    Ok(guard)
}

pub(super) fn read_optional(path: &Path) -> Result<Option<String>> {
    match fs::symlink_metadata(path) {
        Ok(meta) => ensure!(meta.is_file(), "expected a regular file"),
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e.into()),
    }
    let mut opts = OpenOptions::new();
    opts.read(true);
    #[cfg(unix)]
    opts.custom_flags(libc::O_NOFOLLOW);
    Ok(Some(io::read_to_string(opts.open(path)?)?))
}

fn prepare_private(file: &mut NamedTempFile, bytes: &[u8]) -> Result<()> {
    #[cfg(unix)]
    file.as_file()
        .set_permissions(fs::Permissions::from_mode(0o600))?;
    file.write_all(bytes)?;
    file.as_file().sync_all()?;
    ensure!(
        fs::read(file.path())? == bytes,
        "private configuration readback mismatch"
    );
    Ok(())
}

/// 候选文件保留核心要求的 .json 后缀，禁止直接放在核心的配置目录中。
pub(super) fn validation_file(settings: &AgentSettings, rendered: &str) -> Result<NamedTempFile> {
    let conf = parent(&settings.xray_config_path).canonicalize()?;
    let mut dir = transaction_dir(settings)?.canonicalize()?;
    if dir.starts_with(&conf) {
        dir = std::env::temp_dir().canonicalize()?;
        ensure!(
            !dir.starts_with(&conf),
            "agent state or TMPDIR must be outside Xray configuration directory"
        );
    }
    let mut file = Builder::new()
        .prefix("xrayc-")
        .suffix(".pending.json")
        .tempfile_in(&dir)?;
    prepare_private(&mut file, rendered.as_bytes())?;
    Ok(file)
}

pub(super) fn write_private(path: &Path, bytes: &[u8]) -> Result<()> {
    let directory = parent(path);
    fs::create_dir_all(directory)?;
    let mut tmp = NamedTempFile::new_in(directory)?;
    prepare_private(&mut tmp, bytes)?;
    tmp.persist(path).map_err(|e| e.error)?;
    sync_directory(directory)?;
    ensure!(
        fs::read(path)? == bytes,
        "committed private file readback mismatch"
    );
    Ok(())
}

pub(super) fn remove_durable(path: &Path) -> Result<()> {
    fs::remove_file(path)?;
    sync_directory(parent(path))?;
    ensure!(
        !path.try_exists()?,
        "configuration removal verification failed"
    );
    Ok(())
}

pub(super) fn restore_private(path: &Path, previous: Option<&str>) -> Result<()> {
    match previous {
        Some(data) if read_optional(path).is_ok_and(|old| old.as_deref() == Some(data)) => {
            File::open(path)?.sync_all()?;
            sync_directory(parent(path))
        }
        Some(data) => write_private(path, data.as_bytes()),
        None if path.try_exists()? => remove_durable(path),
        None => Ok(()),
    }
}

/// 正式写入和回滚共用同一条 I/O 路径。故障测试仅替换具体系统调用，
/// 控制流、实际文件、验证器、命令、错误传播和恢复记录均不打桩。
pub(super) trait FileIo {
    fn overwrite(&self, file: &mut File, bytes: &[u8]) -> io::Result<()> {
        file.rewind()?;
        // 不用 O_TRUNC，先覆盖再调整长度，避免写入前就丢失整个原文件。
        file.write_all(bytes)?;
        file.set_len(bytes.len() as u64)
    }
    fn sync(&self, file: &File) -> io::Result<()> {
        file.sync_all()
    }
    fn read_back(&self, path: &Path) -> io::Result<Vec<u8>> {
        fs::read(path)
    }
}

pub(super) struct Disk;
impl FileIo for Disk {}

pub(super) struct LiveFile<'a> {
    path: &'a Path,
    file: Option<File>,
}

impl<'a> LiveFile<'a> {
    pub(super) fn lock(path: &'a Path) -> Result<Self> {
        let file = match fs::symlink_metadata(path) {
            Ok(meta) => {
                ensure!(meta.is_file(), "unsafe Xray configuration path");
                let file = options().open(path)?;
                file.try_lock().context("Xray configuration is locked")?;
                Some(file)
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => None,
            Err(e) => return Err(e.into()),
        };
        let active = Self { path, file };
        active.verify_identity()?;
        Ok(active)
    }

    fn verify_identity(&self) -> Result<()> {
        if let Some(file) = &self.file {
            let current = fs::symlink_metadata(self.path)?;
            ensure!(current.is_file(), "Xray file path changed");
            #[cfg(unix)]
            {
                let locked = file.metadata()?;
                ensure!(
                    (current.dev(), current.ino()) == (locked.dev(), locked.ino()),
                    "Xray configuration inode changed"
                );
            }
        } else {
            ensure!(
                !self.path.try_exists()?,
                "Xray configuration appeared during commit"
            );
        }
        Ok(())
    }

    pub(super) fn overwrite(&mut self, contents: &str, io: &impl FileIo) -> Result<()> {
        self.verify_identity()?;
        let created = self.file.is_none();
        if created {
            let file = options().create_new(true).open(self.path)?;
            file.try_lock()?;
            self.file = Some(file);
        }
        let file = self.file.as_mut().context("missing Xray file")?;
        io.overwrite(file, contents.as_bytes())
            .context("write active Xray file")?;
        io.sync(file).context("sync active Xray file")?;
        if created {
            sync_directory(parent(self.path))?;
        }
        self.verify_contents(contents, io)
    }

    pub(super) fn verify_contents(&self, contents: &str, io: &impl FileIo) -> Result<()> {
        self.verify_identity()?;
        let actual = io
            .read_back(self.path)
            .context("read back active Xray file")?;
        ensure!(
            actual == contents.as_bytes(),
            "runtime config write verification failed"
        );
        self.verify_identity()
    }

    pub(super) fn restore(&mut self, previous: Option<&str>, io: &impl FileIo) -> Result<()> {
        self.verify_identity()?;
        match previous {
            // 写入前即失败时避免再次碰触完好的原文件。仍须确保持久化和读回核验成立。
            Some(text)
                if self.file.is_some()
                    && read_optional(self.path).is_ok_and(|old| old.as_deref() == Some(text)) =>
            {
                self.file
                    .as_ref()
                    .context("missing previous Xray file")?
                    .sync_all()?;
                self.verify_contents(text, io)
            }
            Some(text) => self.overwrite(text, io),
            None if self.file.is_some() => remove_durable(self.path),
            None => Ok(()),
        }
    }
}
