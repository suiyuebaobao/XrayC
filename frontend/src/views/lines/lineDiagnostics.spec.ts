// 从用户订阅的过滤条件定位配置断点，不把未知状态和单独出口探测当作组合失败。
import { describe, expect, it } from 'vitest';
import type { PlanInfo } from '@/services/api';
import { lineDiagnostics, type DiagnosticLine } from './lineDiagnostics';
import { distinctRemark, domainRows } from '../access-lines/domainSwitch';

const line = {
  id: 'line', enabled: true, nodeProbeStatus: 'healthy', probeBlocked: false,
  entry: { enabled: true }, exit: { enabled: true, exitResourceEnabled: true, lastProbeStatus: 'offline' },
  node: { configSynced: true, configDirty: false, lastHeartbeatAt: '2026-12-30', healthStatus: 'healthy', status: 'online' },
  memberships: [{ id: 'g', name: '一组', enabled: true }],
} as DiagnosticLine;
const plan = { enabled: true, isDeleted: false, lineGroups: [{ lineGroupId: 'g' }] } as PlanInfo;

describe('订阅可见性诊断', () => {
  it('区分六个独立条件，使用真实组合状态', () => {
    expect(lineDiagnostics(line, [plan]).map(v => v.ok)).toEqual([true, true, true, true, true, true]);
    const failed = { ...line, node: { ...line.node!, status: 'offline', configDirty: true }, enabled: false, probeBlocked: true, memberships: [] };
    const items = lineDiagnostics(failed, [plan]);
    expect(items.map(v => v.ok)).toEqual([false, false, false, false, false, null]);
    expect(items[4].to).toEqual({ path: '/admin/quick-setup', query: { step: 'group', bindingId: 'line' } });
    expect(lineDiagnostics({ ...line, probeBlocked: undefined }, [plan])[3].ok).toBeNull();
    expect(lineDiagnostics(line)[5].ok).toBeNull();
  });
  it('忽略停用套餐，配置失败回执优先于已同步标签', () => {
    const steps = lineDiagnostics({ ...line, node: { ...line.node!, configApplyError: '校验失败' } }, [{ ...plan, enabled: false }]);
    expect(steps[1]).toMatchObject({ ok: false, detail: '校验失败' });
    expect(steps[5]).toMatchObject({ ok: false, to: { query: { step: 'plan', groupId: 'g' } } });
  });
});

describe('节点备用域名', () => {
  it('同源所有入口必须同时兼容新域名和端口', () => {
    const primary = { id: 'a', kind: 'direct' as const, domain: 'main.example.test', isPrimary: true, certStatus: 'valid' };
    const destinations = [primary, { ...primary, id:'b', isPrimary:false, domain:'b.example.test' },
      { ...primary, kind:'cf' as const, id:'c', domain:'c.example.test' }];
    const entry = { nodeDomainId:'a', protocol:'vless', security:'tls', transport:'ws', listenPort:443 };
    const mixed = domainRows(destinations, [entry, { ...entry, listenPort:8443, transport:'tcp' }]);
    expect(mixed.map(v => v.rows.length)).toEqual([2,0,0]);
    expect(mixed.map(v => v.sources.length)).toEqual([0,1,0]);
    expect(domainRows(destinations,[entry])[2].sources).toHaveLength(1);
    expect(domainRows(destinations,[{ ...entry, listenPort:2001 }])[2].sources).toHaveLength(0);
  });
  it('隐藏重复 IP、带端口的地址，保留真实备注', () => {
    const node = { publicHost:'192.0.2.1', publicPort:443, ipDirectAddress:'192.0.2.2' };
    for (const remark of [' 192.0.2.1 ', '192.0.2.1:443', '192.0.2.2']) expect(distinctRemark({ ...node, remark })).toBe('');
    expect(distinctRemark({ ...node, remark:' 华南备用 ' })).toBe('华南备用');
  });
});
