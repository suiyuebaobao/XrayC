//! 本模块覆盖配置应用路径中的限速器前置检查和 dry-run 命令计划。
//! 正限速配置必须先通过 limiter，不能在 disabled、dry-run 或命令失败时
//! 替换 Xray 配置。

use std::fs;
use std::sync::OnceLock;

#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;

use tempfile::tempdir;
use tokio::sync::Mutex;
use xrayc_xray_config::UserRateLimit;

use crate::client::AgentClient;
use crate::config::RuntimeCore;

use super::super::apply::apply_config;
use super::super::limiter::reconcile_limiter;
use super::support::{sample_config, spawn_one_shot_server, test_settings};

static PATH_LOCK: OnceLock<Mutex<()>> = OnceLock::new();

#[tokio::test]
async fn test_apply_config_writes_limiter_plan_when_dry_run_enabled() {
    let base_url = "http://127.0.0.1:1".to_string();
    let dir = tempdir().expect("tempdir");
    let mut settings = test_settings(base_url, dir.path());
    settings.rate_limiter_enabled = true;
    settings.rate_limiter_dry_run = true;
    settings.rate_limiter_interface = "eth0".to_string();
    settings.rate_limiter_ifb_interface = "ifb-xrayc".to_string();
    settings.rate_limiter_plan_path = dir.path().join("limiter-plan.sh");
    let mut config = sample_config();
    config.rate_limits = vec![UserRateLimit {
        user_id: "user-a".to_string(),
        xray_user_key: "u-a@xrayc.local".to_string(),
        rate_limit_bps: 25_000_000,
        rate_limit_up_bps: 25_000_000,
        rate_limit_down_bps: 25_000_000,
        mark: 65_537,
        class_id: 101,
    }];

    reconcile_limiter(&settings, &config.rate_limits, true)
        .await
        .expect("limiter dry-run plan is written");

    let rendered = fs::read_to_string(&settings.rate_limiter_plan_path)
        .expect("limiter dry-run plan was written");
    assert!(rendered
        .contains("tc class replace dev eth0 parent 1: classid 1:101 htb rate 25mbit ceil 25mbit"));
}

#[tokio::test]
async fn test_apply_config_rejects_rate_limited_config_when_limiter_disabled() {
    let (base_url, request) = spawn_one_shot_server().await;
    let dir = tempdir().expect("tempdir");
    let settings = test_settings(base_url, dir.path());
    let client =
        AgentClient::new(&settings.control_plane_url, &settings.node_token).expect("client builds");
    let mut config = sample_config();
    config.rate_limits = single_user_limit();

    let applied = apply_config(
        &client,
        &settings,
        RuntimeCore::Xray,
        "v-limiter-disabled",
        &config,
    )
    .await
    .expect("limiter disabled is reported to control plane");

    assert!(!applied);
    assert!(
        !settings.xray_config_path.exists(),
        "xray config must not be written when limiter is disabled"
    );
    let request = request.await.expect("server task joins");
    assert!(request.contains(r#""success":false"#));
    assert!(request.contains("rate limiter"));
}

#[tokio::test]
async fn test_apply_config_rejects_rate_limited_config_when_limiter_dry_run_enabled() {
    let (base_url, request) = spawn_one_shot_server().await;
    let dir = tempdir().expect("tempdir");
    let mut settings = test_settings(base_url, dir.path());
    settings.rate_limiter_enabled = true;
    settings.rate_limiter_dry_run = true;
    let client =
        AgentClient::new(&settings.control_plane_url, &settings.node_token).expect("client builds");
    let mut config = sample_config();
    config.rate_limits = single_user_limit();

    let applied = apply_config(
        &client,
        &settings,
        RuntimeCore::Xray,
        "v-limiter-dry-run",
        &config,
    )
    .await
    .expect("limiter dry-run is reported to control plane");

    assert!(!applied);
    assert!(
        !settings.xray_config_path.exists(),
        "xray config must not be written when limiter dry-run is enabled"
    );
    let request = request.await.expect("server task joins");
    assert!(request.contains(r#""success":false"#));
    assert!(request.contains("dry-run"));
}

#[tokio::test]
async fn test_apply_config_does_not_replace_xray_when_limiter_plan_write_fails() {
    let (base_url, request) = spawn_one_shot_server().await;
    let dir = tempdir().expect("tempdir");
    let mut settings = test_settings(base_url, dir.path());
    settings.rate_limiter_enabled = true;
    let blocked_parent = dir.path().join("not-a-directory");
    fs::write(&blocked_parent, "file").expect("write blocking file");
    settings.rate_limiter_plan_path = blocked_parent.join("limiter-plan.sh");
    fs::write(&settings.xray_config_path, "previous-good-config").expect("write previous config");
    let client =
        AgentClient::new(&settings.control_plane_url, &settings.node_token).expect("client builds");
    let mut config = sample_config();
    config.rate_limits = single_user_limit();

    let applied = apply_config(
        &client,
        &settings,
        RuntimeCore::Xray,
        "v-limiter-plan-fails",
        &config,
    )
    .await
    .expect("limiter failure is reported to control plane");

    assert!(!applied);
    assert_eq!(
        fs::read_to_string(&settings.xray_config_path).expect("config restored"),
        "previous-good-config"
    );
    let request = request.await.expect("server task joins");
    assert!(request.contains(r#""success":false"#));
}

#[tokio::test]
async fn test_apply_config_restores_old_limiter_after_partial_command_failure() {
    // 模拟部分 tc 命令已执行，新用户级限速命令失败；只能从旧缓存重建原规则。
    let _path_guard = PATH_LOCK.get_or_init(|| Mutex::new(())).lock().await;
    let (base_url, request) = spawn_one_shot_server().await;
    let dir = tempdir().unwrap();
    let bin = dir.path().join("bin");
    let log = dir.path().join("executed");
    install_fake_limiter_commands(bin.clone());
    let original_path = std::env::var("PATH").unwrap_or_default();
    let _env_guard = EnvVarGuard::set("PATH", format!("{}:{original_path}", bin.display()));
    let mut settings = test_settings(base_url, dir.path());
    settings.rate_limiter_enabled = true;
    settings.xray_reload_command = r#"touch "$XRAYC_XRAY_CONFIG.reloaded""#.into();
    let mut old = sample_config();
    old.rate_limits = single_user_limit();
    let previous = &mut old.rate_limits[0];
    previous.rate_limit_bps = 5_000_000;
    previous.rate_limit_up_bps = 5_000_000;
    previous.rate_limit_down_bps = 5_000_000;
    fs::write(&settings.xray_config_path, "{}").unwrap();
    super::super::cache::persist_active_config_cache(
        &settings,
        Some("old".into()),
        Some(old.clone()),
    );
    let cache = fs::read(&settings.agent_state_path).unwrap();
    reconcile_limiter(&settings, &old.rate_limits, true)
        .await
        .unwrap();
    let plan = fs::read(&settings.rate_limiter_plan_path).unwrap();
    write_executable(
        bin.join("tc"),
        &format!(
            r#"#!/bin/sh
echo "$*" >> '{}'
case "$*" in *"rate 25mbit"*) exit 1 ;; esac
"#,
            log.display()
        ),
    );
    let client = AgentClient::new(&settings.control_plane_url, &settings.node_token).unwrap();
    let mut config = sample_config();
    config.rate_limits = single_user_limit();
    assert!(!apply_config(
        &client,
        &settings,
        RuntimeCore::Xray,
        "v-limiter-command-fails",
        &config
    )
    .await
    .unwrap());
    assert_eq!(
        fs::read_to_string(&settings.xray_config_path).unwrap(),
        "{}"
    );
    assert_eq!(fs::read(&settings.agent_state_path).unwrap(), cache);
    assert_eq!(fs::read(&settings.rate_limiter_plan_path).unwrap(), plan);
    assert!(!dir.path().join("config.json.reloaded").exists());
    let executed = fs::read_to_string(log).unwrap();
    assert!(executed.find("rate 25mbit").unwrap() < executed.find("rate 5mbit").unwrap());
    let request = request.await.unwrap();
    assert!(request.contains(r#""success":false"#));
    assert!(request.contains("apply runtime limiter rules"));
    assert!(!request.contains("config inconsistent"));
}

#[tokio::test]
async fn test_apply_config_dry_run_simulates_independent_multi_user_limiter_rules() {
    let base_url = "http://127.0.0.1:1".to_string();
    let dir = tempdir().expect("tempdir");
    let mut settings = test_settings(base_url, dir.path());
    settings.rate_limiter_enabled = true;
    settings.rate_limiter_dry_run = true;
    settings.rate_limiter_interface = "eth0".to_string();
    settings.rate_limiter_ifb_interface = "ifb-xrayc".to_string();
    settings.rate_limiter_plan_path = dir.path().join("multi-user-limiter-plan.sh");
    let mut config = sample_config();
    config.rate_limits = vec![
        UserRateLimit {
            user_id: "user-b".to_string(),
            xray_user_key: "u-b@xrayc.local".to_string(),
            rate_limit_bps: 50_000_000,
            rate_limit_up_bps: 50_000_000,
            rate_limit_down_bps: 50_000_000,
            mark: 65_538,
            class_id: 102,
        },
        UserRateLimit {
            user_id: "user-a".to_string(),
            xray_user_key: "u-a@xrayc.local".to_string(),
            rate_limit_bps: 25_000_000,
            rate_limit_up_bps: 25_000_000,
            rate_limit_down_bps: 25_000_000,
            mark: 65_537,
            class_id: 101,
        },
        UserRateLimit {
            user_id: "user-unlimited".to_string(),
            xray_user_key: "u-unlimited@xrayc.local".to_string(),
            rate_limit_bps: 0,
            rate_limit_up_bps: 0,
            rate_limit_down_bps: 0,
            mark: 65_539,
            class_id: 103,
        },
    ];

    reconcile_limiter(&settings, &config.rate_limits, true)
        .await
        .expect("limiter dry-run plan is written");

    let rendered = fs::read_to_string(&settings.rate_limiter_plan_path)
        .expect("limiter dry-run plan was written");
    assert!(rendered
        .contains("tc class replace dev eth0 parent 1: classid 1:101 htb rate 25mbit ceil 25mbit"));
    assert!(rendered.contains(
        "tc class replace dev ifb-xrayc parent 2: classid 2:101 htb rate 25mbit ceil 25mbit"
    ));
    assert!(rendered
        .contains("tc class replace dev eth0 parent 1: classid 1:102 htb rate 50mbit ceil 50mbit"));
    assert!(rendered.contains(
        "tc class replace dev ifb-xrayc parent 2: classid 2:102 htb rate 50mbit ceil 50mbit"
    ));
    assert!(rendered.contains(
        "tc filter replace dev eth0 parent 1: protocol ip prio 101 handle 65537 fw flowid 1:101"
    ));
    assert!(rendered.contains(
        "tc filter replace dev ifb-xrayc parent 2: protocol ip prio 102 handle 65538 fw flowid 2:102"
    ));
    assert!(rendered.contains(
        "iptables -t mangle -A XRAYC_LIMITER_OUTPUT -m mark --mark 65537 -j CONNMARK --save-mark"
    ));
    assert!(rendered.contains(
        "iptables -t mangle -A XRAYC_LIMITER_OUTPUT -m mark --mark 65538 -j CONNMARK --save-mark"
    ));
    // 下行整形必须随真实 apply 路径一并落盘：缺这条回程不进 IFB、下载不限速。
    assert!(rendered.contains(
        "tc filter add dev eth0 parent ffff: protocol ip prio 32766 matchall action connmark action mirred egress redirect dev ifb-xrayc"
    ));
    assert!(rendered.contains("modprobe act_connmark || true"));
    assert!(rendered
        .contains("iptables -t mangle -A XRAYC_LIMITER_PREROUTING -j CONNMARK --restore-mark"));
    assert!(!rendered.contains("1:103"));
    assert!(!rendered.contains("2:103"));
    assert!(!rendered.contains("--mark 65539"));
    assert!(!rendered.contains("protocol tcp"));
    assert!(!rendered.contains("--protocol tcp"));
    assert!(!rendered.contains("-p tcp"));

    let user_a_index = rendered.find("classid 1:101").expect("user-a class");
    let user_b_index = rendered.find("classid 1:102").expect("user-b class");
    assert!(user_a_index < user_b_index);
}

fn single_user_limit() -> Vec<UserRateLimit> {
    vec![UserRateLimit {
        user_id: "user-a".to_string(),
        // 与 sample_config() 的用户对应，避免被真实的单核心拆分器过滤。
        xray_user_key: "user-1".to_string(),
        rate_limit_bps: 25_000_000,
        rate_limit_up_bps: 25_000_000,
        rate_limit_down_bps: 25_000_000,
        mark: 65_537,
        class_id: 101,
    }]
}

fn install_fake_limiter_commands(bin_dir: std::path::PathBuf) {
    fs::create_dir_all(&bin_dir).expect("create fake bin");
    write_executable(bin_dir.join("iptables"), "#!/bin/sh\nexit 0\n");
    write_executable(bin_dir.join("ip"), "#!/bin/sh\nexit 0\n");
    write_executable(bin_dir.join("modprobe"), "#!/bin/sh\nexit 0\n");
    write_executable(bin_dir.join("tc"), "#!/bin/sh\nexit 0\n");
}

fn write_executable(path: std::path::PathBuf, content: &str) {
    fs::write(&path, content).expect("write fake command");
    #[cfg(unix)]
    {
        let mut permissions = fs::metadata(&path).expect("metadata").permissions();
        permissions.set_mode(0o755);
        fs::set_permissions(path, permissions).expect("chmod fake command");
    }
}

struct EnvVarGuard {
    key: &'static str,
    original: Option<std::ffi::OsString>,
}

impl EnvVarGuard {
    fn set(key: &'static str, value: String) -> Self {
        let original = std::env::var_os(key);
        std::env::set_var(key, value);
        Self { key, original }
    }
}

impl Drop for EnvVarGuard {
    fn drop(&mut self) {
        if let Some(original) = &self.original {
            std::env::set_var(self.key, original);
        } else {
            std::env::remove_var(self.key);
        }
    }
}

#[tokio::test]
async fn idle_nodes_skip_shaping_but_stale_plans_still_require_cleanup() {
    let _path_guard = PATH_LOCK.get_or_init(|| Mutex::new(())).lock().await;
    let dir = tempdir().unwrap();
    let bin = dir.path().join("bin");
    let marker = dir.path().join("touched");
    install_fake_limiter_commands(bin.clone());
    write_executable(
        bin.join("tc"),
        &format!("#!/bin/sh\necho called >> '{}'\n", marker.display()),
    );
    let original_path = std::env::var("PATH").unwrap_or_default();
    let _env_guard = EnvVarGuard::set("PATH", format!("{}:{original_path}", bin.display()));
    for (n, expect_cleanup) in [(1, false), (2, false), (3, true), (4, true)] {
        let (base_url, request) = spawn_one_shot_server().await;
        let mut settings = test_settings(base_url, dir.path());
        settings.rate_limiter_enabled = true;
        if n == 4 {
            // 运行配置中已有用户，计划与缓存都缺失时不能误当成首次安装。
            fs::remove_file(&marker).unwrap();
            fs::remove_file(&settings.agent_state_path).unwrap();
            fs::remove_file(&settings.rate_limiter_plan_path).unwrap();
        } else if expect_cleanup {
            fs::write(
                &settings.rate_limiter_plan_path,
                "# legacy plan with outstanding shaping",
            )
            .unwrap();
        }
        let client = AgentClient::new(&settings.control_plane_url, &settings.node_token).unwrap();
        assert!(apply_config(
            &client,
            &settings,
            RuntimeCore::Xray,
            &format!("v{n}"),
            &sample_config()
        )
        .await
        .unwrap());
        assert_eq!(marker.exists(), expect_cleanup);
        assert!(request.await.unwrap().contains(r#""success":true"#));
    }
}
