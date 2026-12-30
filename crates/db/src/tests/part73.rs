// 订阅热路径回归。使用隔离数据库、两个不同用户和大量历史基线。
// 以保留的全量读模型为对照，覆盖原始 YAML、用户 JSON、响应头与权限边界。

async fn targeted_read_fixture(url: &str) -> PgStore {
    let store = PgStore::connect(url).await.unwrap();
    store.migrate("../../migrations").await.unwrap();
    store.seed_demo_data().await.unwrap();
    sqlx::raw_sql(
        r#"
        WITH others AS (
            INSERT INTO users(email, password_hash, xray_user_key)
            SELECT 'reader-' || i || '@example.test', 'disabled-for-test', 'reader-' || i
            FROM generate_series(1,12) i RETURNING id
        ), subs AS (
            INSERT INTO user_subscriptions(user_id, plan_id, active, expires_at, limit_bytes)
            SELECT id, '00000000-0000-0000-0000-000000000101', TRUE, now()+interval '1 day', 1000
            FROM others RETURNING user_id
        )
        INSERT INTO subscription_tokens(token, token_hash, user_id)
        SELECT user_id::text, encode(digest(user_id::text,'sha256'),'hex'), user_id FROM subs;

        INSERT INTO plans(name, enabled, sort_weight, is_deleted)
        VALUES ('排序乙',TRUE,102,FALSE), ('排序甲',TRUE,101,FALSE),
               ('已归档',FALSE,3,TRUE), ('停用',FALSE,2,FALSE);

        WITH added AS (
            INSERT INTO line_groups(name, country_code, enabled, sort_weight)
            VALUES ('测试分组', 'JP', TRUE, 50) RETURNING id
        ), members AS (
            INSERT INTO line_group_binding_nodes(line_group_id, entry_exit_binding_id)
            SELECT id, '00000000-0000-0000-0000-000000000501' FROM added
            RETURNING line_group_id
        )
        INSERT INTO plan_line_groups(plan_id, line_group_id, billing_multiplier)
        SELECT '00000000-0000-0000-0000-000000000101', line_group_id, 1.5 FROM members;

        WITH rules AS (
            INSERT INTO subscription_rule_sets(name,rules)
            VALUES ('测试规则集', '["DOMAIN-SUFFIX,example.test"]') RETURNING id
        )
        INSERT INTO line_group_rule_set_bindings(line_group_id,rule_set_id,position)
        SELECT '00000000-0000-0000-0000-000000000601', id, 20 FROM rules;
        "#,
    )
    .execute(store.pool())
    .await
    .unwrap();
    store
}

#[tokio::test]
async fn test_pg_targeted_subscription_parity_and_no_snapshot_scan() {
    let Ok(url) = std::env::var("DATABASE_URL") else {
        return;
    };
    let _guard = pg_test_guard().await;
    let store = targeted_read_fixture(&url).await;
    let id = Uuid::from_u128(1);
    let token = "demo-token";
    sqlx::query(
        "INSERT INTO access_traffic_snapshots(access_line_id,xray_user_key,uplink_total,downlink_total,collected_at)
         SELECT '00000000-0000-0000-0000-000000000501', 'baseline-'||i, i, i, now()
         FROM generate_series(1,4096) i",
    ).execute(store.pool()).await.unwrap();

    // 原路径先同步一人，再取全站快照和该用户的授权。
    store.sync_user_access_line_assignments(id).await.unwrap();
    store.sync_user_exit_assignments(id).await.unwrap();
    let original = store
        .load_store_data_for_user_assignments(id)
        .await
        .unwrap();
    assert_eq!(original.snapshots.len(), 4096);
    assert_eq!(original.subscriptions.len(), 13);
    let settings = store
        .update_subscription_settings_json(json!({
            "profile_name": "测试订阅",
            "update_interval_hours": 7,
            "block_unhealthy_lines": true,
        }))
        .await
        .unwrap();
    let options = SubscriptionOptions::from_json(&settings);
    let old_yaml = generate_clash_yaml_with_options(&original, token, &options).unwrap();
    let old_json = user_subscription_json_for_user_with_probe_policy(&original, id, true);
    let old_header = store.subscription_userinfo_header(token).await.unwrap();

    // 持有排它表锁直到三条路径完成。若任何一条偷偷读取历史基线，测试会超时。
    let mut blocked = store.pool().begin().await.unwrap();
    sqlx::query("LOCK TABLE access_traffic_snapshots IN ACCESS EXCLUSIVE MODE")
        .execute(&mut *blocked)
        .await
        .unwrap();
    let actual = tokio::time::timeout(StdDuration::from_secs(4), async {
        let plans = store.list_plans().await.unwrap();
        let bundle = store.generate_subscription_bundle(token).await.unwrap();
        let current = store.user_subscription_json_for_user(id).await.unwrap();
        (plans, bundle, current)
    })
    .await;
    blocked.rollback().await.unwrap();
    let (plans, bundle, current) = actual.expect("订阅或套餐热路径等待了基线表锁");
    assert_eq!(plans.len(), original.plans.len());
    assert_eq!(
        plans.iter().map(|p| p.name.as_str()).collect::<Vec<_>>(),
        ["基础套餐", "排序甲", "排序乙"]
    );
    for plan in plans {
        assert_eq!(json!(plan), json!(original.plans[&plan.id]));
    }
    assert!(bundle.yaml.as_bytes() == old_yaml.as_bytes());
    assert!(current == old_json);
    assert_eq!(bundle.options.profile_name, options.profile_name);
    assert_eq!(bundle.userinfo_header, old_header);

    let data = store
        .load_store_data_for_single_user(id, Some(token))
        .await
        .unwrap();
    assert!(data.snapshots.is_empty() && data.ledgers.is_empty());
    assert_eq!(
        (
            data.users.len(),
            data.subscriptions.len(),
            data.tokens.len()
        ),
        (1, 1, 1)
    );
    assert!(data.user_access_line_assignments_authoritative);
    assert_eq!(data.user_access_line_assignments.len(), 2);
    assert_eq!(data.user_exit_assignments.len(), 1);
    assert!(data
        .user_access_line_assignments
        .iter()
        .all(|a| a.user_id == id));
    assert!(data.user_exit_assignments.iter().all(|a| a.user_id == id));
    let other = original.tokens.values().find(|t| t.user_id != id).unwrap();
    assert!(store
        .load_store_data_for_single_user(other.user_id, Some(token))
        .await
        .unwrap()
        .tokens
        .is_empty());
    assert!(store
        .load_store_data_for_single_user(id, Some(&other.token))
        .await
        .unwrap()
        .tokens
        .is_empty());
}

#[tokio::test]
async fn test_pg_targeted_cache_observes_other_connections_and_probe_state() {
    let Ok(url) = std::env::var("DATABASE_URL") else {
        return;
    };
    let _guard = pg_test_guard().await;
    let store = targeted_read_fixture(&url).await;
    let writer = PgStore::connect_worker(&url).await.unwrap();
    let id = Uuid::from_u128(1);
    let token = "demo-token";
    store
        .update_subscription_settings_json(json!({"block_unhealthy_lines":true}))
        .await
        .unwrap();
    let initial = store.generate_subscription_yaml(token).await.unwrap();
    // 保持拓扑表的排它锁。热缓存命中应只读版本及用户维度，不能重读规则表。
    let mut lock = writer.pool().begin().await.unwrap();
    sqlx::query("LOCK TABLE subscription_rule_sets IN ACCESS EXCLUSIVE MODE")
        .execute(&mut *lock)
        .await
        .unwrap();
    let hit = tokio::time::timeout(
        StdDuration::from_secs(2),
        store.load_store_data_for_single_user(id, None),
    )
    .await;
    lock.rollback().await.unwrap();
    assert!(hit.unwrap().unwrap().tokens.contains_key(token));

    sqlx::query("UPDATE access_lines SET listen_host='next.example.test'")
        .execute(writer.pool())
        .await
        .unwrap();
    let updated = store.generate_subscription_yaml(token).await.unwrap();
    assert!(updated != initial && updated.contains("next.example.test"));
    sqlx::query("UPDATE user_subscriptions SET used_bytes = 41 WHERE user_id=$1")
        .bind(id)
        .execute(writer.pool())
        .await
        .unwrap();
    let current = store.generate_subscription_bundle(token).await.unwrap();
    assert!(current.userinfo_header.contains("download=41;"));

    sqlx::query(
        "INSERT INTO access_exit_probe_states(access_node_id,exit_endpoint_id,effective_status)
                 SELECT access_node_id, exit_endpoint_id, 'offline' FROM access_lines",
    )
    .execute(writer.pool())
    .await
    .unwrap();
    assert!(matches!(
        store.generate_subscription_yaml(token).await,
        Err(DbError::Subscription(SubscriptionError::NoAvailableLines))
    ));
    assert_eq!(
        store.user_subscription_json_for_user(id).await.unwrap()["access_lines"],
        json!([])
    );
    sqlx::query("UPDATE access_exit_probe_states SET effective_status='healthy'")
        .execute(writer.pool())
        .await
        .unwrap();
    assert!(store.generate_subscription_yaml(token).await.is_ok());
    sqlx::query("UPDATE subscription_tokens SET revoked_at=now() WHERE user_id=$1")
        .bind(id)
        .execute(writer.pool())
        .await
        .unwrap();
    assert!(matches!(
        store.generate_subscription_yaml(token).await,
        Err(DbError::Subscription(SubscriptionError::TokenNotFound))
    ));
    assert_eq!(
        store.user_subscription_json_for_user(id).await.unwrap(),
        json!({})
    );
}
