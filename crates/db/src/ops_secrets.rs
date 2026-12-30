//! 运维推播和新增出口的凭据封装。读取部署密钥，用随机数和用途标记隔离不同字段。
//! 仅管理端或核心构建读取明文；不修改先前的明文存量，不把密文当成连接参数传出。
use crate::DbError;
use base64::{engine::general_purpose as b64, Engine};
use chacha20poly1305::{
    aead::{rand_core::OsRng, Aead, AeadCore, Payload},
    KeyInit, XChaCha20Poly1305, XNonce,
};
use serde_json::Value;
use std::{env, fs};

const PREFIX: &str = "xrc.ops.v1:";

fn unavailable() -> DbError {
    DbError::InvalidInput("运维凭据无法解密或未配置有效的运维密钥".into())
}
fn decode(k: &str) -> Option<[u8; 32]> {
    let k = k.trim().trim_end_matches('=');
    b64::URL_SAFE_NO_PAD
        .decode(k)
        .or_else(|_| b64::STANDARD_NO_PAD.decode(k))
        .ok()?
        .try_into()
        .ok()
}

fn keys() -> Result<Vec<[u8; 32]>, DbError> {
    if let Ok(path) = env::var("XRAYC_OPS_ENCRYPTION_KEY_FILE") {
        if !path.trim().is_empty() {
            let key = fs::read_to_string(path).map_err(|_| unavailable())?;
            return Ok(vec![decode(&key).ok_or_else(unavailable)?]);
        }
    }
    if let Ok(value) = env::var("XRAYC_OPS_ENCRYPTION_KEY") {
        if !value.trim().is_empty() {
            return Ok(vec![decode(&value).ok_or_else(unavailable)?]);
        }
    }
    // 兼容已有的多密钥部署。只接受能解码成 32 字节的密钥，首项写入，其余仅用于读取。
    let config = env::var("XRAYC_FIELD_ENCRYPTION_KEYS").map_err(|_| unavailable())?;
    let rows: Vec<_> = config
        .split(',')
        .filter_map(|s| decode(s.split_once(':')?.1))
        .collect();
    if rows.is_empty() {
        return Err(unavailable());
    }
    Ok(rows)
}

fn seal_plain(value: &str, purpose: &str, key: &[u8; 32]) -> Result<String, DbError> {
    let cipher = XChaCha20Poly1305::new(key.into());
    let nonce = XChaCha20Poly1305::generate_nonce(&mut OsRng);
    let encrypted = cipher
        .encrypt(
            &nonce,
            Payload {
                msg: value.as_bytes(),
                aad: purpose.as_bytes(),
            },
        )
        .map_err(|_| unavailable())?;
    let mut bytes = nonce.to_vec();
    bytes.extend(encrypted);
    Ok(format!("{PREFIX}{}", b64::URL_SAFE_NO_PAD.encode(bytes)))
}

fn open_with(value: &str, purpose: &str, keys: &[[u8; 32]]) -> Result<String, DbError> {
    let bytes = b64::URL_SAFE_NO_PAD
        .decode(value.strip_prefix(PREFIX).ok_or_else(unavailable)?)
        .map_err(|_| unavailable())?;
    if bytes.len() < 24 + 16 {
        return Err(unavailable());
    }
    let (nonce, data) = bytes.split_at(24);
    let nonce = XNonce::from_slice(nonce);
    for key in keys {
        let cipher = XChaCha20Poly1305::new(key.into());
        if let Ok(plain) = cipher.decrypt(
            nonce,
            Payload {
                msg: data,
                aad: purpose.as_bytes(),
            },
        ) {
            return String::from_utf8(plain).map_err(|_| unavailable());
        }
    }
    Err(unavailable())
}

pub(crate) fn seal(value: &str, purpose: &str) -> Result<String, DbError> {
    if value.is_empty() {
        return Ok(String::new());
    }
    seal_plain(value, purpose, &keys()?[0])
}
pub(crate) fn open(value: &str, purpose: &str) -> Result<String, DbError> {
    if value.is_empty() {
        return Ok(String::new());
    }
    open_with(value, purpose, &keys()?)
}

// 只封装非空凭据值，不改协议名、字段名和 SQL 中的有无判断。保留未识别的传输扩展。
fn secret_name(name: &str) -> bool {
    let key = name.to_ascii_lowercase().replace(['-', '_'], "");
    matches!(
        key.as_str(),
        "uuid"
            | "id"
            | "username"
            | "user"
            | "pass"
            | "auth"
            | "authorization"
            | "key"
            | "psk"
            | "secret"
            | "credential"
            | "credentials"
            | "apikey"
    ) || key.ends_with("password")
        || key.ends_with("token")
        || key.ends_with("privatekey")
}

fn convert(
    v: &mut Value,
    field: &str,
    writing: bool,
    cache: &mut Option<Vec<[u8; 32]>>,
) -> Result<(), DbError> {
    match v {
        Value::Object(o) => {
            for (name, child) in o {
                convert(child, name, writing, cache)?;
            }
        }
        Value::Array(a) => {
            for child in a {
                convert(child, field, writing, cache)?;
            }
        }
        Value::String(value)
            if !value.is_empty()
                && secret_name(field)
                && (writing || value.starts_with(PREFIX)) =>
        {
            if cache.is_none() {
                *cache = Some(keys()?);
            }
            let keys = cache.as_ref().ok_or_else(unavailable)?;
            let purpose = format!("exit/{field}");
            *value = if writing {
                seal_plain(value, &purpose, &keys[0])?
            } else {
                open_with(value, &purpose, keys)?
            };
        }
        _ => {}
    }
    Ok(())
}

pub(crate) fn seal_exit(mut value: Value) -> Result<Value, DbError> {
    convert(&mut value, "", true, &mut None)?;
    Ok(value)
}

pub(crate) fn open_exit(mut value: Value) -> Result<Value, DbError> {
    convert(&mut value, "", false, &mut None)?;
    Ok(value)
}

pub(crate) fn sealed_exit(value: &Value) -> bool {
    match value {
        Value::Object(o) => o.values().any(sealed_exit),
        Value::Array(a) => a.iter().any(sealed_exit),
        Value::String(s) => s.starts_with(PREFIX),
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn secrets_are_randomized_and_scoped() {
        let key = [9; 32];
        let first = seal_plain("value", "alert", &key).unwrap();
        assert_ne!(first, seal_plain("value", "alert", &key).unwrap());
        assert_eq!(
            open_with(&first, "alert", &[[4; 32], key]).unwrap(),
            "value"
        );
        assert!(open_with(&first, "exit", &[key]).is_err());
        assert!(open_with(&first, "alert", &[[8; 32]]).is_err());
    }
}
