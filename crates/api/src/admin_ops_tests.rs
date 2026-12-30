//! 通过 Axum 路由访问隔离数据库，覆盖运维写接口的鉴权、原子操作、审计脱敏与内网防护。
//! 不发出真实外部通知，所有凭据都来自隔离测试种子或临时随机值。
use super::*;
use axum::body::{to_bytes, Body};
use axum::http::{Method, Request};
use serde_json::{json, Value};
use tower::ServiceExt;

async fn admin_request(
    app: &Router,
    method: Method,
    uri: &str,
    token: Option<&str>,
    body: Value,
) -> (StatusCode, Value) {
    let mut request = Request::builder()
        .method(method)
        .uri(uri)
        .header(header::CONTENT_TYPE, "application/json");
    if let Some(token) = token {
        request = request.header(header::AUTHORIZATION, format!("Bearer {token}"));
    }
    let resp = app
        .clone()
        .oneshot(request.body(Body::from(body.to_string())).unwrap())
        .await
        .unwrap();
    let status = resp.status();
    let bytes = to_bytes(resp.into_body(), 1 << 20).await.unwrap();
    (status, serde_json::from_slice(&bytes).unwrap_or_default())
}

#[tokio::test]
async fn test_pg_ops_admin_actions_guard_and_audit() {
    let Ok(url) = std::env::var("DATABASE_URL") else {
        return;
    };
    let store = PgStore::connect(&url).await.unwrap();
    store.migrate("../../migrations").await.unwrap();
    store.seed_demo_data().await.unwrap();
    let router = app(AppState::with_pg(store.clone()));
    let login = admin_request(
        &router,
        Method::POST,
        "/api/auth/login",
        None,
        json!({"account":"admin","password":xrayc_db::DEMO_ADMIN_PASSWORD}),
    )
    .await;
    assert_eq!(login.0, StatusCode::OK);
    let admin = login.1["data"]["access_token"].as_str();
    let batch = "/api/admin/exit-endpoints/batch";
    let alert = "/api/admin/access-operations/alert-test";
    let settings = "/api/admin/access-operations/settings";
    let node = Uuid::parse_str("00000000-0000-0000-0000-000000000201").unwrap();
    let switch = format!("/api/admin/access-nodes/{node}/domains/switch");
    let source = store
        .add_node_domain(
            node,
            AddNodeDomainInput {
                domain: "one.example.test".into(),
                kind: "direct".into(),
                ..Default::default()
            },
        )
        .await
        .unwrap();
    let target = store
        .add_node_domain(
            node,
            AddNodeDomainInput {
                domain: "two.example.test".into(),
                kind: "direct".into(),
                ..Default::default()
            },
        )
        .await
        .unwrap();
    let change = json!({"from_domain_id":source,"to_domain_id":target});
    let generated = Uuid::new_v4().simple().to_string();
    let row = json!({"resource_name":"第一条","region_code":"US","ownership":"third_party","outbound_type":"http",
        "host":"outside.example.test","port":8080,"outbound_config":{"username":"user","password":generated}});
    let spec = json!({"items":[row]});
    for (uri, value) in [
        (batch, spec.clone()),
        (switch.as_str(), change.clone()),
        (alert, json!({})),
    ] {
        let (status, _) = admin_request(&router, Method::POST, uri, None, value).await;
        assert_eq!(status, StatusCode::UNAUTHORIZED);
    }
    let mut bad = row.clone();
    bad["port"] = json!(0);
    let (status, data) = admin_request(
        &router,
        Method::POST,
        batch,
        admin,
        json!({"items":[row,bad]}),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert!(data["message"].as_str().unwrap().contains("第 2 条"));
    assert!(!data.to_string().contains(&generated));
    let (status, data) = admin_request(&router, Method::POST, batch, admin, spec).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(data["data"]["created_count"], 1);
    assert_eq!(data["data"]["resource_ids"].as_array().unwrap().len(), 1);
    assert_eq!(data["data"]["endpoint_ids"].as_array().unwrap().len(), 1);
    assert!(!data.to_string().contains(&generated));
    store
        .create_admin_access_entry(AdminAccessEntryInput {
            access_node_id: node,
            name: "切换入口".into(),
            listen_host: "one.example.test".into(),
            listen_port: 8443,
            protocol: "trojan".into(),
            transport: "tcp".into(),
            security: "tls".into(),
            server_name: "one.example.test".into(),
            ws_path: String::new(),
            ws_host: String::new(),
            cdn_enabled: false,
            cdn_provider: String::new(),
            cdn_hostname: String::new(),
            cdn_server: String::new(),
            enabled: true,
            sort_weight: 1,
            node_domain_id: Some(source),
            vless_quantum_encryption: false,
        })
        .await
        .unwrap();
    let (status, data) = admin_request(&router, Method::POST, &switch, admin, change).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(data["data"]["switched_entry_count"], 1);
    assert_eq!(data["data"]["to_domain"], "two.example.test");
    let (status, data) = admin_request(
        &router,
        Method::PUT,
        settings,
        admin,
        json!({"alert_notification":{"telegram_bot_token":generated,"telegram_chat_id":"-1"}}),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert!(!data.to_string().contains(&generated));
    assert_eq!(
        data["data"]["alert_notification"]["telegram_bot_token_configured"],
        true
    );
    let (status, data) = admin_request(
        &router,
        Method::POST,
        alert,
        admin,
        json!({"alert_notification":{"channel":"webhook","webhook_url":"https://[::1]/"}}),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert!(!data.to_string().contains(&generated));
    let rows=sqlx::query_as::<_,(String,Value,String)>("SELECT action,request_summary,result FROM audit_logs WHERE action IN ('exit_endpoint.batch_create','access_node.domain_switch','access_operations.alert_test','access_operations_settings.update')").fetch_all(store.pool()).await.unwrap();
    assert_eq!(rows.len(), 4);
    for (name, summary, result) in rows {
        assert!(!summary.to_string().contains(&generated));
        assert!(!summary.to_string().contains(".example.test"));
        assert_eq!(
            result,
            if name == "access_operations.alert_test" {
                "failed"
            } else {
                "success"
            }
        );
    }
}
