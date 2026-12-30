// 真实 API 的节点域名切换与告警配置验收。仅允许自建隔离测试库，禁止真实通知和 SSH。
import { randomUUID } from 'node:crypto';
import { expect, test, type Page } from '@playwright/test';
import { login, runtimeAuth } from './runtime/runtime-api';

test.use({ trace: 'off', screenshot: 'off', video: 'off', serviceWorkers: 'block' });

async function api(page: Page, path: string, method = 'GET', body?: unknown) {
  const result = await page.evaluate(async ({ path, method, body }) => {
    const session = JSON.parse(localStorage.getItem('xrayc.session') || '{}');
    const response = await fetch('/api/admin/' + path, {
      method, redirect: 'error', credentials: 'same-origin',
      headers: { Authorization: 'Bearer ' + session.accessToken, 'Content-Type': 'application/json', 'X-XrayC-CSRF': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return { status: response.status, data: response.ok && response.status !== 204 ? (await response.json()).data : null };
  }, { path, method, body });
  expect(result.status, method + ' ' + path.split('/')[0]).toBeGreaterThanOrEqual(200);
  expect(result.status, method + ' ' + path.split('/')[0]).toBeLessThan(300);
  return result.data;
}

test.beforeEach(async ({ page, baseURL }) => {
  expect(process.env.E2E_QUICK_BATCH_ISOLATED, 'requires explicit isolated database').toBe('1');
  expect(['127.0.0.1', '[::1]', 'localhost']).toContain(new URL(baseURL!).hostname);
  expect(Boolean(runtimeAuth.adminAccount && runtimeAuth.adminPassword)).toBe(true);
  await login(page, '/admin/login', runtimeAuth.adminAccount, runtimeAuth.adminPassword, /\/overview/);
});

test('备用直连域名接管两个 TLS 入口及其关联线路，备注去重并保留单一续期入口', async ({ page }) => {
  test.setTimeout(100_000);
  const mark = 'ops-' + randomUUID().slice(0, 8);
  const address = '192.0.2.242';
  const main = mark + '-main.example.test', backup = mark + '-backup.example.test', cf = mark + '-cf.example.test';
  const created: string[] = [];
  function own(type: string, id: string) {
    if (!/^[a-f0-9-]{36}$/i.test(id)) throw new Error('invalid isolated test id');
    created.push(type + '/' + id);
    return id;
  }
  try {
    const node = own('access-nodes', (await api(page, 'access-nodes', 'POST', {
      name: mark, public_host: address, public_port: 443, ip_direct_address: address,
      agent_token: randomUUID(), remark: address, cert_domain: main, acme_email: 'ops@example.test',
      domains: [
        { kind: 'direct', domain: main, is_primary: true },
        { kind: 'direct', domain: backup, is_primary: false },
        { kind: 'cf', domain: cf, is_primary: true },
      ],
    })).id);
    const readNode = async () => (await api(page, 'access-routing')).access_nodes.find((row: { id: string }) => row.id === node);
    const domains = (await readNode()).domains as { id: string; domain: string }[];
    const from = domains.find((item) => item.domain === main)!.id;
    const to = domains.find((item) => item.domain === backup)!.id;
    const exits = await api(page, 'exit-endpoints/batch', 'POST', { items: [{
      resource_name: mark + '-exit', region_code: 'JP', provider_name: mark, ownership: 'third_party',
      outbound_type: 'socks', host: '198.51.100.164', port: 1080, enabled: true,
      outbound_config: {}, stream_config: {}, probe_config: {},
    }] });
    const endpoint = own('exit-endpoints', exits.endpoint_ids[0]);
    for (const port of [8443, 2053]) {
      const entry = own('access-entries', (await api(page, 'access-entries', 'POST', {
        access_node_id: node, node_domain_id: from, name: mark + '-' + port, listen_host: main,
        listen_port: port, protocol: 'trojan', transport: 'tcp', security: 'tls', server_name: main, enabled: true,
      })).id);
      own('access-entry-exit-bindings', (await api(page, 'access-entries/' + entry + '/exit-bindings', 'POST', {
        exit_endpoint_id: endpoint, enabled: true, name: mark + '-line-' + port,
      })).id);
    }

    await page.goto('/admin/transit-nodes');
    const card = page.locator('.relay-card').filter({ has: page.getByText(mark, { exact: true }) });
    await expect(card).toHaveCount(1);
    await expect(card.locator('.relay-card__remark')).toHaveCount(0);
    await expect(card.getByRole('button', { name: '续期 SSL', exact: true })).toHaveCount(1);
    await expect(card.locator('.cf-help')).toContainText('DNS-01');
    const source = card.getByTestId('domain-row').filter({ hasText: main });
    const target = card.getByTestId('domain-row').filter({ hasText: backup });
    await expect(source).toContainText('当前承载 2 个入口');
    await expect(card.getByTestId('domain-row').filter({ hasText: cf }).getByTestId('switch-domain')).toHaveCount(0);
    await target.getByTestId('switch-domain').click();
    const confirm = page.locator('.el-message-box');
    await expect(confirm).toContainText(main);
    await expect(confirm).toContainText(backup);
    await expect(confirm).toContainText('2 个入口');
    await confirm.getByRole('button', { name: '取消', exact: true }).click();
    await expect(source).toContainText('当前承载 2 个入口');
    await target.getByTestId('switch-domain').click();
    const pending = page.waitForResponse((r) => r.request().method() === 'POST'
      && new URL(r.url()).pathname === '/api/admin/access-nodes/' + node + '/domains/switch');
    await confirm.getByRole('button', { name: '确认切换', exact: true }).click();
    const response = await pending;
    expect(response.status()).toBe(200);
    expect(response.request().postDataJSON()).toEqual({ from_domain_id: from, to_domain_id: to });
    expect((await response.json()).data).toMatchObject({ switched_entry_count: 2, switched_line_count: 2, to_domain: backup });
    await expect(target).toContainText('当前承载 2 个入口');
    await expect(source).toContainText('当前承载 0 个入口');
    const saved = await readNode();
    expect(saved.config_dirty).toBe(true);
    expect(saved.config_dirty_reason).toBe('admin_switch_node_domain');
    const entries = (await api(page, 'access-entries')).access_entries.filter((row: { access_node_id: string }) => row.access_node_id === node);
    expect(entries).toHaveLength(2);
    for (const row of entries) {
      expect(row.node_domain_id).toBe(to);
      expect(row.listen_host).toBe(backup);
      expect(row.server_name).toBe(backup);
    }
  } finally {
    const failures: string[] = [];
    for (const path of created.reverse()) {
      try { await api(page, path, 'DELETE'); }
      catch { failures.push(path.split('/')[0]); }
    }
    expect(failures, 'cleanup of isolated objects').toEqual([]);
  }
});

test('监控中心保存禁用设置，测试推播拒绝环回目标且不外发', async ({ page }) => {
  await page.goto('/admin/access-operations');
  const settings = 'access-operations/settings';
  const initial = (await api(page, settings)).alert_notification;
  // 若有可用凭据，拒绝进入测试，避免误发通知或改动既有配置。
  expect(initial.enabled).toBe(false);
  expect(initial.telegram_bot_token_configured).toBe(false);
  expect(initial.webhook_url_configured).toBe(false);
  expect(initial).not.toHaveProperty('telegram_bot_token');
  expect(initial).not.toHaveProperty('webhook_url');
  await page.getByText('监控与保留设置', { exact: true }).click();
  const section = page.getByTestId('alert-notifications');
  await expect(section.getByRole('switch')).not.toBeChecked();
  const save = page.waitForResponse((r) => r.request().method() === 'PUT' && new URL(r.url()).pathname === '/api/admin/' + settings);
  await section.getByRole('button', { name: '保存推播设置' }).click();
  expect((await save).status()).toBe(200);
  await section.getByText('HTTPS Webhook', { exact: true }).click();
  await section.getByPlaceholder('公网 HTTPS 地址').fill('https://[::1]/');
  const rejected = page.waitForResponse((r) => r.request().method() === 'POST'
    && new URL(r.url()).pathname === '/api/admin/access-operations/alert-test');
  await section.getByRole('button', { name: '发送测试通知' }).click();
  expect((await rejected).status()).toBe(422);
  await expect(section.locator('.el-alert')).toBeVisible();
  await expect(section.locator('.el-alert')).not.toContainText('https://');
  expect((await api(page, settings)).alert_notification).toEqual(initial);
});
