// 本文件定义中转节点、入口管理、出口管理和部署相关的前端 API 类型。
// 这些类型是后台中转控制面、健康检查和套餐分组授权共同使用的结构。
// 文件只描述数据形状，不包含请求、格式化或 UI 逻辑。
// 管理员后台可读取线路明文配置，用户订阅和公开接口仍不能暴露出口。

import type { RuntimeMetricStatus } from './operations';
import type { NodeDomainInput, SelectedNodeDomain } from './nodeDomains';

import type { AccessNodeSummary } from './accessNode';
export type * from './accessNode';

export type AccessLine = {
  id: number;
  uuid: string;
  name: string;
  region: string;
  accessNode: string;
  accessNodeId: string;
  exitEndpointId: string;
  exitEndpointName: string;
  lineGroupId: string;
  lineGroupName: string;
  listenHost: string;
  listenPort: number;
  inboundProtocol: string;
  networkMode: string;
  xhttpMode: string;
  udpEnabled: boolean;
  status: 'enabled' | 'disabled' | 'degraded';
  exitPoolName: string;
  exitPoolId: string;
  onlineUsers: number | null;
  runtimeOnlineUsers: number | null;
  runtimeActiveConnections: number | null;
  uniqueClientIpCount: number | null;
  runtimeUniqueClientIpCount: number | null;
  uplinkRateBps: number | null;
  downlinkRateBps: number | null;
  metricStatus: RuntimeMetricStatus;
  metricCollectedAt: string;
  latencyMs: number | null;
  probeLatencyMs: number | null;
  probeStatus: string;
  lastProbeAt: string;
  probeErrorSummary: string;
  udpPacketEncoding: string;
};

export type AccessEntrySummary = {
  id: string;
  accessNodeId: string;
  accessNodeName: string;
  name: string;
  listenHost: string;
  listenPort: number;
  protocol: string;
  transport: string;
  security: string;
  serverName: string;
  // VLESS 量子加密（后量子）是否开启：后端按 vless_decryption 非空派生为该 bool 返回，仅非 Reality 有效。
  vlessQuantumEncryption: boolean;
  wsPath: string;
  wsHost: string;
  cdnEnabled: boolean;
  cdnProvider: string;
  cdnHostname: string;
  enabled: boolean;
  sortWeight: number;
  // 选中的节点域名 id（免证书入口留空）。
  nodeDomainId: string;
  // 解析出的选中域名（id+domain+kind），后端读模型 node_domain 字段。
  nodeDomain: SelectedNodeDomain | null;
  createdAt: string;
  updatedAt: string;
};

export type AccessEntryPayload = {
  access_node_id: string;
  name?: string;
  listen_host?: string;
  listen_port: number;
  protocol?: string;
  transport?: string;
  security?: string;
  server_name?: string;
  // VLESS 量子加密（后量子）开关；后端据此生成/清空 vless_decryption + vless_encryption。
  vless_quantum_encryption?: boolean;
  ws_path?: string;
  ws_host?: string;
  cdn_enabled?: boolean;
  cdn_provider?: string;
  cdn_hostname?: string;
  enabled?: boolean;
  sort_weight?: number;
  // 选中的节点域名 id（免证书入口留空）；后端 Phase 6 对齐同名字段。
  node_domain_id?: string | null;
};

export type AccessEntryExitBindingSummary = {
  nodeProbeStatus?: string;
  probeBlocked?: boolean;
  id: string;
  accessEntryId: string;
  accessEntryName: string;
  accessNodeId: string;
  accessNodeName: string;
  exitEndpointId: string;
  exitEndpointName: string;
  exitPoolId: string;
  exitPoolName: string;
  name: string;
  enabled: boolean;
  sortWeight: number;
  remark: string;
  createdAt: string;
  updatedAt: string;
};

export type AccessEntryExitBindingPayload = {
  exit_endpoint_id: string;
  exit_pool_id?: string;
  name?: string;
  enabled?: boolean;
  sort_weight?: number;
  remark?: string;
};

export type LineGroupBindingNodePayload = {
  binding_node_ids: string[];
};

export type ExitPool = {
  id: number;
  uuid: string;
  name: string;
  region: string;
  status: 'healthy' | 'degraded' | 'offline';
  healthyMembers: number;
  totalMembers: number;
  strategy: string;
  activeAssignments: number;
  members: ExitEndpointSummary[];
};

export type ExitPoolMemberStatus = 'healthy' | 'degraded' | 'draining' | 'offline' | 'unknown';

export type CurrentExitEndpointOutboundType = 'socks' | 'http' | 'vless' | 'trojan' | 'shadowsocks' | 'hysteria';

export type LegacyExitEndpointOutboundType = 'direct';

export type ExitEndpointOutboundType = LegacyExitEndpointOutboundType | CurrentExitEndpointOutboundType;

export type ThirdPartyExitEndpointOutboundType = CurrentExitEndpointOutboundType;

export type ExitEndpointConfig = Record<string, unknown>;

export type CreateExitEndpointPayload = {
  exit_resource_id: string;
  name?: string;
  outbound_type: ThirdPartyExitEndpointOutboundType;
  host?: string;
  port?: number;
  outbound_config?: ExitEndpointConfig;
  stream_config?: ExitEndpointConfig;
  probe_config?: ExitEndpointConfig;
  enabled?: boolean;
};

export type UpdateExitEndpointPayload = {
  exit_resource_id?: string;
  name?: string;
  outbound_type?: ThirdPartyExitEndpointOutboundType;
  host?: string;
  port?: number;
  outbound_config?: ExitEndpointConfig;
  stream_config?: ExitEndpointConfig;
  probe_config?: ExitEndpointConfig;
  enabled?: boolean;
};

export type UpdateAccessNodePayload = {
  name?: string;
  public_host?: string;
  public_port?: number;
  ssh_host?: string;
  remark?: string;
  ip_direct_address?: string;
  cert_domain?: string;
  acme_email?: string;
  cf_domain?: string;
  // 多域名列表（直连 + CF）；后端 Phase 6 对齐同名字段，旧单域名字段仍兼容。
  domains?: NodeDomainInput[];
};

export type CreateAccessNodePayload = {
  name: string;
  public_host: string;
  public_port: number;
  ssh_host?: string;
  agent_token?: string;
  remark?: string;
  ip_direct_address?: string;
  cert_domain?: string;
  acme_email?: string;
  cf_domain?: string;
  // 多域名列表（直连 + CF）；后端 Phase 6 对齐同名字段，旧单域名字段仍兼容。
  domains?: NodeDomainInput[];
};

export type AccessNodeDeleteResult = {
  deletedNodeIds: string[];
  deletedNodeCount: number;
  deletedAccessLineCount: number;
  deletedLocalResourceCount: number;
  deletedLocalPoolCount: number;
};

export type AgentInstallGuidePayload = {
  accessNodeId?: string;
  installDir: string;
  composeProjectName: string;
  panelUrl: string;
  xrayApiServer?: string;
  xrayApiPort: number;
  heartbeatIntervalSeconds?: number;
  trafficIntervalSeconds?: number;
  sessionIdleSeconds?: number;
  expectedListenPorts?: number[];
  tlsCertDomains?: string[];
  disableLegacySystemdUnits?: boolean;
  forceReinstall: boolean;
};

export type AgentInstallGuideResult = {
  guideId: string;
  accessNodeId: string;
  accessNodeName: string;
  status: 'ready' | 'unknown';
  summary: string;
  installDir: string;
  composeProject: string;
  environmentText: string;
  installCommand: string;
  task: DeploymentTask | null;
  reportToken: string;
  steps: Array<{
    title: string;
    detail: string;
    command: string;
  }>;
};

export type AccessNodeOneClickInstallPayload = {
  name: string;
  publicHost: string;
  publicPort: number;
  remark?: string;
  sshHost: string;
  sshPort: number;
  sshUser: string;
  sshPassword?: string;
  sshPrivateKey?: string;
  controlPlaneUrl?: string;
  installDir: string;
  composeProject: string;
  ipDirectAddress?: string;
  tlsCertDomains?: string[];
  acmeEmail?: string;
  cfDomain?: string;
  cfApiToken?: string;
  forceReinstall: boolean;
};

export type AccessNodeOneClickInstallResult = {
  status: string;
  accessNodeId: string;
  task: DeploymentTask | null;
};

export type DeploymentTask = {
  id: string;
  kind: string;
  status: 'waiting_for_server' | 'running' | 'succeeded' | 'failed' | 'canceled' | 'unknown';
  targetType: string;
  targetId: string;
  title: string;
  summary: string;
  currentStep: string;
  progressPercent: number;
  safeMetadata: Record<string, unknown>;
  steps: Array<{
    key: string;
    title: string;
    detail: string;
    status: string;
  }>;
  result: Record<string, unknown>;
  errorSummary: string;
  createdAt: string;
  updatedAt: string;
  startedAt: string;
  completedAt: string;
};

export type DeploymentTasksResult = {
  items: DeploymentTask[];
};

export type ExitResourceSummary = {
  id: string;
  name: string;
  region: string;
  providerName: string;
  ownership: string;
  accessNodeId: string;
  accessNodeName: string;
  enabled: boolean;
  status: string;
  lastProbeAt: string;
  lastProbeStatus: string;
  createdAt: string;
};

export type CreateLocalExitLinePayload = {
  resource_name: string;
  endpoint_name?: string;
  region_code?: string;
  outbound_type: ThirdPartyExitEndpointOutboundType;
  network_mode: string;
  host: string;
  port: number;
  outbound_config?: ExitEndpointConfig;
  stream_config?: ExitEndpointConfig;
  probe_config?: ExitEndpointConfig;
  enabled?: boolean;
  // 选中的节点域名 id（免证书出口留空）；后端 Phase 6 对齐同名字段。
  node_domain_id?: string | null;
};

export type CreateLocalExitLinesResult = {
  accessNodeId: string;
  accessNodeName: string;
  createdCount: number;
  createdLines: Array<{
    exitResourceId: string;
    exitEndpointId: string;
    resourceName: string;
    endpointName: string;
    outboundType: ExitEndpointOutboundType;
    networkMode: string;
    host: string;
    port: number;
    enabled: boolean;
  }>;
};

export type ExitEndpointSummary = {
  id: string;
  exitResourceId: string;
  resourceName: string;
  name: string;
  outboundType: ExitEndpointOutboundType;
  host: string;
  hostRedacted: boolean;
  port: number;
  outboundConfig: ExitEndpointConfig;
  streamConfig: ExitEndpointConfig;
  probeConfig: ExitEndpointConfig;
  enabled: boolean;
  exitResourceEnabled: boolean;
  weight: number;
  priority: number;
  allowNewAssignments: boolean;
  status: ExitPoolMemberStatus;
  statusKnown: boolean;
  healthy: boolean;
  lastProbeAt: string;
  lastProbeStatus: string;
  createdAt: string;
};

export type LineGroupSummary = {
  id: string;
  name: string;
  parentGroupId: string;
  parentGroupName: string;
  groupLevel: 'group';
  countryCode: string;
  enabled: boolean;
  sortOrder: number;
  billingMultiplier: number;
  exitEndpointIds: string[];
  lineIds: string[];
  bindingNodeIds: string[];
  dedicatedRules: string[];
  ruleSetBindings: LineGroupRuleSetBinding[];
};

export type LineGroupRuleSetBinding = {
  ruleSetId: string;
  ruleSetName: string;
  enabled: boolean;
  position: number;
  rules: string[];
};

export type LineGroupRuleSetBindingPayload = {
  rule_set_id: string;
  enabled?: boolean;
  position?: number;
};

export type SubscriptionRuleSet = {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  rules: string[];
  bindingCount: number;
  createdAt: string;
  updatedAt: string;
};

export type SubscriptionRuleSetPayload = {
  name: string;
  description?: string;
  enabled?: boolean;
  rules?: string[];
};

export type PrimaryLineGroupSummary = {
  id: string;
  name: string;
  enabled: boolean;
  sortOrder: number;
  billingMultiplier: number;
};

export type CreateLineGroupPayload = {
  name: string;
  country_code?: string;
  enabled?: boolean;
  sort_weight?: number;
  dedicated_rules?: string[];
  rule_set_bindings?: LineGroupRuleSetBindingPayload[];
};

export type UpdateLineGroupPayload = {
  name: string;
  country_code?: string;
  enabled?: boolean;
  sort_weight?: number;
  dedicated_rules?: string[];
  rule_set_bindings?: LineGroupRuleSetBindingPayload[];
};

export type ControlPlane = {
  accessNodes: AccessNodeSummary[];
  accessLines: AccessLine[];
  exitPools: ExitPool[];
  primaryLineGroups: PrimaryLineGroupSummary[];
  lineGroups: LineGroupSummary[];
};
