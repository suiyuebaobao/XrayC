//! 配置事务故障测试。用实际临时磁盘、快照、进程锁和子进程，
//! 只在指定文件 I/O 边界注入故障。核心真机与 bind mount 在 commit_linux 覆盖。

use std::cell::Cell;
use std::fs::{self, File};
use std::io::{self, Write};
use std::path::Path;
use std::process::Command;

use tempfile::tempdir;

use super::super::cache::{load_active_config_cache, startup_config_version};
use super::super::commit::{install_runtime_config, start_session};
use super::super::commit_files::{acquire_lock, transaction_dir, Disk, FileIo};
use super::support::test_settings;
use crate::client::AgentClient;
use crate::config::AgentSettings;

const OLD: &str = r#"{"outbounds":[]}"#;
const CRASH_CODE: i32 = 76;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Failure {
    Before,
    Partial,
    Full,
    Sync,
    Read,
    Mismatch,
    Rollback,
    Crash,
    #[cfg(unix)]
    SizeLimit,
}

pub(super) struct Fault(Failure, Cell<usize>);

impl Fault {
    pub(super) fn new(kind: Failure) -> Self {
        Self(kind, Cell::new(0))
    }
}

impl FileIo for Fault {
    fn overwrite(&self, file: &mut File, bytes: &[u8]) -> io::Result<()> {
        self.1.set(self.1.get() + 1);
        if self.1.get() > 1 {
            if self.0 == Failure::Rollback {
                return Err(io::Error::from_raw_os_error(libc::EIO));
            }
            return Disk.overwrite(file, bytes);
        }
        match self.0 {
            Failure::Before => Err(io::Error::from_raw_os_error(libc::EACCES)),
            Failure::Partial | Failure::Full | Failure::Rollback | Failure::Crash => {
                file.write_all(&bytes[..bytes.len() / 2])?;
                if self.0 == Failure::Crash {
                    file.sync_all()?;
                    // 强制退出，不运行析构和应用层清理。随后父进程走真实启动恢复入口。
                    std::process::exit(CRASH_CODE);
                }
                let errno = if self.0 == Failure::Full {
                    libc::ENOSPC
                } else {
                    libc::EIO
                };
                Err(io::Error::from_raw_os_error(errno))
            }
            #[cfg(unix)]
            Failure::SizeLimit => {
                // 只在子进程、恢复记录落盘后设置，确保每次都命中正式文件的部分写入。
                let limit = libc::rlimit {
                    rlim_cur: 256,
                    rlim_max: 256,
                };
                // SAFETY: 只使用当前进程的信号处理和有效的只读 rlimit 参数。
                unsafe {
                    assert_ne!(libc::signal(libc::SIGXFSZ, libc::SIG_IGN), libc::SIG_ERR);
                    assert_eq!(libc::setrlimit(libc::RLIMIT_FSIZE, &limit), 0);
                }
                assert_eq!(bytes.len(), 4_133);
                let e = Disk.overwrite(file, bytes).unwrap_err();
                assert_eq!(e.raw_os_error(), Some(libc::EFBIG));
                assert_eq!(file.metadata()?.len(), 256);
                Err(e)
            }
            _ => Disk.overwrite(file, bytes),
        }
    }
    fn sync(&self, file: &File) -> io::Result<()> {
        if self.0 == Failure::Sync && self.1.get() == 1 {
            return Err(io::Error::from_raw_os_error(libc::EIO));
        }
        Disk.sync(file)
    }
    fn read_back(&self, path: &Path) -> io::Result<Vec<u8>> {
        if self.1.get() == 1 {
            if self.0 == Failure::Read {
                return Err(io::Error::from_raw_os_error(libc::EIO));
            }
            if self.0 == Failure::Mismatch {
                return Ok(b"{}".to_vec());
            }
        }
        Disk.read_back(path)
    }
}

fn new_config() -> String {
    let mut value = r#"{"outbounds":[{"protocol":"blackhole"}]}"#.to_owned();
    value.push_str(&" ".repeat(4133 - value.len()));
    value
}

pub(super) fn settings_for(root: &Path) -> AgentSettings {
    let mut s = test_settings("http://127.0.0.1:1".to_owned(), root);
    s.xray_config_path = root.join("conf").join("config.json");
    fs::create_dir_all(root.join("conf")).unwrap();
    s.xray_test_command = if std::env::var_os("XRAYC_TEST_XRAY_BINARY").is_some() {
        r#""$XRAYC_TEST_XRAY_BINARY" run -test -format json -config "$XRAYC_XRAY_CONFIG""#
            .to_string()
    } else {
        r#"test -s "$XRAYC_XRAY_CONFIG" && test "$XRAYC_XRAY_CONFIG" = "$XRAYC_RUNTIME_CONFIG""#
            .to_string()
    };
    s.xray_reload_command = format!("echo reload >> '{}'", root.join("reloads").display());
    s.xray_reclaim_command.clear();
    s
}

pub(super) async fn update(
    s: &AgentSettings,
    config: &str,
    io: &impl FileIo,
) -> anyhow::Result<()> {
    install_runtime_config(s, config, None, "v-next", &[], true, io).await
}

#[tokio::test]
async fn disk_failures_restore_exact_bytes_without_reload_or_side_effects() {
    for kind in [
        Failure::Before,
        Failure::Partial,
        Failure::Full,
        Failure::Sync,
        Failure::Read,
        Failure::Mismatch,
    ] {
        let dir = tempdir().unwrap();
        let s = settings_for(dir.path());
        fs::write(&s.xray_config_path, OLD).unwrap();
        fs::write(&s.agent_state_path, "previous cache").unwrap();
        fs::write(&s.rate_limiter_plan_path, "previous plan").unwrap();
        let failure = update(&s, &new_config(), &Fault::new(kind))
            .await
            .unwrap_err();
        assert!(
            failure.to_string().contains("commit failed"),
            "unexpected {kind:?} error: {failure:#}"
        );
        assert_eq!(fs::read_to_string(&s.xray_config_path).unwrap(), OLD);
        assert_eq!(
            fs::read_to_string(&s.agent_state_path).unwrap(),
            "previous cache"
        );
        assert_eq!(
            fs::read_to_string(&s.rate_limiter_plan_path).unwrap(),
            "previous plan"
        );
        assert!(!dir.path().join("reloads").exists());
        assert!(!transaction_dir(&s).unwrap().join("rollback").exists());
    }
}

#[tokio::test]
async fn failed_rollback_is_reported_and_keeps_private_recovery_record() {
    let dir = tempdir().unwrap();
    let s = settings_for(dir.path());
    fs::write(&s.xray_config_path, OLD).unwrap();
    let failure = update(&s, &new_config(), &Fault::new(Failure::Rollback))
        .await
        .unwrap_err();
    assert!(failure
        .to_string()
        .contains("xray config inconsistent: rollback failed"));
    let tx = transaction_dir(&s).unwrap();
    let backup = tx.join("rollback");
    assert!(backup.exists());
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        assert_eq!(
            fs::metadata(&tx).unwrap().permissions().mode() & 0o777,
            0o700
        );
        assert_eq!(
            fs::metadata(&backup).unwrap().permissions().mode() & 0o777,
            0o600
        );
    }
    assert!(update(&s, "{}", &Disk)
        .await
        .unwrap_err()
        .to_string()
        .contains("pending rollback"));
    let client = AgentClient::new(&s.control_plane_url, &s.node_token).unwrap();
    let _guard = start_session(&s, &client).await.unwrap();
    assert_eq!(fs::read_to_string(&s.xray_config_path).unwrap(), OLD);
    assert!(!backup.exists());
}

#[tokio::test]
async fn reject_parallel_writer_and_unrecoverable_snapshot_before_mutating_live_file() {
    let dir = tempdir().unwrap();
    let s = settings_for(dir.path());
    fs::write(&s.xray_config_path, OLD).unwrap();
    let tx = transaction_dir(&s).unwrap();
    let lock = acquire_lock(&tx, "update.lock").unwrap();
    let e = update(&s, &new_config(), &Disk).await.unwrap_err();
    assert!(e.to_string().contains("another configuration writer"));
    drop(lock);
    fs::create_dir(tx.join("rollback")).unwrap();
    assert!(update(&s, &new_config(), &Disk).await.is_err());
    assert_eq!(fs::read_to_string(&s.xray_config_path).unwrap(), OLD);
    assert!(!dir.path().join("reloads").exists());
}

#[tokio::test]
async fn reload_rejection_restores_previous_limiter_and_cached_version() {
    let dir = tempdir().unwrap();
    let mut s = settings_for(dir.path());
    update(&s, OLD, &Disk).await.unwrap();
    let before = fs::read(&s.agent_state_path).unwrap();
    fs::write(&s.rate_limiter_plan_path, "old plan").unwrap();
    s.xray_reload_command = r#"test "$(cat "$XRAYC_XRAY_CONFIG")" = '{"outbounds":[]}'"#.into();
    let e = update(&s, &new_config(), &Disk).await.unwrap_err();
    assert!(e
        .to_string()
        .starts_with("reload runtime after config update"));
    assert_eq!(fs::read(&s.agent_state_path).unwrap(), before);
    assert_eq!(
        fs::read_to_string(&s.rate_limiter_plan_path).unwrap(),
        "old plan"
    );
    let cache = load_active_config_cache(&s).unwrap().unwrap();
    assert_eq!(
        startup_config_version(&s, Some(&cache)).await.as_deref(),
        Some("v-next")
    );
    fs::write(&s.xray_config_path, "{}").unwrap();
    assert_eq!(startup_config_version(&s, Some(&cache)).await, None);
}

#[tokio::test]
async fn interrupted_overwrite_child() {
    let Some(root) = std::env::var_os("XRAYC_TEST_TRANSACTION_ROOT") else {
        return;
    };
    let mut s = settings_for(Path::new(&root));
    s.xray_config_path = std::env::var_os("XRAYC_TEST_TRANSACTION_TARGET")
        .unwrap()
        .into();
    let mode = std::env::var("XRAYC_TEST_TRANSACTION_MODE").unwrap();
    if mode == "crash" {
        update(&s, &new_config(), &Fault::new(Failure::Crash))
            .await
            .unwrap();
        panic!("expected abrupt process exit");
    }
    #[cfg(unix)]
    {
        assert_eq!(mode, "limit");
        let err = update(&s, &new_config(), &Fault::new(Failure::SizeLimit))
            .await
            .unwrap_err();
        assert_eq!(
            err.downcast_ref::<io::Error>()
                .and_then(|e| e.raw_os_error()),
            Some(libc::EFBIG)
        );
        assert_eq!(fs::read_to_string(&s.xray_config_path).unwrap(), OLD);
    }
}

pub(super) fn run_child(root: &Path, s: &AgentSettings, mode: &str) {
    let output = Command::new(std::env::current_exe().unwrap())
        .args([
            "--exact",
            "runtime::tests::commit_faults::interrupted_overwrite_child",
            "--nocapture",
        ])
        .env("XRAYC_TEST_TRANSACTION_ROOT", root)
        .env("XRAYC_TEST_TRANSACTION_TARGET", &s.xray_config_path)
        .env("XRAYC_TEST_TRANSACTION_MODE", mode)
        .output()
        .unwrap();
    let expected = if mode == "crash" { CRASH_CODE } else { 0 };
    assert_eq!(
        output.status.code(),
        Some(expected),
        "child: {}",
        String::from_utf8_lossy(&output.stderr)
    );
}

#[cfg(unix)]
#[tokio::test]
async fn real_fsize_limit_efbig_restores_the_original_16_bytes() {
    let dir = tempdir().unwrap();
    let s = settings_for(dir.path());
    fs::write(&s.xray_config_path, OLD).unwrap();
    run_child(dir.path(), &s, "limit");
    assert_eq!(fs::read_to_string(&s.xray_config_path).unwrap(), OLD);
    assert!(!dir.path().join("reloads").exists());
    assert!(!transaction_dir(&s).unwrap().join("rollback").exists());
}

#[tokio::test]
async fn startup_recovers_abrupt_exit_before_reading_cache() {
    let dir = tempdir().unwrap();
    let s = settings_for(dir.path());
    update(&s, OLD, &Disk).await.unwrap();
    run_child(dir.path(), &s, "crash");
    assert_ne!(fs::read_to_string(&s.xray_config_path).unwrap(), OLD);
    let client = AgentClient::new(&s.control_plane_url, &s.node_token).unwrap();
    let _session = start_session(&s, &client).await.unwrap();
    assert_eq!(fs::read_to_string(&s.xray_config_path).unwrap(), OLD);
    let cache = load_active_config_cache(&s).unwrap().unwrap();
    assert_eq!(
        startup_config_version(&s, Some(&cache)).await.as_deref(),
        Some("v-next")
    );
    assert!(!transaction_dir(&s).unwrap().join("rollback").exists());
    assert!(start_session(&s, &client).await.is_err());
}

#[cfg(unix)]
#[tokio::test]
async fn protects_new_files_and_rejects_overlapping_paths() {
    use std::os::unix::fs::{symlink, MetadataExt};
    let dir = tempdir().unwrap();
    let mut s = settings_for(dir.path());
    let candidate = super::super::commit_files::validation_file(&s, OLD).unwrap();
    assert!(!candidate
        .path()
        .starts_with(s.xray_config_path.parent().unwrap()));
    assert_eq!(candidate.path().metadata().unwrap().mode() & 0o777, 0o600);
    candidate.close().unwrap();
    update(&s, OLD, &Disk).await.unwrap();
    for file in [
        &s.xray_config_path,
        &s.agent_state_path,
        &s.rate_limiter_plan_path,
    ] {
        assert_eq!(file.metadata().unwrap().mode() & 0o777, 0o600);
    }
    s.agent_state_path = dir.path().join("alias");
    symlink(&s.xray_config_path, &s.agent_state_path).unwrap();
    assert!(update(&s, &new_config(), &Disk).await.is_err());
    assert_eq!(fs::read_to_string(&s.xray_config_path).unwrap(), OLD);
    assert_eq!(
        fs::read_to_string(dir.path().join("reloads")).unwrap(),
        "reload\n"
    );
}

#[tokio::test]
async fn corrupt_journal_blocks_startup_without_exposing_or_overwriting_state() {
    let dir = tempdir().unwrap();
    let mut s = settings_for(dir.path());
    fs::write(&s.xray_config_path, OLD).unwrap();
    let undo = transaction_dir(&s).unwrap().join("rollback");
    fs::write(&undo, "incomplete-operator-fixture").unwrap();
    let (url, request) = super::support::spawn_one_shot_server().await;
    s.control_plane_url = url;
    let client = AgentClient::new(&s.control_plane_url, &s.node_token).unwrap();
    let e = start_session(&s, &client).await.unwrap_err();
    assert!(e.to_string().contains("xray config inconsistent"));
    assert_eq!(fs::read_to_string(&s.xray_config_path).unwrap(), OLD);
    let report = request.await.unwrap();
    assert!(report.contains(r#""success":false"#));
    assert!(!report.contains("incomplete-operator-fixture"));
    assert!(!report.contains("config_version"));
    assert!(undo.exists());
}

#[tokio::test]
async fn rechecks_disk_after_reload_before_marking_success() {
    let dir = tempdir().unwrap();
    let mut s = settings_for(dir.path());
    update(&s, OLD, &Disk).await.unwrap();
    let cache = fs::read(&s.agent_state_path).unwrap();
    s.xray_reload_command=r#"if [ "$(cat "$XRAYC_XRAY_CONFIG")" != '{"outbounds":[]}' ]; then echo invalid > "$XRAYC_XRAY_CONFIG"; fi"#.into();
    assert!(update(&s, &new_config(), &Disk)
        .await
        .unwrap_err()
        .to_string()
        .contains("commit failed"));
    assert_eq!(fs::read_to_string(&s.xray_config_path).unwrap(), OLD);
    assert_eq!(fs::read(&s.agent_state_path).unwrap(), cache);
}
