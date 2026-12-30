// 仅根据管理端绑定、所属节点和授权数据判断配置链。全局探测不能替代节点与出口的组合探测。
import type { AccessEntryExitBindingSummary, AccessEntrySummary, AccessNodeSummary, ExitEndpointSummary, LineGroupSummary, PlanInfo } from '@/services/api';
import type { RouteLocationRaw } from 'vue-router';

export type DiagnosticLine = AccessEntryExitBindingSummary & {
  node?: AccessNodeSummary;
  entry?: AccessEntrySummary;
  exit?: ExitEndpointSummary;
  memberships: LineGroupSummary[];
  displayName: string;
  protocol: string;
  entryAddress: string;
  exitAddress: string;
  config: { label: string; type: 'success' | 'info' | 'danger' | 'warning' };
};

export type DiagnosticCheck = {
  name: string; detail: string; ok: boolean | null;
  action?: string; to?: RouteLocationRaw;
};
export function lineDiagnostics(line: DiagnosticLine, plans?: PlanInfo[]): DiagnosticCheck[] {
  const { node, entry, exit, probeBlocked, nodeProbeStatus } = line;
  const disabled = !node || ['offline', 'disabled', 'deleted', 'stopped'].includes(node.status)
    || ['stale', 'offline'].includes(node.healthStatus);
  const heartbeat = !disabled && !!node?.lastHeartbeatAt;
  const synced = !!(node?.configSynced && !node.configDirty && !node.configApplyError);
  const groups = line.memberships.filter((group) => group.enabled);
  const authorized = plans?.filter((plan) => plan.enabled && !plan.isDeleted &&
    plan.lineGroups.some((binding) => groups.some((group) => group.id === binding.lineGroupId)));
  const selectable = !!(entry?.enabled && line.enabled);
  const available = !!(exit?.enabled && exit.exitResourceEnabled);
  const quick = '/admin/quick-setup';
  const manage = '/admin/transit-nodes';
  return [
    { name: '中转节点在线', ok: heartbeat, detail: !node ? '未找到中转节点' : disabled ? '节点停用或心跳离线' :
      heartbeat ? node.heartbeatAgeSeconds == null ? '已收到心跳' : '心跳 ' + node.heartbeatAgeSeconds + ' 秒前' : '尚未收到心跳',
      action: '检查节点', to: manage },
    { name: 'Xray 配置已验证并同步', ok: synced,
      detail: node?.configApplyError || (synced ? '已同步' : '等待配置回执'), action: '查看节点', to: manage },
    { name: '入口和线路绑定已启用', ok: selectable, detail: selectable ? '均已启用' : !entry?.enabled ? '入口缺失或停用' : '绑定已停用',
      action: '管理入口', to: { path: '/admin/access-entries', query: { entry: line.accessEntryId } } },
    { name: '出口已启用且组合探测未阻断',
      ok: !available ? false : probeBlocked === undefined ? null : !probeBlocked,
      detail: !available ? '出口资源或端点已停用' : probeBlocked ? '该节点到此出口的探测已阻断' :
        probeBlocked === undefined ? '未获取阻断策略' : nodeProbeStatus === 'offline' ? '探测离线，策略未阻断' :
          nodeProbeStatus === 'healthy' ? '探测正常' : '未阻断，连通性待确认',
      action: '检查出口', to: '/admin/line-pool' },
    { name: '线路已加入启用分组', ok: !!groups.length,
      detail: groups.map(g => g.name).join('、') || '尚未加入启用分组', action: '补入分组',
      to: { path: quick, query: { step: 'group', bindingId: line.id } } },
    { name: '分组已授权给启用套餐', ok: !plans || !groups.length ? null : !!authorized?.length,
      detail: !groups.length ? '请先加入分组' : !plans ? '套餐信息暂不可用' :
        authorized?.map(p => p.name).join('、') || '尚未授权，用户订阅不会显示这条线路',
      action: !plans ? '查看套餐' : '一键授权套餐',
      to: !groups.length ? undefined : !plans ? '/admin/plans' : { path: quick, query: { step: 'plan', groupId: groups[0].id } } },
  ];
}
