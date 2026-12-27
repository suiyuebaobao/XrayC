// 节点卡片和线路列表应区分心跳、新配置是否生效以及明确的验证失败。
import { describe, expect, it } from 'vitest';
import { normalizeAccessNode } from '@/services/api/normalizers/routing';
import { lineConfigStatus } from '@/views/lines/lineStatus';
import { nodeHealthLabel, nodeHealthType, nodeStatusLabel, nodeStatusType } from './format';
import type { RelayNodeView } from './types';

function card(fields: Record<string, unknown>): RelayNodeView {
  return {
    ...normalizeAccessNode({ last_heartbeat_at: '2026-12-27T08:00:00Z', ...fields }),
    lines: [], boundLineNames: [], onlineUsers: null, activeConnections: null,
  };
}

describe('节点配置回执', () => {
  it('心跳在线但验证失败时，节点和线路明确标错，不显示原始诊断', () => {
    const reason = 'Xray 配置验证失败，核心不支持候选文件的扩展名。请更新接入 Agent。';
    const node = card({
      config_dirty: true, health_status: 'degraded', config_apply_error: reason, config_dirty_reason: 'raw diagnostic',
    });
    expect(node.configApplyError).toBe(reason);
    expect(nodeStatusLabel(node)).toBe('配置失败');
    expect(nodeStatusType(node)).toBe('danger');
    expect(nodeHealthLabel(node)).toBe('心跳在线');
    expect(nodeHealthType(node)).not.toBe('success');
    expect(lineConfigStatus(true, { enabled: true }, node, { enabled: true, exitResourceEnabled: true }).label).toBe('配置失败');
  });

  it('等待回执、离线和应用成功分别展示', () => {
    const pending = card({ config_dirty: true, health_status: 'syncing' });
    expect(nodeStatusLabel(pending)).toBe('待同步');
    expect(nodeHealthLabel(pending)).toBe('心跳在线');
    expect(nodeHealthType(pending)).not.toBe('success');
    const offline = card({ health_status: 'offline', config_apply_error: '上次配置失败' });
    expect(nodeHealthLabel(offline)).toBe('节点离线');
    const success = card({ health_status: 'healthy', config_synced: true, config_apply_error: null });
    expect(nodeHealthLabel(success)).toBe('节点正常');
    expect(nodeStatusLabel(success)).not.toBe('配置失败');
    expect(success.configApplyError).toBeFalsy();
  });
});
