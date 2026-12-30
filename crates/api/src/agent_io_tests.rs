//! 隔离 API 测试。通过真实路由验证积压全批预检、归属过滤、重复回执与空内存仓库。
use super::*;
use axum::body::{to_bytes, Body};
use axum::http::Request;
use serde_json::{json, Value};
use tower::ServiceExt;

#[tokio::test]
async fn test_pg_traffic_preflight_precedes_all_writes() {
    let Ok(url) = std::env::var("DATABASE_URL") else {
        return;
    };
    let pg = PgStore::connect(&url).await.unwrap();
    pg.migrate("../../migrations").await.unwrap();
    pg.seed_demo_data().await.unwrap();
    let pool = pg.pool().clone();
    let state = AppState::with_pg(pg);
    assert!(state
        .store
        .read(|data| data.users.is_empty() && data.access_nodes.is_empty()));
    let router = app(state);
    let (line, node): (Uuid, Uuid) =
        sqlx::query_as("SELECT id,access_node_id FROM access_lines ORDER BY id LIMIT 1")
            .fetch_one(&pool)
            .await
            .unwrap();
    let user_key = sqlx::query_scalar::<_, String>("SELECT xray_user_key FROM users WHERE id=$1")
        .bind(Uuid::from_u128(1))
        .fetch_one(&pool)
        .await
        .unwrap();
    let input = json!({"access_line_id":line,"xray_user_key":user_key,"uplink_bytes":100,"downlink_bytes":5,"captured_at_unix":1700000000});
    let post = |snapshots: Value| {
        let app = router.clone();
        async move {
            let body = json!({"access_node_id":node,"snapshots":snapshots});
            let request = Request::post("/api/agent/access/traffic")
                .header(header::CONTENT_TYPE, "application/json")
                .header(
                    header::AUTHORIZATION,
                    format!("Bearer {}", xrayc_db::DEMO_AGENT_TOKEN),
                )
                .body(Body::from(body.to_string()))
                .unwrap();
            app.oneshot(request).await.unwrap()
        }
    };
    let broken = post(json!([input, {}])).await;
    assert!(broken.status().is_client_error());
    let count = || {
        sqlx::query_scalar::<_, i64>("SELECT COUNT(*) FROM access_traffic_snapshots")
            .fetch_one(&pool)
    };
    assert_eq!(count().await.unwrap(), 0);
    let mut stale = input.clone();
    stale["access_line_id"] = json!(Uuid::new_v4());
    let mut other = input.clone();
    other["xray_user_key"] = json!(Uuid::new_v4());
    for expected in [true, false] {
        let response = post(json!([stale, input, other])).await;
        assert_eq!(response.status(), StatusCode::OK);
        let result: Value =
            serde_json::from_slice(&to_bytes(response.into_body(), 1 << 20).await.unwrap())
                .unwrap();
        let rows = result["data"]["results"].as_array().unwrap();
        assert_eq!(rows.len(), 3);
        assert_eq!(rows[0]["accepted"], false);
        assert_eq!(rows[1]["accepted"], expected);
        assert_eq!(rows[2]["accepted"], false);
        assert_eq!(count().await.unwrap(), 1);
    }
}
