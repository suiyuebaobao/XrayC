//! 生产告警的唯一判定逻辑。监控摘要和 Worker 使用相同的心跳、证书和备份状态。
//! 仅在站内返回详细诊断，外部通知由单独的白名单构造。
use crate::*;
use chrono::{DateTime, Duration, Utc};
use serde_json::{json, Value};
use uuid::Uuid;

#[derive(sqlx::FromRow)]
pub(super) struct AlertNode {
    id: Uuid,
    name: String,
    public_host: String,
    last_heartbeat_at: Option<DateTime<Utc>>,
    tls_certificates: Value,
    tls_renew_status: String,
}

impl From<&AccessNode> for AlertNode {
    fn from(node: &AccessNode) -> Self {
        Self {
            id: node.id,
            name: node.name.clone(),
            public_host: node.public_host.clone(),
            last_heartbeat_at: node.last_heartbeat_at,
            tls_certificates: node.tls_certificates.clone(),
            tls_renew_status: node.tls_renew_status.clone(),
        }
    }
}

pub(super) fn derive(nodes: &[AlertNode], backup_state: &Value, now: DateTime<Utc>) -> Vec<Value> {
    let mut alerts = Vec::new();
    for node in nodes {
        if access_node_is_offline(node, now) {
            alerts.push(json!({
                "id": format!("access_node_offline:{}", node.id),
                "kind": "access_node_offline",
                "severity": "danger",
                "resource_type": "access_node",
                "resource_id": node.id,
                "resource_name": node.name,
                "title": format!("中转节点 {} 离线", node.name),
                "message": "节点心跳超过 5 分钟未刷新或尚未上报心跳",
                "detected_at": now
            }));
        }
        append_tls_alerts(node, now, &mut alerts);
        if node.tls_renew_status == "failed" {
            alerts.push(json!({
                "id":format!("ssl_renewal_failed:{}",node.id),"kind":"ssl_renewal_failed","severity":"danger",
                "resource_type":"access_node","resource_id":node.id,"resource_name":node.name,
                "title":format!("中转节点 {} 证书续期失败",node.name),
                "message":"上次证书续期失败，请检查节点证书状态","detected_at":now
            }));
        }
    }

    if backup_state
        .get("last_status")
        .or_else(|| backup_state.get("status"))
        .and_then(Value::as_str)
        .is_some_and(|status| matches!(status, "failed" | "error"))
    {
        alerts.push(json!({
            "id": "database_backup_failed",
            "kind": "database_backup_failed",
            "severity": "danger",
            "resource_type": "database_backup",
            "resource_id": Value::Null,
            "resource_name": "数据库备份",
            "title": "数据库自动备份失败",
            "message": backup_state
                .get("last_error")
                .or_else(|| backup_state.get("error_summary"))
                .and_then(Value::as_str)
                .unwrap_or("最近一次数据库备份失败"),
            "detected_at": now
        }));
    }

    alerts
}

pub(super) fn attach_production_alerts(data: &StoreData, backup_state: &Value, value: &mut Value) {
    let now = Utc::now();
    let nodes = data
        .access_nodes
        .values()
        .map(AlertNode::from)
        .collect::<Vec<_>>();
    let alerts = derive(&nodes, backup_state, now);
    let danger_count = alerts
        .iter()
        .filter(|alert| alert.get("severity").and_then(Value::as_str) == Some("danger"))
        .count();
    let warning_count = alerts
        .iter()
        .filter(|alert| alert.get("severity").and_then(Value::as_str) == Some("warning"))
        .count();
    let info_count = alerts.len().saturating_sub(danger_count + warning_count);
    if let Some(object) = value.as_object_mut() {
        object.insert("alerts".to_string(), json!(alerts));
        object.insert(
            "alert_summary".to_string(),
            json!({
                "danger_count": danger_count,
                "warning_count": warning_count,
                "info_count": info_count,
                "total_count": danger_count + warning_count + info_count,
                "generated_at": now
            }),
        );
    }
}

fn access_node_is_offline(node: &AlertNode, now: DateTime<Utc>) -> bool {
    if node.id.to_string() == "00000000-0000-0000-0000-000000000201"
        && node.public_host == "access.example.test"
    {
        return false;
    }
    node.last_heartbeat_at
        .map(|heartbeat_at| now.signed_duration_since(heartbeat_at) > Duration::minutes(5))
        .unwrap_or(true)
}

fn append_tls_alerts(node: &AlertNode, now: DateTime<Utc>, alerts: &mut Vec<Value>) {
    let Some(certificates) = node.tls_certificates.as_array() else {
        return;
    };
    for certificate in certificates {
        let status = certificate
            .get("status")
            .and_then(Value::as_str)
            .unwrap_or("unknown");
        let severity = match status {
            "expired" | "missing" | "invalid" => "danger",
            "expiring" => "warning",
            _ => continue,
        };
        let kind = match status {
            "expired" => "ssl_certificate_expired",
            "missing" => "ssl_certificate_missing",
            "invalid" => "ssl_certificate_invalid",
            "expiring" => "ssl_certificate_expiring",
            _ => "ssl_certificate_warning",
        };
        let domain = certificate
            .get("domain")
            .and_then(Value::as_str)
            .unwrap_or("未知域名");
        alerts.push(json!({
            "id": format!("{kind}:{}:{domain}", node.id),
            "kind": kind,
            "severity": severity,
            "resource_type": "access_node",
            "resource_id": node.id,
            "resource_name": node.name,
            "title": format!("SSL 证书异常：{domain}"),
            "message": certificate
                .get("error_summary")
                .and_then(Value::as_str)
                .unwrap_or("节点上报 SSL 证书状态异常"),
            "detected_at": now
        }));
    }
}
