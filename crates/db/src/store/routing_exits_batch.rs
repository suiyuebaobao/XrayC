//! 把管理端已勾选的供应商线路作为单个事务写入。逐行复用资源、协议和地区护栏。
//! 只有全部成功才提交，失败信息仅包含行号、非敏感名称与校验摘要。
use crate::{AdminExitEndpointInput, AdminExitResourceInput, DbError, PgStore};
use serde::Deserialize;
use serde_json::{json, Value};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct BatchExitEndpointItem {
    resource_name: String,
    #[serde(default, alias = "endpoint_name")]
    name: String,
    #[serde(default)]
    region_code: String,
    #[serde(default)]
    provider_name: String,
    ownership: String,
    outbound_type: String,
    host: String,
    port: u16,
    #[serde(default = "empty_object")]
    outbound_config: Value,
    #[serde(default = "empty_object")]
    stream_config: Value,
    #[serde(default = "empty_object")]
    probe_config: Value,
    #[serde(default = "enabled")]
    enabled: bool,
}

fn empty_object() -> Value {
    json!({})
}
fn enabled() -> bool {
    true
}

fn item_error(n: usize, name: &str, error: DbError) -> DbError {
    // 错误中只保留校验器的固定描述，协议类型等无效外部输入和数据库细节均不回显。
    let reason = match &error {
        DbError::InvalidAgentPayload(message) | DbError::InvalidInput(message) => {
            message.split(':').next().unwrap_or("线路参数错误")
        }
        _ => "出口保存失败，请检查是否重名或参数冲突",
    };
    let label = if !name.is_empty()
        && name.chars().count() <= 48
        && name
            .chars()
            .all(|c| c.is_alphanumeric() || " _-".contains(c))
    {
        format!("（{name}）")
    } else {
        String::new()
    };
    DbError::InvalidInput(format!("第 {n} 条{label}：{reason}"))
}

impl PgStore {
    pub async fn create_admin_exit_endpoints_batch(
        &self,
        items: Vec<Value>,
    ) -> Result<Value, DbError> {
        if !(1..=100).contains(&items.len()) {
            return Err(DbError::InvalidInput(
                "一次请提交 1 到 100 条出口线路".into(),
            ));
        }
        let mut tx = self.pool.begin().await?;
        let mut resources = Vec::with_capacity(items.len());
        let mut endpoints = Vec::with_capacity(items.len());
        for (index, raw) in items.into_iter().enumerate() {
            let name = raw
                .get("resource_name")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .trim()
                .to_owned();
            let input = serde_json::from_value::<BatchExitEndpointItem>(raw).map_err(|_| {
                item_error(
                    index + 1,
                    &name,
                    DbError::InvalidInput(
                        "字段缺失或格式不正确，请检查名称、归属、协议、地址和端口".into(),
                    ),
                )
            })?;
            let (resource, endpoint) = Self::insert_batch_item(&mut tx, input)
                .await
                .map_err(|err| item_error(index + 1, &name, err))?;
            resources.push(resource);
            endpoints.push(endpoint);
        }
        tx.commit().await?;
        Ok(
            json!({"created_count":endpoints.len(),"endpoint_ids":endpoints,"resource_ids":resources}),
        )
    }

    async fn insert_batch_item(
        conn: &mut sqlx::PgConnection,
        input: BatchExitEndpointItem,
    ) -> Result<(Uuid, Uuid), DbError> {
        if !matches!(input.ownership.as_str(), "third_party" | "self_hosted") {
            return Err(DbError::InvalidInput(
                "仅支持第三方或普通自建出口，本机出口请在节点内创建".into(),
            ));
        }
        if !input.stream_config.is_object() || !input.probe_config.is_object() {
            return Err(DbError::InvalidInput("传输和探测配置必须是对象".into()));
        }
        let endpoint_name = if input.name.trim().is_empty() {
            input.resource_name.clone()
        } else {
            input.name
        };
        let resource = Self::create_resource_on(
            conn,
            AdminExitResourceInput {
                name: input.resource_name,
                region_code: input.region_code,
                provider_name: input.provider_name,
                ownership: input.ownership,
                enabled: input.enabled,
            },
        )
        .await?;
        let endpoint = Self::create_endpoint_on(
            conn,
            AdminExitEndpointInput {
                exit_resource_id: resource,
                name: endpoint_name,
                outbound_type: input.outbound_type,
                host: input.host,
                port: input.port,
                outbound_config: input.outbound_config,
                stream_config: input.stream_config,
                probe_config: input.probe_config,
                enabled: input.enabled,
            },
            true,
        )
        .await?;
        Ok((resource, endpoint))
    }
}
