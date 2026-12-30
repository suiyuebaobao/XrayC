<!-- 入口数来自节点的实际入口列表，一条入口绑定多个出口仍只计一次。 -->
<script setup lang="ts">
import { computed, ref } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import type { RelayNodeView } from './types';
import { maintenanceApi } from '@/services/api/clients/maintenance';
import { domainRows } from './domainSwitch';

const props = defineProps<{ node: RelayNodeView }>();
const emit = defineEmits<{ changed: [] }>();
const rows = computed(() => domainRows(props.node.domains, props.node.entries ?? []));
const busy = ref('');
type Row = ReturnType<typeof domainRows>[number];
async function move(source: Row['sources'][number], target: Row) {
  if (busy.value) return;
  busy.value = target.id;
  try {
    const warning = target.certStatus === 'valid' ? '' : '目标证书尚未确认有效，切换可能导致连接中断。';
    await ElMessageBox.confirm(
      '将 ' + source.domain + ' 上的 ' + source.rows.length + ' 个入口及关联线路切换到 ' + target.domain +
      '。' + warning + '等待节点同步后，用户需要更新订阅。',
      '确认切换入口域名', { type: 'warning', confirmButtonText: '确认切换', cancelButtonText: '取消' },
    );
    const result = await maintenanceApi.switchDomain(props.node.id, source.id, target.id);
    ElMessage.success('已切换 ' + result.switched_entry_count + ' 个入口、' + result.switched_line_count + ' 条线路，等待节点同步');
    emit('changed');
  } catch (e) {
    if (e !== 'cancel' && e !== 'close') ElMessage.error(e instanceof Error ? e.message : '域名切换失败，请刷新后重试');
  } finally { busy.value = ''; }
}
</script>
<template>
  <article v-for="target in rows" :key="target.id" class="domain-choice" :class="{available: target.sources.length && !target.rows.length}" data-testid="domain-row">
    <div>
      <strong>{{ target.domain }}</strong>
      <el-tag size="small" effect="plain" :type="target.kind === 'cf' ? 'primary' : 'info'">
        {{ target.kind === 'cf' ? 'CF 域名' : '直连域名' }}{{ target.isPrimary ? ' · 主' : '' }}
      </el-tag>
      <span class="count">当前承载 {{ target.rows.length }} 个入口</span>
      <small>证书状态　{{ target.certStatus || '未上报' }}</small>
    </div>
    <div v-for="source in target.sources" :key="source.id" class="move">
      <small v-if="target.sources.length > 1">从 {{ source.domain }}</small>
      <el-button type="primary" :loading="busy === target.id" :disabled="!!busy" data-testid="switch-domain"
        :aria-label="'从 ' + source.domain + ' 切换 ' + source.rows.length + ' 个入口到 ' + target.domain"
        @click="move(source, target)">将 {{ source.rows.length }} 个入口一键切到此域名</el-button>
    </div>
  </article>
  <small v-if="node.domains.some(d => d.kind === 'cf')" class="cf-help">CF 域名经 DNS-01 自动签发/续期，未配置 Token 时回退复用直连证书。</small>
</template>
<style scoped>
.domain-choice, .domain-choice > div { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.domain-choice { padding:14px; justify-content:space-between; border:1px solid var(--border); border-radius:12px; background:var(--surface); }
.domain-choice strong, .move { overflow-wrap:anywhere; }
.domain-choice.available { background:var(--el-color-success-light-9); border-color:var(--el-color-success-light-7); }
small { line-height:1.6; color:var(--ink-soft); }
.count { font-weight:600; font-size:13px; }
</style>
