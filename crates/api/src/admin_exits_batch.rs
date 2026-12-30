//! 管理端批量新增出口、备用域名迁移。请求必须通过管理员身份校验。
//! 路由只记录已提交的数量，逐条配置、地址、密钥和通知内容均不写审计。
use super::*;
use serde::Deserialize;
use serde_json::{json, Value};

#[derive(Deserialize)]
pub(crate) struct BatchRequest {
    items: Vec<Value>,
}
#[derive(Deserialize)]
pub(crate) struct DomainSwitch {
    from_domain_id: Uuid,
    to_domain_id: Uuid,
}

pub(crate) async fn create_batch(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    Json(body): Json<BatchRequest>,
) -> Response {
    let (pg, claims) = match require_admin_pg_with_claims(&state, &headers).await {
        Ok(value) => value,
        Err(response) => return *response,
    };
    let data = match pg.create_admin_exit_endpoints_batch(body.items).await {
        Ok(data) => data,
        Err(err) => return operation_error(err),
    };
    record_admin_audit(
        pg,
        &claims,
        &headers,
        "exit_endpoint.batch_create",
        "exit_endpoint",
        None,
        json!({"created_count":data["created_count"],"sensitive_redacted":true}),
    )
    .await;
    Json(json!({"success":true,"data":data})).into_response()
}

pub(crate) async fn switch_domain(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    Path(node): Path<Uuid>,
    Json(body): Json<DomainSwitch>,
) -> Response {
    let (pg, claims) = match require_admin_pg_with_claims(&state, &headers).await {
        Ok(value) => value,
        Err(response) => return *response,
    };
    let data = match pg
        .switch_admin_node_domain(node, body.from_domain_id, body.to_domain_id)
        .await
    {
        Ok(data) => data,
        Err(err) => return operation_error(err),
    };
    record_admin_audit(pg,&claims,&headers,"access_node.domain_switch","access_node",Some(node),
        json!({"switched_entry_count":data["switched_entry_count"],"switched_line_count":data["switched_line_count"]})).await;
    Json(json!({"success":true,"data":data})).into_response()
}

pub(crate) fn operation_error(error: xrayc_db::DbError) -> Response {
    use xrayc_db::DbError;
    match error {
        DbError::InvalidInput(s) | DbError::InvalidAgentPayload(s) => {
            unprocessable(s).into_response()
        }
        _ => internal_error("运维操作暂时不可用").into_response(),
    }
}
