//! 本模块负责运行时活动配置缓存。
//! 缓存保存最近一次成功应用的控制面配置，进程重启后可恢复内存态
//! 并继续回报已应用版本，避免短暂离线导致旧配置丢失。

use sha2::{Digest, Sha256};
use std::fs;

use anyhow::Context;
use serde::{Deserialize, Serialize};
use tracing::warn;
use xrayc_xray_config::AccessConfig;

use crate::config::AgentSettings;

use super::apply::validate_runtime_config;
use super::commit_files::{read_optional, write_private};

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub(super) struct ActiveConfigCache {
    pub(super) node_id: String,
    pub(super) config_version: Option<String>,
    pub(super) config: Option<AccessConfig>,
    // 旧缓存无该字段，仍使用旧格式兼容检查。新缓存可发现启动时文件与回执不符。
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) runtime_digest: Option<String>,
}

/// 控制面版本只标识逻辑配置，不包含本地编译器和核心的版本。
/// 升级后若旧格式已不被接受，就让首次心跳重新拉取，保留旧缓存供计量使用。
pub(super) async fn startup_config_version(
    settings: &AgentSettings,
    cache: Option<&ActiveConfigCache>,
) -> Option<String> {
    let cache = cache?;
    let version = cache.config_version.as_ref()?;
    let rendered = fs::read_to_string(&settings.xray_config_path).ok()?;
    if let Some(expected) = &cache.runtime_digest {
        if *expected != hex::encode(Sha256::digest(rendered.as_bytes())) {
            warn!("cached Xray configuration differs from disk, requesting refresh");
            return None;
        }
    }
    let config: serde_json::Value = serde_json::from_str(&rendered).ok()?;
    let legacy = config["outbounds"].as_array()?.iter().any(|outbound| {
        let settings = &outbound["settings"];
        match outbound["protocol"].as_str() {
            Some("vless") => settings.get("vnext").is_some(),
            Some("socks" | "http" | "trojan" | "shadowsocks") => settings.get("servers").is_some(),
            _ => false,
        }
    });
    // 不要求旧版核心重载仍可使用的配置。扁平格式在正常重启时也不额外执行命令。
    if legacy
        && validate_runtime_config(settings, settings.runtime_core, &rendered)
            .await
            .is_err()
    {
        return None;
    }
    Some(version.clone())
}

pub(super) fn load_active_config_cache(
    settings: &AgentSettings,
) -> anyhow::Result<Option<ActiveConfigCache>> {
    let path = &settings.agent_state_path;
    let Some(contents) = read_optional(path)? else {
        return Ok(None);
    };
    let cache = serde_json::from_str::<ActiveConfigCache>(&contents)
        .with_context(|| format!("parse {:?}", path))?;
    if cache.node_id != settings.node_id {
        warn!("ignored active config cache for different node");
        return Ok(None);
    }
    if cache
        .config
        .as_ref()
        .is_some_and(|config| config.node_id != settings.node_id)
    {
        warn!("ignored active config cache with mismatched config node");
        return Ok(None);
    }
    Ok(Some(cache))
}

pub(super) fn write_active_config_cache(
    settings: &AgentSettings,
    version: Option<String>,
    config: Option<AccessConfig>,
    rendered: Option<&str>,
) -> anyhow::Result<()> {
    let cache = ActiveConfigCache {
        node_id: settings.node_id.clone(),
        config_version: version,
        config,
        runtime_digest: rendered.map(|value| hex::encode(Sha256::digest(value.as_bytes()))),
    };
    write_private(
        &settings.agent_state_path,
        &serde_json::to_vec_pretty(&cache)?,
    )
    .context("persist active configuration cache")
}

#[cfg(test)]
pub(super) fn persist_active_config_cache(
    settings: &AgentSettings,
    config_version: Option<String>,
    config: Option<AccessConfig>,
) {
    write_active_config_cache(settings, config_version, config, None).expect("write test cache");
}
