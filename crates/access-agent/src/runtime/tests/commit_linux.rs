//! 仅在指定隔离 Linux 容器执行。必须使用独立的空测试文件做单文件挂载。
//! 各版真实 Xray 都要验证配置、启动统计监听，并检查故障后 inode 和恢复记录。
//! 若提供额外的小容量 tmpfs，则写到真实磁盘空间耗尽后再恢复。

use std::fs;
use std::io;
use std::net::{TcpListener, TcpStream};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

use super::super::apply_config::empty_runtime_config;
use super::super::cache::load_active_config_cache;
use super::super::commit::start_session;
use super::super::commit_files::{transaction_dir, Disk};
use super::commit_faults::{run_child, settings_for, update, Failure, Fault};
use crate::client::AgentClient;
use crate::config::{AgentSettings, RuntimeCore};

fn is_mount(path: &Path, fs_type: Option<&str>) -> bool {
    fs::read_to_string("/proc/self/mountinfo")
        .unwrap()
        .lines()
        .any(|line| {
            line.split_whitespace().nth(4) == path.to_str()
                && fs_type.is_none_or(|kind| line.contains(&format!(" - {kind} ")))
        })
}

fn prove_xray_starts(settings: &AgentSettings) {
    let port = settings.xray_api_listen_port;
    let mut child = Command::new(std::env::var_os("XRAYC_TEST_XRAY_BINARY").unwrap())
        .args(["run", "-config"])
        .arg(&settings.xray_config_path)
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let mut ready = false;
    for _ in 0..100 {
        if child.try_wait().unwrap().is_some() {
            break;
        }
        if TcpStream::connect(("127.0.0.1", port)).is_ok() {
            ready = true;
            break;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    let _ = child.kill();
    child.wait().unwrap();
    assert!(
        ready,
        "real Xray failed to start with the restored configuration"
    );
}

async fn disk_full(root: &Path, old: &str, settings: &AgentSettings) {
    assert!(
        is_mount(root, Some("tmpfs")),
        "test requires a dedicated tmpfs"
    );
    assert_eq!(
        fs::read_dir(root).unwrap().count(),
        0,
        "test tmpfs must be empty"
    );
    let mut s = settings.clone();
    s.xray_config_path = root.join("old.json");
    fs::write(&s.xray_config_path, old).unwrap();
    let oversized = format!("{old}{}", " ".repeat(4 * 1024 * 1024));
    let err = update(&s, &oversized, &Disk).await.unwrap_err();
    assert_eq!(
        err.downcast_ref::<io::Error>()
            .and_then(|e| e.raw_os_error()),
        Some(libc::ENOSPC),
        "expected ENOSPC: {err:#}"
    );
    assert_eq!(fs::read_to_string(&s.xray_config_path).unwrap(), old);
    prove_xray_starts(&s);
    println!("ENOSPC and subsequent Xray startup passed");
}

#[tokio::test]
#[ignore = "仅供隔离 Docker 单文件挂载与真实 Xray 回归"]
async fn real_xray_commits_bind_mount() {
    assert!(std::env::var_os("XRAYC_TEST_XRAY_BINARY").is_some());
    let mount = PathBuf::from(
        std::env::var_os("XRAYC_TEST_BIND_CONFIG").expect("dedicated empty bind file required"),
    );
    assert!(is_mount(&mount, None), "not a single-file mount");
    let initial = fs::symlink_metadata(&mount).unwrap();
    assert!(initial.is_file() && initial.len() == 0);
    let dir = tempfile::tempdir().unwrap();
    let mut s = settings_for(dir.path());
    s.xray_config_path = mount.clone();
    s.xray_api_listen_port = TcpListener::bind(("127.0.0.1", 0))
        .unwrap()
        .local_addr()
        .unwrap()
        .port();
    let old = empty_runtime_config(&s, RuntimeCore::Xray).to_string();
    update(&s, &old, &Disk).await.unwrap();
    let saved = load_active_config_cache(&s).unwrap();
    let invalid = r#"{"inbounds":[{"protocol":"invalid-test-protocol","port":12345}]}"#;
    let bad = update(&s, invalid, &Disk).await.unwrap_err();
    assert!(bad.to_string().contains("validate rendered runtime config"));
    let proposed = format!("{old}{}", " ".repeat(4096));
    for kind in [
        Failure::Before,
        Failure::Partial,
        Failure::Sync,
        Failure::Read,
        Failure::Mismatch,
    ] {
        let failure = update(&s, &proposed, &Fault::new(kind)).await.unwrap_err();
        assert!(
            failure.to_string().starts_with("xray config commit failed"),
            "{kind:?}: {failure:#}"
        );
        assert_eq!(fs::read_to_string(&mount).unwrap(), old);
        assert_eq!(load_active_config_cache(&s).unwrap(), saved);
        assert_eq!(fs::metadata(&mount).unwrap().ino(), initial.ino());
        assert_eq!(fs::metadata(&mount).unwrap().mode(), initial.mode());
    }
    assert_eq!(
        fs::read_to_string(dir.path().join("reloads")).unwrap(),
        "reload\n"
    );
    prove_xray_starts(&s);
    println!("single-file bind mount, validation, injected I/O faults, unchanged inode and startup passed");

    run_child(dir.path(), &s, "crash");
    assert_ne!(fs::read_to_string(&mount).unwrap(), old);
    let client = AgentClient::new(&s.control_plane_url, &s.node_token).unwrap();
    let _session = start_session(&s, &client).await.unwrap();
    assert_eq!(fs::read_to_string(&mount).unwrap(), old);
    assert_eq!(fs::metadata(&mount).unwrap().ino(), initial.ino());
    assert_eq!(load_active_config_cache(&s).unwrap(), saved);
    assert!(!transaction_dir(&s).unwrap().join("rollback").exists());
    prove_xray_starts(&s);
    println!("interrupted update, automated startup recovery and Xray restart passed");

    if let Some(tmpfs) = std::env::var_os("XRAYC_TEST_SMALL_FS") {
        disk_full(Path::new(&tmpfs), &old, &s).await;
    }
}
