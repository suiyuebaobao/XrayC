//! 心跳反映节点是否在线，配置回执反映新版本是否生效。
//! 前台只展示固定诊断，不直接展示核心输出、配置片段和路径。

use chrono::{DateTime, Duration, Utc};

pub(super) fn config_apply_error(dirty: bool, reason: &str) -> Option<&'static str> {
    if !dirty {
        return None;
    }
    // 兼容旧控制面保存的原始错误，以及新控制面标记的任意 Agent 失败。
    let failure = reason.strip_prefix("config_apply_failed: ");
    let detail = failure.unwrap_or(reason);
    if detail.starts_with("xray config inconsistent") {
        return Some("节点配置不一致，恢复未完成。请立即检查磁盘、缓存、限速规则和核心运行状态。");
    }
    if detail.starts_with("xray config commit failed") {
        return Some("Xray 配置写入或核验失败，新配置未提交。请检查磁盘空间与文件系统。");
    }
    if detail.starts_with("validate rendered runtime config") {
        return Some(if detail.contains("unsupported config file extension") {
            "Xray 配置验证失败，核心不支持候选文件的扩展名。请更新接入 Agent。"
        } else if detail.contains("has been removed")
            && (detail.contains("settings.vnext") || detail.contains("settings.servers"))
        {
            "Xray 配置验证失败，核心已移除旧版出口格式。请更新接入 Agent。"
        } else if detail.contains("without TLS") && detail.contains("prohibited") {
            "Xray 配置验证失败，核心禁止该明文出口。请核对出口的加密设置。"
        } else if detail.contains("empty validation command") {
            "Xray 配置验证命令为空，已拒绝应用新配置。"
        } else if detail.contains("spawn command") || detail.contains("exit status: 127") {
            "无法运行 Xray 配置验证，请检查核心和验证命令。"
        } else {
            "Xray 配置验证失败，新配置未生效。请检查节点配置和 Agent 日志。"
        });
    }
    if detail.starts_with("xray config reload failed and") {
        return Some("Xray 重载和回滚未全部成功，请立即核对节点运行状态。");
    }
    if detail.starts_with("reload runtime after config update") {
        return Some("Xray 配置重载失败，已执行回滚。");
    }
    (failure.is_some() || reason == "config_apply_failed")
        .then_some("节点报告配置应用失败，请检查 Agent 日志。")
}

pub(super) fn access_node_health_status(
    last_heartbeat_at: Option<DateTime<Utc>>,
    config_error: Option<&'static str>,
    config_synced: bool,
) -> (&'static str, &'static str) {
    let Some(last_heartbeat_at) = last_heartbeat_at else {
        return ("offline", "节点尚未上报心跳");
    };
    let heartbeat_age = Utc::now().signed_duration_since(last_heartbeat_at);
    if heartbeat_age > Duration::minutes(5) {
        return ("offline", "心跳超过 5 分钟未刷新");
    }
    if heartbeat_age > Duration::seconds(90) {
        return ("stale", "心跳已超过 90 秒");
    }
    if let Some(error) = config_error {
        return ("degraded", error);
    }
    if !config_synced {
        return ("syncing", "配置等待节点应用");
    }
    ("healthy", "心跳和配置同步正常")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn failure_is_distinct_from_a_pending_edit_or_an_offline_node() {
        let error = config_apply_error(true, "validate rendered runtime config failed: unsupported config file extension: current.json.pending");
        assert!(error.unwrap().contains("扩展名"));
        assert_eq!(
            access_node_health_status(Some(Utc::now()), error, false).0,
            "degraded"
        );
        assert_eq!(access_node_health_status(None, error, false).0, "offline");
        assert_eq!(
            access_node_health_status(Some(Utc::now() - Duration::seconds(100)), error, false).0,
            "stale"
        );
        let pending = config_apply_error(true, "admin_updated_access_entry");
        assert_eq!(pending, None);
        assert_eq!(
            access_node_health_status(Some(Utc::now()), pending, false).0,
            "syncing"
        );
        assert!(config_apply_error(false, "config_apply_failed").is_none());
    }

    #[test]
    fn shows_the_failure_stage_without_echoing_the_command_output() {
        for (detail, label) in [
            ("validate rendered runtime config failed: feature settings.vnext has been removed", "旧版出口格式"),
            ("validate rendered runtime config failed: feature settings.servers has been removed", "旧版出口格式"),
            ("validate rendered runtime config failed: vless without TLS or other encryption is prohibited", "明文出口"),
            ("validate rendered runtime config failed: invalid configuration", "验证失败"),
            ("reload runtime after config update failed", "已执行回滚"),
            ("xray config reload failed and reload after rollback also failed", "未全部成功"),
            ("xray config inconsistent: rollback failed", "恢复未完成"),
            ("xray config commit failed: sync active Xray file", "新配置未提交"),
            ("unrecognized diagnostic", "应用失败"),
        ] {
            let reason = format!("config_apply_failed: {detail} /example/path");
            let message = config_apply_error(true, &reason).unwrap();
            assert!(message.contains(label));
            assert!(!message.contains("example"));
        }
    }
}
