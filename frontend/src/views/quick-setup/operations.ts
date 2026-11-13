// 简易模式协调既有 API；所有草稿仅存组件内存，分组/套餐追加时先读取最新授权。
import { apiClient, type AccessEntryExitBindingSummary, type LineGroupSummary, type PlanInfo } from '@/services/api';

export type QuickModule = 'node' | 'entry' | 'exit' | 'line' | 'group' | 'plan';
export type BindingDraft = { mode: 'new' | 'existing'; targetId: string; entryId: string; exitIds: string[]; name: string };
export const quickModules: Array<{ id: QuickModule; title: string; description: string }> = [
  { id: 'node', title: '接入节点', description: 'SSH 安装、手动安装或接入已有 Agent' },
  { id: 'entry', title: '入口管理', description: '管理节点上的具体协议、地址和端口' },
  { id: 'exit', title: '出口管理', description: '第三方、普通自建上游与节点本机出口' },
  { id: 'line', title: '设置线路', description: '选择具体入口和出口，建立或修改绑定' },
  { id: 'group', title: '加入分组', description: '把绑定线路加入已有分组或新分组' },
  { id: 'plan', title: '套餐与授权', description: '新增套餐，或为已有套餐追加授权分组' },
];
export const uniqueIds = (ids: string[]) => [...new Set(ids.filter(Boolean))];

export function withAddedExits(draft: BindingDraft, ids: string[]): BindingDraft {
  return { ...draft, exitIds: draft.mode === 'existing' ? ids.slice(0, 1) : uniqueIds([...draft.exitIds, ...ids]) };
}

export function mergedGroupMembers(group: Pick<LineGroupSummary, 'bindingNodeIds'>, additions: string[]) {
  return uniqueIds([...group.bindingNodeIds, ...additions]);
}

export function mergedPlanAuthorization(plan: Pick<PlanInfo, 'lineGroups' | 'defaultLineGroupId'>, additions: string[], preferredDefault = '') {
  const groups = plan.lineGroups.map((item) => ({ ...item }));
  for (const id of uniqueIds(additions)) {
    if (!groups.some((item) => item.lineGroupId === id)) groups.push({ lineGroupId: id, billingMultiplier: 1 });
  }
  const defaultId = groups.some((item) => item.lineGroupId === plan.defaultLineGroupId)
    ? plan.defaultLineGroupId
    : groups.some((item) => item.lineGroupId === preferredDefault) ? preferredDefault : groups[0]?.lineGroupId || '';
  return { groups, defaultId };
}

export async function addGroupMembers(groupId: string, ids: string[], api = apiClient) {
  const current = (await api.getControlPlane()).lineGroups.find((item) => item.id === groupId);
  if (!current) throw new Error('分组已不存在，请刷新后重试');
  await api.replaceLineGroupBindingNodes(groupId, mergedGroupMembers(current, ids));
}

export async function addPlanGroups(planId: string, ids: string[], preferredDefault = '', api = apiClient) {
  const current = (await api.getAdminPlans()).find((item) => item.id === planId);
  if (!current) throw new Error('套餐已不存在，请刷新后重试');
  const { groups, defaultId } = mergedPlanAuthorization(current, ids, preferredDefault);
  await api.replacePlanLineGroups(planId, groups, defaultId);
}

export async function saveBindings(draft: BindingDraft, api = apiClient): Promise<string[]> {
  const current = await api.listAccessEntryExitBindings();
  if (draft.mode === 'existing') {
    const original = current.find((item) => item.id === draft.targetId);
    if (!original) throw new Error('绑定已不存在，请刷新后重试');
    if (draft.entryId !== original.accessEntryId) throw new Error('修改绑定时必须保留原入口');
    if (draft.exitIds.length !== 1) throw new Error('修改绑定请选择一个出口');
    await api.updateAccessEntryExitBinding(original.id, {
      exit_endpoint_id: draft.exitIds[0],
      name: draft.name.trim(),
      enabled: original.enabled,
      sort_weight: original.sortWeight,
      remark: original.remark,
    });
    return [original.id];
  }
  if (!draft.entryId || !draft.exitIds.length) throw new Error('请选择具体入口与出口');
  const ids: string[] = [];
  let created = 0;
  for (const exitId of uniqueIds(draft.exitIds)) {
    const existing = current.find((item) => item.accessEntryId === draft.entryId && item.exitEndpointId === exitId);
    if (existing) { ids.push(existing.id); continue; }
    try {
      const id = await api.createAccessEntryExitBinding(draft.entryId, { exit_endpoint_id: exitId, name: draft.name.trim(), enabled: true, sort_weight: 100 });
      ids.push(id); created++;
    } catch (error) {
      if (ids.length) throw new Error(`已保存或沿用 ${ids.length} 条绑定，其中本次新增 ${created} 条；其余未完成。草稿已保留，重试会沿用已保存绑定。`);
      throw error;
    }
  }
  return ids;
}

export function bindingLabel(binding: AccessEntryExitBindingSummary) {
  return binding.name || `${binding.accessEntryName || '入口'} → ${binding.exitEndpointName || '出口'}`;
}
