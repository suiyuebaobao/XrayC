// 真实状态组合由控制面字段决定，禁用资源与过期同步回执不得计入。
import { describe, expect, it } from 'vitest';
import { ref } from 'vue';
import type { AccessEntryExitBindingSummary, AccessEntrySummary, AccessNodeSummary, ExitEndpointSummary, LineGroupSummary, PlanInfo } from '@/services/api';
import { pipelineState, progressLabel } from './pipeline';
import { useAuthorization } from './useAuthorization';

const node = { id: 'node', status: 'online', healthStatus: 'healthy', configSynced: true } as AccessNodeSummary;
const entry = { id: 'entry', accessNodeId: 'node', enabled: true } as AccessEntrySummary;
const exit = { id: 'exit', enabled: true, exitResourceEnabled: true, outboundType: 'vless' } as ExitEndpointSummary;
const binding = { id: 'a', accessEntryId: 'entry', exitEndpointId: 'exit', enabled: true } as AccessEntryExitBindingSummary;
const group = { id: 'g', enabled: true, bindingNodeIds: ['a'] } as LineGroupSummary;
const plan = { id: 'p', enabled: true, defaultLineGroupId: 'g', lineGroups: [{ lineGroupId: 'g', billingMultiplier: 1.25 }] } as PlanInfo;
describe('quick pipeline', () => {
  it('uses all six current counts, without counting missing relations', () => {
    const state = pipelineState([node], [entry], [exit], [binding], [group], [plan]);
    expect(state.counts).toEqual({ node: 1, entry: 1, exit: 1, line: 1, group: 1, plan: 1 });
    expect(state.missingPlans).toEqual([]);
    expect(state.missingGroups).toEqual([]);
    expect(progressLabel('line', state)).toBe('1 条已同步');
  });
  it('does not count unknown, offline or failed nodes as synced', () => {
    for (const n of [{ ...node, configDirty: true }, { ...node, configApplyError: 'invalid' }, { ...node, status: 'offline' }]) {
      expect(pipelineState([n], [entry], [exit], [binding], [group], [plan]).counts.line).toBe(0);
    }
  });
  it('ignores disabled memberships and plans, disabled lines, empty groups', () => {
    const missing = { ...binding, id: 'b' };
    const state = pipelineState([node], [entry], [exit], [binding, missing, { ...binding, id: 'c', enabled: false }],
      [group, { ...group, id: 'disabled', enabled: false, bindingNodeIds: ['b'] }, { ...group, id: 'empty', bindingNodeIds: [] }],
      [{ ...plan, enabled: false }, { ...plan, isDeleted: true }]);
    expect(state.missingGroups).toEqual([missing]);
    expect(state.missingPlans).toEqual([group]);
  });
  it('preselects missing members, preserves seeded ids and resets unsaved edits on switching targets', () => {
    const a = useAuthorization(ref([group]), ref([plan, { ...plan, id: 'other', lineGroups: [] }]));
    a.openGroup(['b']);
    expect(a.group.selected).toEqual(['a', 'b']);
    a.group.mode = 'new'; a.changeGroupMode();
    expect(a.group.selected).toEqual(['b']);
    a.openPlan(['missing']);
    expect(a.plan.rates).toEqual({ g: 1.25, missing: 1 });
    a.plan.selected = ['missing']; a.changePlanSelection();
    expect(a.plan.defaultId).toBe('missing');
    a.selectPlan('other');
    expect(a.plan.selected).toEqual(['missing']);
    a.selectPlan('p');
    expect(a.plan.selected).toEqual(['g', 'missing']);
  });
});
