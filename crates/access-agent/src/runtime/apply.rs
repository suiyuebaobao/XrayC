//! 心跳与流量报告统一从这里刷新配置。编译后先交给实际核心验证，再由
//! commit 模块执行有持久恢复记录的提交，成功后才通知控制面和内存状态。
//! 验证、重载和回滚使用相同的运行时路径变量与错误脱敏逻辑。

use std::{fs, path::Path};

use anyhow::{ensure, Context};
use tokio::process::Command;
use tracing::warn;
use xrayc_xray_config::{compile_xray_config, AccessConfig};

use crate::client::{AgentClient, ConfigResultRequest, ConfigStatus};
use crate::config::{AgentSettings, RuntimeCore};

use super::apply_config::{empty_runtime_config, patch_runtime_config};
use super::commit::install_runtime_config;
use super::commit_files::{validation_file, Disk};
use super::split::split_config_for_runtime;
use super::utils::unix_now;
use super::HeartbeatOutcome;

pub(super) async fn apply_control_plane_config(
    client: &AgentClient,
    settings: &AgentSettings,
    runtime_core: RuntimeCore,
    desired_config_version: Option<String>,
    config_status: ConfigStatus,
    config: Option<AccessConfig>,
    connmark_available: bool,
) -> anyhow::Result<HeartbeatOutcome> {
    if config.is_none() && !config_status.required {
        return Ok(HeartbeatOutcome::unchanged());
    }
    // 活动缓存、计量和限速自愈使用实际交给编译器的同一份单核心配置。
    let config = config
        .as_ref()
        .map(|value| split_config_for_runtime(value, runtime_core));
    let version = desired_config_version.unwrap_or_else(|| unix_now().to_string());
    let result = render_and_apply(
        settings,
        runtime_core,
        &version,
        config.as_ref(),
        connmark_available,
    )
    .await;
    let report = ConfigResultRequest {
        node_id: settings.node_id.clone(),
        config_version: version.clone(),
        success: result.is_ok(),
        message: match &result {
            Err(error) => Some(format!("{error:#}")),
            Ok(()) if config.is_none() => Some("applied empty access config".to_owned()),
            Ok(()) => None,
        },
    };
    if let Err(error) = &result {
        warn!(%error, "runtime configuration not applied");
    }
    let receipt = client.report_config_result(&report).await;
    if result.is_err() {
        ensure!(
            receipt?.accepted,
            "configuration failure report was rejected"
        );
        return Ok(HeartbeatOutcome::unchanged());
    }

    // 本地已提交，回执传输失败不能让计量和限速自愈继续使用旧内存配置。
    // 下次心跳携带已应用版本；若控制面仍为待同步，会重新下发。
    match receipt {
        Ok(response) if response.accepted => {}
        Ok(_) => warn!("control plane rejected configuration result"),
        Err(error) => warn!(%error, "configuration committed but report failed"),
    }
    Ok(HeartbeatOutcome {
        applied_config_version: Some(version),
        replace_active_config: true,
        active_config: config,
        ..HeartbeatOutcome::unchanged()
    })
}

async fn render_and_apply(
    settings: &AgentSettings,
    runtime_core: RuntimeCore,
    version: &str,
    config: Option<&AccessConfig>,
    connmark_available: bool,
) -> anyhow::Result<()> {
    let nonempty = config
        .filter(|value| !value.access_lines.is_empty() || !value.local_exit_services.is_empty());
    let rendered = if let Some(value) = nonempty {
        let mut compiled = compile_xray_config(value)?;
        patch_runtime_config(&mut compiled, settings, runtime_core);
        serde_json::to_string_pretty(&compiled)?
    } else {
        serde_json::to_string_pretty(&empty_runtime_config(settings, runtime_core))?
    };
    let users = nonempty
        .map(|cfg| cfg.rate_limits.as_slice())
        .unwrap_or_default();
    install_runtime_config(
        settings,
        &rendered,
        config,
        version,
        users,
        connmark_available,
        &Disk,
    )
    .await
}

pub(super) async fn validate_runtime_config(
    settings: &AgentSettings,
    _runtime_core: RuntimeCore,
    rendered: &str,
) -> anyhow::Result<()> {
    let command = &settings.xray_test_command;
    ensure!(
        !command.trim().is_empty(),
        "validate rendered runtime config failed: empty validation command"
    );
    ensure_runtime_directories(settings)?;
    let candidate =
        validation_file(settings, rendered).context("prepare private Xray validation file")?;
    let validation = run_config_command(
        command,
        candidate.path(),
        "validate rendered runtime config",
    )
    .await;
    let cleanup = candidate
        .close()
        .context("remove private Xray validation file");
    match (validation, cleanup) {
        (Err(error), Err(cleanup)) => anyhow::bail!("{error:#}; {cleanup:#}"),
        (Err(error), _) => Err(error),
        (_, result) => result,
    }
}

/// 回收占用 Stats API 端口的陈旧 Xray 进程/容器。
/// 命令由部署脚本注入（基于 docker），通过环境变量拿到当前容器名与 Stats 端口，
/// 由部署脚本停止本实例残留容器并保留历史日志。命令为空时跳过（便于单测与
/// 非 docker 环境）。回收失败必须向上抛出：只要旧实例还活着，计费就可能继续读错进程，
/// 这是真实生产故障，不能静默吞掉。
pub(super) async fn reclaim_stale_xray_instances(settings: &AgentSettings) -> anyhow::Result<()> {
    let command = settings.xray_reclaim_command.trim();
    if command.is_empty() {
        return Ok(());
    }
    let output = Command::new("sh")
        .arg("-c")
        .arg(command)
        .env("XRAYC_XRAY_CONTAINER_NAME", &settings.xray_container_name)
        .env("XRAYC_XRAY_API_LISTEN_HOST", &settings.xray_api_listen_host)
        .env(
            "XRAYC_XRAY_API_LISTEN_PORT",
            settings.xray_api_listen_port.to_string(),
        )
        .output()
        .await
        .context("reclaim stale xray instances: spawn command")?;
    if output.status.success() {
        return Ok(());
    }
    anyhow::bail!(
        "reclaim stale xray instances failed: {}",
        command_failure_summary(&output.stdout, &output.stderr)
    );
}

fn ensure_runtime_directories(settings: &AgentSettings) -> anyhow::Result<()> {
    for path in [
        &settings.xray_config_path,
        &settings.agent_state_path,
        &settings.traffic_backlog_path,
        &settings.xray_access_log_path,
        &settings.rate_limiter_plan_path,
    ] {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).with_context(|| format!("create {:?}", parent))?;
        }
    }
    Ok(())
}

pub(super) async fn run_config_command(
    command: &str,
    config_path: &Path,
    action: &str,
) -> anyhow::Result<()> {
    let command = command.trim();
    anyhow::ensure!(!command.is_empty(), "{action} failed: empty command");
    let output = Command::new("sh")
        .kill_on_drop(true)
        .arg("-c")
        .arg(command)
        .env("XRAYC_XRAY_CONFIG", config_path)
        .env("XRAYC_RUNTIME_CONFIG", config_path)
        .output()
        .await
        .with_context(|| format!("{action}: spawn command"))?;
    if output.status.success() {
        return Ok(());
    }

    anyhow::bail!(
        "{action} failed: {} ({})",
        command_failure_summary(&output.stdout, &output.stderr),
        output.status
    );
}

// 命令失败输出的可诊断脱敏摘要拆到 apply_failure_summary 模块（BUG-G 可观测性），
// 这里只重导出，保持本文件聚焦配置应用主流程并守住单文件行数上限。
pub(super) use super::apply_failure_summary::command_failure_summary;

#[cfg(test)]
pub(super) async fn apply_config(
    client: &AgentClient,
    settings: &AgentSettings,
    runtime_core: RuntimeCore,
    version: &str,
    config: &AccessConfig,
) -> anyhow::Result<bool> {
    Ok(apply_control_plane_config(
        client,
        settings,
        runtime_core,
        Some(version.to_owned()),
        ConfigStatus {
            required: true,
            reason: None,
        },
        Some(config.clone()),
        true,
    )
    .await?
    .replace_active_config)
}

#[cfg(test)]
pub(super) async fn apply_empty_config(
    client: &AgentClient,
    settings: &AgentSettings,
    runtime_core: RuntimeCore,
    version: &str,
) -> anyhow::Result<bool> {
    Ok(apply_control_plane_config(
        client,
        settings,
        runtime_core,
        Some(version.to_owned()),
        ConfigStatus {
            required: true,
            reason: None,
        },
        None,
        true,
    )
    .await?
    .replace_active_config)
}
