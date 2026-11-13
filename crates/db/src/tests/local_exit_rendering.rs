// 不限速用户出口渲染的归属边界回归。
// 测试使用内存 Store 与文档示例地址，不连接任何真实节点。
// 地址相同不代表当前节点自有出口，必须同时判断 ownership 和 owner。

fn unlimited_vless_exit_rendering_fixture(
    ownership: &str,
    owner: Option<Uuid>,
) -> (Value, Uuid) {
    let store = MemoryStore::seeded();
    let node_id = store.read(|data| *data.access_nodes.keys().next().unwrap());
    let endpoint_id = store.write(|data| {
        // 让外部出口与入口节点地址一致，证明渲染从不按 IP 猜测归属。
        data.access_nodes.get_mut(&node_id).unwrap().public_host = "198.51.100.20".to_string();
        let user_id = data.tokens["demo-token"].user_id;
        let line = data.access_lines.values().next().unwrap().clone();
        let endpoint = data.exit_pools.get_mut(&line.exit_pool_id).unwrap().members.first_mut().unwrap();
        endpoint.ownership = ownership.to_string();
        endpoint.owner_access_node_id = owner.or(Some(node_id));
        endpoint.outbound_type = EndpointType::Vless;
        endpoint.host = "198.51.100.20".to_string();
        endpoint.port = 41581;
        endpoint.outbound_config = json!({
            "uuid": "11111111-1111-4111-8111-111111111111",
            "security": "reality",
            "server_name": "example.com",
            "public_key": "test-public-key",
            "short_id": "0123456789abcdef"
        });
        endpoint.stream_config = json!({"network": "tcp"});
        let endpoint_id = endpoint.id;
        data.user_exit_assignments.push(UserExitAssignment {
            user_id,
            access_line_id: line.id,
            exit_pool_id: line.exit_pool_id,
            exit_endpoint_id: endpoint_id,
            assigned_at: Utc::now(),
            failover_reason: "unit-test".to_string(),
        });
        endpoint_id
    });
    let heartbeat = store.read(|data| heartbeat_json(data, Some(node_id), None));
    (heartbeat["config"].clone(), endpoint_id)
}

fn assert_unlimited_vless_exit_rendering_preserves_upstream(config: &Value, endpoint_id: Uuid) {
    assert!(config["rate_limits"].as_array().unwrap().is_empty());
    let tag = exit_endpoint_tag(endpoint_id);
    let endpoint = config["exit_endpoints"].as_array().unwrap().iter()
        .find(|endpoint| endpoint["tag"] == tag).unwrap();
    assert_eq!(endpoint["id"], endpoint_id.to_string());
    assert!(endpoint["sockopt_mark"].is_null());
    assert_eq!(endpoint["protocol"]["type"], "vless");
    assert_eq!(endpoint["protocol"]["address"], "198.51.100.20");
    assert_eq!(endpoint["protocol"]["port"], 41581);
    assert_eq!(endpoint["protocol"]["security"], "reality");
    assert_eq!(config["routing_rules"][0]["outbound_tag"], tag);
    assert_eq!(config["routing_rules"][0]["user_email"], config["access_lines"][0]["users"][0]["email"]);
}

#[test]
fn test_heartbeat_unlimited_exit_rendering_cross_node_self_hosted_keeps_vless() {
    let (config, endpoint_id) = unlimited_vless_exit_rendering_fixture("self_hosted", Some(Uuid::new_v4()));
    assert_unlimited_vless_exit_rendering_preserves_upstream(&config, endpoint_id);
}

#[test]
fn test_heartbeat_unlimited_exit_rendering_external_same_ip_keeps_vless() {
    let (config, endpoint_id) = unlimited_vless_exit_rendering_fixture("third_party", None);
    assert_unlimited_vless_exit_rendering_preserves_upstream(&config, endpoint_id);
}
