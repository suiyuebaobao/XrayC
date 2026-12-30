// 快速配置必须保留原草稿、已有授权和并发新增成员，且不改订阅/套餐基本数据。
import { describe, expect, it, vi } from 'vitest';
import { apiClient, type AccessEntryExitBindingSummary, type LineGroupSummary, type PlanInfo } from '@/services/api';
import { saveGroupMembers, savePlanGroups, planDraft, mergedMembers, mergedPlanAuthorization, saveBindings, withAddedExits, type BindingDraft } from './operations';
import { isNodeLocalResource } from '@/views/shared/exitOwnership';
import { normalizeAccessEntry, normalizeAccessEntryExitBinding } from '@/services/api/normalizers/routing';

function mockApi() {
  return { getControlPlane: vi.fn(), getAdminPlans: vi.fn(), replaceLineGroupBindingNodes: vi.fn(),
    replacePlanLineGroups: vi.fn(), updateAdminPlan: vi.fn(), listAccessEntryExitBindings: vi.fn(),
    updateAccessEntryExitBinding: vi.fn(), createAccessEntryExitBinding: vi.fn() };
}
const asApi = (value: ReturnType<typeof mockApi>) => value as unknown as typeof apiClient;
const makeBinding = (id: string, exitId: string) => ({ id, accessEntryId: 'entry', exitEndpointId: exitId,
  enabled: true, sortWeight: 100, remark: '' }) as AccessEntryExitBindingSummary;

describe('quick setup draft and ownership', () => {
  it('adds an inline exit without losing selected exits, entry, name or new mode', () => {
    const original: BindingDraft = { mode: 'new', targetId: '', entryId: 'entry-hk', exitIds: ['exit-a', 'exit-b'], name: 'Line' };
    expect(withAddedExits(original, ['exit-b', 'exit-c'])).toEqual({ ...original, exitIds: ['exit-a', 'exit-b', 'exit-c'] });
    expect(original.exitIds).toEqual(['exit-a', 'exit-b']);
  });
  it('keeps edit mode and original binding identity when returning with a new exit', () => {
    const original: BindingDraft = { mode: 'existing', targetId: 'binding', entryId: 'entry', exitIds: ['old-exit'], name: 'Original' };
    expect(withAddedExits(original, ['new-exit'])).toEqual({ ...original, exitIds: ['new-exit'] });
  });
  it('treats ownerless self hosted upstreams as ordinary endpoints', () => {
    expect(isNodeLocalResource({ ownership: 'self_hosted', accessNodeId: '' })).toBe(false);
    expect(isNodeLocalResource({ ownership: 'self_hosted', accessNodeId: 'node' })).toBe(true);
    expect(isNodeLocalResource({ ownership: 'third_party', accessNodeId: '' })).toBe(false);
  });
});

describe('quick setup membership changes', () => {
  it('merges latest group members added by another administrator before replacing', async () => {
    const api = mockApi();
    api.getControlPlane.mockResolvedValue({ lineGroups: [{ id: 'group', bindingNodeIds: ['old', 'other-admin'] } as LineGroupSummary] });
    await saveGroupMembers('group', { initial: ['old'], selected: ['old', 'new'] }, asApi(api));
    expect(api.getControlPlane).toHaveBeenCalledOnce();
    expect(api.replaceLineGroupBindingNodes).toHaveBeenCalledWith('group', ['old', 'other-admin', 'new']);
  });
  it('preserves current plan multipliers/default and does not write quota or price', async () => {
    const api = mockApi();
    api.getAdminPlans.mockResolvedValue([{ id: 'plan', lineGroups: [
      { lineGroupId: 'old', billingMultiplier: 1.75 }, { lineGroupId: 'other-admin', billingMultiplier: 2.5 },
    ], defaultLineGroupId: 'other-admin', trafficLimitBytes: 12345, priceCents: 999 } as PlanInfo]);
    await savePlanGroups('plan', planDraft({ lineGroups: [{ lineGroupId: 'old', billingMultiplier: 1 }], defaultLineGroupId: 'old' }, ['new']), asApi(api));
    expect(api.replacePlanLineGroups).toHaveBeenCalledWith('plan', [
      { lineGroupId: 'old', billingMultiplier: 1.75 }, { lineGroupId: 'other-admin', billingMultiplier: 2.5 },
      { lineGroupId: 'new', billingMultiplier: 1 },
    ], 'other-admin');
    expect(api.updateAdminPlan).not.toHaveBeenCalled();
  });
  it('selects a valid default only when there is no existing valid default', () => {
    expect(mergedPlanAuthorization({ lineGroups: [], defaultLineGroupId: '' }, { ...planDraft(undefined, ['new']), defaultId: 'missing' })).toEqual({
      groups: [{ lineGroupId: 'new', billingMultiplier: 1 }], defaultId: 'new',
    });
  });
  it('does not replace a missing group or failed latest read', async () => {
    const api = mockApi(); api.getControlPlane.mockResolvedValue({ lineGroups: [] });
    await expect(saveGroupMembers('gone', { initial: [], selected: ['new'] }, asApi(api))).rejects.toThrow('分组已不存在');
    expect(api.replaceLineGroupBindingNodes).not.toHaveBeenCalled();
  });
});

describe('quick setup real binding API coordination', () => {
  const draft: BindingDraft = { mode: 'existing', targetId: 'binding', entryId: 'entry', exitIds: ['exit-new'], name: 'Original' };
  it('updates the existing binding exit and name while preserving its other settings', async () => {
    const api = mockApi(); api.listAccessEntryExitBindings.mockResolvedValue([makeBinding('binding', 'old')]);
    expect(await saveBindings(draft, asApi(api))).toEqual(['binding']);
    expect(api.updateAccessEntryExitBinding).toHaveBeenCalledWith('binding', {
      exit_endpoint_id: 'exit-new', name: 'Original', enabled: true, sort_weight: 100, remark: '',
    });
    expect(api.createAccessEntryExitBinding).not.toHaveBeenCalled();
  });
  it.each([0, 137])('keeps a disabled binding, remark and weight %s through API normalization and save', async (weight) => {
    const api = mockApi();
    api.listAccessEntryExitBindings.mockResolvedValue([normalizeAccessEntryExitBinding({
      id: 'binding', access_entry_id: 'entry', exit_endpoint_id: 'old',
      enabled: false, sort_weight: weight, remark: 'keep original remark',
    })]);
    await saveBindings(draft, asApi(api));
    expect(api.updateAccessEntryExitBinding).toHaveBeenCalledWith('binding', {
      exit_endpoint_id: 'exit-new', name: 'Original', enabled: false,
      sort_weight: weight, remark: 'keep original remark',
    });
    expect(api.createAccessEntryExitBinding).not.toHaveBeenCalled();
  });
  it('preserves zero entry weight and defaults only an absent weight', () => {
    expect(normalizeAccessEntry({ sort_weight: 0 }).sortWeight).toBe(0);
    expect(normalizeAccessEntry({}).sortWeight).toBe(100);
    expect(normalizeAccessEntryExitBinding({}).sortWeight).toBe(100);
  });
  it('rejects an attempt to change the entry while editing', async () => {
    const api = mockApi(); api.listAccessEntryExitBindings.mockResolvedValue([makeBinding('binding', 'old')]);
    await expect(saveBindings({ ...draft, entryId: 'different' }, asApi(api))).rejects.toThrow('保留原入口');
    expect(api.updateAccessEntryExitBinding).not.toHaveBeenCalled();
  });
  it('reuses already saved pairs on retry after a partial multi-exit failure', async () => {
    const api = mockApi();
    api.listAccessEntryExitBindings.mockResolvedValueOnce([]).mockResolvedValueOnce([makeBinding('first', 'a')]);
    api.createAccessEntryExitBinding.mockResolvedValueOnce('first').mockRejectedValueOnce(new Error('temporary failure')).mockResolvedValueOnce('second');
    const multiple: BindingDraft = { mode: 'new', targetId: '', entryId: 'entry', exitIds: ['a', 'b'], name: '' };
    await expect(saveBindings(multiple, asApi(api))).rejects.toThrow('已保存或沿用 1 条绑定，其中本次新增 1 条');
    expect(await saveBindings(multiple, asApi(api))).toEqual(['first', 'second']);
    expect(api.createAccessEntryExitBinding).toHaveBeenCalledTimes(3);
    expect(api.createAccessEntryExitBinding.mock.calls.filter((call) => call[1].exit_endpoint_id === 'a')).toHaveLength(1);
  });
});

describe('apply member and multiplier edits against the latest read', () => {
  it('only removes previously checked members the administrator explicitly unselected', () => {
    expect(mergedMembers(['removed', 'added-by-another'], {
      initial: ['removed', 'gone-already'], selected: ['gone-already', 'new'],
    })).toEqual(['added-by-another', 'new']);
  });

  it('removes revoked groups, changes rates and preserves concurrently added authorizations', async () => {
    const api = mockApi();
    const original = {
      id: 'a', defaultLineGroupId: 'old', lineGroups: [
        { lineGroupId: 'old', billingMultiplier: 1 }, { lineGroupId: 'edit', billingMultiplier: 2 },
      ],
    };
    api.getAdminPlans.mockResolvedValue([{ ...original, lineGroups: [...original.lineGroups, { lineGroupId: 'later', billingMultiplier: 1.25 }] }]);
    const draft = planDraft(original, ['new']);
    draft.selected = ['edit', 'new'];
    draft.rates.edit = 1.3;
    draft.defaultId = 'edit';
    await savePlanGroups('a', draft, asApi(api));
    expect(api.replacePlanLineGroups).toHaveBeenCalledWith('a', [
      { lineGroupId: 'edit', billingMultiplier: 1.3 },
      { lineGroupId: 'later', billingMultiplier: 1.25 },
      { lineGroupId: 'new', billingMultiplier: 1 },
    ], 'edit');
  });

  it('allows empty group membership and revoking all plan groups', () => {
    expect(mergedMembers(['one'], { initial: ['one'], selected: [] })).toEqual([]);
    const old = { defaultLineGroupId: 'one', lineGroups: [{ lineGroupId: 'one', billingMultiplier: 1 }] };
    expect(mergedPlanAuthorization(old, { ...planDraft(old), selected: [] })).toEqual({ groups: [], defaultId: '' });
  });

  it.each([0, -1, 0.09, Number.NaN, undefined])('rejects an invalid multiplier %s', (rate) => {
    const draft = planDraft(undefined, ['group']);
    draft.rates.group = rate;
    expect(() => mergedPlanAuthorization({ lineGroups: [], defaultLineGroupId: '' }, draft)).toThrow('计费倍率');
  });
});
