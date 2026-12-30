//! 在同一数据库事务内切换中转节点的入口域名和所属运行线路。
//! 按目标域名复用协议、端口、TLS 证书锚定护栏；不更换用户凭据或分组关系。
use super::dirty::mark_access_node_dirty_in_tx;
use super::routing_entry_cert::{materialize_entry_tls_config, NodeCertAnchorOwned};
use super::routing_entry_selected_domain::SelectedEntryDomain;
use crate::*;
use serde_json::{json, Value};
use uuid::Uuid;

#[derive(sqlx::FromRow)]
struct DomainEntry {
    id: Uuid,
    protocol: String,
    transport: String,
    security: String,
    listen_port: i32,
    inbound_config: Value,
}

impl DomainEntry {
    fn config_on(
        &self,
        target: SelectedEntryDomain<'_>,
        domain: &str,
        anchor: &NodeCertAnchorOwned,
    ) -> Result<Value, DbError> {
        let cf = target.kind == Some("cf");
        let protocol = validate_access_protocol(&self.protocol)?;
        validate_access_protocol_transport(protocol, &self.transport)?;
        let security = self.security.trim().to_ascii_lowercase();
        validate_protocol_cdn_combination(protocol, &self.transport, &security, cf, target.kind)?;
        validate_cf_entry_listen_port(
            db_port_to_u16(self.listen_port, "入口端口", false)?,
            cf,
            target.kind,
        )?;
        if security != "tls" || !matches!(protocol, "trojan" | "hysteria" | "vless") {
            return Err(DbError::InvalidInput(
                "域名切换只支持使用 TLS 的入口，请先检查协议和安全模式".into(),
            ));
        }
        // 不能重新生成密钥或用户名。只替换 SNI、证书及派生地址。
        let mut current = self.inbound_config.clone();
        let fields = current
            .as_object_mut()
            .ok_or_else(|| DbError::InvalidInput("入口配置不是有效对象".into()))?;
        for alias in ["serverName", "sni", "tls_server_name"] {
            fields.remove(alias);
        }
        fields.insert("server_name".into(), json!(domain));
        fields.insert("security".into(), json!(security));
        let (sni, config) =
            materialize_entry_tls_config(protocol, cf, domain, anchor.anchor(), target, current)?;
        validate_tls_protocol_needs_domain(&self.security, &sni, cf, true)?;
        validate_access_inbound_config(protocol, &config, &sni)?;
        Ok(config)
    }
}

impl PgStore {
    pub async fn switch_admin_node_domain(
        &self,
        node: Uuid,
        from: Uuid,
        to: Uuid,
    ) -> Result<Value, DbError> {
        if from == to {
            return Err(DbError::InvalidInput("原域名与目标域名不能相同".into()));
        }
        let mut tx = self.pool.begin().await?;
        // 与新增入口沿用相同的节点锁，固定次序锁定两个域名，防止并发移除/替换。
        let anchor = NodeCertAnchorOwned::read_in_tx(&mut tx, node).await?;
        let domains=sqlx::query_as::<_,(Uuid,String,String)>(
            "SELECT id,kind,domain FROM node_domains WHERE access_node_id=$1 AND id IN ($2,$3) ORDER BY id FOR SHARE"
        ).bind(node).bind(from).bind(to).fetch_all(&mut *tx).await?;
        let get = |id| {
            domains
                .iter()
                .find(|r| r.0 == id)
                .ok_or_else(|| DbError::InvalidInput("原域名和目标域名都必须属于该中转节点".into()))
        };
        let (_, _, old) = get(from)?;
        let (_, kind, domain) = get(to)?;
        let target = SelectedEntryDomain {
            kind: Some(kind),
            domain: Some(domain),
            has_domain: true,
        };
        let entries = sqlx::query_as::<_, DomainEntry>(
            "SELECT id,protocol,transport,security,listen_port,inbound_config FROM access_entries
           WHERE access_node_id=$1 AND node_domain_id=$2 ORDER BY id FOR UPDATE",
        )
        .bind(node)
        .bind(from)
        .fetch_all(&mut *tx)
        .await?;
        if entries.is_empty() {
            return Err(DbError::InvalidInput(
                "原域名当前没有可切换的入口，请刷新列表".into(),
            ));
        }
        let mut ids = Vec::with_capacity(entries.len());
        let mut configs = Vec::with_capacity(entries.len());
        for entry in entries {
            let config = entry.config_on(target, domain, &anchor)?;
            ids.push(entry.id);
            configs.push(config);
        }
        // 所有入口先通过护栏，再用两个批量更新同步写入。自定义的 Host 继续保留。
        let updated=sqlx::query(r#"
            UPDATE access_entries e SET node_domain_id=$3,listen_host=$4,server_name=$4,
               ws_host=CASE WHEN lower(ws_host)=lower($5) THEN $4 ELSE ws_host END,
               xhttp_host=CASE WHEN lower(xhttp_host)=lower($5) THEN $4 ELSE xhttp_host END,
               cdn_enabled=$6,cdn_provider=CASE WHEN $6 THEN 'cloudflare' ELSE '' END,
               cdn_hostname=CASE WHEN $6 THEN $4 ELSE '' END,
               cdn_server=CASE WHEN NOT $6 THEN '' WHEN lower(cdn_server)=lower($5) THEN $4 ELSE cdn_server END,
               inbound_config=src.conf, updated_at=now()
            FROM unnest($1::uuid[],$2::jsonb[]) AS src(id,conf)
            WHERE e.id=src.id
        "#).bind(&ids).bind(&configs).bind(to).bind(domain).bind(old).bind(kind=="cf").execute(&mut *tx).await?;
        let lines = sqlx::query(
            r#"
            UPDATE access_lines l SET listen_host=e.listen_host,server_name=e.server_name,
                xhttp_host=e.xhttp_host,inbound_config=e.inbound_config
            FROM access_entry_exit_bindings b
            JOIN access_entries e ON e.id=b.access_entry_id
            WHERE l.id=b.id AND e.id=ANY($1)
        "#,
        )
        .bind(&ids)
        .execute(&mut *tx)
        .await?;
        // config_dirty_at 更新触发现有 trg_access_node_config_revision，整次操作只加一。
        mark_access_node_dirty_in_tx(&mut tx, node, "admin_switch_node_domain").await?;
        tx.commit().await?;
        Ok(
            json!({"switched_entry_count":updated.rows_affected(),"switched_line_count":lines.rows_affected(),"to_domain":domain}),
        )
    }
}
