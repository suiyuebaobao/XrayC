// 心跳事务与限流桶维护的 PostgreSQL 回归。模拟中途非法重启结果，应撤销前面的版本和 TLS 写入。

#[tokio::test]
async fn test_pg_heartbeat_telemetry_is_atomic_and_token_bound() {
    let Ok(url) = std::env::var("DATABASE_URL") else {
        return;
    };
    let _guard = pg_test_guard().await;
    let store = PgStore::connect(&url).await.unwrap();
    store.migrate("../../migrations").await.unwrap();
    store.seed_demo_data().await.unwrap();
    let node = uuid("00000000-0000-0000-0000-000000000201");
    let report = || HeartbeatTelemetry {
        agent_version: Some("  telemetry-1  ".into()),
        xray_version: Some("xray-fixture".into()),
        certificates: vec![AgentTlsCertificateReport {
            domain: "edge.example.test".into(),
            status: "valid".into(),
            not_before: None,
            not_after: None,
            days_remaining: Some(80),
            error_summary: String::new(),
        }],
        kernel_connmark_available: Some(false),
        kernel_upgrade_pending: Some(true),
        metrics: Some(NodeRuntimeMetricsReport {
            cpu_pct_milli: 191_000,
            mem_used_bytes: -1,
            ..Default::default()
        }),
        ..Default::default()
    };
    let read = || {
        sqlx::query_scalar::<_, serde_json::Value>(
            "SELECT to_jsonb(n) FROM access_nodes n WHERE id=$1",
        )
        .bind(node)
        .fetch_one(store.pool())
    };
    let before = read().await.unwrap();
    assert!(!store
        .verify_and_record_heartbeat_telemetry(node, "not-a-match", report())
        .await
        .unwrap());
    assert!(before == read().await.unwrap());
    let mut invalid = report();
    invalid.reboot_result = Some((Uuid::new_v4(), "bad-result".into(), String::new()));
    assert!(store
        .verify_and_record_heartbeat_telemetry(node, DEMO_AGENT_TOKEN, invalid)
        .await
        .is_err());
    assert!(before == read().await.unwrap());
    assert!(store
        .verify_and_record_heartbeat_telemetry(node, DEMO_AGENT_TOKEN, report())
        .await
        .unwrap());
    let after = read().await.unwrap();
    assert_eq!(after["agent_version"], "telemetry-1");
    assert_eq!(after["xray_version"], "xray-fixture");
    assert_eq!(after["kernel_connmark_available"], false);
    assert_eq!(after["kernel_upgrade_pending"], true);
    assert_eq!(after["tls_certificates"][0]["status"], "valid");
    let actual: Vec<(i32, i64)> = sqlx::query_as(
        "SELECT cpu_pct_milli,mem_used_bytes FROM node_runtime_metrics WHERE access_node_id=$1",
    )
    .bind(node)
    .fetch_all(store.pool())
    .await
    .unwrap();
    assert_eq!(actual, vec![(100_000, 0)]);
}

#[tokio::test]
async fn test_pg_auth_job_only_prunes_expired_buckets() {
    let Ok(url) = std::env::var("DATABASE_URL") else {
        return;
    };
    let _guard = pg_test_guard().await;
    let store = PgStore::connect(&url).await.unwrap();
    store.migrate("../../migrations").await.unwrap();
    let unique = Uuid::new_v4().to_string();
    sqlx::query("INSERT INTO rate_limit_buckets(scope,identity_hash,window_start,updated_at,request_count)
        VALUES ('auth',$1,now(),now()-interval '23 hours',2),('auth',$1,now()-interval '25 hours',now()-interval '25 hours',1)")
        .bind(&unique).execute(store.pool()).await.unwrap();
    store
        .run_worker_job(WorkerMaintenanceJob::Authentication, 7)
        .await
        .unwrap();
    let rows = sqlx::query_scalar::<_, i32>(
        "DELETE FROM rate_limit_buckets WHERE identity_hash=$1 RETURNING request_count",
    )
    .bind(unique)
    .fetch_all(store.pool())
    .await
    .unwrap();
    assert_eq!(rows, vec![2]);
}
