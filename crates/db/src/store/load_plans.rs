//! 公共套餐及分组倍率读模型。套餐列表和订阅拓扑共用同一映射，
//! 仅查询启用且未删除的套餐，按已有分类排序保留默认组与倍率。
use super::rows::*;
use super::runtime_helpers::*;
use crate::*;
use sqlx::PgConnection;

impl PgStore {
    pub(super) async fn read_public_plans(conn: &mut PgConnection) -> Result<Vec<Plan>, DbError> {
        let mut plan_groups: HashMap<Uuid, Vec<PlanLineGroup>> = HashMap::new();
        for row in sqlx::query_as::<_, PlanLineGroupRow>(
            r#"
            SELECT plg.plan_id, plg.line_group_id,
                   plg.billing_multiplier::float8 AS billing_multiplier
            FROM plan_line_groups plg
            JOIN plans p ON p.id = plg.plan_id AND p.enabled AND NOT p.is_deleted
            JOIN line_groups lg ON lg.id = plg.line_group_id
            ORDER BY plg.plan_id, lg.sort_weight, lg.name, plg.line_group_id
            "#,
        )
        .fetch_all(&mut *conn)
        .await?
        {
            plan_groups
                .entry(row.plan_id)
                .or_default()
                .push(PlanLineGroup {
                    line_group_id: row.line_group_id,
                    billing_multiplier: row.billing_multiplier,
                });
        }

        let mut plans = Vec::new();
        for row in sqlx::query_as::<_, PlanRow>(
            r#"
            SELECT id, name, is_default, traffic_limit_bytes, rate_limit_bps,
                   rate_limit_up_bps, rate_limit_down_bps,
                   billing_multiplier::float8 AS billing_multiplier,
                   price_cents, currency, duration_days, sort_weight,
                   default_line_group_id
            FROM plans
            WHERE enabled = TRUE AND is_deleted = FALSE
            ORDER BY is_default DESC, sort_weight, name, id
            "#,
        )
        .fetch_all(&mut *conn)
        .await?
        {
            let line_groups = plan_groups.remove(&row.id).unwrap_or_default();
            let line_group_ids = line_groups
                .iter()
                .map(|binding| binding.line_group_id)
                .collect();
            plans.push(Plan {
                id: row.id,
                name: row.name,
                is_default: row.is_default,
                traffic_limit_bytes: to_traffic_limit(row.traffic_limit_bytes),
                rate_limit_bps: to_u64(row.rate_limit_bps),
                rate_limit_up_bps: row.rate_limit_up_bps.map(to_u64),
                rate_limit_down_bps: row.rate_limit_down_bps.map(to_u64),
                billing_multiplier: row.billing_multiplier,
                price_cents: row.price_cents,
                currency: row.currency,
                duration_days: row.duration_days,
                sort_weight: row.sort_weight,
                line_group_ids,
                line_groups,
                default_line_group_id: row.default_line_group_id,
            });
        }

        Ok(plans)
    }
}
