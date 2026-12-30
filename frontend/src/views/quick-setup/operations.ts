// 简易模式协调既有 API；所有草稿仅存组件内存，保存前重读，只应用当前草稿里的增删与倍率变化。
import { apiClient, type AccessEntryExitBindingSummary, type PlanInfo } from '@/services/api';

export type QuickModule = 'node' | 'entry' | 'exit' | 'line' | 'group' | 'plan';
export type BindingDraft = { mode: 'new' | 'existing'; targetId: string; entryId: string; exitIds: string[]; name: string };
export const quickModules: Array<{ id: QuickModule; title: string; description: string }> = [
  { id: 'node', title: '接入节点', description: '自动安装、手动安装或登记已有 Agent' },
  { id: 'entry', title: '入口管理', description: '选择连接方式与协议，自动推荐可用端口' },
  { id: 'exit', title: '出口管理', description: '批量导入上游线路，或创建节点本机出口' },
  { id: 'line', title: '设置线路', description: '一个入口可绑定多个出口，分别建立线路' },
  { id: 'group', title: '加入分组', description: '勾选添加或取消移除，保留原分组规则' },
  { id: 'plan', title: '套餐与授权', description: '维护分组授权，按组调整计费倍率' },
];
export const uniqueIds = (ids: string[]) => [...new Set(ids.filter(Boolean))];

export function withAddedExits(draft: BindingDraft, ids: string[]): BindingDraft {
  return { ...draft, exitIds: draft.mode === 'existing' ? ids.slice(0, 1) : uniqueIds([...draft.exitIds, ...ids]) };
}

export type MembershipDraft = { initial: string[]; selected: string[] };
export type AuthorizationDraft = MembershipDraft & {
  rates: Record<string, number | undefined>;
  initialRates: Record<string, number>;
  defaultId: string;
  initialDefault: string;
};

export function planDraft(plan?: Pick<PlanInfo, 'lineGroups' | 'defaultLineGroupId'>, preselect: string[] = []): AuthorizationDraft {
  const initial = plan?.lineGroups.map((item) => item.lineGroupId) ?? [];
  const initialRates = Object.fromEntries((plan?.lineGroups ?? []).map((item) => [item.lineGroupId, item.billingMultiplier]));
  const selected = uniqueIds([...initial, ...preselect]);
  const initialDefault = plan?.defaultLineGroupId || '';
  return {
    initial, selected, initialRates, initialDefault, defaultId: initialDefault,
    rates: Object.fromEntries(selected.map((id) => [id, initialRates[id] ?? 1])),
  };
}

// 仅将本次新增/移除的差集应用到最新快照，避免把他人新加的删掉或把已移除的恢复。
export function mergedMembers(current: string[], draft: MembershipDraft) {
  const selected = new Set(draft.selected);
  const original = new Set(draft.initial);
  return uniqueIds([
    ...current.filter((id) => !original.has(id) || selected.has(id)),
    ...draft.selected.filter((id) => !original.has(id)),
  ]);
}

export function mergedPlanAuthorization(plan: Pick<PlanInfo, 'lineGroups' | 'defaultLineGroupId'>, draft: AuthorizationDraft) {
  const latest = new Map(plan.lineGroups.map((group) => [group.lineGroupId, group.billingMultiplier]));
  const ids = mergedMembers([...latest.keys()], draft);
  const groups = ids.map((id) => {
    const edited = draft.rates[id];
    const previous = draft.initialRates[id];
    const changed = previous == null ? edited !== 1 : edited !== previous;
    const rate = !latest.has(id) || changed && draft.selected.includes(id) ? edited : latest.get(id);
    if (typeof rate !== 'number' || !Number.isFinite(rate) || rate < 0.1) {
      throw new Error('请为所选分组填写至少 0.1 的计费倍率');
    }
    return { lineGroupId: id, billingMultiplier: rate };
  });
  const defaultId = [draft.defaultId !== draft.initialDefault && draft.defaultId, plan.defaultLineGroupId, draft.defaultId]
    .find((id) => id && ids.includes(id)) || ids[0] || '';
  return { groups, defaultId };
}

export async function saveGroupMembers(groupId: string, draft: MembershipDraft, api = apiClient) {
  const current = (await api.getControlPlane()).lineGroups.find((item) => item.id === groupId);
  if (!current) throw new Error('分组已不存在，请刷新后重试');
  if (current.enabled === false) throw new Error('分组已停用，请重新选择');
  await api.replaceLineGroupBindingNodes(groupId, mergedMembers(current.bindingNodeIds, draft));
}

export async function savePlanGroups(planId: string, draft: AuthorizationDraft, api = apiClient) {
  const current = (await api.getAdminPlans()).find((item) => item.id === planId);
  if (!current || current.isDeleted) throw new Error('套餐已不存在，请刷新后重试');
  const { groups, defaultId } = mergedPlanAuthorization(current, draft);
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
