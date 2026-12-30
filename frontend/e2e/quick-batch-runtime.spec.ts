// 仅允许在明确授权的隔离环回后端写入，所有对象由本次测试独立创建并按返回 ID 清理。
// 不启动 SSH 或 Agent，不读取正式站账号，不在报告内保留登录、订阅或出口数据。
import { randomUUID } from 'node:crypto';
import { expect, test, type Locator, type Page } from '@playwright/test';
import { login, runtimeAuth } from './runtime/runtime-api';

test.use({ trace: 'off', screenshot: 'off', video: 'off', serviceWorkers: 'block' });

async function api(page: Page, path: string, method = 'GET', body?: unknown) {
  const result = await page.evaluate(async ({ path, method, body }) => {
    const session = JSON.parse(localStorage.getItem('xrayc.session') || '{}');
    const response = await fetch('/api/admin/' + path, {
      method, credentials: 'same-origin', redirect: 'error',
      headers: { Authorization: 'Bearer ' + session.accessToken, 'Content-Type': 'application/json', 'X-XrayC-CSRF': '1' },
      body: body == null ? undefined : JSON.stringify(body),
    });
    const value = response.ok && response.status !== 204 ? await response.json() : null;
    const reason = !response.ok && path === 'access-entries'
      ? String((await response.json().catch(() => ({}))).message || '').replace(/[^\u4e00-\u9fff ]/g, '').slice(0, 80) : '';
    return { status: response.status, value: value?.data ?? value, reason };
  }, { path, method, body });
  expect(result.status, `${method} ${path.split('/')[0]} ${result.reason}`).toBeGreaterThanOrEqual(200);
  expect(result.status, `${method} ${path.split('/')[0]} ${result.reason}`).toBeLessThan(300);
  return result.value;
}

async function clickAndRead(page: Page, button: string, method: string, path: string) {
  const response = page.waitForResponse((res) => res.request().method() === method && new URL(res.url()).pathname === '/api/admin/' + path);
  await page.getByTestId(button).click();
  const result = await response;
  expect(result.ok(), `save ${button}, HTTP ${result.status()}`).toBe(true);
  return result;
}

async function select(page: Page, testId: string, name: string) {
  await page.getByTestId(testId).click();
  await page.getByRole('option').filter({ hasText: name }).click();
  await expect(page.getByTestId(testId)).toContainText(name);
}

async function keepOnly(scope: Locator, ids: string[]) {
  const checks = scope.locator('.quick-options .el-checkbox input[type=checkbox]');
  const count = await checks.count();
  for (let i = 0; i < count; i++) {
    const input = checks.nth(i);
    const matches = ids.includes(await input.inputValue());
    if (await input.isChecked() !== matches) await input.locator('..').click();
  }
  for (const id of ids) await expect(scope.locator(`.quick-options input[value="${id}"]`)).toBeChecked();
}

async function checkDiagnostics(page: Page, entryName: string, step: 'group' | 'plan', ids: string[]) {
  await page.goto('/admin/lines');
  await page.getByPlaceholder('搜索线路、节点或地址').fill(entryName);
  const rows = page.locator('.lines-table .line-name-button');
  await expect(rows).toHaveCount(2);
  await rows.first().click();
  const checks = page.getByTestId('visibility-diagnostics').locator('li');
  await expect(checks).toHaveCount(6);
  const failure = checks.nth(step === 'group' ? 4 : 5);
  await expect(failure).toHaveClass(/blocked/);
  await failure.getByRole('button', { name: step === 'group' ? '补入分组' : '一键授权套餐' }).click();
  const form = page.getByTestId('quick-' + step + '-form');
  await expect(form).toBeVisible();
  const query = new URL(page.url()).searchParams;
  const id = query.get(step === 'group' ? 'bindingId' : 'groupId');
  expect(ids).toContain(id);
  await expect(form.locator('.quick-options input[value="' + id + '"]')).toBeChecked();
  await page.getByTestId('quick-cancel-task').click();
  await page.goto('/admin/quick-setup');
  await expect(page.getByTestId('quick-task-line')).toBeEnabled();
}

async function finish(page: Page) {
  await page.getByTestId('quick-finish').click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
}

test('隔离真 API · 批量导入、草稿续接、补齐缺口、撤回成员与套餐倍率', async ({ page, baseURL }) => {
  test.setTimeout(160_000);
  expect(process.env.E2E_QUICK_BATCH_ISOLATED, 'requires explicit isolated database').toBe('1');
  const origin = new URL(baseURL!).origin;
  expect(['127.0.0.1', '[::1]', 'localhost']).toContain(new URL(origin).hostname);
  expect(Boolean(runtimeAuth.adminAccount && runtimeAuth.adminPassword)).toBe(true);
  const unexpected: string[] = [];
  page.on('pageerror', () => unexpected.push('page error'));
  page.on('request', (req) => {
    if (/^https?:/.test(req.url()) && new URL(req.url()).origin !== origin) unexpected.push('external request');
  });
  page.setDefaultTimeout(15_000);
  await login(page, '/admin/login', runtimeAuth.adminAccount, runtimeAuth.adminPassword, /\/overview/);
  const mark = 'ui-' + randomUUID().slice(0, 8);
  const tag = (s: string) => mark + '-' + s;
  const created: string[] = [];
  function remember(kind: string, id: string) {
    if (!/^[0-9a-f-]{36}$/i.test(id)) throw new Error('isolated API did not return a valid resource id');
    created.push(kind + '/' + id);
    return id;
  }
  try {
    const node = remember('access-nodes', (await api(page, 'access-nodes', 'POST', {
      name: tag('node'), public_host: '192.0.2.241', ip_direct_address: '192.0.2.241', public_port: 443,
      agent_token: randomUUID(),
    })).id);
    remember('access-entries', (await api(page, 'access-entries', 'POST', {
      name: tag('entry'), access_node_id: node, listen_host: '192.0.2.241',
      protocol: 'vless', transport: 'tcp', security: 'reality', server_name: 'cdn.example.test', listen_port: 22443, enabled: true, sort_weight: 0,
    })).id);
    const group = remember('line-groups', (await api(page, 'line-groups', 'POST', {
      name: tag('group'), country_code: 'JP', enabled: true, sort_weight: 141,
    })).id);
    const plan = remember('plans', (await api(page, 'plans', 'POST', {
      name: tag('plan'), traffic_limit_bytes: 1073741824, rate_limit_bps: 0, enabled: true, price_cents: 100, duration_days: 7,
    })).id);
    await page.goto('/admin/quick-setup');
    await page.getByTestId('quick-task-line').click();
    await select(page, 'quick-line-entry', tag('entry'));
    await page.getByTestId('quick-inline-exit').click();
    const dialog = page.getByRole('dialog', { name: '新增统一出口', exact: true });
    await dialog.locator('textarea').first().fill(`proxies:
  - {name: ${tag('a')}, type: socks5, server: 198.51.100.161, port: 1080}
  - {name: ${tag('skip')}, type: http, server: 198.51.100.162, port: 3128}
  - {name: ${tag('b')}, type: socks5, server: 198.51.100.163, port: 1080}`);
    await expect(page.getByTestId('exit-batch-save')).toContainText('已选 3 条');
    await page.getByTestId('exit-batch-row-1').locator('.el-checkbox').click();
    await page.getByLabel('第 1 条名称', { exact: true }).fill(tag('edited'));
    await page.getByLabel('第 1 条地区', { exact: true }).fill('jp');
    await page.getByLabel('第 3 条地区', { exact: true }).fill('sg');
    await dialog.getByLabel(/统一填入供应商名称/).fill(tag('provider'));
    const resp = await clickAndRead(page, 'exit-batch-save', 'POST', 'exit-endpoints/batch');
    const batch: { created_count: number; endpoint_ids: string[] } = (await resp.json()).data;
    const exits = batch.endpoint_ids.map((id) => remember('exit-endpoints', id));
    expect(batch.created_count).toBe(2);
    await expect(dialog).toBeHidden();
    for (const id of exits) await expect(page.getByTestId('quick-exit-option-' + id).locator('input')).toBeChecked();
    await expect(page.getByTestId('quick-line-entry')).toContainText(tag('entry'));
    await page.getByTestId('quick-save-line').click();
    await expect(page.getByTestId('quick-result')).toBeVisible();
    const lineIds = (await page.getByTestId('quick-result').getAttribute('data-resource-id'))!.split(',');
    for (const id of lineIds) remember('access-entry-exit-bindings', id);
    expect(lineIds).toHaveLength(2);
    await finish(page);

    const groupPath = 'line-groups/' + group + '/binding-nodes';
    const planPath = 'plans/' + plan + '/line-groups';
    await checkDiagnostics(page, tag('entry'), 'group', lineIds);
    await page.getByTestId('quick-fix-group').click();
    await select(page, 'quick-group-target', tag('group'));
    const groupForm = page.getByTestId('quick-group-form');
    for (const id of lineIds) await expect(groupForm.locator(`input[value="${id}"]`)).toBeChecked();
    await keepOnly(groupForm, lineIds);
    await clickAndRead(page, 'quick-save-group', 'PUT', groupPath);
    await finish(page);

    await checkDiagnostics(page, tag('entry'), 'plan', [group]);
    await page.getByTestId('quick-fix-plan').click();
    await select(page, 'quick-plan-target', tag('plan'));
    const planForm = page.getByTestId('quick-plan-form');
    await expect(planForm.locator(`input[value="${group}"]`)).toBeChecked();
    await keepOnly(planForm, [group]);
    const rate = page.getByRole('spinbutton', { name: tag('group') + '计费倍率' });
    await rate.fill('1.5'); await rate.blur();
    await clickAndRead(page, 'quick-save-plan', 'PUT', planPath);
    await finish(page);
    const findPlan = async () => {
      const data = await api(page, 'plans');
      return (data.plans ?? data.items ?? data).find((item: { id: string }) => item.id === plan);
    };
    const updated = await findPlan();
    expect(updated.line_groups).toMatchObject([{ line_group_id: group, billing_multiplier: 1.5 }]);
    expect(updated.duration_days).toBe(7);
    expect(updated.traffic_limit_bytes).toBe(1073741824);

    await page.getByTestId('quick-task-group').click();
    await select(page, 'quick-group-target', tag('group'));
    await keepOnly(groupForm, lineIds.slice(1));
    await clickAndRead(page, 'quick-save-group', 'PUT', groupPath);
    await finish(page);
    const info = await api(page, 'access-routing');
    const saved = info.line_groups.find((item: { id: string }) => item.id === group);
    expect(saved.binding_node_ids).toEqual(lineIds.slice(1));
    expect(saved.country_code).toBe('JP');
    await expect(page.getByTestId('quick-fix-group')).toBeVisible();

    await page.getByTestId('quick-task-plan').click();
    await select(page, 'quick-plan-target', tag('plan'));
    await expect(rate).toHaveValue('1.5');
    await keepOnly(planForm, []);
    await clickAndRead(page, 'quick-save-plan', 'PUT', planPath);
    await finish(page);
    expect((await findPlan()).line_groups).toEqual([]);
    expect(unexpected).toEqual([]);
  } finally {
    const failed: string[] = [];
    for (const path of created.reverse()) {
      try { await api(page, path, 'DELETE'); }
      catch { failed.push(path.split('/')[0]); }
    }
    expect(failed, 'cleanup of owned isolated records').toEqual([]);
  }
});
