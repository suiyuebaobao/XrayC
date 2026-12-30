//! 按唯一用户生成订阅读模型及订阅下载结果。
//! 只缓存已提交版本的拓扑，用户身份、令牌、余额、授权和请求打点绝不进入缓存。
//! 调用者传入来自鉴权或令牌解析的用户编号，下载时还要二次匹配当前有效的令牌。
use super::rows::UserAccessLineAssignmentRow;
use crate::*;
use sqlx::PgConnection;
use std::sync::Arc;
use tokio::sync::Mutex;

pub struct SubscriptionBundle {
    pub yaml: String,
    pub options: SubscriptionOptions,
    pub userinfo_header: String,
}

#[derive(Default)]
pub(crate) struct TopologyCache {
    entry: Mutex<Option<(i64, Arc<StoreData>)>>,
}

// 避免调试仓库对象时把上游和入口配置写入日志。
impl std::fmt::Debug for TopologyCache {
    fn fmt(&self, fmt: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        fmt.debug_struct("TopologyCache").finish_non_exhaustive()
    }
}

impl TopologyCache {
    async fn snapshot(&self, conn: &mut PgConnection) -> Result<Arc<StoreData>, DbError> {
        // 版本号和所有来源表必须属于同一个可重复读快照，避免新版本配上旧缓存。
        let revision = sqlx::query_scalar::<_, i64>(
            "SELECT topology FROM subscription_read_revisions WHERE singleton",
        )
        .fetch_optional(&mut *conn)
        .await?
        .unwrap_or_default();
        let mut entry = self.entry.lock().await;
        if let Some((current, snapshot)) = entry.as_ref() {
            if *current == revision {
                return Ok(snapshot.clone());
            }
        }
        let snapshot = Arc::new(PgStore::read_topology(conn).await?);
        *entry = Some((revision, snapshot.clone()));
        Ok(snapshot)
    }
}

impl PgStore {
    pub(crate) async fn load_store_data_for_single_user(
        &self,
        user_id: Uuid,
        token_filter: Option<&str>,
    ) -> Result<StoreData, DbError> {
        let mut tx = self.pool.begin().await?;
        sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            .execute(&mut *tx)
            .await?;
        // 锁内只拿共享快照；克隆、填充用户数据和后续渲染均不占用缓存锁。
        let snapshot = self.topology.snapshot(&mut tx).await?;
        let mut data = (*snapshot).clone();
        Self::read_user_rows(&mut tx, &mut data, Some(user_id), token_filter).await?;
        data.user_access_line_assignments_authoritative = true;
        for row in sqlx::query_as::<_, UserAccessLineAssignmentRow>(
            "SELECT line_group_id, access_line_id FROM user_access_line_assignments
             WHERE user_id=$1 ORDER BY line_group_id, assigned_at, access_line_id",
        )
        .bind(user_id)
        .fetch_all(&mut *tx)
        .await?
        {
            data.user_access_line_assignments
                .push(UserAccessLineAssignment {
                    user_id,
                    line_group_id: row.line_group_id,
                    access_line_id: row.access_line_id,
                });
        }
        tx.commit().await?;
        Ok(data)
    }

    pub async fn generate_subscription_bundle(
        &self,
        token: &str,
    ) -> Result<SubscriptionBundle, DbError> {
        let user_id = self.user_id_for_subscription_token(token).await?;
        let options = SubscriptionOptions::from_json(&self.subscription_settings_json().await?);
        self.sync_subscription_assignments(user_id, options.block_unhealthy_lines)
            .await?;
        let data = self
            .load_store_data_for_single_user(user_id, Some(token))
            .await?;
        let yaml = generate_clash_yaml_with_options(&data, token, &options)?;
        // 配额响应头与 YAML 使用完全相同的授权快照。无限额度沿用客户端 total=0。
        let subscription = data
            .subscriptions
            .get(&user_id)
            .ok_or(SubscriptionError::TokenNotFound)?;
        let total = if subscription.limit_bytes == u64::MAX {
            0
        } else {
            subscription.limit_bytes
        };
        let userinfo_header = format!(
            "upload=0; download={}; total={}; expire={}",
            subscription.used_bytes,
            total,
            subscription.expires_at.timestamp()
        );
        Ok(SubscriptionBundle {
            yaml,
            options,
            userinfo_header,
        })
    }
}
