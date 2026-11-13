// self_hosted 可以是普通自建上游；只有明确绑定节点的资源才走 Agent 本机出口接口。
import type { ExitResourceSummary } from '@/services/api';
export function isNodeLocalResource(resource?: Pick<ExitResourceSummary, 'ownership' | 'accessNodeId'>) {
  return resource?.ownership === 'self_hosted' && Boolean(resource.accessNodeId);
}
