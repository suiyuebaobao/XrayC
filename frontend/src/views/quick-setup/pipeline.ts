// 计数来自当前管理接口；未同步、离线与尚未分组互相独立，不能用总数代替已同步数量。
import type { AccessNodeSummary, AccessEntrySummary, AccessEntryExitBindingSummary, ExitEndpointSummary, LineGroupSummary, PlanInfo } from '@/services/api';
import { lineConfigStatus } from '../lines/lineStatus';
import type { QuickModule } from './operations';

export type Pipeline = {
  counts: Record<QuickModule, number>;
  missingGroups: AccessEntryExitBindingSummary[];
  missingPlans: LineGroupSummary[];
};

function isOnline(node: AccessNodeSummary) {
  if (['disabled', 'offline', 'deleted'].includes(node.status) || ['offline', 'stale'].includes(node.healthStatus)) return false;
  return ['healthy', 'syncing'].includes(node.healthStatus) || Boolean(node.lastHeartbeatAt || node.status === 'online');
}

export function pipelineState(
  nodes: AccessNodeSummary[], entries: AccessEntrySummary[], exits: ExitEndpointSummary[],
  bindings: AccessEntryExitBindingSummary[], groups: LineGroupSummary[], plans: PlanInfo[],
): Pipeline {
  const byId = <T extends { id: string }>(items: T[]) => new Map(items.map((item) => [item.id, item]));
  const nodesById = byId(nodes), entriesById = byId(entries), exitsById = byId(exits);
  const enabledGroups = groups.filter((group) => group.enabled);
  const grouped = new Set(enabledGroups.flatMap((group) => group.bindingNodeIds));
  const groupIds = new Set(enabledGroups.map((group) => group.id));
  const authorized = plans.filter((plan) => plan.enabled && !plan.isDeleted &&
    plan.lineGroups.some((binding) => groupIds.has(binding.lineGroupId)));
  const granted = new Set(authorized.flatMap((plan) => plan.lineGroups.map((item) => item.lineGroupId)));
  const synced = bindings.filter((binding) => {
    const entry = entriesById.get(binding.accessEntryId);
    const node = nodesById.get(entry?.accessNodeId || binding.accessNodeId);
    return node && isOnline(node) && lineConfigStatus(binding.enabled, entry, node, exitsById.get(binding.exitEndpointId)).type === 'success';
  });
  return {
    counts: {
      node: nodes.filter(isOnline).length,
      entry: entries.filter((item) => item.enabled).length,
      exit: exits.filter((item) => item.enabled && item.exitResourceEnabled && item.outboundType !== 'direct').length,
      line: synced.length, group: enabledGroups.length, plan: authorized.length,
    },
    missingGroups: bindings.filter((binding) => binding.enabled && !grouped.has(binding.id)),
    missingPlans: enabledGroups.filter((group) => group.bindingNodeIds.length > 0 && !granted.has(group.id)),
  };
}

export const labels: Record<QuickModule, string> = {
  node: '接入节点', entry: '设定入口', exit: '统一出口', line: '绑定线路', group: '加入分组', plan: '套餐授权',
};

export function progressLabel(id: QuickModule, { counts, missingGroups, missingPlans }: Pipeline) {
  if (id === 'group' && missingGroups.length) return missingGroups.length + ' 条未进分组';
  if (id === 'plan' && missingPlans.length) return missingPlans.length + ' 组未授权';
  return counts[id] + { node: ' 台在线', entry: ' 个已启用', exit: ' 条可用', line: ' 条已同步', group: ' 个启用分组', plan: ' 个套餐已授权' }[id];
}
