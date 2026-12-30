//! 独立的自检时钟。通过单调时间控制限速探测和证书查询，不延迟流量采集或控制面任务。
//! 只缓存可上报的证书摘要，签发凭据只由证书模块处理。
use super::{collect_tls_certificates, limiter, AccessConfig, AgentSettings, Duration, Instant};
use crate::client::{NodeDomain, TlsCertificateReport};

pub(super) struct SelfCheck {
    period: Duration,
    checked: Option<Instant>,
    pub(super) domains: Vec<NodeDomain>,
    pub(super) certificates: Vec<TlsCertificateReport>,
    pub(super) sign_pending: bool,
}

impl SelfCheck {
    pub(super) fn new(seconds: Option<u64>) -> Self {
        Self {
            period: Duration::from_secs(seconds.unwrap_or(300).max(30)),
            checked: None,
            domains: Vec::new(),
            certificates: Vec::new(),
            sign_pending: false,
        }
    }

    pub(super) fn due(&self, now: Instant, recovered: bool) -> bool {
        recovered
            || self
                .checked
                .is_none_or(|at| now.saturating_duration_since(at) >= self.period)
    }

    pub(super) fn changed(&self, domains: &[NodeDomain], replaced: bool, renewed: bool) -> bool {
        replaced || renewed || domains != self.domains
    }

    pub(super) async fn refresh(
        &mut self,
        settings: &AgentSettings,
        active: Option<&AccessConfig>,
        connmark: bool,
    ) {
        if let Some(config) = active {
            limiter::ensure_limiter_shaping(settings, &config.rate_limits, connmark).await;
        }
        self.certificates = collect_tls_certificates(settings, active, &self.domains);
        self.checked = Some(Instant::now());
        // 网络失败时保留待校验标记，下一次响应再按当时下发的域名清单签发。
        self.sign_pending = true;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::client::NodeDomainKind;

    #[test]
    fn self_check_interval_and_immediate_events() {
        let now = Instant::now();
        let mut state = SelfCheck::new(None);
        assert!(state.due(now, false));
        state.checked = Some(now);
        for i in 1..300 {
            assert!(!state.due(now + Duration::from_secs(i), false));
        }
        assert!(state.due(now + Duration::from_secs(300), false));
        assert!(state.due(now, true));
        assert_eq!(SelfCheck::new(Some(3)).period.as_secs(), 30);
        assert_eq!(SelfCheck::new(Some(65)).period.as_secs(), 65);
        assert!(!state.changed(&[], false, false));
        assert!(state.changed(&[], true, false));
        assert!(state.changed(&[], false, true));
        let mut domains = vec![NodeDomain {
            domain: "edge.example.test".into(),
            kind: NodeDomainKind::Direct,
            cf_cert_mode: None,
            acme_email: None,
        }];
        assert!(state.changed(&domains, false, false));
        state.domains = domains.clone();
        assert!(!state.changed(&domains, false, false));
        domains[0].kind = NodeDomainKind::Cf;
        assert!(state.changed(&domains, false, false));
        assert!(state.changed(&[], false, false));
    }
}
