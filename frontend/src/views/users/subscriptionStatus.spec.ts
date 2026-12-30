import { describe, expect, it } from 'vitest';
import { clashImportUrl, serviceStatus, subscriptionQr } from './subscriptionStatus';

const now = Date.parse('2026-12-30T08:00:00Z');
const service = (days: number, used: number, total = 100) => serviceStatus({
  expiresAt: new Date(now + days * 86_400_000).toISOString(), trafficGb: { used, total }, visibleLines: [],
}, now);

describe('个人订阅提示', () => {
  it('区分到期、流量用尽、暂无线路，兼容不限流量', () => {
    expect(service(0, 100).reason).toContain('过期');
    expect(service(1, 100).reason).toContain('已用尽');
    expect(service(4, 200, -1).reason).toContain('暂无');
    expect(service(3, 84.99).expiry).toBe('warning');
    expect(service(3.1, 84.99).expiry).toBe('success');
    expect(service(0, 0).expiry).toBe('danger');
    expect(service(1, 84.99).progress).toBeUndefined();
    expect(service(1, 85).progress).toBe('warning');
    expect(service(1, 99.99).percent).toBe(99);
    expect(service(1, 100).progress).toBe('exception');
    expect(service(1, 0, 0).reason).toContain('已用尽');
  });
  it('生成本地 PNG 并且只编码一次', async () => {
    const url = 'https://portal.example.test/sub/sample';
    expect(clashImportUrl(url)).toBe('clash://install-config?url=https%3A%2F%2Fportal.example.test%2Fsub%2Fsample&name=XrayC');
    expect(await subscriptionQr(url)).toMatch(/^data:image\/png;base64,/);
    expect(await subscriptionQr('')).toBe('');
    expect(clashImportUrl(url + '?format=demo')).toBe('');
  });
});
