//! 用户、订阅、令牌和出口映射的共享行转换。订阅模式带上唯一用户键。
//! 查询使用静态列名与参数绑定，避免可空谓词让数据库改走全表计划。
use super::rows::*;
use super::runtime_helpers::*;
use crate::*;
use sqlx::{PgConnection, QueryBuilder};

impl PgStore {
    /// 仅管理或全局心跳调用可以省略用户范围。
    pub(super) async fn read_user_rows(
        conn: &mut PgConnection,
        data: &mut StoreData,
        user_id: Option<Uuid>,
        token_filter: Option<&str>,
    ) -> Result<(), DbError> {
        let mut users = QueryBuilder::new("SELECT id, email, xray_user_key, access_credential, disabled, rate_limit_bps, rate_limit_up_bps, rate_limit_down_bps FROM users");
        if let Some(id) = user_id {
            users.push(" WHERE id = ").push_bind(id);
        }
        for row in users
            .build_query_as::<UserRow>()
            .fetch_all(&mut *conn)
            .await?
        {
            data.users.insert(
                row.id,
                User {
                    id: row.id,
                    email: row.email,
                    xray_user_key: row.xray_user_key,
                    access_credential: row.access_credential,
                    disabled: row.disabled,
                    rate_limit_bps: row.rate_limit_bps.map(to_u64),
                    rate_limit_up_bps: row.rate_limit_up_bps.map(to_u64),
                    rate_limit_down_bps: row.rate_limit_down_bps.map(to_u64),
                },
            );
        }

        let mut subscriptions = QueryBuilder::new("SELECT user_id, plan_id, active, expires_at, used_bytes, limit_bytes FROM user_subscriptions");
        if let Some(id) = user_id {
            subscriptions.push(" WHERE user_id = ").push_bind(id);
        }
        for row in subscriptions
            .build_query_as::<SubscriptionRow>()
            .fetch_all(&mut *conn)
            .await?
        {
            data.subscriptions.insert(
                row.user_id,
                UserSubscription {
                    user_id: row.user_id,
                    plan_id: row.plan_id,
                    active: row.active,
                    expires_at: row.expires_at,
                    used_bytes: to_u64(row.used_bytes),
                    limit_bytes: to_traffic_limit(row.limit_bytes),
                },
            );
        }

        let mut tokens = QueryBuilder::new("SELECT token, user_id FROM subscription_tokens WHERE revoked_at IS NULL AND expires_at > now()");
        if let Some(id) = user_id {
            tokens.push(" AND user_id = ").push_bind(id);
        }
        if let Some(token) = token_filter {
            tokens
                .push(" AND token_hash = ")
                .push_bind(super::security::agent_token_hash(token));
        }
        for row in tokens
            .build_query_as::<TokenRow>()
            .fetch_all(&mut *conn)
            .await?
        {
            data.tokens.insert(
                row.token.clone(),
                SubscriptionToken {
                    token: row.token,
                    user_id: row.user_id,
                },
            );
        }

        let mut exits = QueryBuilder::new("SELECT user_id, access_line_id, exit_pool_id, exit_endpoint_id, assigned_at, failover_reason FROM user_exit_assignments");
        if let Some(id) = user_id {
            exits.push(" WHERE user_id = ").push_bind(id);
        }
        for row in exits
            .build_query_as::<UserExitAssignmentRow>()
            .fetch_all(&mut *conn)
            .await?
        {
            data.user_exit_assignments.push(UserExitAssignment {
                user_id: row.user_id,
                access_line_id: row.access_line_id,
                exit_pool_id: row.exit_pool_id,
                exit_endpoint_id: row.exit_endpoint_id,
                assigned_at: row.assigned_at,
                failover_reason: row.failover_reason,
            });
        }

        Ok(())
    }
}
