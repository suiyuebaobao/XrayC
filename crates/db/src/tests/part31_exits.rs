// 共享入口按所属节点区分本机直出和跨节点上游，覆盖限速与不限速用户的路由渲染。
#[test]
fn test_heartbeat_rate_limited_cross_node_self_hosted_exit_not_folded() {
    // 守护谓词不过度折叠:self_hosted 出口若 owner 是「别的节点」,中转连它是经 eth0 的真实网络跳
    // (不是本机环回),mark 本就落 eth0、限速器抓得到。此时绝不能折叠成本节点 freedom,否则会把出网
    // IP 从对端节点错改成本节点。断言带 mark 出站仍保持其原协议(socks),不被折叠成 direct。
    let store = MemoryStore::seeded();
    let node_id = store.read(|data| *data.access_nodes.keys().next().unwrap());
    let other_node_id = Uuid::new_v4();
    store.write(|data| {
        let user_id = data.tokens["demo-token"].user_id;
        let line = data.access_lines.values().next().unwrap().clone();
        let pool = data.exit_pools.get_mut(&line.exit_pool_id).unwrap();
        let endpoint = pool.members.first_mut().unwrap();
        // self_hosted 但归属另一节点:本节点连它走 eth0,非环回。
        endpoint.ownership = "self_hosted".to_string();
        endpoint.owner_access_node_id = Some(other_node_id);
        endpoint.outbound_type = EndpointType::Socks;
        endpoint.host = "198.51.100.20".to_string();
        endpoint.port = 1080;
        endpoint.outbound_config = json!({});
        let plan_id = data.subscriptions[&user_id].plan_id;
        data.plans.get_mut(&plan_id).unwrap().rate_limit_bps = 1_000_000;
        data.users.get_mut(&user_id).unwrap().rate_limit_bps = Some(3_000_000);
        data.user_exit_assignments.push(UserExitAssignment {
            user_id,
            access_line_id: line.id,
            exit_pool_id: line.exit_pool_id,
            exit_endpoint_id: endpoint.id,
            assigned_at: Utc::now(),
            failover_reason: "unit-test".to_string(),
        });
    });

    let heartbeat = store.read(|data| heartbeat_json(data, Some(node_id), None));
    let config = &heartbeat["config"];
    let marked_endpoint = config["exit_endpoints"]
        .as_array()
        .unwrap()
        .iter()
        .find(|endpoint| endpoint["tag"].as_str().is_some_and(|tag| tag.contains("-user-")))
        .expect("marked endpoint exists");
    assert_eq!(
        marked_endpoint["protocol"]["type"], "socks",
        "跨节点 self_hosted 是经 eth0 的真实网络跳,带 mark 出站不能折叠成本节点 freedom"
    );
}

#[test]
fn test_heartbeat_unlimited_exit_rendering_self_hosted_direct_keeps_vless_service() {
    // 当前节点消费自己的 VLESS Reality 出口时直出；对外 VLESS 服务与原出口标签仍保留。
    let store = MemoryStore::seeded();
    let node_id = store.read(|data| *data.access_nodes.keys().next().unwrap());
    store.write(|data| {
        let user_id = data.tokens["demo-token"].user_id;
        let line = data.access_lines.values().next().unwrap().clone();
        let pool = data.exit_pools.get_mut(&line.exit_pool_id).unwrap();
        let endpoint = pool.members.first_mut().unwrap();
        endpoint.ownership = "self_hosted".to_string();
        endpoint.owner_access_node_id = Some(node_id);
        endpoint.outbound_type = EndpointType::Vless;
        endpoint.host = "198.51.100.20".to_string();
        endpoint.port = 41581;
        endpoint.outbound_config = json!({
            "uuid": "11111111-1111-4111-8111-111111111111",
            "security": "reality",
            "server_name": "example.com",
            "public_key": "test-public-key",
            "private_key": "test-private-key",
            "short_id": "0123456789abcdef"
        });
        endpoint.stream_config = json!({"network": "tcp"});
        // 忠实数据模型:本机出口同时在 local_exit_endpoints(渲染服务入站)与 exit_pools(供绑定/出站)。
        let local_exit = endpoint.clone();
        data.local_exit_endpoints.push(local_exit);
        // 套餐与用户都不限速 → 不分配 mark。
        data.user_exit_assignments.push(UserExitAssignment {
            user_id,
            access_line_id: line.id,
            exit_pool_id: line.exit_pool_id,
            exit_endpoint_id: endpoint.id,
            assigned_at: Utc::now(),
            failover_reason: "unit-test".to_string(),
        });
    });

    let heartbeat = store.read(|data| heartbeat_json(data, Some(node_id), None));
    let config = &heartbeat["config"];

    // 不限速用户:无 rate_limits、无带 mark 出站。
    assert!(config["rate_limits"].as_array().unwrap().is_empty());
    let marked = config["exit_endpoints"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|endpoint| endpoint["tag"].as_str().is_some_and(|tag| tag.contains("-user-")))
        .count();
    assert_eq!(marked, 0, "不限速用户不得有带 mark 出站");

    // 消费侧无自连，ID/标签/路由仍指向原出口，入站身份继续承载用户计费。
    let plain_endpoint = config["exit_endpoints"]
        .as_array()
        .unwrap()
        .iter()
        .find(|endpoint| {
            endpoint["tag"]
                .as_str()
                .is_some_and(|tag| tag.starts_with("exit-") && !tag.contains("-user-"))
        })
        .expect("unmarked exit endpoint exists");
    assert_eq!(plain_endpoint["protocol"]["type"], "direct");
    let endpoint_id = store.read(|data| data.local_exit_endpoints[0].id);
    let expected_tag = exit_endpoint_tag(endpoint_id);
    assert_eq!(plain_endpoint["id"], endpoint_id.to_string());
    assert_eq!(plain_endpoint["tag"], expected_tag);
    assert!(plain_endpoint["sockopt_mark"].is_null());
    assert_eq!(config["routing_rules"][0]["outbound_tag"], expected_tag);
    let expected_email = config["access_lines"][0]["users"][0]["email"].as_str().unwrap();
    assert_eq!(config["routing_rules"][0]["user_email"], expected_email);

    // 对外服务保留，其他节点仍能通过原 VLESS Reality 端口使用此出口。
    assert!(
        !config["local_exit_services"].as_array().unwrap().is_empty(),
        "本机出口服务入站应照常渲染"
    );
    let service = &config["local_exit_services"][0];
    assert_eq!(service["id"], endpoint_id.to_string());
    assert_eq!(service["protocol"], "vless");
    assert_eq!(service["security"], "reality");
    assert_eq!(service["listen_port"], 41581);
    let typed: xrayc_xray_config::AccessConfig = serde_json::from_value(config.clone()).unwrap();
    let compiled = xrayc_xray_config::compile_xray_config(&typed).unwrap();
    let outbound = compiled["outbounds"].as_array().unwrap().iter()
        .find(|outbound| outbound["tag"] == expected_tag).unwrap();
    assert_eq!(outbound["protocol"], "freedom");
    assert!(compiled["inbounds"].as_array().unwrap().iter()
        .any(|inbound| inbound["tag"] == service["tag"] && inbound["protocol"] == "vless" && inbound["port"] == 41581));
    store.read(|data| {
        let endpoint = &data.local_exit_endpoints[0];
        assert_eq!(endpoint.host, "198.51.100.20");
        assert_eq!(endpoint.port, 41581);
        assert_eq!(endpoint.outbound_type, EndpointType::Vless);
    });
}
