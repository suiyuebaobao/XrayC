//! 按同一个 SQL 快照收敛入口和出口授权。单用户订阅仅访问该用户的记录。
//! 多节点并发重算只共享已成功提交、同版本、同策略且订阅未过期的一轮。
use crate::*;
use chrono::{DateTime, Utc};
use std::time::Instant;

// 只拼接静态 SQL。单用户路径用明确等值条件，避免可空参数造成全站扫描。
const USER_SQL: &str = concat!(
    "WITH targets AS NOT MATERIALIZED (SELECT id, disabled FROM users WHERE id=$3)",
    include_str!("assignments_batch.sql")
);
const ALL_SQL: &str = concat!(
    "WITH targets AS NOT MATERIALIZED (SELECT id, disabled FROM users)",
    include_str!("assignments_batch.sql")
);

#[derive(Debug)]
pub(crate) struct SyncStamp {
    revision: (i64, i64),
    block: bool,
    finished: Instant,
    next_expiry: Option<DateTime<Utc>>,
}

impl PgStore {
    pub(super) async fn sync_subscription_assignments(
        &self,
        user_id: Uuid,
        block: bool,
    ) -> Result<(), DbError> {
        // 所有增删合并在单条语句内，订阅读取遇上相同授权时不改写分配时间。
        sqlx::query_scalar::<_, Option<DateTime<Utc>>>(USER_SQL)
            .bind(block)
            .bind(super::line_binding::FIXED_MAPPING_NAMES)
            .bind(user_id)
            .fetch_one(&self.pool)
            .await?;
        Ok(())
    }

    pub(crate) async fn sync_assignments_for_active_users(
        &self,
        requested: Instant,
        block: bool,
    ) -> Result<(), DbError> {
        // 在占用池连接之前排队；失败或中断时不发布新结果，等待者接替重算。
        let mut last = self.assignment_sync.lock().await;
        let mut tx = self.pool.begin().await?;
        let (topology, auth, now) = sqlx::query_as::<_, (i64, i64, DateTime<Utc>)>(
            "SELECT COALESCE(max(topology),0), COALESCE(max(authorizations),0), clock_timestamp()
             FROM subscription_read_revisions",
        )
        .fetch_one(&mut *tx)
        .await?;
        let revision = (topology, auth);
        if last.as_ref().is_some_and(|stamp| {
            stamp.finished >= requested
                && stamp.block == block
                && stamp.revision == revision
                && stamp.next_expiry.is_none_or(|expires_at| expires_at > now)
        }) {
            tx.commit().await?;
            return Ok(());
        }
        // 应用内单飞之外，防止不同进程同时改写全站授权。锁随事务释放。
        sqlx::query("SELECT pg_advisory_xact_lock(202612300001::bigint)")
            .execute(&mut *tx)
            .await?;
        let next_expiry = sqlx::query_scalar::<_, Option<DateTime<Utc>>>(ALL_SQL)
            .bind(block)
            .bind(super::line_binding::FIXED_MAPPING_NAMES)
            .fetch_one(&mut *tx)
            .await?;
        tx.commit().await?;
        *last = Some(SyncStamp {
            revision,
            block,
            finished: Instant::now(),
            next_expiry,
        });
        Ok(())
    }
}
