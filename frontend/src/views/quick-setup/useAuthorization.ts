// 草稿保存打开时的成员快照和本次预勾选；切换目标时不把上一个分组的旧成员拷过去。
import { reactive, ref, type Ref } from 'vue';
import { apiClient, type LineGroupSummary, type PlanInfo } from '@/services/api';
import { uniqueIds, planDraft, saveGroupMembers, savePlanGroups } from './operations';

export function useAuthorization(groups: Ref<LineGroupSummary[]>, plans: Ref<PlanInfo[]>) {
  const groupSeed = ref<string[]>([]);
  const planSeed = ref<string[]>([]);
  const group = reactive({ mode: 'existing', id: '', name: '', initial: [] as string[], selected: [] as string[] });
  const plan = reactive({ id: '', ...planDraft() });

  function selectGroup(id: string, carry = groupSeed.value) {
    const current = id && groups.value.find((item) => item.id === id && item.enabled);
    group.id = id;
    group.initial = current ? [...current.bindingNodeIds] : [];
    group.selected = uniqueIds([...group.initial, ...carry]);
  }

  function changeGroupMode() {
    const additions = group.selected.filter((id) => !group.initial.includes(id));
    const id = group.mode === 'existing' ? groups.value.find((item) => item.enabled)?.id || '' : '';
    selectGroup(id, [...groupSeed.value, ...additions]);
  }

  function openGroup(ids?: string[]) {
    if (ids) groupSeed.value = ids;
    const enabled = groups.value.filter((item) => item.enabled);
    const target = (ids && enabled.find((item) => item.bindingNodeIds.some((id) => ids.includes(id))))
      || enabled.find((item) => item.id === group.id) || enabled[0];
    group.mode = target ? 'existing' : 'new';
    group.name = '';
    selectGroup(target?.id ?? '');
  }

  function selectPlan(id: string) {
    plan.id = id;
    Object.assign(plan, planDraft(plans.value.find((item) => item.id === id), planSeed.value));
    changePlanSelection();
  }

  function changePlanSelection() {
    for (const id of plan.selected) plan.rates[id] ??= plan.initialRates[id] ?? 1;
    if (!plan.selected.includes(plan.defaultId)) plan.defaultId = plan.selected[0] || '';
  }

  function openPlan(ids?: string[], prefer = '') {
    if (ids) planSeed.value = ids;
    const enabled = plans.value.filter((item) => !item.isDeleted && item.enabled);
    const target = prefer || (ids && enabled.find((item) => item.lineGroups.some((g) => ids.includes(g.lineGroupId)))?.id)
      || enabled.find((item) => item.id === plan.id)?.id || enabled[0]?.id || '';
    selectPlan(target);
  }

  async function saveGroup() {
    if (group.mode === 'new') {
      if (!group.name.trim()) throw new Error('请填写分组名称');
      group.id = await apiClient.createLineGroup({ name: group.name.trim(), country_code: 'GLOBAL', enabled: true, sort_weight: 100 });
      group.mode = 'existing';
    }
    if (!group.id) throw new Error('请选择已有分组或创建新分组');
    await saveGroupMembers(group.id, group);
    groupSeed.value = [];
  }

  async function savePlan() {
    if (!plan.id) throw new Error('请选择已有套餐或新增套餐');
    await savePlanGroups(plan.id, plan);
    planSeed.value = [];
  }

  return { group, plan, groupSeed, planSeed, openGroup, openPlan, selectGroup, selectPlan, changeGroupMode, changePlanSelection, saveGroup, savePlan };
}
