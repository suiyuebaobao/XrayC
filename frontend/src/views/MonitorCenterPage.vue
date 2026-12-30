<!--
  本文件是「监控中心」装配入口（阶段E 前端合并）。
  它把原运营中心与健康检查两页合并到一个五 tab 页面，并新增平台/节点资源与流量 tab。
  数据复用双 composable：useOperationsPage（运营 summary/控制面/账本）+ useHealthCheck（健康），
  外加新 usePlatformMetrics（控制面资源）；刷新按钮一次性触发三者重新加载。
  本文件只做装配与刷新编排，所有卡片/列表/资源面板都拆到 operations/health/monitor 子组件。
  共享样式沿用运营中心非 scoped 约定，以便覆盖拆出的局部组件结构类。
-->
<script setup lang="ts">
import { Refresh } from '@element-plus/icons-vue';
import { defineAsyncComponent, onBeforeUnmount, ref, watch } from 'vue';
import PageHeader from '@/components/PageHeader.vue';
import OperationsActivitySection from '@/views/operations/OperationsActivitySection.vue';
import OperationsHero from '@/views/operations/OperationsHero.vue';
import OperationsLedgerRankingCard from '@/views/operations/OperationsLedgerRankingCard.vue';
import OperationsMetricGrid from '@/views/operations/OperationsMetricGrid.vue';
import OperationsProbeCard from '@/views/operations/OperationsProbeCard.vue';
import OperationsRuntimeCard from '@/views/operations/OperationsRuntimeCard.vue';
import OperationsStatusSettingsSection from '@/views/operations/OperationsStatusSettingsSection.vue';
import { useOperationsPage } from '@/views/operations/useOperationsPage';
import HealthLineCards from '@/views/health/HealthLineCards.vue';
import HealthNodeCards from '@/views/health/HealthNodeCards.vue';
import HealthPoolList from '@/views/health/HealthPoolList.vue';
import HealthSummaryCards from '@/views/health/HealthSummaryCards.vue';
import HealthTrafficPanel from '@/views/health/HealthTrafficPanel.vue';
import { formatTime } from '@/views/health/format';
import { useHealthCheck } from '@/views/health/useHealthCheck';
import PlatformResourcePanel from '@/views/monitor/PlatformResourcePanel.vue';
import NodeResourcePanel from '@/views/monitor/NodeResourcePanel.vue';
import MonitorTrafficPanel from '@/views/monitor/MonitorTrafficPanel.vue';
import { usePlatformMetrics } from '@/views/monitor/usePlatformMetrics';
import { useNodeTraffic } from '@/views/monitor/useNodeTraffic';

const OperationsAlertWebhookSection = defineAsyncComponent(() => import('./operations/OperationsAlertWebhookSection.vue'));
const panels = ref<string[]>([]);
const activeTab = ref('overview');
const healthBoardTab = ref('node');
const diagnostics = ref(false);
let diagnosticTimer: ReturnType<typeof setTimeout> | undefined;
const ops = useOperationsPage({
  includeDetails: () => diagnostics.value || ['node-resource', 'traffic'].includes(activeTab.value),
  includeRanking: () => diagnostics.value,
});
const health = useHealthCheck({ active: () => activeTab.value === 'health' });
const platform = usePlatformMetrics();
const nodeTraffic = useNodeTraffic();

watch(activeTab, (tab) => {
  if (tab === 'platform') void platform.load();
  else if (tab === 'node-resource') { void ops.load(); void nodeTraffic.load(); }
  else if (tab === 'traffic' || tab === 'overview') void ops.load();
});
watch(diagnostics, (expanded) => {
  if (diagnosticTimer) clearTimeout(diagnosticTimer);
  if (expanded) diagnosticTimer = setTimeout(() => { diagnostics.value = false; }, 10 * 60 * 1000);
  void ops.load();
});
onBeforeUnmount(() => { if (diagnosticTimer) clearTimeout(diagnosticTimer); });
function refreshAll() {
  if (activeTab.value === 'health') void health.load();
  else if (activeTab.value === 'platform') void platform.load();
  else {
    void ops.load();
    if (activeTab.value === 'node-resource') void nodeTraffic.load();
  }
}

function alertType(severity: string) {
  return severity === 'danger' ? 'danger' : severity === 'warning' ? 'warning' : 'info';
}
</script>

<template>
  <PageHeader title="监控中心" description="运行总览、平台/节点资源占用、业务流量与健康检查统一入口，全部来自真实运行上报。">
    <el-button :icon="Refresh" :loading="ops.loading.value || platform.loading.value || nodeTraffic.loading.value" @click="refreshAll">刷新</el-button>
  </PageHeader>

  <el-tabs v-model="activeTab" class="monitor-tabs">
    <!-- 运行总览：原运营中心全部内容 -->
    <el-tab-pane label="运行总览" name="overview">
      <el-alert
        v-if="ops.summaryError.value"
        class="operations-alert"
        :title="ops.summaryError.value"
        type="warning"
        show-icon
        :closable="false"
      />

      <el-skeleton v-if="ops.loading.value && !ops.summary.value" :rows="8" animated />
      <template v-else>
        <OperationsHero
          :summary="ops.summary.value"
          :runtime-metric-status="ops.runtimeMetricStatus.value"
        />

        <el-alert
          v-if="ops.summary.value && ops.runtimeMetricStatus.value !== 'fresh'"
          class="operations-alert"
          :title="ops.runtimeMetricAlertTitle.value"
          :type="ops.runtimeMetricAlertType.value"
          show-icon
          :closable="false"
        />

        <OperationsMetricGrid :cards="ops.metricCards.value" />

        <el-card v-if="ops.summary.value" shadow="never" class="operations-card production-alerts-card">
          <template #header>
            <div class="operations-card__header">
              <strong>生产告警</strong>
              <el-tag
                :type="ops.alertSummary.value.dangerCount > 0 ? 'danger' : ops.alertSummary.value.warningCount > 0 ? 'warning' : 'success'"
                effect="plain"
              >
                {{ ops.alertSummary.value.totalCount }} 条
              </el-tag>
            </div>
          </template>
          <el-empty v-if="ops.productionAlerts.value.length === 0" description="暂无生产告警" />
          <el-table v-else :data="ops.productionAlerts.value" class="production-alerts-table">
            <el-table-column label="级别" width="100">
              <template #default="{ row }">
                <el-tag :type="alertType(row.severity)" effect="dark">{{ row.severity }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="告警" min-width="260">
              <template #default="{ row }">
                <strong>{{ row.title }}</strong>
                <div class="production-alerts-table__meta">{{ row.message }}</div>
              </template>
            </el-table-column>
            <el-table-column label="资源" min-width="180">
              <template #default="{ row }">
                {{ row.resourceName || row.resourceId || row.resourceType }}
              </template>
            </el-table-column>
            <el-table-column label="检测时间" prop="detectedAt" min-width="180" />
          </el-table>
        </el-card>

        <el-card shadow="never" class="operations-card">
          <el-switch v-model="diagnostics" active-text="展开诊断明细（10 分钟）" aria-label="展开诊断明细" />
          <p class="muted">日常查看汇总与告警；排障时展开线路、探测和事件明细，十分钟后自动收起。</p>
        </el-card>
        <div v-if="diagnostics">
        <OperationsLedgerRankingCard
          :error="ops.ledgerRankingError.value"
          :hint="ops.ledgerRankingHint.value"
          :rows="ops.ledgerRankingRows.value"
        />
        <OperationsRuntimeCard
          :error="ops.nodeDetailError.value"
          :lines="ops.runtimeLines.value"
          :runtime-metric-status="ops.runtimeMetricStatus.value"
        />
        <OperationsProbeCard
          :error="ops.probeError.value"
          :message="ops.probeMessage.value"
          :node-detail-error="ops.nodeDetailError.value"
          :probing-exit-endpoint-id="ops.probingExitEndpointId.value"
          :targets="ops.operationProbeTargets.value"
          @trigger="ops.triggerOperationsProbe"
        />
        <OperationsActivitySection
          :dirty-node-count="ops.dirtyNodeCount.value"
          :dirty-nodes="ops.dirtyNodes.value"
          :node-detail-error="ops.nodeDetailError.value"
          :recent-events="ops.recentEvents.value"
        />
        </div>
        <el-collapse v-model="panels">
          <el-collapse-item title="监控与保留设置" name="policies">
            <OperationsAlertWebhookSection v-if="panels.includes('policies')" />
        <OperationsStatusSettingsSection
          :saving-settings="ops.savingSettings.value"
          :settings-error="ops.settingsError.value"
          :settings-form="ops.settingsForm.value"
          :settings-message="ops.settingsMessage.value"
          :summary="ops.summary.value"
          @save="ops.saveSettings"
        />
          </el-collapse-item>
        </el-collapse>
      </template>
    </el-tab-pane>

    <!-- 平台资源：控制面 CPU/内存/磁盘 + 数据库存储 -->
    <el-tab-pane label="平台资源" name="platform">
      <PlatformResourcePanel
        :metrics="platform.metrics.value"
        :loading="platform.loading.value"
        :error="platform.error.value"
      />
    </el-tab-pane>

    <!-- 节点资源：每节点 CPU/内存/磁盘（消费 access_nodes[].runtimeMetrics） -->
    <el-tab-pane label="节点资源" name="node-resource">
      <NodeResourcePanel
        :nodes="ops.accessNodes.value"
        :error="ops.nodeDetailError.value"
        :traffic="nodeTraffic.trafficByNode.value"
        :traffic-error="nodeTraffic.error.value"
      />
    </el-tab-pane>

    <!-- 流量：节点/线路业务流量 + 线路实时态 -->
    <el-tab-pane label="流量" name="traffic">
      <MonitorTrafficPanel
        :traffic-health="ops.summary.value?.trafficHealth ?? null"
        :lines="ops.runtimeLines.value"
      />
    </el-tab-pane>

    <!-- 健康检查：原健康检查页全部内容 -->
    <el-tab-pane label="健康检查" name="health">
      <el-alert
        v-if="health.errorMessage.value"
        class="health-alert"
        :title="health.errorMessage.value"
        type="warning"
        show-icon
        :closable="false"
      />

      <el-skeleton v-if="health.loading.value && !health.summary.value" :rows="8" animated />
      <template v-else>
        <HealthSummaryCards :cards="health.overviewCards.value" />
        <el-card v-if="health.summary.value?.trafficHealth" shadow="never" class="health-board">
          <el-tabs v-model="healthBoardTab" class="health-board__tabs">
            <el-tab-pane label="中转节点健康" name="node">
              <HealthTrafficPanel
                kind="node"
                title="中转节点健康"
                description="按中转服务器聚合真实业务流量。"
                :items="health.summary.value.trafficHealth.nodeItems"
                :generated-at="health.summary.value.trafficHealth.generatedAt"
              />
            </el-tab-pane>
            <el-tab-pane label="出口线路健康" name="exit">
              <HealthTrafficPanel
                kind="exit"
                title="出口线路健康"
                description="按线路聚合流量，便于发现消耗和异常。"
                :items="health.summary.value.trafficHealth.exitItems"
                :generated-at="health.summary.value.trafficHealth.generatedAt"
              />
            </el-tab-pane>
            <el-tab-pane label="分组健康" name="group">
              <HealthTrafficPanel
                kind="group"
                title="分组健康"
                description="按分组聚合真实流量。"
                :items="health.summary.value.trafficHealth.groupItems"
                :generated-at="health.summary.value.trafficHealth.generatedAt"
              />
            </el-tab-pane>
          </el-tabs>
        </el-card>

        <el-collapse class="health-details">
          <el-collapse-item title="高级健康详情" name="advanced">
            <HealthNodeCards :nodes="health.nodeCards.value" />
            <HealthLineCards :lines="health.lineCards.value" :refreshed-label="formatTime(health.refreshedAt.value, '刚刚')" />
            <HealthPoolList :pools="health.exitPools.value" />
          </el-collapse-item>
        </el-collapse>
      </template>
    </el-tab-pane>
  </el-tabs>
</template>

<style src="../styles/monitor-center.css"></style>
