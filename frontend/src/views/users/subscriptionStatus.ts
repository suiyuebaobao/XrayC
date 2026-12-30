// 只根据当前用户的套餐和可见线路判断，不从客户端猜测具体故障节点。
import type { SubscriptionInfo } from '@/services/api';

export function serviceStatus(input: Pick<SubscriptionInfo, 'expiresAt' | 'trafficGb' | 'visibleLines'>, now = Date.now()) {
  const expires = Date.parse(input.expiresAt);
  const days = Number.isFinite(expires) ? Math.max(0, Math.ceil((expires - now) / 86_400_000)) : null;
  const { used, total } = input.trafficGb;
  const ratio = total > 0 ? Math.max(0, used / total) : total === 0 ? 1 : 0;
  const exhausted = ratio >= 1;
  const percent = exhausted ? 100 : Math.floor(ratio * 100);
  const progress = exhausted ? 'exception' : ratio >= 0.85 ? 'warning' : undefined;
  const expiry = days === 0 ? 'danger' : days !== null && days <= 3 ? 'warning' : 'success';
  const reason = input.visibleLines.length ? '' : days === 0 ? '套餐已过期，请续期或兑换新套餐。'
    : exhausted ? '本周期流量已用尽，可兑换套餐或等待下一周期。'
    : '当前套餐暂无已同步的可用节点，请稍后刷新或联系管理员。';
  return { days, expiry, percent, progress, reason } as const;
}

export function clashImportUrl(url: string) {
  try {
    const parsed = new URL(url);
    if (!['http:', 'https:'].includes(parsed.protocol) || !parsed.pathname.match(/\/sub\/[^/]+$/)
      || parsed.username || parsed.password || parsed.search || parsed.hash) return '';
    return 'clash://install-config?url=' + encodeURIComponent(url) + '&name=XrayC';
  } catch {
    return '';
  }
}

export async function subscriptionQr(url: string) {
  if (!clashImportUrl(url)) return '';
  const QRCode = await import('qrcode');
  return QRCode.toDataURL(url, {
    width: 480, margin: 4, errorCorrectionLevel: 'M',
    color: { dark: '#252347', light: '#ffffff' },
  });
}
