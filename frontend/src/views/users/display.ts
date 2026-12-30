// 用户列表及订阅详情共用的展示格式，不处理凭证。
import type { AdminUser } from '@/services/api';

export function statusType(status: AdminUser['status']) {
  if (status === 'active') {
    return 'success';
  }
  if (status === 'locked' || status === 'pending') {
    return 'warning';
  }
  return status === 'disabled' ? 'info' : 'primary';
}
export function roleLabel(role: AdminUser['role']) {
  return role === 'admin' ? '管理员' : '用户';
}
export function statusLabel(status: AdminUser['status']) {
  const labels: Record<AdminUser['status'], string> = {
    active: '正常',
    disabled: '禁用',
    locked: '锁定',
    pending: '待确认',
    unknown: '未知',
  };
  return labels[status];
}
export function subscriptionLabel(status: string) {
  const normalized = status.toLowerCase();
  if (normalized === 'active' || normalized === 'enabled') {
    return '有效';
  }

  if (normalized === 'expired') {
    return '已过期';
  }

  if (normalized === 'cancelled' || normalized === 'canceled') {
    return '已取消';
  }

  return status || '未开通';
}

export function subscriptionTagType(status: string) {
  const normalized = status.toLowerCase();
  if (normalized === 'active' || normalized === 'enabled') {
    return 'success';
  }

  if (normalized === 'expired') {
    return 'warning';
  }

  return normalized ? 'info' : 'primary';
}

export function trafficLabel(user: Pick<AdminUser, 'trafficGb'>) {
  return trafficPair(totalTraffic(user));
}

export function trafficPair(value: { used: number; total: number }) {
  return `${formatGb(value.used)} / ${formatGb(value.total)}`;
}

export function totalTraffic(user: Pick<AdminUser, 'trafficGb'>) {
  return {
    used: user.trafficGb.used,
    total: user.trafficGb.total,
  };
}

export function formatGb(value: number) {
  if (value === -1) return '不限流量';
  return `${Number(value.toFixed(value >= 10 ? 0 : 2))} GB`;
}

export function rateLimitLabel(user: AdminUser) {
  if (!Number.isFinite(user.effectiveRateLimitMbps) || user.effectiveRateLimitMbps <= 0) {
    return '不限速';
  }
  const suffix = user.userRateLimitBps === null ? '套餐' : '用户';
  return `${Number(user.effectiveRateLimitMbps.toFixed(user.effectiveRateLimitMbps >= 10 ? 0 : 2))} Mbps（${suffix}）`;
}

export function formatDate(value: string) {
  return value || '-';
}

export function expiresSoon(value: string) {
  if (!value) {
    return false;
  }

  const time = new Date(value).getTime();
  if (!Number.isFinite(time)) {
    return false;
  }

  const now = Date.now();
  const sevenDays = 7 * 24 * 60 * 60 * 1000;
  return time >= now && time - now <= sevenDays;
}
