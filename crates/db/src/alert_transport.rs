//! 发送脱敏告警到受限的 HTTPS 目标。校验所有解析地址后绑定到本次客户端，拒绝代理和跳转。
//! 管理员单次测试和 Worker 共用传输策略；任何错误都不包含 URL、响应正文或 Bot 凭据。
use crate::DbError;
use reqwest::{redirect::Policy, Client, Url};
use serde_json::{json, Value};
use std::{
    net::{IpAddr, SocketAddr},
    time::Duration,
};
use tokio::{net::lookup_host, time::timeout};

fn invalid() -> DbError {
    DbError::InvalidInput(
        "通知地址必须是公网 HTTPS 地址，禁止本机、内网、保留网段、用户信息和片段".into(),
    )
}
fn undelivered() -> DbError {
    DbError::InvalidInput("通知未送达，请检查通道、凭据、目标访问权限和网络".into())
}

fn public_ip(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(a) => {
            // 排除内网、环回、链路本地、运营商共享、基准测试、保留网络和云平台服务地址。
            !a.is_private()
                && !a.is_loopback()
                && !a.is_link_local()
                && !a.is_documentation()
                && !matches!(
                    a.octets(),
                    [0 | 224..=255, ..]
                        | [100, 64..=127, ..]
                        | [192, 0, 0, _]
                        | [192, 88, 99, _]
                        | [198, 18..=19, ..]
                        | [168, 63, 129, 16]
                )
        }
        IpAddr::V6(a) => {
            // 仅允许公网单播，禁止 IPv4 映射、地址转换、隧道、文档及保留前缀。
            let [first, second, ..] = a.segments();
            (0x2000..=0x3fff).contains(&first)
                && !matches!(
                    (first, second),
                    (0x2001, 0..=0x01ff | 0x0db8) | (0x2002, _) | (0x3fff, 0..=0x0fff)
                )
        }
    }
}

pub(crate) fn public_url(raw: &str) -> Result<Url, DbError> {
    if raw.trim() != raw || raw.len() > 2048 || raw.chars().any(|c| c.is_control() || c == '\\') {
        return Err(invalid());
    }
    let url = Url::parse(raw).map_err(|_| invalid())?;
    if url.scheme() != "https"
        || !url.username().is_empty()
        || url.password().is_some()
        || url.fragment().is_some()
        || url.port() == Some(0)
    {
        return Err(invalid());
    }
    let host = url.host_str().ok_or_else(invalid)?;
    if let Ok(ip) = host.trim_matches(['[', ']']).parse::<IpAddr>() {
        if !public_ip(ip) {
            return Err(invalid());
        }
    } else if !host.contains('.')
        || host.split('.').any(|label| label.is_empty())
        || [".localhost", ".internal", ".local", ".lan", ".home.arpa"]
            .iter()
            .any(|suffix| host.ends_with(suffix))
    {
        return Err(invalid());
    }
    Ok(url)
}

fn checked_addresses(
    rows: impl IntoIterator<Item = SocketAddr>,
) -> Result<Vec<SocketAddr>, DbError> {
    let mut checked = Vec::new();
    for addr in rows {
        if !public_ip(addr.ip()) {
            return Err(invalid());
        }
        checked.push(addr);
    }
    if checked.is_empty() {
        return Err(undelivered());
    }
    Ok(checked)
}

// 拒绝同名目标混入任意内网地址，不让 HTTP 库在验证后重新解析一次 DNS。
async fn destination(url: &Url) -> Result<Client, DbError> {
    let host = url.host_str().ok_or_else(invalid)?;
    let mut builder = Client::builder()
        .no_proxy()
        .redirect(Policy::none())
        .https_only(true)
        .connect_timeout(Duration::from_secs(4))
        .timeout(Duration::from_secs(8));
    if host.trim_matches(['[', ']']).parse::<IpAddr>().is_err() {
        let records = timeout(
            Duration::from_secs(3),
            lookup_host((host, url.port_or_known_default().ok_or_else(invalid)?)),
        )
        .await
        .map_err(|_| undelivered())?
        .map_err(|_| undelivered())?;
        let addresses = checked_addresses(records)?;
        builder = builder.resolve_to_addrs(host, &addresses);
    }
    builder.build().map_err(|_| undelivered())
}

pub(crate) enum Target {
    Telegram { token: String, chat_id: String },
    Webhook { url: String },
}

impl Target {
    pub(crate) fn channel(&self) -> &'static str {
        match self {
            Self::Telegram { .. } => "telegram",
            Self::Webhook { .. } => "webhook",
        }
    }
    fn request(&self, text: &str) -> Result<(Url, Value), DbError> {
        match self {
            Self::Telegram { token, chat_id } => {
                if !valid_token(token) || !valid_chat(chat_id) {
                    return Err(undelivered());
                }
                let url = public_url(&format!("https://api.telegram.org/bot{token}/sendMessage"))?;
                Ok((
                    url,
                    json!({"chat_id":chat_id,"text":text,"disable_web_page_preview":true}),
                ))
            }
            Self::Webhook { url } => Ok((public_url(url)?, json!({"text":text}))),
        }
    }

    pub(crate) async fn send(&self, text: &str) -> Result<(), DbError> {
        let (url, data) = self.request(text)?;
        let mut response = destination(&url)
            .await?
            .post(url)
            .json(&data)
            .send()
            .await
            .map_err(|_| undelivered())?;
        if !response.status().is_success() {
            return Err(undelivered());
        }
        if matches!(self, Self::Telegram { .. }) {
            let mut raw = Vec::new();
            while let Some(block) = response.chunk().await.map_err(|_| undelivered())? {
                if raw.len() + block.len() > 65536 {
                    return Err(undelivered());
                }
                raw.extend_from_slice(&block);
            }
            let json: Value = serde_json::from_slice(&raw).map_err(|_| undelivered())?;
            if json["ok"] != true {
                return Err(undelivered());
            }
        }
        Ok(())
    }
}

pub(crate) fn valid_token(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 256
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b":_-".contains(&b))
}
pub(crate) fn valid_chat(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 128
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"@_-".contains(&b))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::{Ipv4Addr, Ipv6Addr};

    #[test]
    fn reject_private_numeric_and_ambiguous_destinations() {
        for raw in [
            "http://hooks.example.test",
            "https://localhost",
            "https://loop.localhost",
            "https://[::1]/",
            "https://[::ffff:7f00:1]",
            "https://[fe80::1]/",
            "https://user:pass@hooks.example.test",
            "https://hooks.example.test/#fragment",
            "https://127.1",
            "https://0x7f000001",
            "https://2130706433",
            "https://metadata.google.internal",
        ] {
            assert!(public_url(raw).is_err());
        }
        for ip in [
            Ipv4Addr::LOCALHOST,
            Ipv4Addr::new(169, 254, 169, 254),
            Ipv4Addr::new(10, 0, 0, 1),
            Ipv4Addr::new(100, 100, 100, 200),
            Ipv4Addr::new(168, 63, 129, 16),
        ] {
            assert!(!public_ip(ip.into()));
        }
        let global = SocketAddr::from((Ipv6Addr::new(0x2600, 0, 0, 0, 0, 0, 0, 1), 443));
        assert!(checked_addresses([global]).is_ok());
        assert!(checked_addresses([global, SocketAddr::from((Ipv4Addr::LOCALHOST, 443))]).is_err());
        assert!(checked_addresses([]).is_err());
        assert!(public_url("https://hooks.example.test/path").is_ok());
    }

    #[test]
    fn telegram_target_cannot_override_endpoint() {
        let invalid = Target::Telegram {
            token: "../other".into(),
            chat_id: "-1".into(),
        };
        assert!(invalid.request("测试").is_err());
        let valid = Target::Telegram {
            token: "1:example".into(),
            chat_id: "-1".into(),
        };
        let (url, payload) = valid.request("测试").unwrap();
        assert_eq!(url.host_str(), Some("api.telegram.org"));
        assert_eq!(payload["chat_id"], "-1");
        assert_eq!(payload["text"], "测试");
    }
}
