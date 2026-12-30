<!-- 在原线路详情内展示配置阻断项，保留原始入口、出口和最近心跳详情。 -->
<script setup lang="ts">
import { computed } from 'vue';
import { useRouter } from 'vue-router';
import { ArrowRight, CircleCheck, Connection, Warning } from '@element-plus/icons-vue';
import type { PlanInfo } from '@/services/api';
import { lineDiagnostics, type DiagnosticLine } from './lineDiagnostics';

const props = defineProps<{ selected?: DiagnosticLine; plans?: PlanInfo[] }>();
const drawerOpen = defineModel<boolean>({required:true});
const emit = defineEmits<{ edit: [id: string] }>();
const router = useRouter();
const checks = computed(() => props.selected ? lineDiagnostics(props.selected, props.plans) : []);
const blocked = computed(() => checks.value.filter(step => step.ok === false).length);
const pending = computed(() => checks.value.some(step => step.ok === null));
function editEntry(id:string) { emit('edit', id); }
function observedAt(value?: string) {
  if (!value) return "未上报";
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toLocaleString("zh-CN", { hour12: false }) : value;
}
function probeLabel(value?: string) {
  return (
    (
      { healthy: "探测正常", degraded: "探测降级", unhealthy: "探测失败", offline: "探测离线", unknown: "未确认" } as Record<string, string>
    )[value || "unknown"] || "未上报"
  );
}
</script>
<template>
  <el-drawer v-model="drawerOpen" title="线路详情" size="min(620px, 100vw)" destroy-on-close>
    <template v-if="selected"
      ><div class="line-drawer-heading">
        <span class="line-symbol"
          ><el-icon><Connection /></el-icon
        ></span>
        <div>
          <h2>{{ selected.displayName }}</h2>
          <p>{{ selected.protocol }}</p>
        </div>
        <el-tag :type="selected.config.type">{{ selected.config.label }}</el-tag>
      </div>
      <section aria-label="用户订阅可见性诊断" data-testid="visibility-diagnostics">
        <div class="diagnostic-summary">
          <strong>用户订阅可见性诊断</strong>
          <el-tag :type="blocked ? 'danger' : pending ? 'warning' : 'success'">
            {{ blocked ? blocked + ' 项阻断' : pending ? '待确认' : '配置检查通过' }}
          </el-tag>
        </div>
        <ol>
          <li v-for="(step, index) in checks" :key="step.name" :class="{ blocked: step.ok === false, pending: step.ok === null }">
            <el-icon aria-hidden="true"><CircleCheck v-if="step.ok" /><Warning v-else /></el-icon>
            <div>
              <strong>{{ index + 1 }}. {{ step.name }}</strong>
              <p>{{ step.detail }}</p>
            </div>
            <el-button v-if="!step.ok && step.to" type="primary" plain size="small" @click="router.push(step.to)">{{ step.action }}</el-button>
          </li>
        </ol>
        <p class="line-state-note">仅检查线路配置。个人订阅还受套餐、有效期及剩余流量限制。</p>
      </section>
      <div class="line-drawer-route">
        <div>
          <small>客户端公布入口</small><strong>{{ selected.entryAddress }}</strong>
        </div>
        <el-icon><ArrowRight /></el-icon>
        <div>
          <small>处理节点</small><strong>{{ selected.accessNodeName }}</strong>
        </div>
        <el-icon><ArrowRight /></el-icon>
        <div>
          <small>出口地址</small><strong>{{ selected.exitAddress }}</strong><small>{{ selected.exitEndpointName || "未配置" }}</small>
        </div>
      </div>
      <el-descriptions :column="1" border
        ><el-descriptions-item label="入口名称">{{ selected.accessEntryName || "未配置" }}</el-descriptions-item
        ><el-descriptions-item label="访问分组">{{
          selected.memberships.map((g) => g.name).join("、") || "未加入分组"
        }}</el-descriptions-item
        ><el-descriptions-item label="节点心跳">{{ observedAt(selected.node?.lastHeartbeatAt) }}</el-descriptions-item
        ><el-descriptions-item label="出口探测">{{ probeLabel(selected.exit?.lastProbeStatus) }}</el-descriptions-item
        ><el-descriptions-item label="备注">{{ selected.remark || "—" }}</el-descriptions-item></el-descriptions
      >
      <p class="line-state-note">这里分别展示配置与探测状态；实际连通性仍以客户端连接结果为准。</p>
      <div class="line-drawer-actions">
        <el-button type="primary" @click="editEntry(selected.accessEntryId)">管理入口与绑定</el-button
        ><el-button @click="router.push('/admin/line-groups')">分组授权</el-button>
      </div></template
    >
    <el-empty v-else description="此线路已不存在，请刷新列表" />
  </el-drawer>
</template>
<style scoped src="../../styles/lines-workspace.css"></style>
<style scoped>
.diagnostic-summary, li { display:flex; align-items:center; gap:12px; }
.diagnostic-summary { justify-content:space-between; margin:22px 0 12px; }
ol { display:grid; gap:8px; padding:0; margin:0; }
li { padding:12px; border:1px solid var(--border); border-radius:11px; background:var(--el-fill-color-lighter); }
li div { flex:1; min-width:0; overflow-wrap:anywhere; }
li p { margin:5px 0 0; font-size:13px; color:var(--ink-soft); }
li .el-icon { color:var(--el-color-success); font-size:18px; }
li.blocked { border-color:var(--el-color-danger-light-5); background:var(--el-color-danger-light-9); }
.blocked strong, .blocked .el-icon { color:var(--el-color-danger); }
.pending .el-icon { color:var(--el-color-warning); }
@media(max-width:520px) { li { flex-wrap:wrap; } li div { flex-basis:78%; } li button { margin-left:30px; } }
</style>
