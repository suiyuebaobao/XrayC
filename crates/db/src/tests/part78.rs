// 推播专项：密文落库、只写保留和清除、内网拦截、发送失败重试及并发 Worker 去重。
// 发送端使用仅记录脱敏消息的闭包，不访问外部地址或真实通知渠道。
#[tokio::test]
async fn test_pg_ops_notification_secret_survives_partial_updates_and_never_echoes() {
    if std::env::var("DATABASE_URL").is_err() {
        return;
    }
    let _guard = pg_test_guard().await;
    let store = m3_database().await;
    let generated = Uuid::new_v4().simple().to_string();
    let url = format!("https://hooks.example.test/callback/{generated}");
    let input = json!({
        "alert_notification":{"enabled":true,"channel":"telegram","telegram_chat_id":"-1","telegram_bot_token":generated,"webhook_url":url},
        "database_backup":{"retention_days":8}
    });
    let result = store
        .update_access_operations_settings_json(input)
        .await
        .unwrap();
    assert!(result["alert_notification"]["telegram_bot_token_configured"] == true);
    assert!(result["alert_notification"]["webhook_url_configured"] == true);
    assert!(!result.to_string().contains(&generated));
    assert!(result["alert_notification"]
        .get("telegram_bot_token")
        .is_none());
    assert!(result["alert_notification"].get("webhook_url").is_none());
    let stored = sqlx::query_scalar::<_, Value>(
        "SELECT setting_value FROM site_settings WHERE setting_key='access_operations'",
    )
    .fetch_one(store.pool())
    .await
    .unwrap();
    assert!(!stored.to_string().contains(&generated));
    let masked = store.operations_summary_json().await.unwrap();
    assert!(!masked.to_string().contains("xrc.ops.v1:"));
    assert!(!masked.to_string().contains(&generated));
    let updated=store.update_access_operations_settings_json(json!({
        "alert_notification":{"enabled":true,"channel":"webhook","telegram_bot_token":"","webhook_url":""}
    })).await.unwrap();
    assert_eq!(updated["database_backup"]["retention_days"], 8);
    assert_eq!(
        updated["alert_notification"]["telegram_bot_token_configured"],
        true
    );
    let cfg = store
        .update_access_operations_settings_json(
            json!({"probe_policy":{"exit_probe_interval_seconds":200}}),
        )
        .await
        .unwrap();
    assert_eq!(cfg["alert_notification"]["channel"], "webhook");
    assert_eq!(cfg["alert_notification"]["webhook_url_configured"], true);
    for candidate in [
        "http://hooks.example.test",
        "https://localhost/",
        "https://[::1]/",
        "https://192.0.2.1/",
    ] {
        let unsafe_patch =
            json!({"alert_notification":{"channel":"webhook","webhook_url":candidate}});
        assert!(store
            .update_access_operations_settings_json(unsafe_patch.clone())
            .await
            .is_err());
        assert!(store.test_alert_notification(unsafe_patch).await.is_err());
    }
    let cleared = store
        .update_access_operations_settings_json(json!({"alert_notification":{
            "enabled":false,"clear_telegram_bot_token":true,"clear_webhook_url":true
        }}))
        .await
        .unwrap();
    assert_eq!(
        cleared["alert_notification"]["telegram_bot_token_configured"],
        false
    );
    assert_eq!(
        cleared["alert_notification"]["webhook_url_configured"],
        false
    );
}

#[tokio::test]
async fn test_pg_ops_notification_transitions_survive_restarts_and_contention() {
    if std::env::var("DATABASE_URL").is_err() {
        return;
    }
    let _guard = pg_test_guard().await;
    let store = m3_database().await;
    assert_eq!(
        store
            .notify_changes_with(|_, _| async { panic!("禁用状态不应推播") })
            .await
            .unwrap(),
        0
    );
    store.update_access_operations_settings_json(json!({"alert_notification":{
        "enabled":true,"channel":"webhook","webhook_url":"https://hooks.example.test/notifications"
    }})).await.unwrap();
    let node = store
        .create_admin_access_node(AdminAccessNodeInput {
            name: "203.0.113.44".into(),
            public_host: "node.example.test".into(),
            public_port: 443,
            agent_token: Uuid::new_v4().to_string(),
            ..Default::default()
        })
        .await
        .unwrap();
    sqlx::query(
        "UPDATE access_nodes SET last_heartbeat_at=now()-interval '20 minutes',
        tls_renew_status='failed',tls_certificates=$2 WHERE id=$1",
    )
    .bind(node)
    .bind(json!([
        {"domain":"one.example.test","status":"expired","error_summary":"unsafe"},
        {"domain":"two.example.test","status":"expired","error_summary":"unsafe"},
        {"domain":"three.example.test","status":"expiring","error_summary":"unsafe"}
    ]))
    .execute(store.pool())
    .await
    .unwrap();
    store
        .update_database_backup_state_json(json!({"last_status":"failed","last_error":"unsafe"}))
        .await
        .unwrap();
    let start = store
        .notify_changes_with(|_, _| async { Err(DbError::InvalidInput("模拟未送达".into())) })
        .await;
    assert!(start.is_err());
    let send = |_: crate::alert_transport::Target, text: String| async move {
        assert!(
            text.contains("新发") && text.contains("证书续期失败") && text.contains("备份失败")
        );
        assert!(
            !text.contains("203.0.113.44")
                && !text.contains("unsafe")
                && !text.contains(".example.test")
        );
        tokio::time::sleep(std::time::Duration::from_millis(60)).await;
        Ok(())
    };
    let (a, b) = tokio::join!(
        store.notify_changes_with(send),
        store.notify_changes_with(send)
    );
    let mut counts = [a.unwrap(), b.unwrap()];
    counts.sort();
    assert_eq!(counts, [0, 5]);
    let restarted = PgStore::connect_worker(&std::env::var("DATABASE_URL").unwrap())
        .await
        .unwrap();
    assert_eq!(
        restarted
            .notify_changes_with(|_, _| async { panic!("重复告警") })
            .await
            .unwrap(),
        0
    );
    sqlx::query("UPDATE access_nodes SET last_heartbeat_at=now(),tls_renew_status='success',tls_certificates='[]'::jsonb WHERE id=$1").bind(node).execute(store.pool()).await.unwrap();
    store
        .update_database_backup_state_json(json!({"last_status":"success"}))
        .await
        .unwrap();
    let resolved = restarted
        .notify_changes_with(|_, text| async move {
            assert_eq!(text.matches("恢复").count(), 5);
            Ok(())
        })
        .await
        .unwrap();
    assert_eq!(resolved, 5);
    assert_eq!(
        store
            .notify_changes_with(|_, _| async { panic!("重复恢复") })
            .await
            .unwrap(),
        0
    );
}
