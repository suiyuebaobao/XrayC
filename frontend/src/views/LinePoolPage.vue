<!-- 出口管理维护统一的上游清单。入口与出口绑定后的线路才归入分组并由套餐授权。 -->
<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus';
import { computed, defineAsyncComponent, onMounted, ref } from 'vue';
import { Plus } from '@element-plus/icons-vue';
import PageHeader from '@/components/PageHeader.vue';
import { apiClient, type ExitEndpointSummary, type ExitResourceSummary } from '@/services/api';
import ExitEndpointsTable from './line-pool/ExitEndpointsTable.vue';

const ExitEndpointEditorDialog = defineAsyncComponent(() => import('./shared/ExitEndpointEditorDialog.vue'));
const ExitCreateBatchDialog = defineAsyncComponent(() => import('./line-pool/ExitCreateBatchDialog.vue'));
const loading = ref(true);
const dialogOpen = ref(false);
const editorOpen = ref(false);
const editingEndpoint = ref<ExitEndpointSummary>();
const editingResource = ref<ExitResourceSummary>();
const exitResources = ref<ExitResourceSummary[]>([]);
const exitEndpoints = ref<ExitEndpointSummary[]>([]);
const totalExitEndpoints = computed(() => exitEndpoints.value.length);
const enabledExitEndpoints = computed(() =>
  exitEndpoints.value.filter((endpoint) => endpoint.enabled && endpoint.exitResourceEnabled).length,
);
const regionCount = computed(() => new Set(
  exitResources.value
    .map((resource) => resource.region)
    .filter((region) => region.trim()),
).size);
const resourceById = computed(() => {
  const items = new Map<string, ExitResourceSummary>();
  for (const resource of exitResources.value) {
    items.set(resource.id, resource);
  }
  return items;
});

onMounted(load);

async function load() {
  loading.value = true;
  try {
    const [resources, endpoints] = await Promise.all([
      apiClient.getExitResources(),
      apiClient.getExitEndpoints(),
    ]);
    exitResources.value = resources;
    exitEndpoints.value = endpoints;
  } finally {
    loading.value = false;
  }
}

function openEditDialog(endpoint: ExitEndpointSummary) {
  editingEndpoint.value = endpoint;
  editingResource.value = resourceById.value.get(endpoint.exitResourceId);
  editorOpen.value = true;
}

async function deleteLine(endpoint: ExitEndpointSummary) {
  try {
    await ElMessageBox.confirm(
      `确认删除线路「${endpoint.resourceName || endpoint.name}」？系统会同步清理分组成员、中转入口绑定和用户入口/出口分配。`,
      '删除线路',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    );
  } catch {
    return;
  }
  await apiClient.deleteExitEndpoint(endpoint.id);
  ElMessage.success('线路已删除，关联分组、中转入口绑定和用户入口/出口分配已同步清理');
  await load();
}

async function triggerProbe(endpoint: ExitEndpointSummary) {
  await apiClient.triggerExitEndpointProbe(endpoint.id);
  ElMessage.success('已触发线路探测');
}
</script>

<template>
  <PageHeader title="出口管理" description="统一维护第三方供应商、普通自建与节点本机出口线路。入口绑定出口后归入分组，再由套餐授权，真实出口凭证不暴露给用户订阅。">
    <el-button :loading="loading" @click="load">刷新</el-button>
    <el-button type="primary" :icon="Plus" aria-label="添加线路" @click="dialogOpen = true">添加线路 / 批量导入</el-button>
  </PageHeader>

  <el-row :gutter="16" class="line-pool-summary">
    <el-col :xs="24" :sm="8" :md="8">
      <el-card shadow="never"><span>线路</span><strong>{{ totalExitEndpoints }}</strong></el-card>
    </el-col>
    <el-col :xs="24" :sm="8" :md="8">
      <el-card shadow="never"><span>可用线路</span><strong>{{ enabledExitEndpoints }}</strong></el-card>
    </el-col>
    <el-col :xs="24" :sm="8" :md="8">
      <el-card shadow="never"><span>地区</span><strong>{{ regionCount }}</strong></el-card>
    </el-col>
  </el-row>

  <ExitEndpointsTable
    :endpoints="exitEndpoints"
    :resources="exitResources"
    :loading="loading"
    @edit="openEditDialog"
    @delete="deleteLine"
    @probe="triggerProbe"
  />

  <ExitEndpointEditorDialog v-if="editorOpen" v-model="editorOpen" :endpoint-id="editingEndpoint?.id ?? ''"
    :initial-endpoint="editingEndpoint" :initial-resource="editingResource" @changed="load" />
  <ExitCreateBatchDialog v-if="dialogOpen" v-model="dialogOpen" @saved="load()" />
</template>

<style scoped>
.line-pool-summary { margin-bottom:16px; row-gap:12px; }
.line-pool-summary span { color:var(--ink-soft); }
.line-pool-summary strong { display:block; margin-top:8px; color:var(--el-text-color-primary); font-size:28px; }
</style>
