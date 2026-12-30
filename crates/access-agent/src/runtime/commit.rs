//! 管理接入节点一次配置应用的完整提交边界。写入正式文件前，在持久状态卷
//! 发布私有恢复记录，直到文件、限速、核心与活动缓存全部成功才删除记录。
//! 普通更新与进程重启共用恢复逻辑。恢复失败保留记录，禁止继续覆盖现场。

use std::fs::File;
use std::path::{Path, PathBuf};

use anyhow::{bail, ensure, Context, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use tracing::warn;
use xrayc_xray_config::{AccessConfig, UserRateLimit};

use super::apply::{reclaim_stale_xray_instances, run_config_command, validate_runtime_config};
use super::cache::{load_active_config_cache, write_active_config_cache, ActiveConfigCache};
use super::commit_files::{
    acquire_lock, check_layout, read_optional, remove_durable, restore_private, transaction_dir,
    write_private, Disk, FileIo, LiveFile,
};
use super::limiter::{execute_limiter_plan, limiter_commands, persist_limiter_plan, EMPTY_PLAN};
use crate::client::{AgentClient, ConfigResultRequest};
use crate::config::AgentSettings;

pub(super) const UNDO: &str = "rollback";
const INCONSISTENT: &str = "xray config inconsistent";

#[derive(Serialize, Deserialize)]
struct Snapshot {
    node_id: String,
    version: String,
    target: PathBuf,
    state: PathBuf,
    plan: PathBuf,
    runtime: Option<String>,
    cache: Option<String>,
    limiter: Option<String>,
    connmark_available: bool,
    touches_rules: bool,
}

impl Snapshot {
    fn capture(
        settings: &AgentSettings,
        version: &str,
        connmark_available: bool,
        limited: bool,
    ) -> Result<Self> {
        let target = &settings.xray_config_path;
        let state = &settings.agent_state_path;
        let plan = &settings.rate_limiter_plan_path;
        ensure!(
            target != state && target != plan && plan != state,
            "overlapping runtime files"
        );
        let runtime = read_optional(target)?;
        let cache = read_optional(state)?;
        let limiter = read_optional(plan)?;
        // 仅首装无历史，或旧计划为空且同节点缓存明确无正限速时，允许继续保持空闲。
        // 旧版计划、缺失一半的状态、遗留规则以及从限速切到不限速都必须正常重建。
        let idle = match (&cache, limiter.as_deref()) {
            // 两份状态同时丢失也可能是旧实例。只接受确实无文件或安装脚本生成的空壳。
            (None, None) => runtime.as_deref().is_none_or(|text| {
                serde_json::from_str::<serde_json::Value>(text).is_ok_and(|value| {
                    value["inbounds"].as_array().is_some_and(Vec::is_empty)
                        && value["outbounds"]
                            == serde_json::json!([{"tag":"direct","protocol":"freedom"}])
                })
            }),
            (Some(text), Some(EMPTY_PLAN)) => serde_json::from_str::<ActiveConfigCache>(text)
                .is_ok_and(|cached| {
                    cached.node_id == settings.node_id
                        && cached.config.as_ref().is_none_or(|cfg| {
                            cfg.node_id == settings.node_id
                                && !cfg.rate_limits.iter().any(|limit| limit.rate_limit_bps > 0)
                        })
                }),
            _ => false,
        };
        Ok(Self {
            node_id: settings.node_id.clone(),
            version: version.to_owned(),
            target: target.clone(),
            state: state.clone(),
            plan: plan.clone(),
            runtime,
            cache,
            limiter,
            connmark_available,
            touches_rules: settings.rate_limiter_enabled
                && !settings.rate_limiter_dry_run
                && (limited || !idle),
        })
    }

    fn publish(&self, undo: &Path) -> Result<()> {
        // 恢复只相信完整的快照。检查存储损坏，不能把损坏的“旧配置”覆盖回正式文件。
        let body = serde_json::to_string(self)?;
        let sealed = format!("{}\n{body}", hex::encode(Sha256::digest(body.as_bytes())));
        write_private(undo, sealed.as_bytes()).context("save runtime rollback record")
    }

    fn read(settings: &AgentSettings, undo: &Path) -> Result<Option<Self>> {
        let Some(sealed) = read_optional(undo)? else {
            return Ok(None);
        };
        let (expected, body) = sealed
            .split_once('\n')
            .context("incomplete rollback record")?;
        ensure!(
            expected == hex::encode(Sha256::digest(body.as_bytes())),
            "damaged rollback record"
        );
        let saved: Self = serde_json::from_str(body)?;
        ensure!(
            saved.node_id == settings.node_id
                && saved.target == settings.xray_config_path
                && saved.state == settings.agent_state_path
                && saved.plan == settings.rate_limiter_plan_path,
            "rollback record belongs to a different deployment"
        );
        Ok(Some(saved))
    }

    async fn restore_limiter(&self, settings: &AgentSettings) -> Result<()> {
        if !self.touches_rules {
            return Ok(());
        }
        ensure!(
            settings.rate_limiter_enabled && !settings.rate_limiter_dry_run,
            "limiter unavailable during rollback"
        );
        // 限速计划是可编辑的文本。绝不把备份当成 shell 执行，按已恢复的用户缓存重新生成。
        let previous = load_active_config_cache(settings)?;
        ensure!(
            self.cache.is_none() || previous.is_some(),
            "previous limiter cache identity mismatch"
        );
        let users = previous
            .as_ref()
            .and_then(|value| value.config.as_ref())
            .map(|cfg| cfg.rate_limits.as_slice())
            .unwrap_or_default();
        if previous.is_none()
            && self
                .limiter
                .as_deref()
                .is_some_and(|plan| plan.contains(" fw flowid "))
        {
            bail!("cannot restore user shaping without its previous cache");
        }
        let connmark = self.connmark_available
            && !self
                .limiter
                .as_deref()
                .is_some_and(|plan| plan.contains("act_connmark unavailable"));
        execute_limiter_plan(settings, &limiter_commands(settings, users, connmark)).await
    }

    async fn rollback(
        &self,
        settings: &AgentSettings,
        live: &mut LiveFile<'_>,
        io: &impl FileIo,
        progress: &Progress,
    ) -> Result<()> {
        // 某一处恢复失败也必须尽力恢复其余文件。回执列出失败阶段，绝不输出配置正文。
        let mut failures = Vec::new();
        let disk = live.restore(self.runtime.as_deref(), io);
        let mut ready = disk.is_ok();
        if let Err(e) = disk {
            failures.push(format!("restore runtime: {e:#}"));
        } else if let Some(previous) = &self.runtime {
            if let Err(e) = validate_runtime_config(settings, settings.runtime_core, previous).await
            {
                ready = false;
                failures.push(format!("verify previous runtime: {e:#}"));
            }
        }
        let cache = restore_private(&self.state, self.cache.as_deref());
        let cache_ok = cache.is_ok();
        if let Err(e) = cache {
            failures.push(format!("restore cache: {e:#}"));
        }
        if progress.plan {
            if let Err(e) = restore_private(&self.plan, self.limiter.as_deref()) {
                failures.push(format!("restore limiter plan: {e:#}"));
            }
        }
        if progress.rules && cache_ok {
            if let Err(e) = self.restore_limiter(settings).await {
                failures.push(format!("restore limiter rules: {e:#}"));
            }
        }
        if progress.reload && ready {
            let command = if self.runtime.is_some() {
                &settings.xray_reload_command
            } else {
                // 首装没有旧文件可重新装载。若已尝试启动新核心，须撤销本次启动。
                &settings.xray_stop_command
            };
            if let Err(e) =
                run_config_command(command, &self.target, "reload runtime after rollback").await
            {
                failures.push(format!("rollback runtime command: {e:#}"));
            }
        }
        ensure!(failures.is_empty(), "{}", failures.join("; "));
        Ok(())
    }
}

#[derive(Default)]
struct Progress {
    plan: bool,
    rules: bool,
    reload: bool,
}

/// 进程死亡或断电时不能只依靠内存中的进度。只要有未提交记录，就按可能
/// 已重载处理，在恢复磁盘与限速后把内核也带回已知版本。
pub(super) async fn recover_pending(settings: &AgentSettings, directory: &Path) -> Result<()> {
    let _guard = acquire_lock(directory, "update.lock")?;
    let undo = directory.join(UNDO);
    if let Some(saved) = Snapshot::read(settings, &undo)? {
        check_layout(settings, directory)?;
        let mut live = LiveFile::lock(&saved.target)?;
        saved
            .rollback(
                settings,
                &mut live,
                &Disk,
                &Progress {
                    plan: true,
                    rules: true,
                    reload: true,
                },
            )
            .await?;
        remove_durable(&undo)?;
        warn!("recovered interrupted runtime configuration transaction");
    }
    Ok(())
}

/// 同节点不可启动两个并发写入者。启动恢复先于缓存加载、心跳和任何自愈命令。
pub(super) async fn start_session(
    settings: &AgentSettings,
    client: &AgentClient,
) -> Result<(File, PathBuf)> {
    let directory = transaction_dir(settings)?;
    let owner = acquire_lock(&directory, "agent.lock")?;
    if let Err(error) = recover_pending(settings, &directory).await {
        let failure = format!("{INCONSISTENT}: startup recovery failed: {error:#}");
        let version = Snapshot::read(settings, &directory.join(UNDO))
            .ok()
            .flatten()
            .map(|snapshot| snapshot.version)
            .unwrap_or_default();
        let report = ConfigResultRequest {
            node_id: settings.node_id.clone(),
            config_version: version,
            success: false,
            message: Some(failure.clone()),
        };
        match client.report_config_result(&report).await {
            Ok(reply) if reply.accepted => {}
            Ok(_) => warn!("startup recovery failure report rejected"),
            Err(e) => warn!(%e,"cannot report startup recovery failure"),
        }
        bail!("{failure}");
    }
    Ok((owner, directory))
}

/// 本地落盘、限速和重载全都成功后才发布缓存。网络回执在事务之外发送。
pub(super) async fn install_runtime_config(
    settings: &AgentSettings,
    rendered: &str,
    config: Option<&AccessConfig>,
    version: &str,
    users: &[UserRateLimit],
    connmark_available: bool,
    io: &impl FileIo,
) -> Result<()> {
    let directory = transaction_dir(settings)?;
    let _guard = acquire_lock(&directory, "update.lock")?;
    let undo = directory.join(UNDO);
    ensure!(
        !undo.try_exists()?,
        "{INCONSISTENT}: pending rollback requires recovery"
    );
    validate_runtime_config(settings, settings.runtime_core, rendered).await?;
    ensure!(
        !settings.xray_reload_command.trim().is_empty(),
        "empty runtime reload command"
    );
    let limited = users.iter().any(|user| user.rate_limit_bps > 0);
    if limited {
        ensure!(
            settings.rate_limiter_enabled,
            "rate limiter is disabled while positive user rate limits are present"
        );
        ensure!(
            !settings.rate_limiter_dry_run,
            "rate limiter dry-run cannot enforce positive user rate limits"
        );
    }

    check_layout(settings, &directory).context("xray config commit failed")?;
    let mut live =
        LiveFile::lock(&settings.xray_config_path).context("xray config commit failed")?;
    let saved = Snapshot::capture(settings, version, connmark_available, limited)
        .context("xray config commit failed")?;
    // 写前恢复记录未完成持久化时，绝不写正式文件或应用规则。
    saved.publish(&undo).context("xray config commit failed")?;
    let mut progress = Progress::default();
    let result: Result<()> = async {
        live.overwrite(rendered, io)
            .context("xray config commit failed")?;
        let commands = if settings.rate_limiter_enabled
            && !settings.rate_limiter_dry_run
            && !saved.touches_rules
        {
            Vec::new()
        } else {
            limiter_commands(settings, users, connmark_available)
        };
        progress.plan = true;
        persist_limiter_plan(settings, &commands).context("persist runtime limiter plan")?;
        progress.rules = true;
        // §7.7.1 的能力降级已在生成计划时跳过不支持的下行规则。
        // 已选中的命令若只执行一部分，不能把新配置上报成功，必须重建上一版规则。
        execute_limiter_plan(settings, &commands)
            .await
            .context("apply runtime limiter rules")?;
        progress.reload = true;
        run_config_command(
            &settings.xray_reload_command,
            &settings.xray_config_path,
            "reload runtime after config update",
        )
        .await?;
        reclaim_stale_xray_instances(settings).await?;
        // 重载命令可能由运维自定义。再次确认正式路径仍指向验证过的同一文件及内容。
        live.verify_contents(rendered, io)
            .context("xray config commit failed")?;
        write_active_config_cache(
            settings,
            Some(version.to_owned()),
            config.cloned(),
            Some(rendered),
        )?;
        remove_durable(&undo).context("finalize runtime commit")
    }
    .await;
    if let Err(error) = result {
        // 若删除记录后目录同步失败，先补回持久记录，再开始回退。
        let reseal = match undo.try_exists() {
            Ok(true) => Ok(()),
            _ => saved.publish(&undo),
        };
        let restored = saved.rollback(settings, &mut live, io, &progress).await;
        if let Err(rollback) = restored {
            bail!("{INCONSISTENT}: rollback failed: {rollback:#}; original failure: {error:#}");
        }
        if let Err(cleanup) = reseal.and_then(|_| remove_durable(&undo)) {
            bail!("{INCONSISTENT}: rollback record finalization failed: {cleanup:#}; original failure: {error:#}");
        }
        return Err(error);
    }
    Ok(())
}
