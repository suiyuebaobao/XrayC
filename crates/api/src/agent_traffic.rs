//! 流量积压批次先完整校验，再按节点逐条幂等计费并生成与原顺序一致的回执。
use super::*;
pub(crate) async fn agent_traffic(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    Json(payload): Json<serde_json::Value>,
) -> impl IntoResponse {
    let applied_config_version = payload
        .get("applied_config_hash")
        .or_else(|| payload.get("applied_config_version"))
        .and_then(|value| value.as_str())
        .map(ToOwned::to_owned);
    let reported_node_id = match parse_required_agent_node_id_from_payload(&payload) {
        Ok(node_id) => node_id,
        Err(response) => return *response,
    };
    if let Some(pg) = &state.pg {
        match require_agent_token(pg, Some(reported_node_id), &headers).await {
            Ok(true) => {}
            Ok(false) => return unauthorized().into_response(),
            Err(err) => return internal_error(err).into_response(),
        }
    }
    let reported_node_id = Some(reported_node_id);

    let report = if payload.get("snapshots").is_some() {
        let Some(snapshots) = payload
            .get("snapshots")
            .and_then(|snapshots| snapshots.as_array())
        else {
            return bad_request("snapshots 必须是数组").into_response();
        };

        // 先解析完整批次，任何一条格式错误都不能在前序快照已经计费后再返回。
        let reports = match snapshots
            .iter()
            .map(traffic_report_from_snapshot)
            .collect::<Result<Vec<_>, _>>()
        {
            Ok(rows) => rows,
            Err(response) => return *response,
        };
        if reports
            .iter()
            .any(|r| r.uplink_total > i64::MAX as u64 || r.downlink_total > i64::MAX as u64)
        {
            return bad_request("累计流量超出允许范围").into_response();
        }
        // 已删除线路、已迁移的节点归属和已删用户沿用旧积压逐项丢弃协议。
        let eligible = if let (Some(pg), Some(node)) = (&state.pg, reported_node_id) {
            match pg.preflight_traffic_reports(node, &reports).await {
                Ok(rows) => rows,
                Err(err) => return internal_error(err).into_response(),
            }
        } else {
            state.store.read(|data| {
                reports
                    .iter()
                    .map(|r| {
                        data.access_lines
                            .get(&r.access_line_id)
                            .is_some_and(|line| Some(line.access_node_id) == reported_node_id)
                            && data
                                .users
                                .values()
                                .any(|u| u.xray_user_key == r.xray_user_key)
                    })
                    .collect::<Vec<_>>()
            })
        };
        let mut results = Vec::with_capacity(reports.len());
        for (report, valid) in reports.into_iter().zip(eligible) {
            if !valid {
                results.push(discarded_traffic_report_result());
                continue;
            }
            let result = if let (Some(pg), Some(reported_node_id)) = (&state.pg, reported_node_id) {
                match pg
                    .apply_report_for_node(Some(reported_node_id), report)
                    .await
                {
                    Ok(result) => result,
                    Err(err) if should_discard_stale_traffic_snapshot(&err) => {
                        discarded_traffic_report_result()
                    }
                    Err(err) => return unprocessable(err).into_response(),
                }
            } else {
                match state.traffic.apply_report(report) {
                    Ok(result) => result,
                    Err(err) => return unprocessable(err).into_response(),
                }
            };
            results.push(result);
        }
        let refresh_required = results.iter().any(|result| result.config_refresh_required);
        let mut response = serde_json::json!({
            "success": true,
            "accepted": true,
            "data": {
                "accepted": true,
                "results": results
            }
        });
        if refresh_required {
            match agent_config_refresh_payload(
                &state,
                reported_node_id,
                applied_config_version.as_deref(),
            )
            .await
            {
                Ok(refresh) => {
                    let should_apply = refresh_payload_requires_apply(&refresh);
                    attach_config_refresh_fields(&mut response, refresh);
                    if should_apply {
                        force_config_refresh_required(&mut response, "traffic_refresh_required");
                    }
                }
                Err(response) => return *response,
            }
        }
        return Json(response).into_response();
    } else {
        match serde_json::from_value::<TrafficReport>(payload) {
            Ok(report) => report,
            Err(error) => {
                return (
                    StatusCode::BAD_REQUEST,
                    Json(serde_json::json!({"success": false, "message": error.to_string()})),
                )
                    .into_response();
            }
        }
    };

    let result = if let (Some(pg), Some(reported_node_id)) = (&state.pg, reported_node_id) {
        pg.apply_report_for_node(Some(reported_node_id), report)
            .await
            .map_err(|err| err.to_string())
    } else {
        state
            .traffic
            .apply_report(report)
            .map_err(|err| err.to_string())
    };

    match result {
        Ok(result) => {
            let refresh_required = result.config_refresh_required;
            let mut response = serde_json::json!({
                "success": true,
                "accepted": true,
                "data": result
            });
            if refresh_required {
                match agent_config_refresh_payload(
                    &state,
                    reported_node_id,
                    applied_config_version.as_deref(),
                )
                .await
                {
                    Ok(refresh) => {
                        let should_apply = refresh_payload_requires_apply(&refresh);
                        attach_config_refresh_fields(&mut response, refresh);
                        if should_apply {
                            force_config_refresh_required(
                                &mut response,
                                "traffic_refresh_required",
                            );
                        }
                    }
                    Err(response) => return *response,
                }
            }
            Json(response).into_response()
        }
        Err(err) => (
            StatusCode::UNPROCESSABLE_ENTITY,
            Json(serde_json::json!({"success": false, "message": err})),
        )
            .into_response(),
    }
}

pub(super) fn refresh_payload_requires_apply(refresh: &serde_json::Value) -> bool {
    refresh
        .get("config_status")
        .and_then(|status| status.get("required"))
        .and_then(|required| required.as_bool())
        .unwrap_or(false)
        || refresh
            .get("config")
            .is_some_and(|config| !config.is_null())
}

pub(super) fn should_discard_stale_traffic_snapshot(err: &DbError) -> bool {
    matches!(
        err,
        DbError::AccessLineNotFound | DbError::AccessLineNodeMismatch | DbError::UserNotFound
    )
}

pub(super) fn discarded_traffic_report_result() -> TrafficReportResult {
    // 旧积压可能引用已删除线路或旧用户；丢弃单条，避免刷新 Xray 导致 stats 反复归零。
    TrafficReportResult {
        accepted: false,
        baseline_only: false,
        delta_uplink: 0,
        delta_downlink: 0,
        billed_bytes: 0,
        config_refresh_required: false,
    }
}
