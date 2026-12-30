-- 前缀 targets 由 Rust 固定为全站或单用户，两种路径共用同一业务规则。
-- 授权按用户过滤，候选出口按线路只算一次，不随用户数反复读取整套拓扑。
, active AS MATERIALIZED (
    SELECT s.user_id, s.plan_id, LEAST(s.expires_at, t.expires_at) AS expires_at
    FROM targets a
    JOIN user_subscriptions s ON s.user_id = a.id
    JOIN subscription_tokens t ON t.user_id = s.user_id
    JOIN plans p ON p.id = s.plan_id
    WHERE NOT a.disabled AND s.active AND s.expires_at > now()
      AND (s.limit_bytes = -1 OR s.used_bytes < s.limit_bytes)
      AND t.revoked_at IS NULL AND t.expires_at > now()
      AND p.enabled AND NOT p.is_deleted
), policies AS MATERIALIZED (
    SELECT DISTINCT a.plan_id, g.id AS line_group_id
    FROM (SELECT DISTINCT plan_id FROM active) a
    JOIN plan_line_groups pg ON pg.plan_id = a.plan_id
    JOIN line_groups g ON g.id = pg.line_group_id
    WHERE g.enabled
), fallback_groups AS (
    SELECT DISTINCT p.line_group_id FROM policies p
    WHERE NOT EXISTS (
        SELECT 1 FROM line_group_binding_nodes b WHERE b.line_group_id = p.line_group_id
    )
), group_lines AS MATERIALIZED (
    -- 显式绑定优先；只有尚未迁入绑定关系的分组才按旧字段或指定出口匹配。
    SELECT b.line_group_id, b.entry_exit_binding_id AS access_line_id
    FROM line_group_binding_nodes b
    JOIN policies p USING (line_group_id)
    UNION
    SELECT g.line_group_id, l.id
    FROM fallback_groups g
    JOIN access_lines l ON l.line_group_id = g.line_group_id
    UNION
    SELECT g.line_group_id, l.id
    FROM fallback_groups g
    JOIN line_group_exit_endpoints ge ON ge.line_group_id = g.line_group_id
    JOIN access_lines l ON l.exit_endpoint_id = ge.exit_endpoint_id
), candidates AS MATERIALIZED (
    SELECT l.id, l.exit_pool_id, p.strategy,
           array_agg(e.id ORDER BY m.priority DESC, m.weight DESC, e.id) AS endpoints
    FROM access_lines l
    JOIN access_nodes n ON n.id = l.access_node_id
    JOIN exit_pools p ON p.id = l.exit_pool_id
    JOIN exit_pool_members m ON m.exit_pool_id = p.id
    JOIN exit_endpoints e ON e.id = m.exit_endpoint_id
    JOIN exit_resources r ON r.id = e.exit_resource_id
    LEFT JOIN access_exit_probe_states ps
      ON ps.access_node_id = l.access_node_id AND ps.exit_endpoint_id = e.id
    WHERE l.enabled AND p.enabled AND e.enabled AND r.enabled
      AND EXISTS (SELECT 1 FROM group_lines gl WHERE gl.access_line_id = l.id)
      AND lower(COALESCE(trim(n.status), '')) NOT IN ('disabled','offline','unavailable')
      AND (l.exit_endpoint_id IS NULL OR m.exit_endpoint_id = l.exit_endpoint_id)
      AND m.status = 'healthy' AND m.allow_new_assignments
      AND (NOT $1 OR COALESCE(ps.effective_status, 'healthy') <> 'offline')
      AND (
          (e.outbound_type = 'direct' AND r.ownership = 'local_direct'
             AND r.access_node_id = l.access_node_id)
          OR (trim(e.host) <> '' AND e.port > 0 AND (
              (e.outbound_type IN ('socks','http') AND (
                  e.outbound_config = '{}'::jsonb OR (
                      trim(COALESCE(e.outbound_config->>'username', e.outbound_config->>'user', '')) <> ''
                      AND trim(COALESCE(e.outbound_config->>'password', e.outbound_config->>'pass', '')) <> ''
                  )
              ))
              OR (e.outbound_type = 'vless'
                  AND trim(COALESCE(e.outbound_config->>'uuid', e.outbound_config->>'id', '')) <> ''
                  AND (lower(trim(COALESCE(e.outbound_config->>'security', 'tls'))) IN ('', 'tls', 'none')
                    OR (lower(trim(e.outbound_config->>'security')) = 'reality'
                      AND trim(COALESCE(e.outbound_config->>'server_name', e.outbound_config->>'servername', e.outbound_config->>'sni', '')) <> ''
                      AND trim(COALESCE(e.outbound_config->>'public_key', e.outbound_config->>'publicKey', e.outbound_config->>'reality_public_key', '')) <> ''
                    )
                  )
              )
              OR (e.outbound_type = 'trojan' AND trim(COALESCE(e.outbound_config->>'password', '')) <> '')
              OR (e.outbound_type = 'shadowsocks'
                  AND trim(COALESCE(e.outbound_config->>'method', e.outbound_config->>'cipher', '')) <> ''
                  AND trim(COALESCE(e.outbound_config->>'password', '')) <> '')
              OR (e.outbound_type = 'hysteria'
                  AND trim(COALESCE(e.outbound_config->>'password', e.outbound_config->>'auth', '')) <> '')
          ))
      )
    GROUP BY l.id, l.exit_pool_id, p.strategy
), wanted AS MATERIALIZED (
    SELECT a.user_id, p.line_group_id, gl.access_line_id
    FROM active a
    JOIN policies p USING(plan_id)
    JOIN group_lines gl USING(line_group_id)
    JOIN candidates c ON c.id = gl.access_line_id
), chosen AS MATERIALIZED (
    -- 一个用户通过多个组命中同一条线路时，出口仅写一次。
    SELECT w.user_id, w.access_line_id, c.exit_pool_id,
           c.endpoints[CASE WHEN lower(trim(c.strategy)) = ANY($2::text[])
             AND cardinality(c.endpoints) > 1 THEN
               -- 兼容既有稳定映射，按大端字节计算原 UUID 组合的无符号余数。
               1 + (SELECT mod(sum((get_byte(uuid_send(w.user_id), i) # get_byte(uuid_send(w.access_line_id), i))
                     * power(256::numeric, 15-i)), cardinality(c.endpoints))::int
                    FROM generate_series(0,15) i)
             ELSE 1 END] AS exit_endpoint_id
    FROM (SELECT DISTINCT user_id, access_line_id FROM wanted) w
    JOIN candidates c ON c.id = w.access_line_id
), drop_lines AS (
    DELETE FROM user_access_line_assignments a USING targets t
    WHERE a.user_id = t.id AND NOT EXISTS (
        SELECT 1 FROM wanted w WHERE (w.user_id, w.line_group_id, w.access_line_id)
          = (a.user_id, a.line_group_id, a.access_line_id)
    )
), add_lines AS (
    INSERT INTO user_access_line_assignments (user_id, line_group_id, access_line_id)
    SELECT user_id, line_group_id, access_line_id FROM wanted w
    WHERE NOT EXISTS (
        SELECT 1 FROM user_access_line_assignments a
        WHERE (w.user_id, w.line_group_id, w.access_line_id) = (a.user_id, a.line_group_id, a.access_line_id)
    )
    ORDER BY user_id, line_group_id, access_line_id
    ON CONFLICT (user_id, line_group_id, access_line_id) DO NOTHING
), drop_exits AS (
    DELETE FROM user_exit_assignments a USING targets t
    WHERE a.user_id = t.id AND NOT EXISTS (
        SELECT 1 FROM chosen c WHERE (c.user_id, c.access_line_id, c.exit_pool_id)
          = (a.user_id, a.access_line_id, a.exit_pool_id)
    )
), add_exits AS (
    INSERT INTO user_exit_assignments
        (user_id, access_line_id, exit_pool_id, exit_endpoint_id, failover_reason)
    SELECT c.user_id, c.access_line_id, c.exit_pool_id, c.exit_endpoint_id, 'initial'
    FROM chosen c
    LEFT JOIN user_exit_assignments a USING (user_id, access_line_id, exit_pool_id)
    WHERE a.exit_endpoint_id IS DISTINCT FROM c.exit_endpoint_id
    ORDER BY c.user_id, c.access_line_id, c.exit_pool_id
    ON CONFLICT (user_id, access_line_id, exit_pool_id) DO UPDATE
    SET exit_endpoint_id = EXCLUDED.exit_endpoint_id, assigned_at = now(), failover_reason = 'failover:unavailable'
    WHERE user_exit_assignments.exit_endpoint_id IS DISTINCT FROM EXCLUDED.exit_endpoint_id
)
SELECT min(expires_at) FROM active
