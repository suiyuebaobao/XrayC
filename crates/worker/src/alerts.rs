//! Worker 独立告警巡检循环。复用数据库跨实例送达状态与受限 HTTPS 通道。
//! 业务失败只记录固定摘要，等待下轮重试，不暴露服务地址或凭据。
use std::time::Duration;
use xrayc_db::PgStore;

pub(crate) async fn run(store: PgStore, interval: u64) {
    loop {
        match store.notify_alert_changes().await {
            Ok(0) => {}
            Ok(count) => tracing::info!(count, "生产告警状态变化已通知"),
            Err(_) => tracing::warn!("告警推播失败，请检查通道设置、网络和数据库状态"),
        }
        tokio::time::sleep(Duration::from_secs(interval)).await;
    }
}
