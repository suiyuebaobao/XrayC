<!-- 快速配置的进度与缺口提示。只预选待修复的对象，不自动写入资源。 -->
<script setup lang="ts">
import { computed } from 'vue';
import { ArrowRight, Check, Warning } from '@element-plus/icons-vue';
import { bindingLabel, quickModules, type QuickModule } from './operations';
import { labels, progressLabel, type Pipeline } from './pipeline';
const props = defineProps<{ state: Pipeline; disabled: boolean }>();
const emit = defineEmits<{ open: [step: QuickModule]; fix: [step: 'group' | 'plan', ids: string[]] }>();
const notices = computed(() => [
  { step: 'group' as const, items: props.state.missingGroups.map((item) => ({ id: item.id, name: bindingLabel(item) })),
    reason: '条已启用线路尚未加入启用分组，用户在订阅中看不到这些线路。', button: '一键补入分组' },
  { step: 'plan' as const, items: props.state.missingPlans, reason: '个分组尚未授权给启用中的套餐。', button: '一键授权套餐' },
].filter((n) => n.items.length));
function notified(id: QuickModule) { return notices.value.some((notice) => notice.step === id); }
</script>

<template>
  <div class="pipeline" aria-label="配置进度" data-testid="quick-pipeline">
    <button v-for="({ id }, index) in quickModules" :key="id" type="button" :disabled="disabled"
      :class="{ pending: notified(id) }" aria-haspopup="dialog" @click="emit('open', id)">
      <span>{{ '①②③④⑤⑥'[index] }} {{ labels[id] }}</span>
      <strong>{{ progressLabel(id, state) }}
        <el-icon v-if="notified(id)"><Warning /></el-icon><el-icon v-else-if="state.counts[id]"><Check /></el-icon>
      </strong>
    </button>
  </div>
  <div v-for="n in notices" :key="n.step" class="gap" role="status">
    <el-icon :size="20"><Warning /></el-icon>
    <div><strong>{{ n.items.length }} {{ n.reason }}</strong>
      <p>{{ n.items.slice(0, 3).map((item) => item.name).join('、') }}{{ n.items.length > 3 ? ' 等' : '' }}</p>
    </div>
    <el-button type="warning" :data-testid="`quick-fix-${n.step}`" :disabled="disabled"
      @click="emit('fix', n.step, n.items.map((item) => item.id))">{{ n.button }}<el-icon><ArrowRight /></el-icon></el-button>
  </div>
</template>

<style scoped>
.pipeline { display:grid; grid-template-columns:repeat(6,minmax(0,1fr)); gap:10px; }
.pipeline button { text-align:left; font:inherit; color:var(--ink-soft); padding:14px 12px; border:1px solid var(--border); border-radius:10px; background:var(--surface); cursor:pointer; }
.pipeline button:hover { border-color:var(--accent); }
.pipeline strong { display:flex; align-items:center; gap:4px; margin-top:9px; color:var(--accent-dark); }
.pipeline strong i { color:var(--el-color-success); }
.pipeline .pending { background:#fffaef; border-color:#e99a26; box-shadow:inset 0 0 0 1px #e99a26; }
.pending, .pending strong, .pending strong i { color:#995600; }
.gap { display:flex; align-items:center; gap:12px; margin-top:12px; padding:14px 18px; border:1px solid #f7c77a; background:#fff8ec; color:#824700; border-radius:10px; }
.gap div { flex:1; min-width:0; overflow-wrap:anywhere; }
.gap p { margin:4px 0 0; font-size:13px; }
.gap button { --el-button-bg-color:#b95c00; --el-button-border-color:#b95c00; }
.gap button i { margin-left:6px; }
@media(max-width:1160px) { .pipeline { grid-template-columns:repeat(3,minmax(0,1fr)); } }
@media(max-width:640px) {
  .pipeline { grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
  .pipeline button { padding:10px; }
  .gap { flex-wrap:wrap; padding:12px; }
  .gap button { margin-left:32px; }
}
</style>
