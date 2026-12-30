//! 监控设置的只写通知凭据与测试通知。编辑时合并当前值，避免空框擦除密钥。
//! 原始设置只供数据库内部读取；对外返回独立的字段白名单，兼容原有探测和保留策略。
use crate::{
    alert_transport::{public_url, valid_chat, valid_token, Target},
    default_access_operations_setting, merge_json, normalize_access_operations_setting,
    ops_secrets, DbError, PgStore,
};
use serde::Deserialize;
use serde_json::{json, Value};
use sqlx::PgConnection;

const TOKEN: &str = "telegram_bot_token";
const WEBHOOK: &str = "webhook_url";
const SETTING: &str = "access_operations";
const NOTIFICATION: &str = "alert_notification";
const UPDATE_LOCK: i64 = 202_612_300_020;

#[derive(Deserialize, Default)]
#[serde(default, deny_unknown_fields)]
struct NotificationPatch {
    enabled: Option<bool>,
    channel: Option<String>,
    telegram_chat_id: Option<String>,
    telegram_bot_token: Option<String>,
    webhook_url: Option<String>,
    clear_telegram_bot_token: bool,
    clear_webhook_url: bool,
    // 管理界面整表回写时允许带配置标志，但永远不以其决定密钥是否存在。
    #[serde(rename = "telegram_bot_token_configured")]
    _token_set: Option<bool>,
    #[serde(rename = "webhook_url_configured")]
    _url_set: Option<bool>,
}

fn invalid(reason: &str) -> DbError {
    DbError::InvalidInput(reason.into())
}
fn field<'a>(cfg: &'a Value, name: &str) -> &'a str {
    cfg.get(name).and_then(Value::as_str).unwrap_or_default()
}

fn public(mut config: Value) -> Value {
    let row = &config[NOTIFICATION];
    let sanitized = json!({
        "enabled":row["enabled"]==true,
        "channel":if row["channel"]=="webhook"{"webhook"}else{"telegram"},
        "telegram_chat_id":field(row,"telegram_chat_id"),
        "telegram_bot_token_configured":!field(row,TOKEN).is_empty(),
        "webhook_url_configured":!field(row,WEBHOOK).is_empty()
    });
    config[NOTIFICATION] = sanitized;
    config
}

fn changed_secret(
    old: &str,
    new: Option<String>,
    clear: bool,
    name: &str,
) -> Result<String, DbError> {
    let raw = new.as_deref().unwrap_or_default().trim();
    if clear {
        return Ok(String::new());
    }
    if raw.is_empty() || raw == "***" {
        return Ok(old.to_owned());
    }
    if name == WEBHOOK {
        public_url(raw)?;
    } else if !valid_token(raw) {
        return Err(invalid("请填写有效的 Telegram Bot Token"));
    }
    ops_secrets::seal(raw, name)
}

fn apply(current: &Value, patch: Value) -> Result<Value, DbError> {
    let patch: NotificationPatch =
        serde_json::from_value(patch).map_err(|_| invalid("告警通知设置格式无效"))?;
    let channel = patch
        .channel
        .as_deref()
        .unwrap_or_else(|| field(current, "channel"));
    if !matches!(channel, "telegram" | "webhook") {
        return Err(invalid("仅支持 Telegram 或 HTTPS Webhook 通知"));
    }
    let chat = patch
        .telegram_chat_id
        .as_deref()
        .unwrap_or_else(|| field(current, "telegram_chat_id"))
        .trim();
    if !chat.is_empty() && !valid_chat(chat) {
        return Err(invalid("Telegram Chat ID 格式无效"));
    }
    let token = changed_secret(
        field(current, TOKEN),
        patch.telegram_bot_token,
        patch.clear_telegram_bot_token,
        TOKEN,
    )?;
    let url = changed_secret(
        field(current, WEBHOOK),
        patch.webhook_url,
        patch.clear_webhook_url,
        WEBHOOK,
    )?;
    let data = json!({"enabled":patch.enabled.unwrap_or(current["enabled"]==true),"channel":channel,
        "telegram_chat_id":chat,"telegram_bot_token":token,"webhook_url":url});
    if data["enabled"] == true {
        target(&data)?;
    }
    Ok(data)
}

pub(super) fn target(cfg: &Value) -> Result<Target, DbError> {
    match field(cfg, "channel") {
        "telegram" => {
            let token = ops_secrets::open(field(cfg, TOKEN), TOKEN)?;
            let chat_id = field(cfg, "telegram_chat_id").to_string();
            if !valid_chat(&chat_id) || !valid_token(&token) {
                return Err(invalid("请同时配置 Telegram Bot Token 和 Chat ID"));
            }
            Ok(Target::Telegram { token, chat_id })
        }
        "webhook" => {
            let url = ops_secrets::open(field(cfg, WEBHOOK), WEBHOOK)?;
            public_url(&url)?;
            Ok(Target::Webhook { url })
        }
        _ => Err(invalid("通知通道无效")),
    }
}

pub(super) async fn read(conn: &mut PgConnection) -> Result<Value, DbError> {
    let cfg = sqlx::query_scalar::<_, Value>(
        "SELECT setting_value FROM site_settings WHERE setting_key=$1",
    )
    .bind(SETTING)
    .fetch_optional(&mut *conn)
    .await?
    .unwrap_or_else(default_access_operations_setting);
    Ok(normalize_access_operations_setting(cfg))
}

impl PgStore {
    pub async fn access_operations_settings_json(&self) -> Result<Value, DbError> {
        let current = self
            .site_setting_json(SETTING, default_access_operations_setting())
            .await?;
        Ok(public(normalize_access_operations_setting(current)))
    }

    pub async fn update_access_operations_settings_json(
        &self,
        mut value: Value,
    ) -> Result<Value, DbError> {
        let patch = value
            .as_object_mut()
            .ok_or_else(|| invalid("监控设置必须为对象"))?;
        if patch.contains_key(TOKEN) || patch.contains_key(WEBHOOK) {
            return Err(invalid("请在告警通知设置中提交凭据"));
        }
        let change = patch.remove(NOTIFICATION);
        let mut tx = self.pool.begin().await?;
        // 即使首次尚无站点设置行，两个管理员的并发保存也应按提交顺序合并。
        sqlx::query("SELECT pg_advisory_xact_lock($1)")
            .bind(UPDATE_LOCK)
            .execute(&mut *tx)
            .await?;
        let current = read(&mut tx).await?;
        if let Some(patch) = change {
            value[NOTIFICATION] = apply(&current[NOTIFICATION], patch)?;
        }
        let next = normalize_access_operations_setting(merge_json(current, value));
        sqlx::query("INSERT INTO site_settings(setting_key,setting_value,updated_at) VALUES ($1,$2,now())
            ON CONFLICT (setting_key) DO UPDATE SET setting_value=EXCLUDED.setting_value,updated_at=now()")
            .bind(SETTING).bind(&next).execute(&mut *tx).await?;
        tx.commit().await?;
        Ok(public(next))
    }

    pub async fn test_alert_notification(&self, value: Value) -> Result<&'static str, DbError> {
        let current = self
            .site_setting_json(SETTING, default_access_operations_setting())
            .await?;
        let config = normalize_access_operations_setting(current);
        let patch = value.get(NOTIFICATION).cloned().unwrap_or(value);
        let next = apply(&config[NOTIFICATION], patch)?;
        let destination = target(&next)?;
        destination
            .send("XrayC 监控中心测试通知：通知通道连接正常。")
            .await?;
        Ok(destination.channel())
    }
}
