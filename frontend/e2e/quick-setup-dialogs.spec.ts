// 前端彈窗契約測試：所有 API 都是測試 doubles，不代表真後端、SSH、協議或出網驗收。
// 只允許目前 loopback 前端 origin；未列出的 API 不得 fallback 到任何後端。
import { expect, test, type Locator, type Page } from '@playwright/test';
import { mockAdminSession } from './helpers/smoke';

type Row = Record<string, any>;
type Write = { method: string; path: string; body: Row };

async function uiFixtures(page: Page, baseURL: string | undefined) {
  expect(baseURL, 'Explicit loopback frontend URL').toBeTruthy();
  const origin = new URL(baseURL!).origin;
  expect(new URL(origin).hostname).toBe('127.0.0.1');
  expect(['18080', '18443', '18887', '19090']).not.toContain(new URL(origin).port);
  await mockAdminSession(page);
  const writes: Write[] = [], unexpected: string[] = [], errors: string[] = [];
  const nodes: Row[] = [{ id: 'ui-node', name: 'UI 測試節點', public_host: '192.0.2.10', ip_direct_address: '192.0.2.10', public_port: 443, domains: [], enabled: true, config_synced: true }];
  const entries: Row[] = [{ id: 'ui-entry', access_node_id: 'ui-node', access_node_name: 'UI 測試節點', name: 'UI 既有入口', listen_host: '192.0.2.10', listen_port: 443, protocol: 'vless', transport: 'tcp', security: 'reality', server_name: 'www.cloudflare.com', enabled: true, sort_weight: 0 }];
  const resources: Row[] = [1, 2].map(n => ({ id: `ui-resource-${n}`, name: `UI 出口 ${n}`, ownership: 'third_party', access_node_id: null, enabled: true, region_code: 'US' }));
  const exits: Row[] = [1, 2].map(n => ({ id: `ui-exit-${n}`, exit_resource_id: `ui-resource-${n}`, name: `UI 出口 ${n}`, host: `192.0.2.${20 + n}`, port: 2440 + n, outbound_type: 'vless', outbound_config: { uuid: '00000000-0000-4000-8000-000000000001', security: 'tls', server_name: 'fixture.example.test' }, stream_config: {}, probe_config: {}, enabled: true, exit_resource_enabled: true }));
  const bindings: Row[] = [{ id: 'ui-binding-old', access_entry_id: 'ui-entry', access_entry_name: 'UI 既有入口', access_node_id: 'ui-node', exit_endpoint_id: 'ui-exit-2', exit_endpoint_name: 'UI 出口 2', name: 'UI 原有綁定', enabled: true, sort_weight: 0, remark: 'fixture note' }];
  const groups: Row[] = [{ id: 'ui-group', name: 'UI 既有分組', enabled: true, binding_node_ids: ['ui-binding-old'], sort_weight: 0 }];
  const plans: Row[] = [{ id: 'ui-plan', name: 'UI 既有套餐', enabled: true, traffic_limit_bytes: 10737418240, rate_limit_bps: 0, billing_multiplier: 1, price_cents: 100, currency: 'USDT', duration_days: 30, line_groups: [], default_line_group_id: null }];
  let serial = 0;
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url());
    if (url.origin !== origin) { unexpected.push('external origin blocked'); await route.abort(); return; }
    if (!url.pathname.startsWith('/api/')) { await route.continue(); return; }
    const method = request.method(), path = url.pathname;
    const reply = async (data: unknown) => route.fulfill({ json: { success: true, data } });
    if (method === 'GET') {
      if (path === '/api/admin/access-routing') { await reply({ access_nodes: nodes, access_lines: [], exit_pools: [], line_groups: groups }); return; }
      if (path === '/api/admin/access-entries') { await reply({ access_entries: entries }); return; }
      if (path === '/api/admin/access-entry-exit-bindings') { await reply({ bindings }); return; }
      if (path === '/api/admin/exit-resources') { await reply({ exit_resources: resources }); return; }
      if (path === '/api/admin/exit-endpoints') { await reply({ exit_endpoints: exits.map(e => ({ ...e, exit_resource_name: resources.find(r => r.id === e.exit_resource_id)?.name })) }); return; }
      if (path === '/api/admin/plans') { await reply({ plans }); return; }
      if (path === '/api/admin/deployment-tasks') { await reply({ items: [] }); return; }
      if (path === '/api/sales-landing') { await reply({ portal_features: {} }); return; }
      if (path === '/api/auth/security') { await reply({ captcha_enabled: false }); return; }
    } else {
      const body = request.postDataJSON() as Row;
      writes.push({ method, path, body: structuredClone(body) });
      if (method === 'POST' && path === '/api/admin/access-entries') {
        const entry = { ...body, id: `ui-entry-new-${++serial}` }; entries.push(entry); await reply({ id: entry.id }); return;
      }
      if (method === 'POST' && path === '/api/admin/exit-resources') {
        const resource = { ...body, id: `ui-resource-new-${++serial}` }; resources.push(resource); await reply({ id: resource.id }); return;
      }
      if (method === 'POST' && path === '/api/admin/exit-endpoints') {
        const endpoint = { ...body, id: `ui-exit-new-${++serial}`, exit_resource_enabled: true }; exits.push(endpoint); await reply({ id: endpoint.id }); return;
      }
      if (method === 'POST' && path === '/api/admin/exit-endpoints/batch') {
        const endpoint_ids: string[] = [], resource_ids: string[] = [];
        for (const item of body.items) {
          const resource = { ...item, id: 'ui-resource-batch-' + (++serial), name: item.resource_name };
          const endpoint = { ...item, id: 'ui-exit-batch-' + serial, exit_resource_id: resource.id, name: resource.name, exit_resource_enabled: true };
          resources.push(resource); exits.push(endpoint); resource_ids.push(resource.id); endpoint_ids.push(endpoint.id);
        }
        await reply({ created_count: endpoint_ids.length, endpoint_ids, resource_ids }); return;
      }
      const entryBinding = path.match(/^\/api\/admin\/access-entries\/([^/]+)\/exit-bindings$/);
      if (method === 'POST' && entryBinding) {
        const binding = { ...body, id: `ui-binding-new-${++serial}`, access_entry_id: entryBinding[1] }; bindings.push(binding); await reply({ id: binding.id }); return;
      }
      if (method === 'PUT' && path === '/api/admin/line-groups/ui-group/binding-nodes') { groups[0].binding_node_ids = [...body.binding_node_ids]; await reply({}); return; }
      if (method === 'PUT' && path === '/api/admin/plans/ui-plan/line-groups') { plans[0].line_groups = structuredClone(body.line_groups); plans[0].default_line_group_id = body.default_line_group_id; await reply({}); return; }
    }
    unexpected.push(`${method} ${path}`);
    await route.fulfill({ status: 501, json: { success: false, message: 'Unspecified UI fixture API; no backend fallback' } });
  });
  await page.goto('/admin/quick-setup');
  await expect(page.getByTestId('quick-task-line')).toBeEnabled();
  return { writes, unexpected, errors, entries, exits, bindings, groups, plans };
}

function field(scope: Locator, label: string) {
  return scope.locator('.el-form-item').filter({ hasText: new RegExp(`^${label}`) }).first();
}
async function choose(page: Page, select: Locator, name: string) {
  await select.click();
  const option = page.getByRole('option').filter({ hasText: name });
  await expect(option).toHaveCount(1); await option.click();
}
async function lineDraft(page: Page) {
  await page.getByTestId('quick-task-line').click();
  await choose(page, page.getByTestId('quick-line-entry'), 'UI 既有入口');
  await page.getByTestId('quick-line-name').fill('UI 保留中的線路草稿');
  for (const id of ['ui-exit-1', 'ui-exit-2']) await page.getByTestId(`quick-exit-option-${id}`).click();
}
async function expectDraft(page: Page, selectedEntry = 'UI 既有入口') {
  await expect(page.getByRole('dialog', { name: '设置线路', exact: true })).toBeVisible();
  await expect(page.getByTestId('quick-line-name')).toHaveValue('UI 保留中的線路草稿');
  await expect(page.getByTestId('quick-line-entry')).toContainText(selectedEntry);
  for (const id of ['ui-exit-1', 'ui-exit-2']) await expect(page.getByTestId(`quick-exit-option-${id}`).locator('input')).toBeChecked();
}
async function addInlineExit(page: Page) {
  await page.getByTestId('quick-inline-exit').click();
  const dialog = page.getByRole('dialog', { name: '新增统一出口', exact: true });
  await field(dialog, '粘贴分享链接').locator('textarea').fill('vless://00000000-0000-4000-8000-000000000003@192.0.2.61:443?encryption=none&security=tls&sni=fixture.example.test&type=tcp#UI-new-exit');
  await dialog.getByRole('button', { name: '识别并预填', exact: true }).click();
  await dialog.getByTestId('quick-exit-save').click();
  await expect(dialog).toBeHidden();
}
async function noHorizontalOverflow(page: Page) {
  await expect(page.locator('.dialog-fade-enter-active, .dialog-fade-leave-active')).toHaveCount(0);
  const violations = await page.evaluate(() => {
    const visible = (e: Element) => e.getClientRects().length > 0;
    const result: unknown[] = [];
    if (document.documentElement.scrollWidth > innerWidth + 1) result.push({ element: 'document', width: document.documentElement.scrollWidth });
    for (const e of document.querySelectorAll('[role="dialog"]')) {
      if (!visible(e)) continue;
      const b = e.getBoundingClientRect();
      const title = e.getAttribute('aria-label') || document.getElementById(e.getAttribute('aria-labelledby') || '')?.textContent || 'dialog';
      if (b.left < -1 || b.right > innerWidth + 1 || e.scrollWidth > e.clientWidth + 1) result.push({ title, element: 'dialog', left: b.left, right: b.right, scroll: e.scrollWidth, client: e.clientWidth });
      const body = e.querySelector('.el-dialog__body');
      // ElRow's negative 8px gutter may paint inside dialog padding with
      // overflow:visible; that is not a horizontal scrollbar or clipped input.
      if (body && ['auto', 'scroll'].includes(getComputedStyle(body).overflowX) && body.scrollWidth > body.clientWidth + 1) result.push({ title, element: 'scrollable dialog body', scroll: body.scrollWidth, client: body.clientWidth });
      for (const control of e.querySelectorAll('input, textarea, button, .el-select, .el-input-number')) {
        if (!visible(control)) continue;
        const c = control.getBoundingClientRect();
        if (c.left < b.left - 1 || c.right > b.right + 1) result.push({ title, element: 'control outside dialog', tag: control.tagName, left: c.left, right: c.right });
      }
    }
    return result;
  });
  expect(violations, '390px dialog/body must fit without horizontal scrolling').toEqual([]);
}

test.describe('简易模式弹窗：仅前端 mock API 契约（非真实后端验收）', () => {
  test('六个卡片都打开对话框；关闭、ESC及取消没有 inline 残留或写入', async ({ page, baseURL }) => {
    const fixture = await uiFixtures(page, baseURL);
    const tasks = [
      ['node', ''], ['entry', '入口管理'], ['exit', '出口管理'],
      ['line', '设置线路'], ['group', '加入分组'], ['plan', '套餐与授权'],
    ];
    for (let i = 0; i < tasks.length; i++) {
      const [id, title] = tasks[i]; await page.getByTestId(`quick-task-${id}`).click();
      const dialog = title ? page.getByRole('dialog', { name: title, exact: true }) : page.getByRole('dialog');
      await expect(dialog).toBeVisible(); await expect(dialog).toHaveAttribute('role', 'dialog');
      if (i % 3 === 0) await page.keyboard.press('Escape');
      else if (i % 3 === 1) await dialog.locator('.el-dialog__headerbtn').click();
      else if (id === 'node') await dialog.getByRole('button', { name: '取消', exact: true }).click();
      else await page.getByTestId('quick-cancel-task').click();
      await expect(page.getByRole('dialog')).toHaveCount(0);
      await expect(page.locator('.quick-panel')).toHaveCount(0);
      for (const form of ['line', 'group', 'plan']) await expect(page.getByTestId(`quick-${form}-form`)).toHaveCount(0);
    }
    expect(fixture.writes).toEqual([]); expect(fixture.unexpected).toEqual([]); expect(fixture.errors).toEqual([]);
  });

  test('线路子窗取消或保存均回原草稿，保留入口与多选出口', async ({ page, baseURL }) => {
    const fixture = await uiFixtures(page, baseURL); await lineDraft(page);
    await page.getByTestId('quick-inline-entry').click();
    let child = page.getByRole('dialog', { name: '建立入口', exact: true });
    await field(child, '入口名称').locator('input').fill('UI 取消入口');
    await child.getByRole('button', { name: '取消', exact: true }).click(); await expect(child).toBeHidden(); await expectDraft(page);
    await page.getByTestId('quick-inline-exit').click(); child = page.getByRole('dialog', { name: '新增统一出口', exact: true });
    await field(child, '出口名称').locator('input').fill('UI 取消出口'); await page.keyboard.press('Escape');
    await expect(child).toBeHidden(); await expectDraft(page); expect(fixture.writes).toEqual([]);
    await page.getByTestId('quick-inline-entry').click(); child = page.getByRole('dialog', { name: '建立入口', exact: true });
    await field(child, '入口名称').locator('input').fill('UI 新增入口');
    await field(child, '监听端口').locator('input').fill('9443');
    await child.getByRole('button', { name: '保存', exact: true }).click(); await expect(child).toBeHidden(); await expectDraft(page, 'UI 新增入口');
    await addInlineExit(page); await expectDraft(page, 'UI 新增入口');
    const added = fixture.exits.find(e => e.name === 'UI-new-exit'); expect(added).toBeTruthy();
    await expect(page.getByTestId(`quick-exit-option-${added!.id}`).locator('input')).toBeChecked();
    expect(fixture.writes.map(w => w.path)).toEqual(['/api/admin/access-entries', '/api/admin/exit-resources', '/api/admin/exit-endpoints']);
    await page.getByTestId('quick-cancel-task').click(); await expect(page.getByRole('dialog')).toHaveCount(0);
    expect(fixture.unexpected).toEqual([]); expect(fixture.errors).toEqual([]);
  });

  test('修改绑定子窗往返保留模式、目标与锁定入口', async ({ page, baseURL }) => {
    const fixture = await uiFixtures(page, baseURL); await page.getByTestId('quick-task-line').click();
    await page.getByRole('radio', { name: '修改绑定', exact: true }).locator('xpath=ancestor::label[1]').click();
    await choose(page, page.getByTestId('quick-binding-target'), 'UI 原有綁定');
    await page.getByTestId('quick-inline-exit').click();
    await expect(page.getByRole('dialog', { name: '新增统一出口', exact: true })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog')).toHaveCount(1);
    await expect(page.getByRole('radio', { name: '修改绑定', exact: true })).toBeChecked();
    await expect(page.getByTestId('quick-binding-target')).toContainText('UI 原有綁定');
    await expect(page.getByTestId('quick-line-entry').locator('input[role="combobox"]')).toBeDisabled();
    expect(fixture.writes).toEqual([]);
    await addInlineExit(page);
    await expect(page.getByRole('radio', { name: '修改绑定', exact: true })).toBeChecked();
    await expect(page.getByTestId('quick-binding-target')).toContainText('UI 原有綁定');
    await expect(page.getByTestId('quick-line-entry').locator('input[role="combobox"]')).toBeDisabled();
    await expect(page.getByTestId('quick-line-name')).toHaveValue('UI 原有綁定');
    await expect(page.getByTestId('quick-line-exit')).toContainText('UI-new-exit');
    await page.getByTestId('quick-cancel-task').click();
    expect(fixture.writes.map(w => w.path)).toEqual(['/api/admin/exit-resources', '/api/admin/exit-endpoints']);
    expect(fixture.unexpected).toEqual([]); expect(fixture.errors).toEqual([]);
  });

  test('线路保存结果modal串接分组与套餐，完成后仍可独立进入', async ({ page, baseURL }) => {
    const fixture = await uiFixtures(page, baseURL);
    await page.getByTestId('quick-task-line').click(); await page.getByTestId('quick-line-name').fill('UI 串接線路'); await page.getByTestId('quick-exit-option-ui-exit-1').click();
    await page.getByTestId('quick-save-line').click();
    await expect(page.getByRole('dialog', { name: '绑定线路已保存', exact: true })).toBeVisible();
    const result = page.getByTestId('quick-result'); await expect(result).toBeVisible();
    const id = await result.getAttribute('data-resource-id'); expect(id).toMatch(/^ui-binding-new-/);
    await page.getByTestId('quick-continue').click(); await expect(page.getByRole('dialog', { name: '加入分组', exact: true })).toBeVisible();
    await expect(page.locator(`.quick-options input[value="${id}"]`)).toBeChecked();
    await page.getByTestId('quick-save-group').click(); await expect(page.getByRole('dialog', { name: '分组成员已保存', exact: true })).toBeVisible();
    await page.getByTestId('quick-continue').click(); await expect(page.getByRole('dialog', { name: '套餐与授权', exact: true })).toBeVisible();
    await page.getByTestId('quick-save-plan').click(); await expect(page.getByRole('dialog', { name: '套餐分组授权已保存', exact: true })).toBeVisible();
    await page.getByTestId('quick-finish').click(); await expect(page.getByRole('dialog')).toHaveCount(0);
    expect(fixture.groups[0].binding_node_ids).toEqual(['ui-binding-old', id]);
    expect(fixture.plans[0].line_groups).toEqual([{ line_group_id: 'ui-group', billing_multiplier: 1 }]);
    expect(fixture.writes.map(w => w.path)).toEqual(['/api/admin/access-entries/ui-entry/exit-bindings', '/api/admin/line-groups/ui-group/binding-nodes', '/api/admin/plans/ui-plan/line-groups']);
    const count = fixture.writes.length;
    for (const task of ['group', 'plan']) { await page.getByTestId(`quick-task-${task}`).click(); await expect(page.getByTestId(`quick-${task}-form`)).toBeVisible(); await page.keyboard.press('Escape'); await expect(page.getByRole('dialog')).toHaveCount(0); }
    expect(fixture.writes).toHaveLength(count); expect(fixture.unexpected).toEqual([]); expect(fixture.errors).toEqual([]);
  });

  test('390px父子modal均不横向溢出，ESC先关闭子窗保留父草稿', async ({ page, baseURL }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const fixture = await uiFixtures(page, baseURL);
    for (const task of ['node', 'entry', 'exit', 'group', 'plan']) {
      await page.getByTestId(`quick-task-${task}`).click(); await expect(page.getByRole('dialog')).toBeVisible(); await noHorizontalOverflow(page);
      if (task === 'entry' || task === 'exit' || task === 'plan') {
        await page.getByTestId(`quick-${task}-new`).click(); await expect(page.getByRole('dialog')).toHaveCount(2); await expect(page.getByRole('dialog').last()).toBeVisible(); await noHorizontalOverflow(page);
        await page.keyboard.press('Escape'); await expect(page.getByRole('dialog')).toHaveCount(1); await expect(page.getByTestId('quick-task-dialog')).toBeVisible(); await noHorizontalOverflow(page);
      }
      await page.keyboard.press('Escape'); await expect(page.getByRole('dialog')).toHaveCount(0);
    }
    await lineDraft(page); await noHorizontalOverflow(page);
    for (const child of ['entry', 'exit']) {
      await page.getByTestId(`quick-inline-${child}`).click(); await expect(page.getByRole('dialog')).toHaveCount(2); await expect(page.getByRole('dialog').last()).toBeVisible(); await noHorizontalOverflow(page);
      await page.keyboard.press('Escape'); await expect(page.getByRole('dialog')).toHaveCount(1); await expectDraft(page); await noHorizontalOverflow(page);
    }
    await page.keyboard.press('Escape'); await expect(page.getByRole('dialog')).toHaveCount(0); await noHorizontalOverflow(page);
    expect(fixture.writes).toEqual([]); expect(fixture.unexpected).toEqual([]); expect(fixture.errors).toEqual([]);
  });
});

test('批量勾选保存后带回所有新增出口，保留已有草稿，手机无横溢', async ({ page, baseURL }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const fixture = await uiFixtures(page, baseURL);
  await lineDraft(page);
  await page.getByTestId('quick-inline-exit').click();
  const dialog = page.getByRole('dialog', { name: '新增统一出口', exact: true });
  await field(dialog, '粘贴分享链接').locator('textarea').fill(`proxies:
  - {name: a, type: socks5, server: 192.0.2.60, port: 3128}
  - {name: b, type: http, server: 192.0.2.61, port: 3128}
  - {name: c, type: socks5, server: 192.0.2.62, port: 1080}`);
  await expect(page.getByTestId('exit-batch-save')).toContainText('已选 3 条');
  await page.getByTestId('exit-batch-row-1').locator('.el-checkbox').click();
  await page.getByLabel('第 1 条名称', { exact: true }).fill('UI-one');
  await page.getByLabel('第 1 条地区', { exact: true }).fill('jp');
  await field(dialog, '统一填入供应商名称').locator('input').fill('UI');
  await expect(page.getByTestId('exit-batch-save')).toContainText('已选 2 条');
  await noHorizontalOverflow(page);
  await page.getByTestId('exit-batch-save').click();
  await expect(dialog).toBeHidden();
  await expectDraft(page);
  for (const id of [1, 2]) await expect(page.getByTestId(`quick-exit-option-ui-exit-batch-${id}`).locator('input')).toBeChecked();
  expect(fixture.writes).toHaveLength(1);
  expect(fixture.writes[0].body.items).toMatchObject([
    { resource_name: 'UI-one', region_code: 'JP', provider_name: 'UI' }, { resource_name: 'c', provider_name: 'UI' },
  ]);
});

test('断链提示预选，授权倍率可改，取消原分组成员生效', async ({ page, baseURL }) => {
  const fixture = await uiFixtures(page, baseURL);
  await page.getByTestId('quick-fix-plan').click();
  const group = page.locator('.quick-options input[value="ui-group"]');
  await expect(group).toBeChecked();
  const rate = page.getByRole('spinbutton', { name: /计费倍率/ });
  await rate.fill('1.5');
  await rate.blur();
  await page.getByTestId('quick-save-plan').click();
  await page.getByTestId('quick-finish').click();
  expect(fixture.plans[0].line_groups).toEqual([{ line_group_id: 'ui-group', billing_multiplier: 1.5 }]);
  await expect(page.getByTestId('quick-fix-plan')).toHaveCount(0);
  await page.getByTestId('quick-task-group').click();
  const member = page.locator('.quick-options input[value="ui-binding-old"]');
  await expect(member).toBeChecked();
  await member.locator('..').click();
  await page.getByTestId('quick-save-group').click();
  await page.getByTestId('quick-finish').click();
  expect(fixture.groups[0].binding_node_ids).toEqual([]);
  await page.getByTestId('quick-fix-group').click();
  await expect(member).toBeChecked();
  await page.getByTestId('quick-cancel-task').click();
  expect(fixture.groups[0].binding_node_ids).toEqual([]);
  expect(fixture.unexpected).toEqual([]); expect(fixture.errors).toEqual([]);
});
