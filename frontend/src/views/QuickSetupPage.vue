<!-- 六项独立任务只协调既有资源和 API；保存可停止，续接不隐式创建其它资源。 -->
<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
import { ElMessage } from 'element-plus';
import PageHeader from '@/components/PageHeader.vue';
import { apiClient, type AccessNodeSummary, type AccessEntrySummary, type AccessEntryExitBindingSummary, type ExitEndpointSummary, type ExitResourceSummary, type LineGroupSummary, type PlanInfo } from '@/services/api';
import ExitEndpointEditorDialog from '@/views/shared/ExitEndpointEditorDialog.vue';
import QuickNodeDialog from '@/views/quick-setup/QuickNodeDialog.vue';
import QuickEntryDialog from '@/views/quick-setup/QuickEntryDialog.vue';
import QuickExitDialog from '@/views/quick-setup/QuickExitDialog.vue';
import QuickLocalExitDialog from '@/views/quick-setup/QuickLocalExitDialog.vue';
import QuickPlanDialog from '@/views/quick-setup/QuickPlanDialog.vue';
import { quickModules, uniqueIds, withAddedExits, addGroupMembers, addPlanGroups, saveBindings, bindingLabel, type QuickModule, type BindingDraft } from '@/views/quick-setup/operations';
const loading = ref(true), saving = ref(false), loadError = ref('');
const active = ref<QuickModule | ''>('');
const nodes = ref<AccessNodeSummary[]>([]), entries = ref<AccessEntrySummary[]>([]), bindings = ref<AccessEntryExitBindingSummary[]>([]);
const exits = ref<ExitEndpointSummary[]>([]), resources = ref<ExitResourceSummary[]>([]), groups = ref<LineGroupSummary[]>([]), plans = ref<PlanInfo[]>([]);
const nodeOpen = ref(false), entryOpen = ref(false), exitOpen = ref(false), localOpen = ref(false), newPlanOpen = ref(false), editorOpen = ref(false);
const entryInitial = ref<AccessEntrySummary>(), editorEndpoint = ref<ExitEndpointSummary>();
const localNodeId = ref(''), preferredNodeId = ref(''), preferredEntryId = ref('');
const inlineLine = ref(false), entryTargetId = ref('');
const line = reactive<BindingDraft>({ mode: 'new', targetId: '', entryId: '', exitIds: [], name: '' });
const groupForm = reactive({ mode: 'existing', id: '', name: '', bindingIds: [] as string[] });
const planForm = reactive({ id: '', groupIds: [] as string[], defaultId: '' });
type Result = { module: QuickModule; title: string; ids: string[]; next?: QuickModule; nextLabel?: string; queued?: boolean };
const result = ref<Result>();
const selectedEntry = computed(() => entries.value.find((item) => item.id === line.entryId));
const selectedGroup = computed(() => groupForm.mode === 'existing' ? groups.value.find((item) => item.id === groupForm.id) : undefined);
const selectedPlan = computed(() => plans.value.find((item) => item.id === planForm.id));
const oldGroupMembers = computed(() => selectedGroup.value?.bindingNodeIds || []);
const oldPlanGroups = computed(() => selectedPlan.value?.lineGroups.map((item) => item.lineGroupId) || []);
const allPlanGroupIds = computed(() => uniqueIds([...oldPlanGroups.value, ...planForm.groupIds]));
const groupSelection = computed({ get: () => uniqueIds([...oldGroupMembers.value, ...groupForm.bindingIds]),
  set: (ids: string[]) => { groupForm.bindingIds = ids.filter((id) => !oldGroupMembers.value.includes(id)); } });
const planSelection = computed({ get: () => allPlanGroupIds.value,
  set: (ids: string[]) => { planForm.groupIds = ids.filter((id) => !oldPlanGroups.value.includes(id)); } });
const editorResource = computed(() => resources.value.find((item) => item.id === editorEndpoint.value?.exitResourceId));
const childDialogOpen = computed(() => entryOpen.value || exitOpen.value || localOpen.value || newPlanOpen.value || editorOpen.value);
const taskDialogOpen = computed({
  get: () => Boolean(active.value || result.value),
  set: (open: boolean) => { if (!open) home(); },
});
const taskDialogTitle = computed(() => result.value?.title || quickModules.find((item) => item.id === active.value)?.title || '简易模式');
onMounted(load);
async function load() {
  loading.value = true; loadError.value = '';
  try {
    const [control, nextEntries, nextBindings, nextExits, nextResources, nextPlans] = await Promise.all([
      apiClient.getControlPlane(), apiClient.listAccessEntries(), apiClient.listAccessEntryExitBindings(),
      apiClient.getExitEndpoints(), apiClient.getExitResources(), apiClient.getAdminPlans(),
    ]);
    nodes.value = control.accessNodes; groups.value = control.lineGroups; entries.value = nextEntries;
    bindings.value = nextBindings; exits.value = nextExits; resources.value = nextResources; plans.value = nextPlans;
  } catch (error) { loadError.value = error instanceof Error ? error.message : '读取配置失败'; }
  finally { loading.value = false; }
}
function openTask(module: QuickModule) {
  active.value = module === 'node' ? '' : module; result.value = undefined; inlineLine.value = false;
  if (module === 'node') nodeOpen.value = true;
  if (module === 'entry') entryTargetId.value ||= entries.value[0]?.id || '';
  if (module === 'line' && !line.entryId) line.entryId = preferredEntryId.value || entries.value[0]?.id || '';
  if (module === 'group' && !groupForm.id) { groupForm.id = groups.value[0]?.id || ''; groupForm.mode = groupForm.id ? 'existing' : 'new'; }
  if (module === 'plan' && !planForm.id) planForm.id = plans.value[0]?.id || '';
}
function home() { active.value = ''; result.value = undefined; inlineLine.value = false; }
function finish(value: Result) { result.value = value; active.value = ''; }
function startEntry(initial?: AccessEntrySummary, inline = false) { entryInitial.value = initial; inlineLine.value = inline; entryOpen.value = true; }
function startExit(inline = false) { inlineLine.value = inline; exitOpen.value = true; }
function startLocal(id: string) { localNodeId.value = id; localOpen.value = true; }
async function nodeSaved(id: string, queued: boolean) {
  preferredNodeId.value = id; await load();
  finish({ module: 'node', title: queued ? '安装任务已创建' : '节点已登记', ids: id ? [id] : [], queued,
    next: id && nodes.value.some((item) => item.id === id) ? 'entry' : undefined, nextLabel: '在此节点建立入口' });
}
async function entrySaved(ids: string[]) {
  preferredEntryId.value = ids[0] || ''; await load();
  if (inlineLine.value) { if (line.mode === 'new') line.entryId = ids[0] || line.entryId; inlineLine.value = false; ElMessage.success('入口已保存，已返回原线路草稿'); return; }
  finish({ module: 'entry', title: '入口设置已保存', ids, next: 'line', nextLabel: '继续绑定出口' });
}
async function exitSaved(ids: string[]) {
  await load();
  if (inlineLine.value) { Object.assign(line, withAddedExits(line, ids)); inlineLine.value = false; ElMessage.success('出口已保存，已带回原线路草稿'); return; }
  finish({ module: 'exit', title: '出口已加入统一出口清单', ids, next: 'line', nextLabel: '选择入口，继续建立线路' });
}
function chooseBinding(id: string) {
  const binding = bindings.value.find((item) => item.id === id);
  if (binding) Object.assign(line, { targetId: id, entryId: binding.accessEntryId, exitIds: [binding.exitEndpointId], name: binding.name });
}
function changeLineMode() { if (line.mode === 'existing') chooseBinding(line.targetId || bindings.value[0]?.id || ''); }
async function run(action: () => Promise<void>) {
  saving.value = true;
  try { await action(); }
  catch (error) { ElMessage.error(error instanceof Error ? error.message : '保存失败'); await load(); }
  finally { saving.value = false; }
}
async function saveLine() {
  await run(async () => {
    if (!entries.value.some((item) => item.id === line.entryId) || !line.exitIds.length || line.exitIds.some((id) => !exits.value.some((item) => item.id === id))) throw new Error('请选择现有的具体入口和出口');
    const ids = await saveBindings(line); await load();
    finish({ module: 'line', title: '绑定线路已保存', ids, next: 'group', nextLabel: '继续加入分组' });
  });
}
async function saveGroup() {
  await run(async () => {
    if (groupForm.mode === 'new') {
      if (!groupForm.name.trim()) throw new Error('请填写分组名称');
      groupForm.id = await apiClient.createLineGroup({ name: groupForm.name.trim(), country_code: 'GLOBAL', enabled: true, sort_weight: 100 });
      groupForm.mode = 'existing';
    }
    if (!groupForm.id) throw new Error('请选择已有分组或创建新分组');
    await addGroupMembers(groupForm.id, groupForm.bindingIds); await load();
    finish({ module: 'group', title: '分组成员已保存', ids: [groupForm.id], next: 'plan', nextLabel: '继续套餐授权' });
  });
}
async function savePlanAuthorization() {
  await run(async () => {
    if (!planForm.id) throw new Error('请选择已有套餐或新增套餐');
    await addPlanGroups(planForm.id, planForm.groupIds, planForm.defaultId); await load();
    finish({ module: 'plan', title: '套餐分组授权已保存', ids: [planForm.id] });
  });
}
async function planCreated(plan: PlanInfo) {
  await load(); planForm.id = plan.id;
  finish({ module: 'plan', title: '套餐基本内容已保存', ids: [plan.id], next: 'plan', nextLabel: '为此套餐授权分组' });
}
function continueResult() {
  const previous = result.value;
  if (!previous?.next) return;
  openTask(previous.next);
  if (previous.next === 'line') Object.assign(line, { mode: 'new', targetId: '', name: '',
    entryId: previous.module === 'entry' ? previous.ids[0] : preferredEntryId.value || entries.value[0]?.id || '',
    exitIds: previous.module === 'exit' ? previous.ids.slice() : [] });
  if (previous.next === 'group') {
    groupForm.id = groups.value.find((item) => previous.ids.some((id) => item.bindingNodeIds.includes(id)))?.id || groups.value[0]?.id || '';
    groupForm.mode = groupForm.id ? 'existing' : 'new'; groupForm.bindingIds = previous.ids.slice();
  }
  if (previous.next === 'plan') {
    if (previous.module === 'plan') planForm.id = previous.ids[0];
    else { planForm.id = plans.value.find((item) => item.lineGroups.some((binding) => previous.ids.includes(binding.lineGroupId)))?.id || plans.value[0]?.id || ''; planForm.groupIds = previous.ids.slice(); }
  }
}
function endpointName(id: string) { const item = exits.value.find((endpoint) => endpoint.id === id); return item ? `${item.name || item.resourceName} · ${item.hostRedacted ? '地址已隐藏' : item.host + ':' + item.port}` : '出口资料缺失'; }
</script>

<template>
  <PageHeader title="简易模式" description="每项都能独立完成，也可以沿用已保存的资源继续下一项。">
    <el-button :loading="loading" @click="load">刷新</el-button>
  </PageHeader>
  <el-alert v-if="loadError" :title="loadError" type="error" :closable="false" class="quick-notice" />
  <div class="quick-tasks" aria-label="独立配置任务">
    <button v-for="task in quickModules" :key="task.id" :data-testid="`quick-task-${task.id}`" :class="{ selected: active === task.id || (task.id === 'node' && nodeOpen) }" :disabled="saving || loading" aria-haspopup="dialog" @click="openTask(task.id)"><strong>{{ task.title }}</strong><span>{{ task.description }}</span><small>打开弹窗 →</small></button>
  </div>
  <el-dialog v-model="taskDialogOpen" :title="taskDialogTitle" width="900px" top="6vh" class="quick-task-dialog"
    data-testid="quick-task-dialog" append-to-body destroy-on-close :close-on-click-modal="false"
    :close-on-press-escape="!saving && !childDialogOpen" :show-close="!saving && !childDialogOpen">
    <div v-if="result" data-testid="quick-result" :data-resource-id="result.ids.join(',')">
    <p>此项已保存，可以在这里停止，也可继续下一项。</p>
    <el-alert v-if="result.queued" title="安装正在后台进行，尚未确认 Agent 上线；请在节点页查看部署任务。" type="info" :closable="false" />
    <el-alert v-else-if="['entry', 'exit', 'line'].includes(result.module)" title="配置已保存；Agent 同步和实际连通需分别确认，保存成功不代表线路实测通过。" type="info" :closable="false" />
    </div>
    <template v-else-if="active === 'entry'">
      <p>入口是节点上的具体协议、连接地址和端口；同一节点可以有多个入口。</p>
      <el-alert v-if="!nodes.length" title="尚无已登记节点，请先接入节点；已有上游出口可在出口管理独立新增。" type="info" :closable="false" />
      <el-button data-testid="quick-entry-new" type="primary" :disabled="!nodes.length" @click="startEntry()">新增入口</el-button>
      <div v-if="entries.length" class="quick-actions"><el-select v-model="entryTargetId" data-testid="quick-entry-target" placeholder="选择已有入口" filterable><el-option v-for="entry in entries" :key="entry.id" :value="entry.id" :label="`${entry.name} · ${entry.listenHost}:${entry.listenPort}`" /></el-select><el-button @click="startEntry(entries.find((item) => item.id === entryTargetId))">修改入口</el-button></div>
    </template>
    <template v-else-if="active === 'exit'">
      <p>第三方与普通自建上游无需安装 Agent；节点本机出口单独建立，三者进入同一出口清单。</p>
      <el-button data-testid="quick-exit-new" type="primary" @click="startExit()">新增或导入出口</el-button>
      <div v-for="exit in exits" :key="exit.id" class="quick-row"><span>{{ endpointName(exit.id) }}</span><el-button @click="editorEndpoint = exit; editorOpen = true">查看／编辑</el-button></div>
    </template>
    <el-form v-else-if="active === 'line'" label-position="top" data-testid="quick-line-form" @submit.prevent>
      <el-radio-group v-model="line.mode" :disabled="saving" @change="changeLineMode"><el-radio-button value="new" label="new">新增绑定</el-radio-button><el-radio-button value="existing" label="existing">修改绑定</el-radio-button></el-radio-group>
      <el-form-item v-if="line.mode === 'existing'" label="修改哪条绑定"><el-select v-model="line.targetId" data-testid="quick-binding-target" @change="chooseBinding"><el-option v-for="binding in bindings" :key="binding.id" :value="binding.id" :label="bindingLabel(binding)" /></el-select></el-form-item>
      <el-form-item label="具体入口" required><el-select v-model="line.entryId" data-testid="quick-line-entry" :disabled="line.mode === 'existing'" filterable><el-option v-for="entry in entries" :key="entry.id" :value="entry.id" :label="`${entry.name} · ${entry.listenHost}:${entry.listenPort}`" :disabled="!entry.enabled && line.mode !== 'existing'" /></el-select></el-form-item>
      <el-button v-if="line.mode === 'new'" data-testid="quick-inline-entry" :disabled="!nodes.length || saving" @click="startEntry(undefined, true)">＋ 新增入口后带回</el-button>
      <p v-else>修改绑定保留原入口、绑定身份和已有分组；这里只更换出口或线路名称。</p>
      <el-form-item label="线路名称（可选）"><el-input v-model="line.name" data-testid="quick-line-name" /></el-form-item>
      <el-form-item label="统一出口清单" required>
        <el-select v-if="line.mode === 'existing'" :model-value="line.exitIds[0]" data-testid="quick-line-exit" filterable @update:model-value="line.exitIds = [$event]"><el-option v-for="exit in exits" :key="exit.id" :value="exit.id" :label="endpointName(exit.id)" /></el-select>
        <el-checkbox-group v-else v-model="line.exitIds" class="quick-options"><el-checkbox v-for="exit in exits" :key="exit.id" :value="exit.id" :label="exit.id" :data-testid="`quick-exit-option-${exit.id}`" :disabled="!exit.enabled || !exit.exitResourceEnabled || exit.outboundType === 'direct'">{{ endpointName(exit.id) }}</el-checkbox></el-checkbox-group>
      </el-form-item>
      <el-button data-testid="quick-inline-exit" :disabled="saving" @click="startExit(true)">＋ 新增出口后带回</el-button>
      <div v-if="selectedEntry" class="quick-preview"><p>入口：{{ selectedEntry.name }} · {{ selectedEntry.listenHost }}:{{ selectedEntry.listenPort }}</p><p v-for="id in line.exitIds" :key="id">→ 出口：{{ endpointName(id) }}</p></div>
    </el-form>
    <el-form v-else-if="active === 'group'" label-position="top" data-testid="quick-group-form" @submit.prevent>
      <el-radio-group v-model="groupForm.mode"><el-radio-button value="existing" label="existing">已有分组</el-radio-button><el-radio-button value="new" label="new">新增分组</el-radio-button></el-radio-group>
      <el-form-item v-if="groupForm.mode === 'existing'" label="加入哪个分组"><el-select v-model="groupForm.id" data-testid="quick-group-target" filterable><el-option v-for="group in groups" :key="group.id" :value="group.id" :label="group.name" :disabled="!group.enabled" /></el-select></el-form-item>
      <el-form-item v-else label="分组名称"><el-input v-model="groupForm.name" data-testid="quick-group-name" /></el-form-item>
      <p>本次仅追加成员，保留分组原成员、规则库和套餐授权。分组可以暂时为空。</p>
      <el-checkbox-group v-model="groupSelection" class="quick-options"><el-checkbox v-for="binding in bindings" :key="binding.id" :value="binding.id" :label="binding.id" :disabled="oldGroupMembers.includes(binding.id) || !binding.enabled">{{ bindingLabel(binding) }}{{ oldGroupMembers.includes(binding.id) ? '（原成员，保留）' : '' }}</el-checkbox></el-checkbox-group>
    </el-form>
    <el-form v-else-if="active === 'plan'" label-position="top" data-testid="quick-plan-form" @submit.prevent>
      <el-button data-testid="quick-plan-new" @click="newPlanOpen = true">新增套餐基本内容</el-button>
      <el-form-item label="为已有套餐追加授权分组"><el-select v-model="planForm.id" data-testid="quick-plan-target" filterable><el-option v-for="plan in plans" :key="plan.id" :value="plan.id" :label="plan.name" /></el-select></el-form-item>
      <p>只追加分组，保留已有倍率、预设分组、流量额度、价格及周期。新授权分组默认 1 倍。</p>
      <el-checkbox-group v-model="planSelection" class="quick-options"><el-checkbox v-for="group in groups" :key="group.id" :value="group.id" :label="group.id" :disabled="oldPlanGroups.includes(group.id) || !group.enabled">{{ group.name }} · {{ group.bindingNodeIds.length }} 条绑定{{ oldPlanGroups.includes(group.id) ? '（已授权，保留）' : '' }}</el-checkbox></el-checkbox-group>
      <el-form-item v-if="!selectedPlan?.defaultLineGroupId && allPlanGroupIds.length" label="预设分组"><el-select v-model="planForm.defaultId" data-testid="quick-plan-default"><el-option v-for="id in allPlanGroupIds" :key="id" :value="id" :label="groups.find((item) => item.id === id)?.name || '分组资料缺失'" /></el-select></el-form-item>
      <p v-if="selectedPlan?.defaultLineGroupId">沿用预设分组：{{ groups.find((item) => item.id === selectedPlan?.defaultLineGroupId)?.name || '分组资料缺失' }}</p>
      <p v-for="binding in selectedPlan?.lineGroups || []" :key="binding.lineGroupId">原授权：{{ groups.find((item) => item.id === binding.lineGroupId)?.name || '分组资料缺失' }} · {{ binding.billingMultiplier }} 倍</p>
    </el-form>
    <template #footer>
      <div v-if="result" class="quick-dialog-actions">
        <RouterLink v-if="result.module === 'node'" to="/admin/transit-nodes">查看节点与部署进度</RouterLink>
        <el-button data-testid="quick-finish" @click="home">完成，回到首页</el-button>
        <el-button v-if="result.next" data-testid="quick-continue" type="primary" @click="continueResult">{{ result.nextLabel }}</el-button>
      </div>
      <div v-else class="quick-dialog-actions">
        <RouterLink v-if="active === 'plan'" to="/admin/plans">管理完整套餐内容</RouterLink>
        <el-button data-testid="quick-cancel-task" :disabled="saving" @click="home">{{ active === 'entry' || active === 'exit' ? '关闭' : '取消' }}</el-button>
        <el-button v-if="active === 'line'" data-testid="quick-save-line" type="primary" :loading="saving" @click="saveLine">{{ line.mode === 'existing' ? '保存绑定修改' : '保存所选绑定' }}</el-button>
        <el-button v-if="active === 'group'" data-testid="quick-save-group" type="primary" :loading="saving" @click="saveGroup">保存分组成员</el-button>
        <el-button v-if="active === 'plan'" data-testid="quick-save-plan" type="primary" :loading="saving" @click="savePlanAuthorization">保存套餐授权</el-button>
      </div>
    </template>
  </el-dialog>
  <QuickNodeDialog v-if="nodeOpen" v-model="nodeOpen" @saved="nodeSaved" />
  <QuickEntryDialog v-if="entryOpen" v-model="entryOpen" :nodes="nodes" :entries="entries" :exits="exits" :resources="resources" :initial="entryInitial" :node-id="preferredNodeId" @saved="entrySaved" />
  <QuickExitDialog v-if="exitOpen" v-model="exitOpen" :nodes="nodes" :node-id="preferredNodeId" @saved="exitSaved" @local="startLocal" />
  <QuickLocalExitDialog v-if="localOpen" v-model="localOpen" :node-id="localNodeId" @saved="exitSaved" />
  <QuickPlanDialog v-if="newPlanOpen" v-model="newPlanOpen" @saved="planCreated" />
  <ExitEndpointEditorDialog v-if="editorOpen" v-model="editorOpen" :endpoint-id="editorEndpoint?.id || ''" :initial-endpoint="editorEndpoint" :initial-resource="editorResource" @changed="load" />
</template>
<style scoped>
.quick-tasks { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; }
.quick-tasks button { display: flex; flex-direction: column; gap: 10px; min-width: 0; padding: 20px; text-align: left; font: inherit; color: var(--ink); background: var(--surface); border: 1px solid var(--border); border-radius: 12px; cursor: pointer; }
.quick-tasks button:hover, .quick-tasks button.selected { border-color: var(--el-color-primary); }
.quick-tasks button:disabled { opacity: .6; cursor: wait; }
.quick-tasks strong { font-size: 17px; }.quick-tasks span, .quick-tasks small { color: var(--ink-soft); }
.quick-notice { margin-top: 20px; }.quick-row { display: flex; justify-content: space-between; align-items: center; gap: 16px; padding: 10px 0; border-bottom: 1px solid var(--border); overflow-wrap: anywhere; }.quick-row > span { flex: 1; min-width: 0; }.quick-row > .el-button { flex-shrink: 0; }
.quick-task-dialog :deep(.el-dialog__body) { max-height: calc(88dvh - 160px); overflow-y: auto; }.quick-task-dialog p { line-height: 1.7; }
.quick-dialog-actions { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 12px; }.quick-dialog-actions :deep(.el-button + .el-button) { margin-left: 0; }
.quick-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; margin-top: 20px; }.quick-options { display: flex; flex-direction: column; align-items: start; gap: 10px; padding: 10px 0; }.quick-options :deep(.el-checkbox) { height: auto; white-space: normal; margin: 0; }.quick-options :deep(.el-checkbox__label) { white-space: normal; overflow-wrap: anywhere; }.quick-preview { margin-top: 18px; padding: 12px 16px; background: var(--el-fill-color-light); border-radius: 10px; overflow-wrap: anywhere; }
@media (max-width: 720px) { .quick-tasks { grid-template-columns: repeat(2, minmax(0, 1fr)); }.quick-tasks button { padding: 14px; }.quick-row { align-items: start; }.quick-actions :deep(.el-select) { width: 100%; } }
@media (max-width: 400px) { .quick-tasks { grid-template-columns: 1fr; } }
</style>
