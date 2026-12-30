-- 订阅读缓存只按同一数据库内已提交的版本复用，不能使用会回滚失真的独立序列。
-- 每个事务只改变一次相应版本。约束触发器在提交时写标记，业务 SQL 无需长时间持有全局行锁。
CREATE TABLE subscription_read_revisions (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    topology BIGINT NOT NULL DEFAULT 0,
    authorizations BIGINT NOT NULL DEFAULT 0
);
INSERT INTO subscription_read_revisions DEFAULT VALUES;

CREATE FUNCTION xrayc_invalidate_subscription_read() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE revision BIGINT := txid_current();
BEGIN
    IF TG_ARGV[0]='topology' THEN
        INSERT INTO subscription_read_revisions (topology) VALUES (revision)
        ON CONFLICT (singleton) DO UPDATE SET topology = EXCLUDED.topology
        WHERE subscription_read_revisions.topology <> EXCLUDED.topology;
    ELSE
        INSERT INTO subscription_read_revisions (authorizations) VALUES (revision)
        ON CONFLICT (singleton) DO UPDATE SET authorizations = EXCLUDED.authorizations
        WHERE subscription_read_revisions.authorizations <> EXCLUDED.authorizations;
    END IF;
    RETURN NULL;
END;
$$;

-- 同一份读模型的来源表，包括不一定触发节点配置重算的展示字段和规则绑定。
DO $$
DECLARE item TEXT;
BEGIN
    FOREACH item IN ARRAY ARRAY[
        'exit_pools', 'exit_pool_members', 'exit_endpoints', 'exit_resources',
        'access_entries', 'access_entry_exit_bindings', 'access_lines', 'node_domains',
        'line_groups', 'line_group_binding_nodes', 'line_group_exit_endpoints',
        'line_group_rule_set_bindings', 'subscription_rule_sets', 'plans', 'plan_line_groups'
    ] LOOP
        EXECUTE format(
            'CREATE CONSTRAINT TRIGGER trg_subscription_topology
             AFTER INSERT OR UPDATE OR DELETE ON %I DEFERRABLE INITIALLY DEFERRED
             FOR EACH ROW EXECUTE FUNCTION xrayc_invalidate_subscription_read(''topology'')', item
        );
    END LOOP;
    FOREACH item IN ARRAY ARRAY[
        'access_nodes', 'access_exit_probe_states', 'users', 'user_subscriptions', 'subscription_tokens'
    ] LOOP
        EXECUTE format(
            'CREATE CONSTRAINT TRIGGER trg_subscription_membership
             AFTER INSERT OR DELETE ON %I DEFERRABLE INITIALLY DEFERRED
             FOR EACH ROW EXECUTE FUNCTION xrayc_invalidate_subscription_read(%L)', item,
            CASE WHEN item IN ('access_nodes','access_exit_probe_states')
                THEN 'topology' ELSE 'authorizations' END
        );
    END LOOP;
    -- 清空测试或重新导入时不得沿用清空前的快照。
    FOREACH item IN ARRAY ARRAY[
        'exit_pools', 'exit_pool_members', 'exit_endpoints', 'exit_resources',
        'access_entries', 'access_entry_exit_bindings', 'access_lines', 'node_domains',
        'line_groups', 'line_group_binding_nodes', 'line_group_exit_endpoints',
        'line_group_rule_set_bindings', 'subscription_rule_sets', 'plans', 'plan_line_groups',
        'access_nodes', 'access_exit_probe_states', 'users', 'user_subscriptions', 'subscription_tokens'
    ] LOOP
        EXECUTE format(
            'CREATE TRIGGER trg_subscription_truncate AFTER TRUNCATE ON %I
             FOR EACH STATEMENT EXECUTE FUNCTION xrayc_invalidate_subscription_read(''topology'')', item
        );
    END LOOP;
END;
$$;

-- 普通心跳时间、探测时间和未跨越额度边界的计数变更不影响可见性。
CREATE CONSTRAINT TRIGGER trg_subscription_node_state AFTER UPDATE ON access_nodes
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
WHEN ((OLD.status, OLD.config_revision, OLD.public_host, OLD.public_port, OLD.name,
       OLD.cert_domain, OLD.cf_domain, OLD.ip_direct_address, OLD.cf_enabled)
      IS DISTINCT FROM
      (NEW.status, NEW.config_revision, NEW.public_host, NEW.public_port, NEW.name,
       NEW.cert_domain, NEW.cf_domain, NEW.ip_direct_address, NEW.cf_enabled))
EXECUTE FUNCTION xrayc_invalidate_subscription_read('topology');

CREATE CONSTRAINT TRIGGER trg_subscription_probe_state AFTER UPDATE ON access_exit_probe_states
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
WHEN ((OLD.access_node_id, OLD.exit_endpoint_id, OLD.effective_status) IS DISTINCT FROM
      (NEW.access_node_id, NEW.exit_endpoint_id, NEW.effective_status))
EXECUTE FUNCTION xrayc_invalidate_subscription_read('topology');

CREATE CONSTRAINT TRIGGER trg_subscription_user_status AFTER UPDATE ON users
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
WHEN (OLD.disabled IS DISTINCT FROM NEW.disabled)
EXECUTE FUNCTION xrayc_invalidate_subscription_read('authorizations');

CREATE CONSTRAINT TRIGGER trg_subscription_quota AFTER UPDATE ON user_subscriptions
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
WHEN ((OLD.user_id, OLD.plan_id, OLD.active, OLD.expires_at,
       OLD.limit_bytes = -1 OR OLD.used_bytes < OLD.limit_bytes) IS DISTINCT FROM
      (NEW.user_id, NEW.plan_id, NEW.active, NEW.expires_at,
       NEW.limit_bytes = -1 OR NEW.used_bytes < NEW.limit_bytes))
EXECUTE FUNCTION xrayc_invalidate_subscription_read('authorizations');

CREATE CONSTRAINT TRIGGER trg_subscription_token_status AFTER UPDATE ON subscription_tokens
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
WHEN ((OLD.user_id, OLD.token_hash, OLD.revoked_at, OLD.expires_at) IS DISTINCT FROM
      (NEW.user_id, NEW.token_hash, NEW.revoked_at, NEW.expires_at))
EXECUTE FUNCTION xrayc_invalidate_subscription_read('authorizations');
