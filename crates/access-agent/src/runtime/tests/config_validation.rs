//! 验证真实下发路径上的候选文件格式、失败隔离和回滚。
//! 普通配置、显式空配置及清空节点共用同一套校验约束。

use std::fs;

use tempfile::tempdir;

use super::super::apply::apply_control_plane_config;
use super::super::cache::{load_active_config_cache, persist_active_config_cache};
use super::support::{sample_config, spawn_one_shot_server, test_settings};
use crate::client::{AgentClient, ConfigStatus};
use crate::config::RuntimeCore;

fn required() -> ConfigStatus {
    ConfigStatus {
        required: true,
        reason: Some("config_dirty".into()),
    }
}

#[tokio::test]
async fn candidate_keeps_json_extension_and_reload_uses_the_live_file() {
    for config in [Some(sample_config()), None] {
        let dir = tempdir().unwrap();
        let (base_url, request) = spawn_one_shot_server().await;
        let mut settings = test_settings(base_url, dir.path());
        settings.xray_config_path = dir.path().join("conf/current.test config.json");
        // 状态目录和配置目录分离。验证命令断言候选文件不在核心扫描目录。
        settings.xray_test_command = r#"
            set -eu
            test "$XRAYC_XRAY_CONFIG" = "$XRAYC_RUNTIME_CONFIG"
            case "$XRAYC_XRAY_CONFIG" in
              */agent-state.json.transaction/*.pending.json)
                cp "$XRAYC_XRAY_CONFIG" "$(dirname "$XRAYC_XRAY_CONFIG")/validated" ;;
              *) echo 'unsupported config file extension' >&2; exit 23 ;;
            esac"#
            .into();
        settings.xray_reload_command = r#"
            set -eu
            test "$XRAYC_XRAY_CONFIG" = "$XRAYC_RUNTIME_CONFIG"
            cmp "$XRAYC_XRAY_CONFIG" "$(dirname "$XRAYC_XRAY_CONFIG")/../agent-state.json.transaction/validated"
            touch "$XRAYC_XRAY_CONFIG.reloaded""#
            .into();
        let client = AgentClient::new(&settings.control_plane_url, &settings.node_token).unwrap();
        let outcome = apply_control_plane_config(
            &client,
            &settings,
            RuntimeCore::Xray,
            Some("new".into()),
            required(),
            config,
            true,
        )
        .await
        .unwrap();
        assert!(outcome.replace_active_config);
        assert_eq!(outcome.applied_config_version.as_deref(), Some("new"));
        assert!(dir
            .path()
            .join("conf/current.test config.json.reloaded")
            .exists());
        assert!(!dir
            .path()
            .join("conf/current.test config.json.pending.json")
            .exists());
        assert!(request.await.unwrap().contains(r#""success":true"#));
    }
}

#[tokio::test]
async fn rejected_config_preserves_running_state_and_limiter_for_every_refresh() {
    let mut empty = sample_config();
    empty.access_lines.clear();
    for config in [Some(sample_config()), Some(empty), None] {
        let dir = tempdir().unwrap();
        let (base_url, request) = spawn_one_shot_server().await;
        let mut settings = test_settings(base_url, dir.path());
        fs::write(&settings.xray_config_path, "previous config").unwrap();
        fs::write(&settings.rate_limiter_plan_path, "previous limiter").unwrap();
        persist_active_config_cache(&settings, Some("old".into()), Some(sample_config()));
        let cached = load_active_config_cache(&settings).unwrap();
        settings.xray_test_command =
            r#"echo 'failed to parse json config: invalid value' >&2; exit 23"#.into();
        settings.xray_reload_command = r#"touch "$XRAYC_XRAY_CONFIG.reloaded""#.into();
        settings.xray_reclaim_command = format!("touch {}", dir.path().join("reclaimed").display());
        let client = AgentClient::new(&settings.control_plane_url, &settings.node_token).unwrap();
        let outcome = apply_control_plane_config(
            &client,
            &settings,
            RuntimeCore::Xray,
            Some("bad".into()),
            required(),
            config,
            true,
        )
        .await
        .unwrap();
        assert!(!outcome.replace_active_config);
        assert!(outcome.applied_config_version.is_none());
        assert_eq!(load_active_config_cache(&settings).unwrap(), cached);
        assert_eq!(
            fs::read_to_string(&settings.xray_config_path).unwrap(),
            "previous config"
        );
        assert_eq!(
            fs::read_to_string(&settings.rate_limiter_plan_path).unwrap(),
            "previous limiter"
        );
        assert!(!dir.path().join("config.json.pending.json").exists());
        assert!(!dir.path().join("config.json.reloaded").exists());
        assert!(!dir.path().join("reclaimed").exists());
        let report = request.await.unwrap();
        assert!(report.contains(r#""success":false"#));
        assert!(report.contains(r#""config_version":"bad""#));
        assert!(report.contains("validate rendered runtime config"));
        assert!(report.contains("invalid value"));
    }
}

#[tokio::test]
async fn blank_validator_cannot_activate_a_configuration() {
    let dir = tempdir().unwrap();
    let (base_url, request) = spawn_one_shot_server().await;
    let mut settings = test_settings(base_url, dir.path());
    settings.xray_test_command = "  ".into();
    fs::write(&settings.xray_config_path, "original").unwrap();
    let client = AgentClient::new(&settings.control_plane_url, &settings.node_token).unwrap();
    let outcome = apply_control_plane_config(
        &client,
        &settings,
        RuntimeCore::Xray,
        Some("bad".into()),
        required(),
        None,
        true,
    )
    .await
    .unwrap();
    assert!(!outcome.replace_active_config);
    assert_eq!(
        fs::read_to_string(&settings.xray_config_path).unwrap(),
        "original"
    );
    assert!(request.await.unwrap().contains("empty validation command"));
}

#[tokio::test]
async fn reload_failure_restores_and_reloads_the_previous_json() {
    let dir = tempdir().unwrap();
    let (base_url, request) = spawn_one_shot_server().await;
    let mut settings = test_settings(base_url, dir.path());
    fs::write(&settings.xray_config_path, "{}").unwrap();
    settings.xray_test_command = r#"test -s "$XRAYC_XRAY_CONFIG""#.into();
    settings.xray_reload_command = r#"
        set -eu
        test "$XRAYC_XRAY_CONFIG" = "$XRAYC_RUNTIME_CONFIG"
        case "$XRAYC_XRAY_CONFIG" in */config.json) ;; *) exit 23 ;; esac
        echo reload >> "$XRAYC_XRAY_CONFIG.calls"
        test "$(cat "$XRAYC_XRAY_CONFIG")" = '{}'
        touch "$XRAYC_XRAY_CONFIG.restored"
    "#
    .into();
    let client = AgentClient::new(&settings.control_plane_url, &settings.node_token).unwrap();
    let outcome = apply_control_plane_config(
        &client,
        &settings,
        RuntimeCore::Xray,
        Some("v2".into()),
        required(),
        Some(sample_config()),
        true,
    )
    .await
    .unwrap();
    assert!(!outcome.replace_active_config);
    assert_eq!(
        fs::read_to_string(&settings.xray_config_path).unwrap(),
        "{}"
    );
    assert_eq!(
        fs::read_to_string(dir.path().join("config.json.calls")).unwrap(),
        "reload\nreload\n"
    );
    assert!(dir.path().join("config.json.restored").exists());
    assert!(load_active_config_cache(&settings).unwrap().is_none());
    let report = request.await.unwrap();
    assert!(report.contains(r#""success":false"#));
    assert!(report.contains("reload runtime after config update"));
}

/// 显式选择本地真实核心，避免普通单测依赖外网、系统配置或已安装的 Xray。
#[tokio::test]
#[ignore = "指定 XRAYC_TEST_XRAY_BINARY 后针对每个受支持版本执行"]
async fn real_xray_validates_candidate_outbounds_and_rejects_invalid_refresh() {
    use xrayc_xray_config::{AccessProtocol, ExitEndpoint, ExitProtocol};
    assert!(std::env::var_os("XRAYC_TEST_XRAY_BINARY").is_some());
    let dir = tempdir().unwrap();
    let mut valid = sample_config();
    let address = "exit.example.test".to_owned();
    let tls = Some(address.clone());
    let protocols = [
        ExitProtocol::Http {
            address: address.clone(),
            port: 8443,
            username: Some("example".into()),
            password: Some("example-only".into()),
        },
        ExitProtocol::Vless {
            address: address.clone(),
            port: 443,
            uuid: "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee".into(),
            security: Some("tls".into()),
            flow: None,
            server_name: tls.clone(),
            public_key: None,
            short_id: None,
            fingerprint: None,
            network: Some("tcp".into()),
            xhttp_path: None,
            xhttp_host: None,
            xhttp_mode: None,
            udp_packet_encoding: None,
        },
        ExitProtocol::Trojan {
            address,
            port: 443,
            password: "example-only".into(),
            security: Some("tls".into()),
            server_name: tls,
        },
    ];
    for (i, protocol) in protocols.into_iter().enumerate() {
        let tag = format!("exit-{i}");
        // 按真实拆分逻辑，没有线路或路由引用的出口会被过滤，必须显式引用各协议。
        let mut line = valid.access_lines[0].clone();
        line.id = format!("line-{i}");
        line.listen_port = 4400 + i as u16;
        line.default_exit_tag = tag.clone();
        valid.access_lines.push(line);
        valid.exit_endpoints.push(ExitEndpoint {
            id: tag.clone(),
            tag,
            sockopt_mark: None,
            protocol,
        });
    }
    let mut bad = valid.clone();
    bad.access_lines[0].protocol = AccessProtocol::Vless {
        flow: None,
        decryption: Some("invalid-test-decryption".into()),
    };
    for (version, config, ok) in [
        ("good", Some(valid), true),
        ("bad", Some(bad), false),
        ("clear", None, true),
    ] {
        let (base_url, request) = spawn_one_shot_server().await;
        let mut settings = test_settings(base_url, dir.path());
        settings.xray_test_command =
            r#""$XRAYC_TEST_XRAY_BINARY" run -test -format json -config "$XRAYC_XRAY_CONFIG""#
                .into();
        let client = AgentClient::new(&settings.control_plane_url, &settings.node_token).unwrap();
        let previous = fs::read(&settings.xray_config_path).ok();
        let outcome = apply_control_plane_config(
            &client,
            &settings,
            RuntimeCore::Xray,
            Some(version.into()),
            required(),
            config,
            true,
        )
        .await
        .unwrap();
        let report = request.await.unwrap();
        assert_eq!(outcome.replace_active_config, ok, "{version}");
        assert!(!dir.path().join("config.json.pending.json").exists());
        let cache = load_active_config_cache(&settings).unwrap().unwrap();
        if version == "good" {
            let active: serde_json::Value =
                serde_json::from_slice(&fs::read(&settings.xray_config_path).unwrap()).unwrap();
            for name in ["socks", "http", "vless", "trojan"] {
                assert!(active["outbounds"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .any(|out| out["protocol"] == name));
            }
        }
        if ok {
            assert_eq!(cache.config_version.as_deref(), Some(version));
            assert!(report.contains(r#""success":true"#));
        } else {
            assert!(report.contains("validate rendered runtime config"));
            assert!(report.contains("exit status: 23"));
            assert_eq!(cache.config_version.as_deref(), Some("good"));
            assert_eq!(
                fs::read(&settings.xray_config_path).unwrap(),
                previous.unwrap()
            );
        }
    }
}

#[tokio::test]
async fn startup_only_requests_recompile_when_legacy_settings_are_rejected() {
    use super::super::cache::startup_config_version;
    let dir = tempdir().unwrap();
    let mut settings = test_settings(String::new(), dir.path());
    persist_active_config_cache(&settings, Some("v1".into()), Some(sample_config()));
    let cache = load_active_config_cache(&settings).unwrap();
    for (protocol, key) in [("vless", "vnext"), ("http", "servers")] {
        let previous =
            serde_json::json!({"outbounds":[{"protocol":protocol, "settings":{(key):[{}]}}]})
                .to_string();
        fs::write(&settings.xray_config_path, &previous).unwrap();
        settings.xray_test_command = r#"test -s "$XRAYC_XRAY_CONFIG""#.into();
        assert_eq!(
            startup_config_version(&settings, cache.as_ref())
                .await
                .as_deref(),
            Some("v1")
        );
        settings.xray_test_command = "exit 23".into();
        assert_eq!(
            startup_config_version(&settings, cache.as_ref()).await,
            None
        );
        assert_eq!(
            fs::read_to_string(&settings.xray_config_path).unwrap(),
            previous
        );
        assert_eq!(load_active_config_cache(&settings).unwrap(), cache);
    }
    fs::write(&settings.xray_config_path, r#"{"outbounds":[{"protocol":"http","settings":{"address":"exit.example.test","port":443}}]}"#).unwrap();
    assert_eq!(
        startup_config_version(&settings, cache.as_ref())
            .await
            .as_deref(),
        Some("v1")
    );
}
