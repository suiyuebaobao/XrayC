// 批量新增：以隔离数据库验证整批回滚、加密存储与管理、心跳和订阅三条读取路径。
async fn m3_database() -> PgStore {
    let url = std::env::var("DATABASE_URL").unwrap();
    let store = PgStore::connect(&url).await.unwrap();
    store.migrate("../../migrations").await.unwrap();
    store.seed_demo_data().await.unwrap();
    store
}

fn m3_exit(name: &str) -> Value {
    json!({"resource_name":name,"region_code":"US","provider_name":"example","ownership":"third_party",
        "outbound_type":"http","host":"upstream.example.test","port":8181,
        "outbound_config":{"username":"user","password":"opaque"},"enabled":true})
}

#[tokio::test]
async fn test_pg_ops_bulk_invalid_entry_rolls_back_both_tables() {
    if std::env::var("DATABASE_URL").is_err() {
        return;
    }
    let _guard = pg_test_guard().await;
    let store = m3_database().await;
    assert!(store
        .create_admin_exit_endpoints_batch(vec![])
        .await
        .is_err());
    assert!(store
        .create_admin_exit_endpoints_batch(vec![m3_exit("r"); 101])
        .await
        .is_err());
    let mut invalid = m3_exit("香港出口");
    invalid["region_code"] = json!("HK");
    invalid["outbound_type"] = json!("hy2");
    let mut incomplete = m3_exit("凭据错误");
    incomplete["outbound_config"] = json!({"username":"example"});
    let mut unsupported = m3_exit("无效类型");
    unsupported["ownership"] = json!("local_direct");
    for (row, reason) in [
        (invalid, "香港线路"),
        (incomplete, "同时填写"),
        (unsupported, "本机出口"),
        (json!({}), "字段缺失"),
    ] {
        let err = store
            .create_admin_exit_endpoints_batch(vec![m3_exit("首个出口"), row])
            .await
            .unwrap_err()
            .to_string();
        assert!(err.contains("第 2 条") && err.contains(reason));
        assert!(!err.contains("opaque"));
        let count=sqlx::query_scalar::<_,i64>("SELECT (SELECT count(*) FROM exit_endpoints WHERE host='upstream.example.test') + (SELECT count(*) FROM exit_resources WHERE name='首个出口')")
            .fetch_one(store.pool()).await.unwrap();
        assert_eq!(count, 0);
    }
}

#[tokio::test]
async fn test_pg_ops_bulk_renders_private_agent_and_public_subscription() {
    if std::env::var("DATABASE_URL").is_err() {
        return;
    }
    let _guard = pg_test_guard().await;
    let store = m3_database().await;
    let mut second = m3_exit("第二条");
    second["ownership"] = json!("self_hosted");
    second["stream_config"] = json!({"headers":{"Authorization":"opaque"}});
    let result = store
        .create_admin_exit_endpoints_batch(vec![m3_exit("第一条"), second])
        .await
        .unwrap();
    assert_eq!(result["created_count"], 2);
    let id = uuid(result["endpoint_ids"][1].as_str().unwrap());
    let rx=sqlx::query_as::<_,(String,Value,Value,Option<Uuid>)>("SELECT r.name,e.outbound_config,e.stream_config,r.access_node_id FROM exit_resources r JOIN exit_endpoints e ON e.exit_resource_id=r.id WHERE e.id=$1")
        .bind(id).fetch_one(store.pool()).await.unwrap();
    assert_eq!(rx.0, "第二条");
    assert!(rx.3.is_none());
    assert!(!rx.1.to_string().contains("opaque") && !rx.2.to_string().contains("opaque"));
    let data = store.admin_exit_endpoints_json().await.unwrap();
    let row = data["items"]
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["id"] == id.to_string())
        .unwrap();
    assert_eq!(row["outbound_config"]["password"], "opaque");
    assert_eq!(row["stream_config"]["headers"]["Authorization"], "opaque");
    store
        .update_admin_exit_endpoint(
            id,
            AdminExitEndpointUpdate {
                outbound_config: Some(json!({"username":"user","password":"changed"})),
                ..Default::default()
            },
        )
        .await
        .unwrap();
    let config =
        sqlx::query_scalar::<_, Value>("SELECT outbound_config FROM exit_endpoints WHERE id=$1")
            .bind(id)
            .fetch_one(store.pool())
            .await
            .unwrap();
    assert!(!config.to_string().contains("changed"));
    let node = uuid("00000000-0000-0000-0000-000000000201");
    let line = uuid("00000000-0000-0000-0000-000000000501");
    store
        .update_admin_access_entry_exit_binding(
            line,
            AdminAccessEntryExitBindingInput {
                exit_endpoint_id: id,
                name: "加密测试".into(),
                enabled: true,
                sort_weight: 100,
                remark: String::new(),
            },
        )
        .await
        .unwrap();
    let response = store.heartbeat_json(Some(node), None).await.unwrap();
    let config = response["config"].to_string();
    assert!(
        config.contains("upstream.example.test")
            && config.contains("changed")
            && !config.contains("xrc.ops.v1:")
    );
    store
        .record_config_result(
            Some(node),
            response["desired_config_version"].as_str(),
            true,
            None,
        )
        .await
        .unwrap();
    let yaml = store
        .generate_subscription_yaml("demo-token")
        .await
        .unwrap();
    assert!(yaml.contains("加密测试"));
    assert!(
        !yaml.contains("upstream.example.test")
            && !yaml.contains("changed")
            && !yaml.contains("xrc.ops.v1:")
    );
}
