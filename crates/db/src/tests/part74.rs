// 集合式授权和并发重算的 PostgreSQL 回归，覆盖分配一致性、变更失效及故障回滚。

#[derive(Debug, PartialEq)]
struct AssignmentSnapshot {
    access: Vec<(Uuid, Uuid, Uuid)>,
    exits: Vec<(Uuid, Uuid, Uuid, Uuid, String)>,
}

async fn assignment_snapshot(store: &PgStore) -> AssignmentSnapshot {
    AssignmentSnapshot {
        access: sqlx::query_as(
            "SELECT user_id, line_group_id, access_line_id FROM user_access_line_assignments
             ORDER BY user_id, line_group_id, access_line_id",
        )
        .fetch_all(store.pool())
        .await
        .unwrap(),
        exits: sqlx::query_as(
            "SELECT user_id, access_line_id, exit_pool_id, exit_endpoint_id, failover_reason
             FROM user_exit_assignments ORDER BY user_id, access_line_id, exit_pool_id",
        )
        .fetch_all(store.pool())
        .await
        .unwrap(),
    }
}

async fn sync_one_by_one_for_comparison(store: &PgStore) -> AssignmentSnapshot {
    let users: Vec<Uuid> = sqlx::query_scalar("SELECT user_id FROM user_subscriptions")
        .fetch_all(store.pool())
        .await
        .unwrap();
    for id in users {
        store.sync_user_access_line_assignments(id).await.unwrap();
        store.sync_user_exit_assignments(id).await.unwrap();
    }
    assignment_snapshot(store).await
}

async fn fresh_assignment_batch(store: &PgStore) -> AssignmentSnapshot {
    store
        .sync_assignments_for_active_users(Instant::now(), false)
        .await
        .unwrap();
    assignment_snapshot(store).await
}

#[tokio::test]
async fn test_pg_batch_eligibility_priority_and_failover_parity() {
    let Ok(url) = std::env::var("DATABASE_URL") else {
        return;
    };
    let _guard = pg_test_guard().await;
    let store = targeted_read_fixture(&url).await;
    sqlx::raw_sql(
        "UPDATE access_lines SET exit_endpoint_id=NULL;
         UPDATE users SET disabled=TRUE WHERE xray_user_key='reader-1';
         UPDATE user_subscriptions SET used_bytes=limit_bytes
           WHERE user_id=(SELECT id FROM users WHERE xray_user_key='reader-2');
         UPDATE user_subscriptions SET expires_at=now()-interval '1 second'
           WHERE user_id=(SELECT id FROM users WHERE xray_user_key='reader-3');
         UPDATE user_subscriptions SET limit_bytes=-1
           WHERE user_id=(SELECT id FROM users WHERE xray_user_key='reader-4');
         INSERT INTO exit_endpoints (id, exit_resource_id, outbound_type, host, port, outbound_config, enabled)
           SELECT '00000000-0000-0000-0000-000000000303', exit_resource_id, 'socks', '198.51.100.11', 1080, '{}', TRUE
           FROM exit_endpoints;
         INSERT INTO exit_pool_members(exit_pool_id, exit_endpoint_id, weight, status, priority, allow_new_assignments)
           SELECT exit_pool_id, '00000000-0000-0000-0000-000000000303', weight+1, 'healthy',priority, TRUE FROM exit_pool_members;",
    ).execute(store.pool()).await.unwrap();
    let preferred = uuid("00000000-0000-0000-0000-000000000303");
    let expected = sync_one_by_one_for_comparison(&store).await;
    assert_eq!(expected.access.len(), 20);
    assert_eq!(expected.exits.len(), 10);
    assert!(expected
        .exits
        .iter()
        .all(|x| x.3 == preferred && x.4 == "initial"));
    sqlx::query("UPDATE exit_pool_members SET status='offline' WHERE exit_endpoint_id=$1")
        .bind(preferred)
        .execute(store.pool())
        .await
        .unwrap();
    let failover = sync_one_by_one_for_comparison(&store).await;
    assert!(failover
        .exits
        .iter()
        .all(|x| x.3 != preferred && x.4 == "failover:unavailable"));

    sqlx::raw_sql(
        "DELETE FROM user_exit_assignments; DELETE FROM user_access_line_assignments;
                   UPDATE exit_pool_members SET status='healthy';",
    )
    .execute(store.pool())
    .await
    .unwrap();
    assert_eq!(fresh_assignment_batch(&store).await, expected);
    sqlx::query("UPDATE exit_pool_members SET status='offline' WHERE exit_endpoint_id=$1")
        .bind(preferred)
        .execute(store.pool())
        .await
        .unwrap();
    assert_eq!(fresh_assignment_batch(&store).await, failover);

    // 旧库中保留的确定性选择同样要按用户与入口进行匹配。
    for strategy in crate::store::line_binding::FIXED_MAPPING_NAMES {
        sqlx::query("UPDATE exit_pools SET strategy=$1")
            .bind(strategy)
            .execute(store.pool())
            .await
            .unwrap();
        sqlx::raw_sql(
            "UPDATE exit_pool_members SET status='healthy'; DELETE FROM user_exit_assignments;",
        )
        .execute(store.pool())
        .await
        .unwrap();
        let reference = sync_one_by_one_for_comparison(&store).await;
        sqlx::query("DELETE FROM user_exit_assignments")
            .execute(store.pool())
            .await
            .unwrap();
        assert_eq!(fresh_assignment_batch(&store).await, reference);
    }
    sqlx::query("UPDATE line_groups SET enabled=FALSE")
        .execute(store.pool())
        .await
        .unwrap();
    let disabled = fresh_assignment_batch(&store).await;
    assert!(disabled.access.is_empty() && disabled.exits.is_empty());
}

#[tokio::test]
async fn test_pg_batch_singleflight_and_revision_invalidation() {
    let Ok(url) = std::env::var("DATABASE_URL") else {
        return;
    };
    let _guard = pg_test_guard().await;
    let store = targeted_read_fixture(&url).await;
    // 测试侧计数每次集合写入的语句，包含没有新增行的情况。
    sqlx::raw_sql(
        "CREATE TABLE assignment_rounds(id BIGSERIAL);
         CREATE FUNCTION observe_assignment_round() RETURNS TRIGGER LANGUAGE plpgsql AS $$
         BEGIN INSERT INTO assignment_rounds DEFAULT VALUES; RETURN NULL; END; $$;
         CREATE TRIGGER count_assignment_round BEFORE INSERT ON user_access_line_assignments
         FOR EACH STATEMENT EXECUTE FUNCTION observe_assignment_round();",
    )
    .execute(store.pool())
    .await
    .unwrap();
    let joined = Arc::new(Barrier::new(8));
    let mut tasks = tokio::task::JoinSet::new();
    let start = Instant::now();
    for _ in 0..8 {
        let node = store.clone();
        let joined = joined.clone();
        tasks.spawn(async move {
            let request = Instant::now();
            joined.wait().await;
            node.sync_assignments_for_active_users(request, false).await
        });
    }
    while let Some(result) = tasks.join_next().await {
        result.unwrap().unwrap();
    }
    let first: i64 = sqlx::query_scalar("SELECT count(*) FROM assignment_rounds")
        .fetch_one(store.pool())
        .await
        .unwrap();
    let initial = assignment_snapshot(&store).await;
    // 仍是等待中的请求，但已跨越授权版本或拓扑版本，必须分别执行新一轮。
    sqlx::query("UPDATE user_subscriptions SET used_bytes=limit_bytes WHERE user_id=$1")
        .bind(Uuid::from_u128(1))
        .execute(store.pool())
        .await
        .unwrap();
    store
        .sync_assignments_for_active_users(start, false)
        .await
        .unwrap();
    let exhausted = assignment_snapshot(&store).await;
    sqlx::query("UPDATE access_nodes SET status='offline'")
        .execute(store.pool())
        .await
        .unwrap();
    store
        .sync_assignments_for_active_users(start, false)
        .await
        .unwrap();
    let offline = assignment_snapshot(&store).await;
    let total: i64 = sqlx::query_scalar("SELECT count(*) FROM assignment_rounds")
        .fetch_one(store.pool())
        .await
        .unwrap();
    sqlx::raw_sql(
        "DROP TRIGGER count_assignment_round ON user_access_line_assignments;
                   DROP FUNCTION observe_assignment_round(); DROP TABLE assignment_rounds;",
    )
    .execute(store.pool())
    .await
    .unwrap();
    assert_eq!((first, total), (1, 3));
    assert_eq!((initial.access.len(), initial.exits.len()), (26, 13));
    assert_eq!((exhausted.access.len(), exhausted.exits.len()), (24, 12));
    assert!(offline.access.is_empty() && offline.exits.is_empty());
}

#[tokio::test]
async fn test_pg_batch_rollback_keeps_previous_authorizations_and_allows_retry() {
    let Ok(url) = std::env::var("DATABASE_URL") else {
        return;
    };
    let _guard = pg_test_guard().await;
    let store = targeted_read_fixture(&url).await;
    let baseline = fresh_assignment_batch(&store).await;
    sqlx::raw_sql(
        "UPDATE line_groups SET enabled=FALSE;
         CREATE FUNCTION refuse_exit_delete() RETURNS TRIGGER LANGUAGE plpgsql AS $$
         BEGIN RAISE EXCEPTION 'injected assignment error'; END; $$;
         CREATE TRIGGER refuse_exit_delete AFTER DELETE ON user_exit_assignments
         FOR EACH STATEMENT EXECUTE FUNCTION refuse_exit_delete();",
    )
    .execute(store.pool())
    .await
    .unwrap();
    let request = Instant::now();
    let result = store
        .sync_assignments_for_active_users(request, false)
        .await;
    sqlx::raw_sql(
        "DROP TRIGGER refuse_exit_delete ON user_exit_assignments;
                   DROP FUNCTION refuse_exit_delete();",
    )
    .execute(store.pool())
    .await
    .unwrap();
    assert!(result.is_err());
    assert_eq!(assignment_snapshot(&store).await, baseline);
    store
        .sync_assignments_for_active_users(request, false)
        .await
        .unwrap();
    let after = assignment_snapshot(&store).await;
    assert!(after.exits.is_empty() && after.access.is_empty());
}

#[tokio::test]
async fn test_pg_batch_database_pool_configuration() {
    let Ok(url) = std::env::var("DATABASE_URL") else {
        return;
    };
    let _guard = pg_test_guard().await;
    let configured = |name: &str, default: u32| {
        std::env::var(name)
            .ok()
            .and_then(|s| s.trim().parse::<u32>().ok())
            .filter(|v| *v > 0)
            .unwrap_or(default)
    };
    let api = PgStore::connect(&url).await.unwrap();
    let worker = PgStore::connect_worker(&url).await.unwrap();
    for (store, limit) in [
        (&api, configured("DATABASE_MAX_CONNECTIONS", 25)),
        (&worker, configured("WORKER_DATABASE_MAX_CONNECTIONS", 5)),
    ] {
        let options = store.pool().options();
        assert_eq!(options.get_max_connections(), limit);
        assert_eq!(
            options.get_acquire_timeout(),
            StdDuration::from_secs(configured("DATABASE_ACQUIRE_TIMEOUT_SECONDS", 10).into())
        );
        assert_eq!(
            options.get_idle_timeout(),
            Some(StdDuration::from_secs(
                configured("DATABASE_IDLE_TIMEOUT_SECONDS", 300).into()
            ))
        );
    }
}
