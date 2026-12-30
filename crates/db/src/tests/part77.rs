// 节点备用域名：模拟真实入口、绑定及证书，断言域名归属、协议限制和派生列一致性。
async fn m3_domain(store: &PgStore, node: Uuid, kind: &str, domain: &str) -> Uuid {
    store
        .add_node_domain(
            node,
            AddNodeDomainInput {
                domain: domain.into(),
                kind: kind.into(),
                ..Default::default()
            },
        )
        .await
        .unwrap()
}

async fn m3_entry(
    store: &PgStore,
    node: Uuid,
    domain: Uuid,
    port: u16,
    transport: &str,
) -> (Uuid, Uuid) {
    let mut entry = direct_trojan_entry_input(node, &format!("切换 {transport}"), port);
    entry.protocol = "vless".into();
    entry.transport = transport.into();
    entry.ws_host = "source.example.test".into();
    entry.ws_path = "/test".into();
    entry.node_domain_id = Some(domain);
    let id = store.create_admin_access_entry(entry).await.unwrap();
    let line = store
        .create_admin_access_entry_exit_binding(
            id,
            AdminAccessEntryExitBindingInput {
                name: format!("切换 {port}"),
                exit_endpoint_id: uuid("00000000-0000-0000-0000-000000000302"),
                enabled: true,
                sort_weight: 100,
                remark: String::new(),
            },
        )
        .await
        .unwrap();
    (id, line)
}

#[tokio::test]
async fn test_pg_ops_domain_switch_is_atomic_and_matches_tls_materialization() {
    if std::env::var("DATABASE_URL").is_err() {
        return;
    }
    let _guard = pg_test_guard().await;
    let store = m3_database().await;
    let node = uuid("00000000-0000-0000-0000-000000000201");
    let other = store
        .create_admin_access_node(AdminAccessNodeInput {
            name: "其他节点".into(),
            public_host: "other.example.test".into(),
            public_port: 443,
            agent_token: Uuid::new_v4().to_string(),
            ..Default::default()
        })
        .await
        .unwrap();
    let foreign = m3_domain(&store, other, "direct", "foreign.example.test").await;
    let from = m3_domain(&store, node, "direct", "source.example.test").await;
    let direct = m3_domain(&store, node, "direct", "backup.example.test").await;
    let cf = m3_domain(&store, node, "cf", "cf.example.test").await;
    let (ws, line1) = m3_entry(&store, node, from, 8443, "ws").await;
    let (tcp, line2) = m3_entry(&store, node, from, 2053, "tcp").await;
    let rev = sqlx::query_scalar::<_, i64>(
        "UPDATE access_nodes SET config_dirty=false WHERE id=$1 RETURNING config_revision",
    )
    .bind(node)
    .fetch_one(store.pool())
    .await
    .unwrap();
    for target in [foreign, from, cf] {
        assert!(store
            .switch_admin_node_domain(node, from, target)
            .await
            .is_err());
    }
    assert_eq!(
        sqlx::query_scalar::<_, i64>("SELECT count(*) FROM access_entries WHERE node_domain_id=$1")
            .bind(from)
            .fetch_one(store.pool())
            .await
            .unwrap(),
        2
    );
    let result = store
        .switch_admin_node_domain(node, from, direct)
        .await
        .unwrap();
    assert_eq!(result["switched_entry_count"], 2);
    assert_eq!(result["switched_line_count"], 2);
    assert_eq!(result["to_domain"], "backup.example.test");
    let node_state = sqlx::query_as::<_, (i64, bool, String)>(
        "SELECT config_revision,config_dirty,config_dirty_reason FROM access_nodes WHERE id=$1",
    )
    .bind(node)
    .fetch_one(store.pool())
    .await
    .unwrap();
    assert_eq!(
        node_state,
        (rev + 1, true, "admin_switch_node_domain".into())
    );
    for (id, line) in [(ws, line1), (tcp, line2)] {
        let valid=sqlx::query_scalar::<_,bool>("SELECT e.node_domain_id=$3 AND e.listen_host=e.server_name AND l.listen_host=e.listen_host AND l.server_name=e.server_name
        AND e.server_name='backup.example.test' AND l.inbound_config=e.inbound_config AND l.inbound_config->>'certificate_file' LIKE '%/backup.example.test/%'
        AND NOT e.cdn_enabled AND l.user_uuid=e.user_uuid FROM access_entries e,access_lines l WHERE e.id=$1 AND l.id=$2")
        .bind(id).bind(line).bind(direct).fetch_one(store.pool()).await.unwrap();
        assert!(valid);
    }
    // 只留兼容的 WS 入口后，允许直连域名跨到 CF，入口和运行线路都改用新的 Host 与 SNI。
    store.delete_admin_access_entry(tcp).await.unwrap();
    let switched = store
        .switch_admin_node_domain(node, direct, cf)
        .await
        .unwrap();
    assert_eq!(switched["switched_line_count"], 1);
    assert!(sqlx::query_scalar::<_,bool>("SELECT e.cdn_enabled AND e.cdn_hostname='cf.example.test' AND e.ws_host=e.cdn_hostname AND l.xhttp_host=e.cdn_hostname AND l.server_name=e.cdn_hostname
        FROM access_entries e,access_lines l WHERE e.id=$1 AND l.id=$2").bind(ws).bind(line1).fetch_one(store.pool()).await.unwrap());
}
