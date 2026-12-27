// 管理端节点读模型，区分心跳、配置回执、证书和运行指标。
import type { HealthStatus } from './operations';
import type { NodeDomain } from './nodeDomains';

export type AccessNodeSummary = {
  id: string;
  name: string;
  publicHost: string;
  publicPort: number;
  sshHost: string;
  remark: string;
  ipDirectAddress: string;
  certDomain: string;
  acmeEmail: string;
  cfEnabled: boolean;
  cfDomain: string;
  // 多域名清单：后端读模型按 kind 聚合的直连/CF 域名列表（含证书状态、主域名标记）。
  domains: NodeDomain[];
  status: string;
  agentVersion: string;
  configDirty: boolean;
  configSynced: boolean;
  lastHeartbeatAt: string;
  lastTrafficReportAt: string;
  lastTrafficSuccessAt: string;
  heartbeatAgeSeconds: number | null;
  configDirtyAt: string;
  configDirtyReason: string;
  configApplyError?: string;
  healthStatus: HealthStatus;
  healthReason: string;
  tlsCertificates: AccessNodeTlsCertificate[];
  tlsCertLastReportAt: string;
  tlsRenewRequestId: string;
  tlsRenewRequestedAt: string;
  tlsRenewCompletedAt: string;
  tlsRenewStatus: string;
  tlsRenewMessage: string;
  // 内核能力与重启状态：connmark 不可用或内核待升级时前端提示需重启；reboot* 跟踪重启请求生命周期。
  kernelConnmarkAvailable: boolean;
  kernelUpgradePending: boolean;
  rebootStatus: string;
  rebootMessage: string;
  rebootRequestedAt: string;
  rebootCompletedAt: string;
  // 监控中心·节点资源：每节点最新一条运行态指标，后端无数据时为 null（未上报/待 agent 升级）。
  runtimeMetrics: NodeRuntimeMetrics | null;
};

// 监控中心·节点业务流量汇总：某区间内该节点上/下/总字节，面板每行「今日」量与详情汇总复用。
export type NodeTrafficSummary = {
  partialArchivedHours?: number;
  accessNodeId: string;
  accessNodeName: string;
  uplinkBytes: number;
  downlinkBytes: number;
  totalBytes: number;
};

// 监控中心·节点流量趋势单个时间桶点（桶起始毫秒 + 该桶上/下/总字节）。
export type NodeTrafficTrendPoint = {
  bucketStartMs: number;
  uplinkBytes: number;
  downlinkBytes: number;
  totalBytes: number;
};

// 监控中心·节点流量趋势响应：按桶排列的趋势点 + 整区间汇总数字。
export type NodeTrafficTrend = {
  partialArchivedHours?: number;
  points: NodeTrafficTrendPoint[];
  summary: {
    uplinkBytes: number;
    downlinkBytes: number;
    totalBytes: number;
  };
};

// 监控中心·节点运行态指标（CPU 千分比 + 内存/磁盘字节用量），挂在控制面读模型上。
export type NodeRuntimeMetrics = {
  // CPU 占用千分比（0..100000），展示 /1000 得百分比。
  cpuPctMilli: number;
  memUsedBytes: number;
  memTotalBytes: number;
  diskUsedBytes: number;
  diskTotalBytes: number;
  collectedAt: string;
};

export type AccessNodeTlsCertificate = {
  domain: string;
  status: string;
  notBefore: string;
  notAfter: string;
  daysRemaining: number | null;
  errorSummary: string;
};

export type AccessNodeTlsRenewResult = {
  requestId: string;
  status: string;
  domains: string[];
};

// 节点重启请求结果：后端记一个重启请求，经心跳下发给 agent 带安全自检后重启宿主。
export type AccessNodeRebootResult = {
  requestId: string;
  status: string;
};
