// 将接入节点读模型统一为前端字段。配置错误独立于心跳状态，只使用 API 返回的安全提示。
import type {
  AccessNodeSummary,
  AccessNodeTlsCertificate,
  NodeRuntimeMetrics,
  NodeTrafficSummary,
  NodeTrafficTrend,
  NodeTrafficTrendPoint,
} from '../types';
import { arrayValue, booleanValue, isRecord, numberValue, optionalNumberValue, recordValue, stringValue } from '../primitives';
import { normalizeHealthStatus } from './operations';
import { normalizeNodeDomain } from './nodeDomains';

export function normalizeAccessNode(value: unknown): AccessNodeSummary {
  const data = recordValue(value);

  return {
    id: stringValue(data.id),
    name: stringValue(data.name),
    publicHost: stringValue(data.publicHost ?? data.public_host),
    publicPort: numberValue(data.publicPort ?? data.public_port) || 443,
    sshHost: stringValue(data.sshHost ?? data.ssh_host),
    remark: stringValue(data.remark),
    ipDirectAddress: stringValue(data.ipDirectAddress ?? data.ip_direct_address),
    certDomain: stringValue(data.certDomain ?? data.cert_domain),
    acmeEmail: stringValue(data.acmeEmail ?? data.acme_email),
    cfEnabled: booleanValue(data.cfEnabled ?? data.cf_enabled),
    cfDomain: stringValue(data.cfDomain ?? data.cf_domain),
    domains: arrayValue(data.domains ?? data.node_domains).map(normalizeNodeDomain),
    status: stringValue(data.status),
    agentVersion: stringValue(data.agentVersion ?? data.agent_version),
    configDirty: data.configDirty === true || data.config_dirty === true,
    configSynced: data.configSynced === true || data.config_synced === true,
    lastHeartbeatAt: stringValue(data.lastHeartbeatAt ?? data.last_heartbeat_at),
    lastTrafficReportAt: stringValue(data.lastTrafficReportAt ?? data.last_traffic_report_at),
    lastTrafficSuccessAt: stringValue(data.lastTrafficSuccessAt ?? data.last_traffic_success_at),
    heartbeatAgeSeconds: optionalNumberValue(data.heartbeatAgeSeconds ?? data.heartbeat_age_seconds),
    configDirtyAt: stringValue(data.configDirtyAt ?? data.config_dirty_at),
    configDirtyReason: stringValue(data.configDirtyReason ?? data.config_dirty_reason),
    configApplyError: stringValue(data.configApplyError ?? data.config_apply_error),
    healthStatus: normalizeHealthStatus(data.healthStatus ?? data.health_status),
    healthReason: stringValue(data.healthReason ?? data.health_reason),
    tlsCertificates: arrayValue(data.tlsCertificates ?? data.tls_certificates).map(normalizeAccessNodeTlsCertificate),
    tlsCertLastReportAt: stringValue(data.tlsCertLastReportAt ?? data.tls_cert_last_report_at),
    tlsRenewRequestId: stringValue(data.tlsRenewRequestId ?? data.tls_renew_request_id),
    tlsRenewRequestedAt: stringValue(data.tlsRenewRequestedAt ?? data.tls_renew_requested_at),
    tlsRenewCompletedAt: stringValue(data.tlsRenewCompletedAt ?? data.tls_renew_completed_at),
    tlsRenewStatus: stringValue(data.tlsRenewStatus ?? data.tls_renew_status),
    tlsRenewMessage: stringValue(data.tlsRenewMessage ?? data.tls_renew_message),
    // connmark 缺省可用：仅显式 false 才判不可用（缺省按 true，避免老读模型误报需重启）。
    kernelConnmarkAvailable: data.kernelConnmarkAvailable !== false && data.kernel_connmark_available !== false,
    // 内核待升级缺省 false：只有显式置真才提示需重启。
    kernelUpgradePending: booleanValue(data.kernelUpgradePending ?? data.kernel_upgrade_pending),
    rebootStatus: stringValue(data.rebootStatus ?? data.reboot_status),
    rebootMessage: stringValue(data.rebootMessage ?? data.reboot_message),
    rebootRequestedAt: stringValue(data.rebootRequestedAt ?? data.reboot_requested_at),
    rebootCompletedAt: stringValue(data.rebootCompletedAt ?? data.reboot_completed_at),
    // 节点资源指标：后端无数据时挂 null，前端原样保留以区分「未上报」与「0」。
    runtimeMetrics: normalizeNodeRuntimeMetrics(data.runtimeMetrics ?? data.runtime_metrics),
  };
}

// 把控制面节点上挂的 runtime_metrics 转成前端结构；后端无数据（null/非对象）时返回 null。
function normalizeNodeRuntimeMetrics(value: unknown): NodeRuntimeMetrics | null {
  if (value === null || value === undefined || !isRecord(value)) {
    return null;
  }
  return {
    cpuPctMilli: numberValue(value.cpuPctMilli ?? value.cpu_pct_milli),
    memUsedBytes: numberValue(value.memUsedBytes ?? value.mem_used_bytes),
    memTotalBytes: numberValue(value.memTotalBytes ?? value.mem_total_bytes),
    diskUsedBytes: numberValue(value.diskUsedBytes ?? value.disk_used_bytes),
    diskTotalBytes: numberValue(value.diskTotalBytes ?? value.disk_total_bytes),
    collectedAt: stringValue(value.collectedAt ?? value.collected_at),
  };
}

// 监控中心·节点流量汇总归一（snake→camel）：一行 = 一个节点某区间上/下/总字节。
export function normalizeNodeTrafficSummary(value: unknown): NodeTrafficSummary {
  const data = recordValue(value);
  return {
    partialArchivedHours: numberValue(data.partialArchivedHours ?? data.partial_archived_hours),
    accessNodeId: stringValue(data.accessNodeId ?? data.access_node_id),
    accessNodeName: stringValue(data.accessNodeName ?? data.access_node_name),
    uplinkBytes: numberValue(data.uplinkBytes ?? data.uplink_bytes),
    downlinkBytes: numberValue(data.downlinkBytes ?? data.downlink_bytes),
    totalBytes: numberValue(data.totalBytes ?? data.total_bytes),
  };
}

// 监控中心·节点流量趋势单桶点归一（snake→camel）。
function normalizeNodeTrafficTrendPoint(value: unknown): NodeTrafficTrendPoint {
  const data = recordValue(value);
  return {
    bucketStartMs: numberValue(data.bucketStartMs ?? data.bucket_start_ms),
    uplinkBytes: numberValue(data.uplinkBytes ?? data.uplink_bytes),
    downlinkBytes: numberValue(data.downlinkBytes ?? data.downlink_bytes),
    totalBytes: numberValue(data.totalBytes ?? data.total_bytes),
  };
}

// 监控中心·节点流量趋势响应归一：趋势点数组 + 区间汇总（缺 summary 时按 0 兜底，不崩）。
export function normalizeNodeTrafficTrend(value: unknown): NodeTrafficTrend {
  const data = recordValue(value);
  const summary = recordValue(data.summary);
  return {
    partialArchivedHours: numberValue(data.partialArchivedHours ?? data.partial_archived_hours),
    points: arrayValue(data.points ?? data.items).map(normalizeNodeTrafficTrendPoint),
    summary: {
      uplinkBytes: numberValue(summary.uplinkBytes ?? summary.uplink_bytes),
      downlinkBytes: numberValue(summary.downlinkBytes ?? summary.downlink_bytes),
      totalBytes: numberValue(summary.totalBytes ?? summary.total_bytes),
    },
  };
}

function normalizeAccessNodeTlsCertificate(value: unknown): AccessNodeTlsCertificate {
  const data = recordValue(value);
  return {
    domain: stringValue(data.domain),
    status: stringValue(data.status) || 'unknown',
    notBefore: stringValue(data.notBefore ?? data.not_before),
    notAfter: stringValue(data.notAfter ?? data.not_after ?? data.expiresAt ?? data.expires_at),
    daysRemaining: optionalNumberValue(data.daysRemaining ?? data.days_remaining ?? data.remainingDays ?? data.remaining_days),
    errorSummary: stringValue(data.errorSummary ?? data.error_summary),
  };
}
