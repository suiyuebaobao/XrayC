//! 节点心跳事务。用同一连接校验令牌并写入版本、证书、内核及监控数据。
//! 任何无效任务结果都撤销整次写入，提交后才由接口层请求心跳配置。
use crate::*;
use uuid::Uuid;

#[derive(Default)]
pub struct HeartbeatTelemetry {
    pub agent_version: Option<String>,
    pub xray_version: Option<String>,
    pub certificates: Vec<AgentTlsCertificateReport>,
    pub renew_result: Option<AgentTlsRenewResult>,
    pub kernel_connmark_available: Option<bool>,
    pub kernel_upgrade_pending: Option<bool>,
    pub reboot_result: Option<(Uuid, String, String)>,
    pub metrics: Option<NodeRuntimeMetricsReport>,
}

impl PgStore {
    pub async fn verify_and_record_heartbeat_telemetry(
        &self,
        node: Uuid,
        token: &str,
        report: HeartbeatTelemetry,
    ) -> Result<bool, DbError> {
        if token.trim().is_empty() {
            return Ok(false);
        }
        let mut tx = self.pool.begin().await?;
        // 锁定令牌所属行，避免校验与落库之间令牌被替换。
        let expected = sqlx::query_scalar::<_, String>(
            "SELECT agent_token_hash FROM access_nodes WHERE id=$1 FOR UPDATE",
        )
        .bind(node)
        .fetch_optional(&mut *tx)
        .await?;
        if !expected
            .is_some_and(|v| constant_time_eq(v.as_bytes(), agent_token_hash(token).as_bytes()))
        {
            tx.rollback().await?;
            return Ok(false);
        }
        Self::record_agent_versions_on(
            &mut tx,
            node,
            report.agent_version.as_deref(),
            report.xray_version.as_deref(),
        )
        .await?;
        Self::record_agent_tls_status_on(&mut tx, node, report.certificates, report.renew_result)
            .await?;
        Self::record_agent_kernel_and_reboot_status_on(
            &mut tx,
            node,
            report.kernel_connmark_available,
            report.kernel_upgrade_pending,
            report.reboot_result,
        )
        .await?;
        if let Some(metrics) = report.metrics {
            Self::record_node_runtime_metrics_on(&mut tx, node, metrics).await?;
        }
        tx.commit().await?;
        Ok(true)
    }
}
