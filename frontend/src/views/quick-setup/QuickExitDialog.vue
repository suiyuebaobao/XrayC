<!-- 统一出口新增：弱管理上游不收 SSH；本机出口交给现有节点专用表单。 -->
<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { ElMessage } from 'element-plus';
import { apiClient, type AccessNodeSummary, type ThirdPartyExitEndpointOutboundType } from '@/services/api';
import { parseThirdPartyLines } from '@/views/line-pool/importParser';
import { defaultOutboundConfig, outboundOptionsForRegion, ensureNoHongKongHysteria, validateProtocolConfig, parseJsonObject, setVlessOutboundSecurity, vlessSecurityFromConfigText, vlessSecurityOptions } from '@/views/exit-pools/exitPoolsPageHelpers';
const visible = defineModel<boolean>({ required: true });
const props = defineProps<{ nodes: AccessNodeSummary[]; nodeId?: string }>();
const emit = defineEmits<{ saved: [ids: string[]]; local: [nodeId: string] }>();
const source = ref('third_party');
const localNodeId = ref(props.nodeId || props.nodes[0]?.id || '');
const saving = ref(false);
const raw = ref('');
const resourceId = ref('');
const importMessage = ref('');
const form = reactive({ name: '', host: '', port: 443, region: '', provider: '',
  protocol: 'vless' as ThirdPartyExitEndpointOutboundType, outbound: defaultOutboundConfig('vless'), stream: '{}', probe: '{}' });
const security = computed({ get: () => vlessSecurityFromConfigText(form.outbound),
  set: (value: 'none' | 'tls' | 'reality') => { form.outbound = setVlessOutboundSecurity(form.outbound, value); } });
const credentialFields = computed(() => {
  if (form.protocol === 'vless') return [['uuid', 'UUID'], ['server_name', 'Server Name'], ...(security.value === 'reality' ? [['public_key', 'REALITY 公钥'], ['short_id', 'Short ID'], ['flow', 'Flow']] : [])];
  if (form.protocol === 'socks' || form.protocol === 'http') return [['username', '账号'], ['password', '密码']];
  if (form.protocol === 'shadowsocks') return [['method', '加密方式'], ['password', '密码']];
  return [['password', '密码'], ['server_name', 'Server Name']];
});
function configText(key: string) {
  try { return String(parseJsonObject(form.outbound)[key] ?? ''); } catch { return ''; }
}
function setConfig(key: string, value: string) {
  try { const config = parseJsonObject(form.outbound); config[key] = value; form.outbound = JSON.stringify(config, null, 2); }
  catch { ElMessage.warning('请先修正连接配置 JSON'); }
}
function changeProtocol() { form.outbound = defaultOutboundConfig(form.protocol); form.stream = '{}'; }
function parseImport() {
  const parsed = parseThirdPartyLines(raw.value);
  const first = parsed.lines[0];
  if (!first) { importMessage.value = parsed.errors[0] || '没有识别到出口'; return; }
  Object.assign(form, { name: first.resourceName, host: first.host, port: first.port, protocol: first.outboundType,
    region: first.regionCode, provider: first.providerName, outbound: JSON.stringify(first.outboundConfig, null, 2),
    stream: JSON.stringify(first.streamConfig, null, 2), probe: JSON.stringify(first.probeConfig, null, 2) });
  raw.value = '';
  importMessage.value = `已预填第 1 条，共识别 ${parsed.lines.length} 条。请核对后保存；多条不会自动批量导入。${first.warnings.join('；')}`;
}
async function save() {
  if (source.value === 'local') {
    if (!localNodeId.value) { ElMessage.warning('请先接入节点，再建立本机出口'); return; }
    emit('local', localNodeId.value); visible.value = false; return;
  }
  saving.value = true;
  try {
    if (!form.name.trim() || !form.host.trim()) throw new Error('请填写出口名称与地址');
    if (!Number.isInteger(form.port) || form.port < 1 || form.port > 65535) throw new Error('端口必须为 1–65535');
    const outbound = parseJsonObject(form.outbound), stream = parseJsonObject(form.stream), probe = parseJsonObject(form.probe);
    ensureNoHongKongHysteria(form.protocol, form.region); validateProtocolConfig(form.protocol, outbound);
    const resource = { name: form.name.trim(), region_code: form.region.trim(), provider_name: form.provider.trim(),
      ownership: source.value === 'third_party' ? 'third_party' : 'self_hosted', enabled: true };
    if (!resourceId.value) resourceId.value = await apiClient.createExitResource(resource);
    else await apiClient.updateExitResource(resourceId.value, resource);
    const id = await apiClient.createExitEndpoint({ exit_resource_id: resourceId.value, name: form.name.trim(), host: form.host.trim(),
      port: form.port, outbound_type: form.protocol, outbound_config: outbound, stream_config: stream, probe_config: probe, enabled: true });
    raw.value = ''; form.outbound = '{}'; visible.value = false; emit('saved', [id]);
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : '保存出口失败'); }
  finally { saving.value = false; }
}
</script>
<template>
  <el-dialog v-model="visible" title="新增统一出口" width="720px" :close-on-click-modal="!saving" :close-on-press-escape="!saving" :show-close="!saving" destroy-on-close>
    <el-form label-position="top" @submit.prevent>
      <el-form-item label="出口来源"><el-select v-model="source" :disabled="!!resourceId">
        <el-option label="第三方出口" value="third_party" /><el-option label="普通自建上游（已有代理服务）" value="ordinary_self" /><el-option label="节点本机出口（由 Agent 建立）" value="local" />
      </el-select></el-form-item>
      <template v-if="source === 'local'">
        <el-form-item label="所属节点"><el-select v-model="localNodeId" placeholder="选择已接入节点"><el-option v-for="node in nodes" :key="node.id" :value="node.id" :label="node.name" /></el-select></el-form-item>
        <p>继续后使用节点本机出口表单；不会自动建立入口、绑定或分组。</p>
      </template>
      <template v-else>
        <p class="quick-hint">上游已有代理服务即可登记，无需 SSH 或安装 Agent。出口凭证用于连接上游，不会进入用户订阅。</p>
        <el-form-item label="粘贴分享链接、Clash/mihomo YAML 或 Xray outbound JSON"><el-input v-model="raw" type="textarea" :rows="3" autocomplete="off" /></el-form-item>
        <el-button @click="parseImport">识别并预填</el-button>
        <el-alert v-if="importMessage" :title="importMessage" type="info" :closable="false" />
        <el-form-item label="出口名称" required><el-input v-model="form.name" /></el-form-item>
        <div class="quick-fields"><el-form-item label="出口地址" required><el-input v-model="form.host" /></el-form-item><el-form-item label="出口端口"><el-input-number v-model="form.port" :min="1" :max="65535" /></el-form-item></div>
        <div class="quick-fields"><el-form-item label="地区代码"><el-input v-model="form.region" placeholder="可选" /></el-form-item><el-form-item label="供应商"><el-input v-model="form.provider" /></el-form-item></div>
        <el-form-item label="出口协议"><el-select v-model="form.protocol" @change="changeProtocol"><el-option v-for="item in outboundOptionsForRegion(form.region)" :key="item.value" v-bind="item" /></el-select></el-form-item>
        <el-form-item v-if="form.protocol === 'vless'" label="VLESS 安全模式"><el-select v-model="security"><el-option v-for="item in vlessSecurityOptions" :key="item.value" v-bind="item" /></el-select></el-form-item>
        <div class="quick-fields"><el-form-item v-for="field in credentialFields" :key="field[0]" :label="field[1]"><el-input :model-value="configText(field[0])" :type="field[0] === 'password' ? 'password' : 'text'" :show-password="field[0] === 'password'" autocomplete="off" @update:model-value="setConfig(field[0], $event)" /></el-form-item></div>
        <details><summary>高级连接配置</summary><el-form-item label="连接配置 JSON"><el-input v-model="form.outbound" type="textarea" :rows="5" /></el-form-item><el-form-item label="传输配置 JSON"><el-input v-model="form.stream" type="textarea" :rows="3" /></el-form-item><el-form-item label="探测配置 JSON"><el-input v-model="form.probe" type="textarea" :rows="2" /></el-form-item></details>
        <el-alert v-if="resourceId" title="出口资源已创建。连接档案尚未完成时，可修正后重试，不会重复创建资源。" type="info" :closable="false" />
      </template>
    </el-form>
    <template #footer><el-button :disabled="saving" @click="visible = false">取消</el-button><el-button data-testid="quick-exit-save" type="primary" :loading="saving" @click="save">{{ source === 'local' ? '继续配置本机出口' : '保存出口' }}</el-button></template>
  </el-dialog>
</template>
<style scoped>
.quick-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 16px; }
.quick-hint { color: var(--ink-soft); margin: 0 0 16px; }
@media (max-width: 640px) { .quick-fields { grid-template-columns: 1fr; } }
</style>
