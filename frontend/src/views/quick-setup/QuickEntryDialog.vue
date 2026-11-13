<!-- 入口沿用现有表单、连接方式、传输和端口护栏；不隐式创建出口。 -->
<script setup lang="ts">
import { computed, reactive, ref, toRef, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { apiClient, type AccessEntrySummary, type AccessNodeSummary, type ExitEndpointSummary, type ExitResourceSummary } from '@/services/api';
import AccessEntryDialog from '@/views/access-entries/AccessEntryDialog.vue';
import type { AccessEntryFormState } from '@/views/access-entries/entryFormState';
import { entryPayloadForMode, selectedEntryNetworkModes, entryTransportsCarriageFromMode } from '@/views/access-entries/entryPayload';
import { availableConnectionModes } from '@/views/access-entries/entryConnectionMode';
import { useEntryPortDefaults } from '@/views/access-entries/useEntryPortDefaults';
import { isCfSupportedHttpsPort } from '@/views/access-entries/entryProtocolMatrix';
import { createAddressDirtyFlags, resetAddressDirtyFlags, applyNodeAddressDefaults, applyProtocolFieldDefaults, nodeListenHostForMode } from '@/views/access-entries/useEntryAddressAutofill';
const visible = defineModel<boolean>({ required: true });
const props = defineProps<{ nodes: AccessNodeSummary[]; entries: AccessEntrySummary[]; exits: ExitEndpointSummary[]; resources: ExitResourceSummary[]; initial?: AccessEntrySummary; nodeId?: string }>();
const emit = defineEmits<{ saved: [ids: string[]] }>();
const saving = ref(false);
const mode = computed(() => props.initial ? 'edit' as const : 'create' as const);
const form = reactive<AccessEntryFormState>({ id: '', accessNodeId: '', name: '', listenHost: '', listenPort: 443,
  protocol: 'vless', transport: 'tcp', transports: ['tcp'], carriage: 'tcp', security: 'reality', serverName: '',
  vlessQuantumEncryption: false, wsPath: '', wsHost: '', cdnEnabled: false, cdnProvider: '', cdnHostname: '',
  nodeDomainId: '', connectionMode: 'ip', enabled: true, sortWeight: 100 });
const dirty = createAddressDirtyFlags();
const node = computed(() => props.nodes.find((item) => item.id === form.accessNodeId));
const domain = computed(() => node.value?.domains.find((item) => item.id === form.nodeDomainId)?.domain || '');
const { portError, applyDefaultPort } = useEntryPortDefaults({ entryForm: form, entryMode: mode,
  entries: toRef(props, 'entries'), exitEndpoints: toRef(props, 'exits'), exitResources: toRef(props, 'resources') });

function defaults() {
  if (!availableConnectionModes(node.value?.domains || []).includes(form.connectionMode)) form.connectionMode = 'ip';
  if (form.nodeDomainId && !node.value?.domains.some((item) => item.id === form.nodeDomainId)) form.nodeDomainId = '';
  applyNodeAddressDefaults(form, node.value, dirty, form.connectionMode, domain.value);
  applyProtocolFieldDefaults(form, node.value, dirty);
  applyDefaultPort();
}
function fieldsNormalized() { applyProtocolFieldDefaults(form, node.value, dirty); }
watch(visible, (open) => {
  if (!open) return;
  const initial = props.initial;
  if (initial) {
    const selectedDomain = props.nodes.find((item) => item.id === initial.accessNodeId)?.domains.find((item) => item.id === initial.nodeDomainId);
    Object.assign(form, { ...initial, ...entryTransportsCarriageFromMode(initial.protocol, initial.transport),
      connectionMode: initial.cdnEnabled || selectedDomain?.kind === 'cf' ? 'cf' : selectedDomain?.kind === 'direct' ? 'domain' : 'ip' });
  } else {
    const selected = props.nodes.find((item) => item.id === props.nodeId) || props.nodes[0];
    Object.assign(form, { id: '', accessNodeId: selected?.id || '', name: '', listenHost: nodeListenHostForMode(selected, 'ip'),
      listenPort: 443, protocol: 'vless', transport: 'tcp', transports: ['tcp'], carriage: 'tcp', security: 'reality',
      serverName: '', vlessQuantumEncryption: false, wsPath: '', wsHost: '', cdnEnabled: false, cdnProvider: '',
      cdnHostname: '', nodeDomainId: '', connectionMode: 'ip', enabled: true, sortWeight: 100 });
  }
  resetAddressDirtyFlags(dirty, form, node.value, mode.value);
  if (!initial) defaults();
}, { immediate: true });

async function save() {
  if (!form.accessNodeId || !form.name.trim()) { ElMessage.warning('请填写入口名称并选择节点'); return; }
  if (portError.value) { ElMessage.warning(portError.value); return; }
  const modes = selectedEntryNetworkModes(form);
  if (!modes.length || (props.initial && modes.length > 1)) { ElMessage.warning('编辑入口只能保存一个传输模式；多模式请新建入口'); return; }
  if (Number(form.listenPort) + modes.length - 1 > 65535) { ElMessage.warning('入口端口超出 65535'); return; }
  if (form.connectionMode === 'cf' && modes.some((_, index) => !isCfSupportedHttpsPort(Number(form.listenPort) + index))) {
    ElMessage.warning('CF 入口端口必须属于 CF 支持的 HTTPS 端口'); return;
  }
  saving.value = true;
  const savedIds: string[] = [];
  try {
    const payloads = modes.map((item, index) => entryPayloadForMode(form, item, index, modes.length));
    if (props.initial) { await apiClient.updateAccessEntry(props.initial.id, payloads[0]); savedIds.push(props.initial.id); }
    else for (const payload of payloads) savedIds.push(await apiClient.createAccessEntry(payload));
    visible.value = false; emit('saved', savedIds);
  } catch (error) {
    if (savedIds.length) { visible.value = false; emit('saved', savedIds); }
    ElMessage.error(savedIds.length ? '部分入口已保存，请刷新后查看其余传输模式' : error instanceof Error ? error.message : '保存入口失败');
  } finally { saving.value = false; }
}
</script>
<template>
  <AccessEntryDialog v-model="visible" :title="initial ? '修改入口' : '建立入口'" :access-nodes="nodes" :entry-form="form" :saving="saving" :port-error="portError"
    @save="save" @access-node-change="defaults" @connection-mode-change="defaults" @node-domain-change="defaults" @cdn-mode-change="defaults"
    @fields-normalized="fieldsNormalized" @listen-host-input="dirty.listenHost = true" @cdn-hostname-input="dirty.cdnHostname = true"
    @server-name-input="dirty.serverName = true" @transport-path-input="dirty.wsPath = true" @transport-host-input="dirty.wsHost = true" />
</template>
