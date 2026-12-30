//! 仅对新发与恢复状态进行外发。单飞事务中读取真实告警，送达后再写进度。
//! 多 Worker 共用同一份站点状态，不把上游地址、错误正文或认证字段写进通知。
use super::{
    notification_settings,
    production_alerts::{self, AlertNode},
};
use crate::{alert_transport::Target, DbError, PgStore};
use chrono::Utc;
use serde_json::{json, Value};
use std::{collections::BTreeMap, future::Future};

const STATE: &str = "alert_notification_state";
const DELIVERY_LOCK: i64 = 202_612_300_021;
const MAX_CHANGES: usize = 32;
type Signals = BTreeMap<String, String>;

fn event_kind(name: &str) -> Option<&'static str> {
    match name {
        "access_node_offline" => Some("节点心跳离线"),
        "ssl_certificate_expired" => Some("证书已过期"),
        "ssl_certificate_missing" => Some("证书缺失"),
        "ssl_certificate_invalid" => Some("证书无效"),
        "ssl_certificate_expiring" => Some("证书即将到期"),
        "ssl_renewal_failed" => Some("证书续期失败"),
        "database_backup_failed" => Some("数据库备份失败"),
        _ => None,
    }
}

fn active(items: &[Value]) -> Signals {
    let mut current = Signals::new();
    for alert in items {
        let kind = alert["kind"].as_str().unwrap_or_default();
        if event_kind(kind).is_none() {
            continue;
        }
        let id = alert["resource_id"].as_str().unwrap_or("database");
        // 自由填写的资源名称可能本身就是服务器地址或密钥。不符合短显示名约束时只留资源代号。
        let name = alert["resource_name"].as_str().unwrap_or_default().trim();
        let safe = if !name.is_empty()
            && name.chars().count() <= 24
            && name
                .chars()
                .all(|c| c.is_alphabetic() || c.is_ascii_digit() || " _-".contains(c))
            && !name.to_ascii_lowercase().contains("token")
            && !name.to_ascii_lowercase().contains("password")
            && name.chars().filter(char::is_ascii_digit).count() <= 5
        {
            name.to_owned()
        } else {
            format!("节点 {}", id.chars().take(8).collect::<String>())
        };
        current.insert(format!("{kind}:{id}"), safe);
    }
    current
}

// 不同证书域名可能同时出现同一故障。按告警种类和资源合并，最后一个恢复才发送恢复。
// 每次仅确认本次消息实际列出的状态变化。超过单条上限的部分留到下次巡检。
fn transitions(previous: &Signals, current: &Signals) -> (Signals, Vec<String>) {
    let mut acknowledged = previous.clone();
    let mut lines = Vec::new();
    for (source, other, is_active) in [(current, previous, true), (previous, current, false)] {
        for (key, name) in source {
            if other.contains_key(key) {
                continue;
            }
            let Some(label) = key.split_once(':').and_then(|(kind, _)| event_kind(kind)) else {
                continue;
            };
            let status = if is_active {
                acknowledged.insert(key.to_string(), name.clone());
                "新发"
            } else {
                acknowledged.remove(key);
                "恢复"
            };
            lines.push(format!("【{status}】{name} · {label}"));
            if lines.len() == MAX_CHANGES {
                return (acknowledged, lines);
            }
        }
    }
    (acknowledged, lines)
}

impl PgStore {
    pub async fn notify_alert_changes(&self) -> Result<usize, DbError> {
        self.notify_changes_with(|target, text| async move { target.send(&text).await })
            .await
    }

    pub(crate) async fn notify_changes_with<F, Fut>(&self, send: F) -> Result<usize, DbError>
    where
        F: FnOnce(Target, String) -> Fut,
        Fut: Future<Output = Result<(), DbError>>,
    {
        let mut tx = self.pool.begin().await?;
        let locked = sqlx::query_scalar::<_, bool>("SELECT pg_try_advisory_xact_lock($1)")
            .bind(DELIVERY_LOCK)
            .fetch_one(&mut *tx)
            .await?;
        if !locked {
            return Ok(0);
        }
        let settings = notification_settings::read(&mut tx).await?;
        let cfg = &settings["alert_notification"];
        if cfg["enabled"] != true {
            return Ok(0);
        }
        let state = sqlx::query_scalar::<_, Value>(
            "SELECT setting_value FROM site_settings WHERE setting_key=$1",
        )
        .bind(STATE)
        .fetch_optional(&mut *tx)
        .await?
        .unwrap_or_else(|| json!({}));
        let previous: Signals = serde_json::from_value(state)
            .map_err(|_| DbError::InvalidInput("告警送达记录格式无效".into()))?;
        let nodes=sqlx::query_as::<_,AlertNode>(
            "SELECT id,name,public_host,last_heartbeat_at,tls_certificates,tls_renew_status FROM access_nodes"
        ).fetch_all(&mut *tx).await?;
        let backup = sqlx::query_scalar::<_, Value>(
            "SELECT setting_value FROM site_settings WHERE setting_key='database_backup_state'",
        )
        .fetch_optional(&mut *tx)
        .await?
        .unwrap_or(Value::Null);
        let now = Utc::now();
        let current = active(&production_alerts::derive(&nodes, &backup, now));
        let (next, lines) = transitions(&previous, &current);
        if lines.is_empty() {
            return Ok(0);
        }
        let text = format!("XrayC · {}\n{}", now.to_rfc3339(), lines.join("\n"));
        let target = notification_settings::target(cfg)?;
        // 传输有独立总超时，异常直接回滚。锁随事务释放，重启后仍能判断上次已通知状态。
        send(target, text).await?;
        sqlx::query("INSERT INTO site_settings(setting_key,setting_value,updated_at) VALUES ($1,$2,now())
            ON CONFLICT(setting_key) DO UPDATE SET setting_value=EXCLUDED.setting_value,updated_at=now()")
            .bind(STATE).bind(json!(next)).execute(&mut *tx).await?;
        tx.commit().await?;
        Ok(lines.len())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bounded_delivery_keeps_excess_for_next_round() {
        let current = (0..40)
            .map(|i| (format!("access_node_offline:{i}"), format!("节点 {i}")))
            .collect();
        let (first, lines) = transitions(&Signals::new(), &current);
        assert_eq!(lines.len(), MAX_CHANGES);
        let (second, lines) = transitions(&first, &current);
        assert_eq!(lines.len(), 40 - MAX_CHANGES);
        assert_eq!(second, current);
        assert!(transitions(&second, &current).1.is_empty());
    }
    #[test]
    fn outbound_text_does_not_contain_addresses_or_error_details() {
        let alerts = vec![
            json!({"kind":"ssl_renewal_failed","resource_id":"a","resource_name":"203.0.113.1","message":"unsafe"}),
        ];
        let (_, lines) = transitions(&Signals::new(), &active(&alerts));
        assert_eq!(lines, ["【新发】节点 a · 证书续期失败"]);
    }
}
