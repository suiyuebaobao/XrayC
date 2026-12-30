<!-- 出口新增、编辑、简易模式共用。普通输入同步协议 JSON，本机出口按实际选择的域名限制安全模式。 -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import type { ThirdPartyExitEndpointOutboundType as Protocol } from '@/services/api';
import { defaultOutboundConfig, outboundOptionsForRegion, vlessSecurityFromConfigText, vlessSecurityOptions, type VlessSecurityMode } from '../exit-pools/exitPoolsPageHelpers';
import { localExitShadowsocksMethodOptions, localExitVlessSecurityOptionsForDomainKind } from '../access-lines/localExitLines';
import { changeSecurity, configObject, fieldIssue, protocolFields, readField, updateField, type ProtocolField } from './exitProtocol';

const props = defineProps<{ region: string; local?: boolean; domainId?: string; prefix?: string }>();
const protocol = defineModel<Protocol>('protocol', { required: true });
const outbound = defineModel<string>('outbound', { required: true });
const stream = defineModel<string>('stream', { required: true });
const probe = defineModel<string>('probe', { required: true });
const options = computed(() => outboundOptionsForRegion(props.region));
const security = computed(() => vlessSecurityFromConfigText(outbound.value));
const choices = computed(() => props.local
  ? localExitVlessSecurityOptionsForDomainKind(props.domainId ? 'direct' : '') : vlessSecurityOptions);
const fields = computed(() => protocolFields(protocol.value, security.value, props.local));
const touched = ref<string[]>([]);
const config = computed(() => {
  try { return configObject(outbound.value, '连接配置'); }
  catch { return null; }
});
watch([protocol, security], () => { touched.value = []; });
function blur(field: ProtocolField) {
  if (!touched.value.includes(field.key)) touched.value.push(field.key);
}
function setProtocol(type: Protocol) {
  protocol.value = type;
  outbound.value = defaultOutboundConfig(type);
  stream.value = '{}';
}
function setSecurity(value: VlessSecurityMode) {
  try { outbound.value = changeSecurity(outbound.value, value); }
  catch { ElMessage.warning('请先修正高级连接配置'); }
}
function setField(key: string, value: string | undefined) {
  if (config.value) outbound.value = updateField(outbound.value, key, value ?? '');
}
</script>

<template>
  <div class="protocol-fields">
    <el-form-item :label="prefix ? '出口协议' : '协议'">
      <el-select :model-value="protocol" :disabled="local" @change="setProtocol">
        <el-option v-for="item in options" :key="item.value" v-bind="item" />
      </el-select>
    </el-form-item>
    <el-form-item v-if="protocol === 'vless'" label="VLESS 安全模式">
      <el-select :model-value="security" :disabled="!config" @change="setSecurity">
        <el-option v-for="item in choices" :key="item.value" v-bind="item" />
      </el-select>
    </el-form-item>
    <slot />
    <template v-if="config">
      <el-form-item v-for="field in fields" :key="field.key" :label="field.label" :required="field.required"
        :error="touched.includes(field.key) ? fieldIssue(field, config, protocol) : ''" :class="{ wide: field.key === 'uuid' }">
        <el-select v-if="field.choices || field.key === 'method'" :model-value="readField(config, field.key)"
          filterable allow-create default-first-option clearable placeholder="选择或输入"
          @blur="blur(field)" @update:model-value="setField(field.key, $event)">
          <el-option v-for="choice in field.choices || localExitShadowsocksMethodOptions.map((o) => o.value)"
            :key="choice" :label="choice" :value="choice" />
        </el-select>
        <el-input v-else :model-value="readField(config, field.key)" :type="field.key === 'password' ? 'password' : 'text'"
          :show-password="field.key === 'password'" autocomplete="off" :data-testid="'exit-field-' + field.key"
          @blur="blur(field)" @update:model-value="setField(field.key, $event)" />
      </el-form-item>
    </template>
    <el-alert v-else class="wide" type="error" title="请先修正高级连接配置中的 JSON" :closable="false" />
  </div>
  <details class="config-json">
    <summary>高级连接 / 传输 / 探测配置（自动生成 JSON，一般无需手填）</summary>
    <el-form-item label="连接配置 JSON"><el-input v-model="outbound" type="textarea" :rows="6" autocomplete="off" /></el-form-item>
    <el-form-item label="Stream 配置 JSON"><el-input v-model="stream" type="textarea" :rows="3" autocomplete="off" /></el-form-item>
    <el-form-item label="探测配置 JSON"><el-input v-model="probe" type="textarea" :rows="3" autocomplete="off" /></el-form-item>
  </details>
</template>

<style scoped>
.protocol-fields { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:0 16px; }
.protocol-fields :deep(.el-form-item) { min-width:0; }
.protocol-fields :deep(.el-form-item__error) { position:static; margin-top:4px; }
.protocol-fields :deep(.el-input-number), .protocol-fields :deep(.el-select) { width:100%; }
.wide { grid-column:1 / -1; }
.config-json { padding:0 12px; border-radius:10px; border:1px dashed var(--el-border-color); background:var(--el-fill-color-light); }
summary { padding:12px 0; cursor:pointer; font-size:13px; line-height:1.6; color:var(--el-text-color-regular); }
summary:hover { color:var(--accent); }
@media(max-width:650px) { .protocol-fields { grid-template-columns:minmax(0,1fr); } }
</style>
