<!-- 出口清单和简易模式共用新增弹窗。解析全程在浏览器内完成，批量保存仅发送已选线路。 -->
<script setup lang="ts">
import { computed, ref } from 'vue';
import { ElMessage } from 'element-plus';
import { EditPen, UploadFilled } from '@element-plus/icons-vue';
import { apiClient, type AccessNodeSummary } from '@/services/api';
import type { BatchExitItem } from '@/services/api/clients/exitBatch';
import { endpointAddress } from '../lines/lineStatus';
import ExitProtocolFields from '../shared/ExitProtocolFields.vue';
import { protocolLabel } from './format';
import { exitDraft, type ExitDraft, saveSingleExit, selectedItems, toBatchItem } from './exitDraft';
import { parseThirdPartyLines } from './importParser';
import { vlessSecurityFromConfigText } from '../exit-pools/exitPoolsPageHelpers';

const visible = defineModel<boolean>({ required: true });
const props = defineProps<{ quick?: boolean; nodes?: AccessNodeSummary[]; nodeId?: string; singleOnly?: boolean }>();
const emit = defineEmits<{ saved: [ids: string[]]; local: [nodeId: string] }>();
const source = ref<BatchExitItem['ownership'] | 'local'>('third_party');
const localNode = ref(props.nodeId || props.nodes?.[0]?.id || '');
const raw = ref(''), provider = ref(''), resourceId = ref('');
const saving = ref(false), error = ref(''), errors = ref<string[]>([]);
const rows = ref<ExitDraft[]>([]), manual = ref(exitDraft());
const active = ref(0), batch = ref(false);
const selectedCount = computed(() => rows.value.filter((row) => row.selected).length);
const form = computed(() => rows.value[active.value] ?? manual.value);
const canBatch = computed(() => !props.singleOnly && !resourceId.value);
const canSubmit = computed(() => source.value === 'local' ? Boolean(localNode.value)
  : !batch.value || selectedCount.value >= 1 && selectedCount.value <= 100);
function parse() {
  const result = parseThirdPartyLines(raw.value);
  errors.value = result.errors;
  error.value = '';
  rows.value = result.lines.map((line) => exitDraft(line));
  active.value = 0;
  batch.value = rows.value.length >= 2;
  if (batch.value && !canBatch.value) chooseOnly(0);
}
function chooseOnly(index: number) {
  active.value = index;
  rows.value.forEach((row, i) => { row.selected = i === index; });
}
function focusRow(index: number) {
  if (canBatch.value) active.value = index;
  else chooseOnly(index);
}
function toggleAll(checked: string | number | boolean) {
  rows.value.forEach((row) => { row.selected = Boolean(checked); });
}
function protocolName(item: ExitDraft) {
  if (item.protocol !== 'vless') return protocolLabel(item.protocol);
  const mode = vlessSecurityFromConfigText(item.outbound);
  return mode === 'none' ? 'VLESS' : 'VLESS + ' + mode.toUpperCase();
}
async function save() {
  if (saving.value || !canSubmit.value) return;
  if (source.value === 'local') {
    emit('local', localNode.value);
    visible.value = false;
    return;
  }
  saving.value = true; error.value = '';
  try {
    const owner = source.value;
    const ids = batch.value && canBatch.value
      ? (await apiClient.createExitEndpointsBatch(selectedItems(rows.value, owner, provider.value))).endpoint_ids
      : [await saveSingleExit(toBatchItem(form.value, owner), resourceId, apiClient)];
    raw.value = ''; rows.value = []; manual.value = exitDraft();
    visible.value = false;
    emit('saved', ids);
    if (!props.quick) ElMessage.success(ids.length > 1 ? `已批量添加 ${ids.length} 条出口线路` : '线路已加入出口管理');
  } catch (e) {
    error.value = e instanceof Error ? e.message : '保存线路失败';
    const match = /第\s*(\d+)\s*[条條]/.exec(error.value);
    const failed = match && rows.value.filter((row) => row.selected)[Number(match[1]) - 1];
    if (failed) active.value = rows.value.indexOf(failed);
  } finally { saving.value = false; }
}
</script>

<template>
  <el-dialog v-model="visible" :title="quick ? '新增统一出口' : '添加线路'" width="1140px" top="4vh"
    class="exit-create" append-to-body destroy-on-close :close-on-click-modal="false" :show-close="!saving"
    :close-on-press-escape="!saving">
    <el-form label-position="top" class="exit-form" :disabled="saving" @submit.prevent>
      <div class="source">
        <el-form-item label="出口来源">
          <el-select v-model="source" :disabled="!!resourceId" @change="error = ''">
            <el-option label="第三方出口" value="third_party" />
            <el-option label="普通自建上游（已有代理服务）" value="self_hosted" />
            <el-option v-if="quick" label="节点本机出口（由 Agent 建立）" value="local" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="source === 'local'" label="所属节点">
          <el-select v-model="localNode" placeholder="选择已接入节点">
            <el-option v-for="node in nodes" :key="node.id" :value="node.id" :label="node.name" />
          </el-select>
        </el-form-item>
        <p v-else>上游服务无需安装 Agent。连接凭证只供节点使用，不会写入用户订阅。</p>
      </div>
      <el-alert v-if="source === 'local'" type="info" :closable="false"
        :title="localNode ? '继续后配置本机出口，不会自动建立入口、绑定或分组。' : '请先接入节点，再建立本机出口。'" />
      <div v-else class="create-grid">
        <section>
          <h3>① 粘贴分享链接或 Clash YAML</h3>
          <el-form-item :label="quick ? '粘贴分享链接、Clash/mihomo YAML 或 Xray outbound JSON' : '原始线路配置'">
            <el-input v-model="raw" data-testid="exit-import-text" type="textarea" :rows="5" autocomplete="off" spellcheck="false"
              placeholder="每行一条分享链接，也可粘贴整份 Clash YAML 或出口 JSON" @input="parse" />
          </el-form-item>
          <div class="import-info">
            <el-button v-if="quick" :disabled="!raw.trim()" @click="parse">识别并预填</el-button>
            <el-tag v-if="rows.length" type="success">已自动识别 {{ rows.length }} 条线路</el-tag>
            <el-button v-if="rows.length === 1 && canBatch" link type="primary" @click="batch = !batch">
              {{ batch ? '返回单条填写' : '切换到批量模式' }}
            </el-button>
          </div>
          <el-alert v-if="errors.length" :title="errors.slice(0,3).join(' ') + (errors.length > 3 ? ' 另有 ' + (errors.length - 3) + ' 条无法识别。' : '')"
            :closable="false" type="warning" />
          <template v-if="batch">
            <p v-if="!canBatch">当前操作仅允许新增一条，请选中需要保存的线路。</p>
            <p v-else>勾选需要的线路，可直接修改名称和地区。点击编辑按钮核对连接信息。</p>
            <div class="preview" data-testid="exit-batch-preview">
              <table>
                <thead><tr>
                  <th scope="col">
                    <el-checkbox v-if="canBatch" aria-label="全选线路" :model-value="selectedCount === rows.length"
                      :indeterminate="selectedCount > 0 && selectedCount < rows.length" @change="toggleAll" />
                    <span v-else>选择</span>
                  </th>
                  <th scope="col">线路名称</th><th scope="col">地区</th><th scope="col">协议</th><th scope="col">上游地址</th><th scope="col">编辑</th>
                </tr></thead>
                <tbody><tr v-for="(row, index) in rows" :key="index" :data-testid="'exit-batch-row-' + index" :class="{ focused: index === active }">
                  <td>
                    <el-checkbox v-if="canBatch" v-model="row.selected" :aria-label="'选择第 ' + (index + 1) + ' 条线路'" />
                    <input v-else type="radio" name="one-exit" :checked="row.selected" :aria-label="'选择第 ' + (index + 1) + ' 条线路'" @change="chooseOnly(index)" />
                  </td>
                  <td><el-input v-model="row.name" :aria-label="'第 ' + (index + 1) + ' 条名称'" @focus="focusRow(index)" /></td>
                  <td><el-input v-model="row.region" :aria-label="'第 ' + (index + 1) + ' 条地区'" @focus="focusRow(index)" /></td>
                  <td><el-tag>{{ protocolName(row) }}</el-tag></td>
                  <td>{{ endpointAddress(row.host, row.port) }}</td>
                  <td><el-button :icon="EditPen" link type="primary" :aria-label="'编辑第 ' + (index + 1) + ' 条'" @click="focusRow(index)" /></td>
                </tr></tbody>
              </table>
            </div>
            <el-form-item v-if="canBatch" label="统一填入供应商名称（可选）" class="common-provider">
              <el-input v-model="provider" data-testid="exit-batch-provider" placeholder="留空则沿用各行设置" />
            </el-form-item>
            <el-alert v-if="selectedCount > 100" type="warning" :closable="false" title="每批最多 100 条，请取消部分勾选后分批保存。" />
          </template>
          <p v-else>可以不粘贴，直接填写连接信息。支持 VLESS、Trojan、Shadowsocks、Hysteria2、SOCKS5 和 HTTP。</p>
          <el-alert v-if="resourceId" type="info" :closable="false" title="资源已创建，修正后重试将沿用该资源。" />
        </section>
        <section :key="active" class="manual">
          <h3>② {{ batch ? '编辑第 ' + (active + 1) + ' 条线路' : '手动新增 / 编辑' }}</h3>
          <div class="pair">
            <el-form-item :label="quick ? '出口名称' : '线路名称'" required><el-input v-model="form.name" /></el-form-item>
            <el-form-item label="地区代码"><el-input v-model="form.region" placeholder="可选" /></el-form-item>
            <el-form-item label="供应商"><el-input v-model="form.provider" :disabled="batch && canBatch && !!provider.trim()" /></el-form-item>
            <el-form-item label="状态"><el-switch v-model="form.enabled" active-text="启用" inactive-text="停用" /></el-form-item>
          </div>
          <ExitProtocolFields v-model:protocol="form.protocol" v-model:outbound="form.outbound"
            v-model:stream="form.stream" v-model:probe="form.probe" :region="form.region" :prefix="quick ? '出口' : ''">
            <el-form-item :label="quick ? '出口地址' : '地址'" required><el-input v-model="form.host" /></el-form-item>
            <el-form-item :label="quick ? '出口端口' : '端口'" required><el-input-number v-model="form.port" :min="1" :max="65535" /></el-form-item>
          </ExitProtocolFields>
        </section>
      </div>
    </el-form>
    <template #footer>
      <el-alert v-if="error" class="save-error" :title="error" type="error" :closable="false" />
      <div class="footer-actions">
        <el-button :disabled="saving" @click="visible = false">取消</el-button>
        <el-button v-if="batch && canBatch && source !== 'local'" data-testid="exit-batch-save" type="primary"
          :icon="UploadFilled" :disabled="!canSubmit" :loading="saving" @click="save">一键批量入库（已选 {{ selectedCount }} 条）</el-button>
        <el-button v-else :data-testid="quick ? 'quick-exit-save' : 'exit-single-save'" type="primary"
          :disabled="!canSubmit" :loading="saving" @click="save">{{ source === 'local' ? '继续配置本机出口' : quick ? '保存出口' : '保存' }}</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.exit-form { max-height:calc(92dvh - 168px); overflow-y:auto; padding:2px 6px 4px 2px; }
.source { display:flex; align-items:center; flex-wrap:wrap; column-gap:20px; margin-bottom:14px; border-bottom:1px solid var(--border); }
.source > .el-form-item { flex:0 1 320px; min-width:0; }
.source p { flex:1 1 240px; }
.exit-form h3 { font-size:16px; margin:0 0 18px; color:var(--el-text-color-primary); }
.exit-form p { font-size:13px; color:var(--ink-soft); line-height:1.65; overflow-wrap:anywhere; }
.create-grid { display:grid; grid-template-columns:minmax(0,1.25fr) minmax(0,1fr); gap:24px; }
.manual { border-left:1px solid var(--border); padding-left:24px; }
.pair { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:0 16px; }
.import-info,.footer-actions { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
.import-info:has(> *),.save-error { margin-bottom:12px; }
.footer-actions { justify-content:flex-end; }
.footer-actions .el-button + .el-button { margin:0; }
.preview { border:1px solid var(--border); border-radius:10px; max-height:300px; overflow-y:auto; }
table { border-collapse:collapse; font-size:13px; width:100%; table-layout:fixed; }
td,th { padding:6px; overflow-wrap:anywhere; text-align:left; border-bottom:1px solid var(--border); }
th { font-weight:500; background:var(--el-fill-color-light); color:var(--ink-soft); position:sticky; top:0; z-index:2; }
td:first-child, th:first-child, td:last-child, th:last-child { text-align:center; width:42px; }
td:nth-child(2) { width:27%; }
th:nth-child(3) { width:68px; }
th:nth-child(4) { width:94px; }
td .el-tag { white-space:normal; height:auto; min-height:24px; text-align:center; line-height:1.25; padding:4px; }
.focused { background:var(--el-color-primary-light-9); }
.common-provider { margin-top:14px; }
@media(max-width:1040px) {
  .create-grid { grid-template-columns:minmax(0,1fr); }
  .manual { padding:20px 0 0; border:0; border-top:1px solid var(--border); }
}
@media(max-width:650px) {
  .pair { grid-template-columns:minmax(0,1fr); }
  thead { display:block; }
  thead tr { display:flex; align-items:center; }
  thead th { flex:1; text-align:center; }
  thead th:nth-child(n+4) { display:none; }
  tbody { display:block; }
  tbody tr { display:grid; grid-template-columns:30px minmax(0,1fr) 68px 36px; align-items:center; padding:6px; border-top:1px solid var(--border); }
  td { padding:4px; border:0; }
  td:first-child, td:nth-child(2), td:last-child { width:auto; }
  td:nth-child(4) { grid-column:1/3; width:fit-content; }
  td:nth-child(5) { grid-column:3/5; font-size:12px; }
  td:last-child { grid-column:4; grid-row:1; }
}
</style>
