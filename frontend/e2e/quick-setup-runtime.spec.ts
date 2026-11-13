// 真 API 弹窗保存验收：只允许隔离数据库、无 Worker/Agent 的 loopback 环境，不 mock API。
// 不执行 SSH、协议连通或出网矩阵；这些范围已有独立实机证据。
import { expect, test, type Locator, type Page } from '@playwright/test';
import { login, runtimeAuth } from './runtime/runtime-api';

test.use({ trace: 'off', screenshot: 'off', video: 'off', serviceWorkers: 'block' });

function field(scope: Locator, label: string) {
  return scope.locator('.el-form-item').filter({ hasText: new RegExp(`^${label}`) }).first();
}

async function choose(page: Page, select: Locator, name: string) {
  await select.click();
  await page.getByRole('option').filter({ hasText: name }).last().click();
}

async function taskDialog(page: Page, title: string) {
  const dialog = page.getByRole('dialog', { name: title, exact: true });
  await expect(dialog).toBeVisible();
  await expect(page.getByTestId('quick-task-dialog')).toBeVisible();
  await expect(dialog.getByTestId('quick-cancel-task')).toBeVisible();
  await expect(page.locator('.quick-panel')).toHaveCount(0);
  return dialog;
}

async function resultIds(page: Page, title: string, hasNext = true) {
  const dialog = page.getByRole('dialog', { name: title, exact: true });
  await expect(dialog).toBeVisible();
  const result = dialog.getByTestId('quick-result');
  await expect(result).toBeVisible();
  await expect(result).toHaveAttribute('data-resource-id', /.+/);
  await expect(dialog.getByTestId('quick-finish')).toBeVisible();
  if (hasNext) await expect(dialog.getByTestId('quick-continue')).toBeEnabled();
  else await expect(dialog.getByTestId('quick-continue')).toHaveCount(0);
  for (const form of ['line', 'group', 'plan']) await expect(page.getByTestId(`quick-${form}-form`)).toHaveCount(0);
  return (await result.getAttribute('data-resource-id'))!.split(',');
}

async function atHome(page: Page) {
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.locator('.quick-panel')).toHaveCount(0);
  for (const form of ['line', 'group', 'plan']) await expect(page.getByTestId(`quick-${form}-form`)).toHaveCount(0);
}

async function saveViaApi(page: Page, method: string, path: string, save: () => Promise<unknown>) {
  const pending = page.waitForResponse((response) => response.request().method() === method
    && new URL(response.url()).pathname === path);
  await save();
  const response = await pending;
  expect(response.ok(), `${method} ${path} saved through the real API`).toBe(true);
  return response;
}

async function api(page: Page, path: string, method = 'GET', body?: unknown): Promise<any> {
  const result = await page.evaluate(async ({ path, method, body }) => {
    const session = JSON.parse(localStorage.getItem('xrayc.session') || '{}');
    const response = await fetch(path, {
      method, credentials: 'include',
      headers: { Authorization: `Bearer ${session.accessToken}`, 'Content-Type': 'application/json', 'X-XrayC-CSRF': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return { status: response.status, value: response.status === 204 ? null : await response.json() };
  }, { path, method, body });
  expect(result.status, `${method} ${path}`).toBeGreaterThanOrEqual(200);
  expect(result.status, `${method} ${path}`).toBeLessThan(300);
  return result.value?.data ?? result.value;
}

function items(value: any, ...keys: string[]): any[] {
  if (Array.isArray(value)) return value;
  for (const key of keys) if (Array.isArray(value?.[key])) return value[key];
  throw new Error('Expected collection in real API response');
}

test('简易模式：真实 API 串联、独立操作及既有成员授权保留', async ({ page, context, request, baseURL }) => {
  test.setTimeout(300_000);
  page.setDefaultTimeout(20_000);
  page.setDefaultNavigationTimeout(30_000);
  expect(process.env.E2E_QUICK_SETUP_ISOLATED, 'Explicit isolated-environment opt-in').toBe('1');
  expect(baseURL, 'Explicit isolated loopback URL').toBeTruthy();
  const origin = new URL(baseURL!).origin;
  expect(['127.0.0.1', 'localhost', '[::1]']).toContain(new URL(origin).hostname);
  const blockedOrigins: string[] = [];
  await context.route('**/*', async (route) => {
    const requestedOrigin = new URL(route.request().url()).origin;
    if (requestedOrigin !== origin) { blockedOrigins.push(requestedOrigin); await route.abort(); return; }
    await route.continue(); // 真 API 透传；禁止 fixture 或任何其他后端 fallback。
  });
  const marker = await request.get('/__quick-isolation', { maxRedirects: 0 });
  expect(marker.ok()).toBe(true);
  expect(new URL(marker.url()).origin).toBe(origin);
  expect(await marker.json()).toEqual({ isolated: true, worker: false, agent: false });
  expect(Boolean(runtimeAuth.adminAccount && runtimeAuth.adminPassword), 'Private admin credentials provided').toBe(true);

  const errors: string[] = [];
  page.on('pageerror', () => errors.push('browser runtime error'));
  await login(page, '/admin/login', runtimeAuth.adminAccount, runtimeAuth.adminPassword, /\/overview(?:[/?#]|$)/);
  await page.goto('/admin/quick-setup');
  await expect(page.getByTestId('quick-task-node')).toBeEnabled();
  for (const module of ['node', 'entry', 'exit', 'line', 'group', 'plan']) {
    await expect(page.getByTestId(`quick-task-${module}`)).toHaveAttribute('aria-haspopup', 'dialog');
  }
  const suffix = process.env.E2E_QUICK_SETUP_SUFFIX || Date.now().toString(36);
  const name = (part: string) => `quick-e2e-${part}-${suffix}`;
  if (process.env.E2E_QUICK_SETUP_RESUME_FINAL_CONTINUE === '1') {
    // 仅续跑已保存的最后一条绑定，不重复节点、入口、出口、分组或套餐的成功步骤。
    expect(Boolean(process.env.E2E_QUICK_SETUP_SUFFIX), 'Final continuation resume requires the original suffix').toBe(true);
    const savedBindings = items(await api(page, '/api/admin/access-entry-exit-bindings'), 'bindings', 'access_entry_exit_bindings', 'items');
    const ownUpdatedBindings = savedBindings.filter((binding) => binding.name === name('line-updated'));
    expect(ownUpdatedBindings).toHaveLength(1);
    const editedBinding = ownUpdatedBindings[0];
    await page.getByTestId('quick-task-line').click();
    await taskDialog(page, '设置线路');
    await page.getByRole('radio', { name: '修改绑定', exact: true }).locator('..').click();
    await choose(page, page.getByTestId('quick-binding-target'), name('line-updated'));
    await expect(page.getByTestId('quick-line-entry').locator('input[role="combobox"]')).toBeDisabled();
    await expect(page.getByTestId('quick-line-name')).toHaveValue(name('line-updated'));
    const response = await saveViaApi(page, 'PUT', `/api/admin/access-entry-exit-bindings/${editedBinding.id}`,
      () => page.getByTestId('quick-save-line').click());
    const payload = response.request().postDataJSON();
    expect(payload).toEqual({
      exit_endpoint_id: editedBinding.exit_endpoint_id,
      name: editedBinding.name,
      enabled: editedBinding.enabled,
      sort_weight: editedBinding.sort_weight,
      remark: editedBinding.remark ?? '',
    });
    expect(await resultIds(page, '绑定线路已保存')).toEqual([editedBinding.id]);
    const control = await api(page, '/api/admin/access-routing');
    const groups = items(control, 'line_groups', 'lineGroups');
    const expectedGroup = groups.find((group) => group.binding_node_ids.includes(editedBinding.id));
    expect(Boolean(expectedGroup), 'An existing group contains the saved binding').toBe(true);
    await page.getByTestId('quick-continue').click();
    await taskDialog(page, '加入分组');
    await expect(page.getByTestId('quick-group-target')).toContainText(expectedGroup.name);
    await expect(page.locator(`.quick-options input[value="${editedBinding.id}"]`)).toBeChecked();
    await expect(page.locator(`.quick-options input[value="${editedBinding.id}"]`)).toBeDisabled();
    await page.getByTestId('quick-cancel-task').click();
    await atHome(page);
    expect(blockedOrigins, 'No requests left the isolated frontend/API origin').toEqual([]);
    expect(errors).toEqual([]);
    return;
  }
  let dialog: Locator;
  let nodeId = process.env.E2E_QUICK_SETUP_RESUME_NODE_ID || '';
  let entryId = process.env.E2E_QUICK_SETUP_RESUME_ENTRY_ID || '';

  // 接入已有 Agent 只登记虚拟测试节点，不执行安装，也不自动创建入口或出口。
  if (nodeId && entryId) {
    // 仅在前半段已通过而后续测试定位失败时续跑，不重复创建已验证资源。
    const control = await api(page, '/api/admin/access-routing');
    expect(items(control, 'access_nodes', 'accessNodes').find((item) => item.id === nodeId)?.name).toBe(name('node'));
    const existing = items(await api(page, '/api/admin/access-entries'), 'entries', 'access_entries', 'items');
    expect(existing.find((item) => item.id === entryId)?.name).toBe(name('entry'));
    await page.getByTestId('quick-task-line').click();
    await taskDialog(page, '设置线路');
    await choose(page, page.getByTestId('quick-line-entry'), name('entry'));
  } else {
  await page.getByTestId('quick-task-node').click();
  await expect(page.getByRole('dialog', { name: '新增中转节点', exact: true })).toBeVisible();
  await expect(page.getByTestId('quick-task-dialog')).not.toBeVisible();
  await page.getByRole('button', { name: '接入已有 Agent', exact: true }).click();
  dialog = page.getByRole('dialog', { name: '接入已有 Agent', exact: true });
  await expect(dialog).toBeVisible();
  await dialog.getByPlaceholder('例如：香港中转 01').fill(name('node'));
  await dialog.getByPlaceholder(/公网 IP，例如/).fill('203.0.113.10');
  await dialog.getByPlaceholder('服务器安装 agent 成功后输出的节点鉴权码').fill(`isolated-no-agent-${suffix}`);
  await saveViaApi(page, 'POST', '/api/admin/access-nodes', () => dialog.getByRole('button', { name: '保存', exact: true }).click());
  await expect(dialog).not.toBeVisible();
  [nodeId] = await resultIds(page, '节点已登记');
  const registeredNodes = items(await api(page, '/api/admin/access-routing'), 'access_nodes', 'accessNodes');
  expect(registeredNodes.find((node) => node.id === nodeId)?.name).toBe(name('node'));
  const entriesBefore = items(await api(page, '/api/admin/access-entries'), 'entries', 'access_entries', 'items');
  expect(entriesBefore.some((entry) => entry.access_node_id === nodeId)).toBe(false);

  await page.getByTestId('quick-continue').click();
  await taskDialog(page, '入口管理');
  // 续接到入口后也可独立返回并重新打开卡片，不重复登记节点。
  await page.getByTestId('quick-cancel-task').click();
  await atHome(page);
  await page.getByTestId('quick-task-entry').click();
  await taskDialog(page, '入口管理');
  await page.getByTestId('quick-entry-new').click();
  dialog = page.getByRole('dialog', { name: '建立入口', exact: true });
  await expect(dialog).toBeVisible();
  await expect(page.getByRole('dialog', { name: '入口管理', exact: true })).toBeVisible();
  await field(dialog, '入口名称').locator('input').fill(name('entry'));
  await expect(field(dialog, '监听地址').locator('input')).toHaveValue('203.0.113.10');
  await saveViaApi(page, 'POST', '/api/admin/access-entries', () => dialog.getByRole('button', { name: '保存', exact: true }).click());
  await expect(dialog).not.toBeVisible();
  [entryId] = await resultIds(page, '入口设置已保存');
  const savedEntries = items(await api(page, '/api/admin/access-entries'), 'entries', 'access_entries', 'items');
  expect(savedEntries.find((entry) => entry.id === entryId)?.access_node_id).toBe(nodeId);
  await page.getByTestId('quick-continue').click();
  await taskDialog(page, '设置线路');
  await expect(page.getByTestId('quick-line-entry')).toContainText(name('entry'));
  }
  let third: any, ordinary: any, inlineEntry: any, bindingIds: string[];
  if (process.env.E2E_QUICK_SETUP_RESUME_AFTER_BINDINGS === '1') {
    const endpoints = items(await api(page, '/api/admin/exit-endpoints'), 'exit_endpoints', 'exitEndpoints', 'items');
    third = endpoints.find((item) => item.name === name('third'));
    ordinary = endpoints.find((item) => item.name === name('ordinary'));
    const entries = items(await api(page, '/api/admin/access-entries'), 'entries', 'access_entries', 'items');
    inlineEntry = entries.find((item) => item.name === name('inline-entry'));
    const bindings = items(await api(page, '/api/admin/access-entry-exit-bindings'), 'bindings', 'access_entry_exit_bindings', 'items');
    bindingIds = bindings.filter((item) => item.access_entry_id === inlineEntry.id && [third.id, ordinary.id].includes(item.exit_endpoint_id)).map((item) => item.id);
    expect(bindingIds).toHaveLength(2);
    await page.getByTestId('quick-cancel-task').click();
    await atHome(page);
    await page.getByTestId('quick-task-group').click();
    await taskDialog(page, '加入分组');
    await page.getByRole('radio', { name: '新增分组', exact: true }).locator('..').click();
    for (const id of bindingIds) await page.locator(`.quick-options .el-checkbox:has(input[value="${id}"])`).click();
  } else {
  await page.getByTestId('quick-line-name').fill(name('line'));

  // 临时新增第三方与普通自建出口，回到同一线路草稿并保留多选。
  const newExit = async (part: string, source: 'third' | 'ordinary', host: string) => {
    await page.getByTestId('quick-inline-exit').click();
    const exitDialog = page.getByRole('dialog', { name: '新增统一出口', exact: true });
    await expect(exitDialog).toBeVisible();
    await expect(page.getByRole('dialog', { name: '设置线路', exact: true })).toBeVisible();
    if (source === 'ordinary') await choose(page, field(exitDialog, '出口来源').locator('.el-select'), '普通自建上游');
    await field(exitDialog, '粘贴分享链接').locator('textarea').fill(
      `vless://00000000-0000-4000-8000-000000000001@${host}:443?encryption=none&security=tls&sni=example.com&type=tcp#${name(part)}`,
    );
    await exitDialog.getByRole('button', { name: '识别并预填', exact: true }).click();
    await expect(field(exitDialog, '出口名称').locator('input')).toHaveValue(name(part));
    await saveViaApi(page, 'POST', '/api/admin/exit-endpoints', () => exitDialog.getByTestId('quick-exit-save').click());
    await expect(exitDialog).not.toBeVisible();
    await taskDialog(page, '设置线路');
    await expect(page.getByTestId('quick-result')).toHaveCount(0);
    await expect(page.getByTestId('quick-line-name')).toHaveValue(name('line'));
    const endpoints = items(await api(page, '/api/admin/exit-endpoints'), 'exit_endpoints', 'exitEndpoints', 'items');
    const endpoint = endpoints.find((item) => item.name === name(part));
    expect(Boolean(endpoint), 'New endpoint saved through real API').toBe(true);
    await expect(page.getByTestId(`quick-exit-option-${endpoint.id}`).locator('input')).toBeChecked();
    return endpoint;
  };
  third = await newExit('third', 'third', '203.0.113.40');
  ordinary = await newExit('ordinary', 'ordinary', '203.0.113.50');
  await expect(page.getByTestId(`quick-exit-option-${third.id}`).locator('input')).toBeChecked();

  // 线路内新增入口：取消保留原草稿，保存后只替换本次入口选择，原有多选出口仍在。
  await page.getByTestId('quick-inline-entry').click();
  dialog = page.getByRole('dialog', { name: '建立入口', exact: true });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: '取消', exact: true }).click();
  await expect(dialog).not.toBeVisible();
  await taskDialog(page, '设置线路');
  await expect(page.getByTestId('quick-line-entry')).toContainText(name('entry'));
  await expect(page.getByTestId(`quick-exit-option-${third.id}`).locator('input')).toBeChecked();
  await expect(page.getByTestId(`quick-exit-option-${ordinary.id}`).locator('input')).toBeChecked();
  await expect(page.getByTestId('quick-line-name')).toHaveValue(name('line'));
  await page.getByTestId('quick-inline-entry').click();
  dialog = page.getByRole('dialog', { name: '建立入口', exact: true });
  await field(dialog, '入口名称').locator('input').fill(name('inline-entry'));
  await saveViaApi(page, 'POST', '/api/admin/access-entries', () => dialog.getByRole('button', { name: '保存', exact: true }).click());
  await expect(dialog).not.toBeVisible();
  await taskDialog(page, '设置线路');
  await expect(page.getByTestId('quick-result')).toHaveCount(0);
  await expect(page.getByTestId('quick-line-entry')).toContainText(name('inline-entry'));
  await expect(page.getByTestId('quick-line-name')).toHaveValue(name('line'));
  for (const endpoint of [third, ordinary]) await expect(page.getByTestId(`quick-exit-option-${endpoint.id}`).locator('input')).toBeChecked();
  const entriesWithInline = items(await api(page, '/api/admin/access-entries'), 'entries', 'access_entries', 'items');
  inlineEntry = entriesWithInline.find((entry) => entry.name === name('inline-entry'));
  expect(Boolean(inlineEntry), 'Inline entry saved through real API').toBe(true);
  expect(inlineEntry.access_node_id).toBe(nodeId);
  expect(inlineEntry.id).not.toBe(entryId);
  await saveViaApi(page, 'POST', `/api/admin/access-entries/${inlineEntry.id}/exit-bindings`, () => page.getByTestId('quick-save-line').click());
  bindingIds = await resultIds(page, '绑定线路已保存');
  expect(bindingIds.length).toBe(2);
  const bindings = items(await api(page, '/api/admin/access-entry-exit-bindings'), 'bindings', 'access_entry_exit_bindings', 'items');
  expect(bindings.filter((binding) => bindingIds.includes(binding.id)).every((binding) => binding.access_entry_id === inlineEntry.id)).toBe(true);

  await page.getByTestId('quick-continue').click();
  await taskDialog(page, '加入分组');
  }
  await taskDialog(page, '加入分组');
  for (const id of bindingIds) await expect(page.locator(`.quick-options input[value="${id}"]`)).toBeChecked();
  await page.getByRole('radio', { name: '新增分组', exact: true }).locator('..').click();
  await page.getByTestId('quick-group-name').fill(name('group'));
  await saveViaApi(page, 'POST', '/api/admin/line-groups', () => page.getByTestId('quick-save-group').click());
  const [groupId] = await resultIds(page, '分组成员已保存');
  await page.getByTestId('quick-continue').click();
  await taskDialog(page, '套餐与授权');
  await expect(page.locator(`.quick-options input[value="${groupId}"]`)).toBeChecked();
  await page.getByTestId('quick-plan-new').click();
  dialog = page.getByRole('dialog', { name: '新增套餐', exact: true });
  await expect(dialog).toBeVisible();
  await expect(page.getByRole('dialog', { name: '套餐与授权', exact: true })).toBeVisible();
  await field(dialog, '套餐名称').locator('input').fill(name('plan'));
  await field(dialog, '价格').locator('input').fill('9');
  await saveViaApi(page, 'POST', '/api/admin/plans', () => dialog.getByRole('button', { name: '创建套餐', exact: true }).click());
  await expect(dialog).not.toBeVisible();
  const [planId] = await resultIds(page, '套餐基本内容已保存');
  await page.getByTestId('quick-continue').click();
  await taskDialog(page, '套餐与授权');
  await expect(page.getByTestId('quick-plan-target')).toContainText(name('plan'));
  await expect(page.locator(`.quick-options input[value="${groupId}"]`)).toBeChecked();
  await saveViaApi(page, 'PUT', `/api/admin/plans/${planId}/line-groups`, () => page.getByTestId('quick-save-plan').click());
  expect(await resultIds(page, '套餐分组授权已保存', false)).toEqual([planId]);
  let control = await api(page, '/api/admin/access-routing');
  let groups = items(control, 'line_groups', 'lineGroups');
  expect(groups.find((group) => group.id === groupId).binding_node_ids.sort()).toEqual(bindingIds.sort());
  let plans = items(await api(page, '/api/admin/plans'), 'plans', 'items');
  let plan = plans.find((item) => item.id === planId);
  expect(plan.line_groups.some((group: any) => group.line_group_id === groupId)).toBe(true);

  // 既有套餐授权只追加组，不重置倍率、默认组或套餐内容。
  await api(page, `/api/admin/plans/${planId}/line-groups`, 'PUT', {
    line_groups: [{ line_group_id: groupId, billing_multiplier: 2.5 }], default_line_group_id: groupId,
  });
  plans = items(await api(page, '/api/admin/plans'), 'plans', 'items');
  const originalPlan = plans.find((item) => item.id === planId);
  await page.getByTestId('quick-finish').click();
  await atHome(page);
  await page.getByTestId('quick-task-group').click();
  await taskDialog(page, '加入分组');
  await page.getByRole('radio', { name: '新增分组', exact: true }).locator('..').click();
  await page.getByTestId('quick-group-name').fill(name('extra-group'));
  await saveViaApi(page, 'POST', '/api/admin/line-groups', () => page.getByTestId('quick-save-group').click());
  const [extraGroupId] = await resultIds(page, '分组成员已保存');
  await page.getByTestId('quick-continue').click();
  await taskDialog(page, '套餐与授权');
  await expect(page.locator(`.quick-options input[value="${extraGroupId}"]`)).toBeChecked();
  // 独立套餐卡片重新打开后保留本次授权选择，只保存一次真实授权。
  await page.getByTestId('quick-cancel-task').click();
  await atHome(page);
  await page.getByTestId('quick-task-plan').click();
  await taskDialog(page, '套餐与授权');
  await expect(page.locator(`.quick-options input[value="${extraGroupId}"]`)).toBeChecked();
  await choose(page, page.getByTestId('quick-plan-target'), name('plan'));
  await saveViaApi(page, 'PUT', `/api/admin/plans/${planId}/line-groups`, () => page.getByTestId('quick-save-plan').click());
  expect(await resultIds(page, '套餐分组授权已保存', false)).toEqual([planId]);
  plans = items(await api(page, '/api/admin/plans'), 'plans', 'items');
  plan = plans.find((item) => item.id === planId);
  expect(plan.default_line_group_id).toBe(groupId);
  expect(plan.line_groups.find((group: any) => group.line_group_id === groupId).billing_multiplier).toBe(2.5);
  expect(plan.line_groups.some((group: any) => group.line_group_id === extraGroupId)).toBe(true);
  for (const key of ['name', 'traffic_limit_bytes', 'rate_limit_bps', 'rate_limit_up_bps', 'rate_limit_down_bps', 'price_cents', 'currency', 'duration_days']) {
    expect(Object.prototype.hasOwnProperty.call(originalPlan, key), `Raw plan field ${key} exists`).toBe(true);
    expect(plan[key]).toEqual(originalPlan[key]);
  }

  // 修改绑定锁住原入口，普通自建出口的编辑使用通用接口且保留凭证。
  await page.getByTestId('quick-finish').click();
  await atHome(page);
  await page.getByTestId('quick-task-line').click();
  await taskDialog(page, '设置线路');
  await page.getByRole('radio', { name: '修改绑定', exact: true }).locator('..').click();
  await choose(page, page.getByTestId('quick-binding-target'), name('line'));
  await expect(page.getByTestId('quick-line-entry').locator('input[role="combobox"]')).toBeDisabled();
  await page.getByTestId('quick-inline-exit').click();
  dialog = page.getByRole('dialog', { name: '新增统一出口', exact: true });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: '取消', exact: true }).click();
  await expect(dialog).not.toBeVisible();
  await taskDialog(page, '设置线路');
  await expect(page.getByRole('radio', { name: '修改绑定', exact: true })).toBeChecked();
  await expect(page.getByTestId('quick-line-entry').locator('input[role="combobox"]')).toBeDisabled();
  await page.getByTestId('quick-cancel-task').click();
  await atHome(page);
  await page.getByTestId('quick-task-exit').click();
  await taskDialog(page, '出口管理');
  const row = page.locator('.quick-row').filter({ hasText: name('ordinary') });
  await row.getByRole('button', { name: '查看／编辑' }).click();
  dialog = page.getByRole('dialog', { name: '查看/编辑线路', exact: true });
  await expect(dialog).toBeVisible();
  // 没有变更时编辑器按设计不发 PUT；实际只改名称来验证通用出口分支与凭证保留。
  await field(dialog, '线路名称').locator('input').fill(name('ordinary-updated'));
  const saved = page.waitForResponse((response) => response.request().method() === 'PUT' && new URL(response.url()).pathname === `/api/admin/exit-endpoints/${ordinary.id}`);
  await dialog.getByRole('button', { name: '保存', exact: true }).click();
  const savedResponse = await saved;
  expect(savedResponse.ok()).toBe(true);
  expect(savedResponse.request().postDataJSON()).not.toHaveProperty('outbound_config');
  await expect(dialog).not.toBeVisible();
  await taskDialog(page, '出口管理');
  const endpointsAfter = items(await api(page, '/api/admin/exit-endpoints'), 'exit_endpoints', 'exitEndpoints', 'items');
  expect(endpointsAfter.find((item) => item.id === ordinary.id).outbound_config).toEqual(ordinary.outbound_config);

  // 独立建立本机出口：仅在本测试节点登记一条 VLESS Reality，Worker/Agent 均关闭，不验证流量。
  const entriesBeforeLocal = items(await api(page, '/api/admin/access-entries'), 'entries', 'access_entries', 'items').map((entry) => entry.id).sort();
  const bindingsBeforeLocal = items(await api(page, '/api/admin/access-entry-exit-bindings'), 'bindings', 'access_entry_exit_bindings', 'items').map((binding) => binding.id).sort();
  await page.getByTestId('quick-exit-new').click();
  dialog = page.getByRole('dialog', { name: '新增统一出口', exact: true });
  await expect(dialog).toBeVisible();
  await choose(page, field(dialog, '出口来源').locator('.el-select'), '节点本机出口');
  await choose(page, field(dialog, '所属节点').locator('.el-select'), name('node'));
  await dialog.getByTestId('quick-exit-save').click();
  const localDialog = page.getByRole('dialog', { name: '本机出口服务', exact: true });
  await expect(dialog).not.toBeVisible();
  await expect(localDialog).toBeVisible();
  await expect(page.getByRole('dialog', { name: '出口管理', exact: true })).toBeVisible();
  const localRows = localDialog.locator('.line-list .line-row');
  await expect(localRows).toHaveCount(2);
  await localRows.nth(1).getByRole('button', { name: '删除', exact: true }).click();
  await expect(localRows).toHaveCount(1);
  await field(localRows.first(), '线路名称').locator('input').fill(name('local'));
  await field(localRows.first(), '协议档名称').locator('input').fill(name('local'));
  const localSaved = page.waitForResponse((response) => response.request().method() === 'POST'
    && new URL(response.url()).pathname === `/api/admin/access-nodes/${nodeId}/local-exit-lines`);
  await localDialog.getByRole('button', { name: '添加到出口管理', exact: true }).click();
  const localResponse = await localSaved;
  expect(localResponse.ok()).toBe(true);
  const localPayload = localResponse.request().postDataJSON();
  expect(localPayload.lines).toHaveLength(1);
  expect(localPayload.lines[0].outbound_type).toBe('vless');
  expect(localPayload.lines[0].outbound_config.security).toBe('reality');
  expect(localPayload.lines[0].host).toBe('203.0.113.10');
  await expect(localDialog).not.toBeVisible();
  const [localEndpointId] = await resultIds(page, '出口已加入统一出口清单');
  const localEndpoints = items(await api(page, '/api/admin/exit-endpoints'), 'exit_endpoints', 'exitEndpoints', 'items');
  expect(localEndpoints.find((endpoint) => endpoint.id === localEndpointId).name).toBe(name('local'));
  const resources = items(await api(page, '/api/admin/exit-resources'), 'exit_resources', 'exitResources', 'items');
  const localEndpoint = localEndpoints.find((endpoint) => endpoint.id === localEndpointId);
  expect(resources.find((resource) => resource.id === localEndpoint.exit_resource_id).access_node_id).toBe(nodeId);
  expect(items(await api(page, '/api/admin/access-entries'), 'entries', 'access_entries', 'items').map((entry) => entry.id).sort()).toEqual(entriesBeforeLocal);
  expect(items(await api(page, '/api/admin/access-entry-exit-bindings'), 'bindings', 'access_entry_exit_bindings', 'items').map((binding) => binding.id).sort()).toEqual(bindingsBeforeLocal);

  // 独立出口保存后的真实续接：出口预选交给新线路草稿，继续按钮本身不隐式创建绑定。
  await page.getByTestId('quick-continue').click();
  await taskDialog(page, '设置线路');
  await expect(page.getByRole('radio', { name: '新增绑定', exact: true })).toBeChecked();
  // Resume 不恢复组件内 preferredEntryId；仍须选择真实已存在的入口，不能依赖刷新前的草稿。
  if (process.env.E2E_QUICK_SETUP_RESUME_AFTER_BINDINGS !== '1') {
    await expect(page.getByTestId('quick-line-entry')).toContainText(name('inline-entry'));
  }
  await choose(page, page.getByTestId('quick-line-entry'), name('inline-entry'));
  await expect(page.getByTestId('quick-line-name')).toHaveValue('');
  await expect(page.getByTestId(`quick-exit-option-${localEndpointId}`).locator('input')).toBeChecked();
  for (const endpoint of [third, ordinary]) await expect(page.getByTestId(`quick-exit-option-${endpoint.id}`).locator('input')).not.toBeChecked();
  expect(items(await api(page, '/api/admin/access-entry-exit-bindings'), 'bindings', 'access_entry_exit_bindings', 'items').map((binding) => binding.id).sort()).toEqual(bindingsBeforeLocal);
  await page.getByTestId('quick-cancel-task').click();
  await atHome(page);

  // 实际修改本测试创建的绑定：下拉按 API 顺序渲染，同名两条明确选最后一条。
  const currentBindings = items(await api(page, '/api/admin/access-entry-exit-bindings'), 'bindings', 'access_entry_exit_bindings', 'items');
  const ownBindings = currentBindings.filter((binding) => bindingIds.includes(binding.id));
  expect(ownBindings).toHaveLength(2);
  const editedBinding = ownBindings[ownBindings.length - 1];
  expect(editedBinding.name).toBe(name('line'));
  const previousEndpoint = localEndpoints.find((endpoint) => endpoint.id === editedBinding.exit_endpoint_id);
  await page.getByTestId('quick-task-line').click();
  await taskDialog(page, '设置线路');
  await page.getByRole('radio', { name: '修改绑定', exact: true }).locator('..').click();
  await choose(page, page.getByTestId('quick-binding-target'), name('line'));
  await expect(page.getByTestId('quick-line-entry')).toContainText(name('inline-entry'));
  await expect(page.getByTestId('quick-line-entry').locator('input[role="combobox"]')).toBeDisabled();
  await expect(page.getByTestId('quick-line-exit')).toContainText(`${previousEndpoint.host}:${previousEndpoint.port}`);
  await choose(page, page.getByTestId('quick-line-exit'), name('local'));
  await page.getByTestId('quick-line-name').fill(name('line-updated'));
  const bindingUpdated = page.waitForResponse((response) => response.request().method() === 'PUT'
    && new URL(response.url()).pathname === `/api/admin/access-entry-exit-bindings/${editedBinding.id}`);
  await page.getByTestId('quick-save-line').click();
  const updateResponse = await bindingUpdated;
  expect(updateResponse.ok()).toBe(true);
  expect(updateResponse.request().postDataJSON()).not.toHaveProperty('access_entry_id');
  expect(await resultIds(page, '绑定线路已保存')).toEqual([editedBinding.id]);
  const updatedBindings = items(await api(page, '/api/admin/access-entry-exit-bindings'), 'bindings', 'access_entry_exit_bindings', 'items');
  const updatedBinding = updatedBindings.find((binding) => binding.id === editedBinding.id);
  expect(updatedBinding.access_entry_id).toBe(editedBinding.access_entry_id);
  expect(updatedBinding.access_entry_id).toBe(inlineEntry.id);
  expect(updatedBinding.exit_endpoint_id).toBe(localEndpointId);
  expect(updatedBinding.name).toBe(name('line-updated'));

  control = await api(page, '/api/admin/access-routing');
  groups = items(control, 'line_groups', 'lineGroups');
  expect(groups.find((group) => group.id === groupId).binding_node_ids.sort()).toEqual(bindingIds.sort());
  // 修改绑定也沿同一结果弹窗续接；原分组成员只读显示，不额外保存或重建。
  const expectedGroup = groups.find((group) => group.binding_node_ids.includes(editedBinding.id));
  expect(Boolean(expectedGroup), 'An existing group contains the saved binding').toBe(true);
  await page.getByTestId('quick-continue').click();
  await taskDialog(page, '加入分组');
  await expect(page.getByTestId('quick-group-target')).toContainText(expectedGroup.name);
  await expect(page.locator(`.quick-options input[value="${editedBinding.id}"]`)).toBeChecked();
  await expect(page.locator(`.quick-options input[value="${editedBinding.id}"]`)).toBeDisabled();
  await page.getByTestId('quick-cancel-task').click();
  await atHome(page);
  expect(blockedOrigins, 'No requests left the isolated frontend/API origin').toEqual([]);
  expect(errors).toEqual([]);
});
