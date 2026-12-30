<!--
  本页面用于普通用户查看订阅链接、套餐状态和流量用量。
  它支持复制订阅地址、重置订阅 token 和查看授权线路。
  页面不得展示第三方出口真实地址或上游凭据。
-->
<script setup lang="ts">
import { DocumentCopy, RefreshRight, Refresh, Cellphone, Lightning } from '@element-plus/icons-vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { computed, defineAsyncComponent, onMounted, onUnmounted, ref, watch } from 'vue';
import { usePortalFeaturesStore } from '@/stores/portalFeatures';
import { useSessionStore } from '@/stores/session';
import PageHeader from '@/components/PageHeader.vue';
import { apiClient, type SubscriptionInfo, type UserUsageSummary, type OrderInfo } from '@/services/api';

import { clashImportUrl, serviceStatus, subscriptionQr } from './users/subscriptionStatus';

const SubscriptionQrDialog = defineAsyncComponent(() => import('./users/SubscriptionQrDialog.vue'));
const portal = usePortalFeaturesStore();
const session = useSessionStore();
const orders = ref<OrderInfo[]>([]);
const ordersError = ref('');
const loading = ref(true);
const resetting = ref(false);
const subscription = ref<SubscriptionInfo>();
const usage = ref<UserUsageSummary>();
const usageError = ref('');

const totalTraffic = computed(() => ({
  used: subscription.value?.trafficGb.used ?? 0,
  total: subscription.value?.trafficGb.total ?? 0,
}));
const now = ref(Date.now());
const expiryLabel = computed(() => {
  const date = new Date(subscription.value?.expiresAt || '');
  if (!Number.isFinite(date.getTime())) return '暂未提供';
  return date.toLocaleString('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
  });
});
const clock = window.setInterval(() => { now.value = Date.now(); }, 60_000);
onUnmounted(() => window.clearInterval(clock));
const status = computed(() => subscription.value ? serviceStatus(subscription.value, now.value) : null);
const clash = computed(() => clashImportUrl(subscription.value?.subscriptionUrl || ''));
const qrOpen = ref(false);
const qr = ref('');
const qrFailed = ref(false);
watch(() => subscription.value?.subscriptionUrl, async (url, _old, invalidate) => {
  let active = true;
  invalidate(() => { active = false; });
  qr.value = '';
  qrOpen.value = qrFailed.value = false;
  if (!url) return;
  try {
    const image = await subscriptionQr(url);
    if (active) qr.value = image;
  } catch {
    if (active) qrFailed.value = true;
  }
});

const usageCards = computed(() => [
  {
    label: '累计真实流量',
    value: formatBytes(usage.value?.realBytes),
    hint: `${formatGb(usage.value?.realGb)} GB 实际传输`,
  },
  {
    label: '累计扣费流量',
    value: formatBytes(usage.value?.billedBytes),
    hint: `${formatGb(usage.value?.billedGb)} GB 按套餐及分组倍率计费`,
  },
  {
    label: '套餐总流量已用',
    value: `${formatGb(totalTraffic.value.used)} GB`,
    hint: totalTraffic.value.total === -1 ? '不限流量' : `配额 ${formatGb(totalTraffic.value.total)} GB`,
  },
]);

onMounted(async () => { await portal.load(); await loadSubscription(); });

async function loadSubscription() {
  loading.value = true;
  usageError.value = '';
  ordersError.value = '';
  try {
    const [subscriptionResult, usageResult, ordersResult] = await Promise.allSettled([
      apiClient.getSubscription(),
      apiClient.getUserUsage(),
      portal.features.orders ? apiClient.getUserOrders() : Promise.resolve([]),
    ]);

    if (subscriptionResult.status === 'fulfilled') {
      subscription.value = subscriptionResult.value;
    } else {
      ElMessage.error(errorText(subscriptionResult.reason, '加载订阅信息失败'));
    }

    if (ordersResult.status === 'fulfilled') orders.value = ordersResult.value;
    else { orders.value = []; ordersError.value = '订单暂时无法加载'; }

    if (usageResult.status === 'fulfilled') {
      usage.value = usageResult.value;
    } else {
      usage.value = undefined;
      usageError.value = errorText(usageResult.reason, '加载用量统计失败');
    }
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '加载订阅信息失败');
  } finally {
    loading.value = false;
  }
}

async function copyUrl() {
  if (!subscription.value) {
    return;
  }

  try {
    await navigator.clipboard.writeText(subscription.value.subscriptionUrl);
    ElMessage.success('订阅链接已复制');
  } catch {
    ElMessage.warning('请选中订阅链接手动复制');
  }
}

async function resetToken() {
  if (!subscription.value) {
    return;
  }

  try {
    await ElMessageBox.confirm('重置后旧订阅链接会立即失效，是否继续？', '重置订阅链接', {
      type: 'warning',
      confirmButtonText: '重置',
      cancelButtonText: '取消',
    });
  } catch {
    return;
  }
  resetting.value = true;
  try {
    subscription.value = await apiClient.resetSubscriptionToken();
    ElMessage.success('订阅链接已重置');
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '重置订阅链接失败');
  } finally {
    resetting.value = false;
  }
}

function formatGb(value: number | null | undefined) {
  if (!Number.isFinite(value)) {
    return '0.00';
  }

  return Number(value).toFixed(2);
}

function formatBytes(value: number | null | undefined) {
  if (!Number.isFinite(value) || value === undefined || value === null) {
    return '0 B';
  }

  if (value < 1024) {
    return `${Math.round(value)} B`;
  }

  const units = ['KB', 'MB', 'GB', 'TB', 'PB'];
  let scaled = value;
  let unitIndex = -1;
  do {
    scaled /= 1024;
    unitIndex += 1;
  } while (scaled >= 1024 && unitIndex < units.length - 1);

  return `${scaled.toFixed(scaled >= 10 ? 1 : 2)} ${units[unitIndex]}`;
}

function errorText(error: unknown, fallback: string) {
  return error instanceof Error && error.message ? error.message : fallback;
}
</script>

<template>
  <PageHeader title="我的服务" :description="`${session.user?.name || session.user?.account || '欢迎回来'}，在这里查看套餐、用量及可用节点。`">
    <el-button :icon="Refresh" :loading="loading" @click="loadSubscription">刷新</el-button>
  </PageHeader>

  <el-skeleton v-if="loading" :rows="8" animated />
  <template v-else-if="subscription && status">
    <div class="service-grid">
      <el-card shadow="never" class="subscription-card">
        <header class="service-heading">
          <strong>当前套餐 · {{ subscription.planName }}</strong>
          <el-tag v-if="status.days !== null" :type="status.expiry" effect="light">
            {{ status.days ? '剩余 ' + status.days + ' 天' : '已过期' }}
          </el-tag>
        </header>
        <p class="muted">到期时间　<time :datetime="subscription.expiresAt || undefined">{{ expiryLabel }}</time></p>
        <div class="service-heading quota">
          <span>套餐总流量</span>
          <strong>{{ formatGb(totalTraffic.used) }} / {{ totalTraffic.total === -1 ? '不限流量' : formatGb(totalTraffic.total) + ' GB' }}</strong>
        </div>
        <el-progress :percentage="status.percent" :status="status.progress" :stroke-width="10" />
        <p class="muted">剩余流量　{{ totalTraffic.total === -1 ? '不限流量' : formatGb(Math.max(0, totalTraffic.total - totalTraffic.used)) + ' GB' }}</p>
      </el-card>
      <el-card shadow="never" class="import-card">
        <div class="import-grid">
          <div class="import-content">
            <header class="service-heading">
              <strong>订阅链接</strong>
              <el-tag effect="plain">Clash / mihomo YAML</el-tag>
            </header>
            <el-input aria-label="个人订阅地址" :model-value="subscription.subscriptionUrl" readonly size="large" />
            <div class="subscription-actions">
              <el-button tag="a" type="primary" :icon="Lightning" :href="clash || undefined" :disabled="!clash" data-testid="clash-import">一键导入 Clash</el-button>
              <el-button :icon="DocumentCopy" :disabled="!subscription.subscriptionUrl" @click="copyUrl">复制订阅链接</el-button>
              <el-button :icon="RefreshRight" :loading="resetting" type="warning" plain @click="resetToken">重置订阅链接</el-button>
            </div>
            <p class="muted">电脑可直接唤起已安装的客户端。若未打开，请复制链接导入。</p>
          </div>
          <button v-if="qr" class="qr-launch" type="button" data-testid="open-subscription-qr" @click="qrOpen = true">
            <img :src="qr" alt="" width="106" height="106" />
            <span><el-icon><Cellphone /></el-icon>手机扫码导入</span>
          </button>
          <span v-else-if="qrFailed" role="status">二维码生成失败，请复制链接。</span>
        </div>
      </el-card>
    </div>
    <SubscriptionQrDialog v-if="qrOpen" v-model="qrOpen" :image="qr" />

    <section class="section-row" aria-label="订阅用量统计">
      <el-alert
        v-if="usageError"
        :title="usageError"
        type="warning"
        show-icon
        :closable="false"
      />
      <div v-else class="usage-metric-grid">
        <article v-for="card in usageCards" :key="card.label" class="usage-metric">
          <span>{{ card.label }}</span>
          <strong>{{ card.value }}</strong>
          <p>{{ card.hint }}</p>
        </article>
      </div>
    </section>

    <el-card shadow="never" class="section-row">
      <template #header><span>可用节点</span> <el-tag size="small" effect="plain">{{ subscription.visibleLines.length }} 条</el-tag></template>
      <el-alert v-if="status.reason" :type="status.expiry === 'danger' ? 'error' : 'warning'" :closable="false" show-icon :title="status.reason" data-testid="subscription-empty">
        <RouterLink v-if="portal.features.redeem" class="resolve" to="/redeem">兑换套餐</RouterLink>
        <RouterLink v-if="portal.features.plans" class="resolve" to="/plans">选择套餐</RouterLink>
      </el-alert>
      <el-table v-else :data="subscription.visibleLines" stripe>
        <el-table-column label="名称" min-width="160">
          <template #default="{ row }">
            <strong>{{ row.name }}</strong>
            <small v-if="row.lineGroupName" class="node-group-meta">
              {{ row.lineGroupName }}
            </small>
          </template>
        </el-table-column>
        <el-table-column prop="region" label="地区" min-width="120" />
        <el-table-column label="客户端连接地址" min-width="200">
          <template #default="{ row }">
            {{ row.server }}:{{ row.port }}
          </template>
        </el-table-column>
        <el-table-column prop="protocol" label="协议" min-width="150" />
      </el-table>
    </el-card>

    <el-card v-if="portal.features.plans || portal.features.orders || portal.features.redeem || portal.features.invites" shadow="never" class="section-row">
      <template #header>账户服务</template>
      <el-space wrap>
        <RouterLink v-if="portal.features.plans" to="/plans"><el-button>选择套餐</el-button></RouterLink>
        <RouterLink v-if="portal.features.orders" to="/orders"><el-button>我的订单</el-button></RouterLink>
        <RouterLink v-if="portal.features.redeem" to="/redeem"><el-button>兑换套餐</el-button></RouterLink>
        <RouterLink v-if="portal.features.invites" to="/invite-codes"><el-button>邀请注册</el-button></RouterLink>
      </el-space>
      <p v-if="portal.features.orders && orders[0]" class="muted">最近订单：{{ orders[0].planName || orders[0].orderNo }} · {{ orders[0].status }} · {{ orders[0].createdAt }}</p>
      <p v-else-if="ordersError" class="muted">{{ ordersError }}</p>
    </el-card>
  </template>
</template>

<style scoped>
.service-grid { display:grid; gap:18px; grid-template-columns:minmax(0, 4fr) minmax(0, 6fr); }
.service-grid :deep(.el-card__body) { padding:22px; }
.service-heading, .subscription-actions { display:flex; gap:10px; flex-wrap:wrap; align-items:center; }
.service-heading { justify-content:space-between; font-size:16px; }
.quota { margin:22px 0 10px; font-size:14px; }
.import-grid { display:flex; align-items:center; justify-content:space-between; gap:20px; }
.import-content { flex:1; min-width:0; }
.import-content .service-heading { margin-bottom:14px; }
.import-content .el-input :deep(.el-input__inner) { font-family:monospace; }
.subscription-actions { margin-top:14px; }
.subscription-actions :deep(.el-button) { margin:0; text-decoration:none; }
.service-grid p { font-size:13px; line-height:1.6; margin:12px 0 0; }
.qr-launch { cursor:pointer; flex:none; border:1px solid var(--border); border-radius:14px; padding:10px; background:var(--surface); color:var(--accent); }
.qr-launch img { display:block; margin:0 auto 6px; }
.qr-launch span { display:flex; gap:4px; justify-content:center; align-items:center; }
.qr-launch:hover, .qr-launch:focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
.resolve { display:inline-block; color:var(--accent); margin:8px 14px 0 0; font-weight:600; }
@media(max-width:1160px) { .service-grid { grid-template-columns:1fr; } }
@media(max-width:680px) {
  .import-grid { display:block; }
  .qr-launch { width:100%; margin-top:12px; }
  .qr-launch img { display:none; }
}

.node-group-meta {
  display: block;
  margin-top: 4px;
  color: var(--ink-soft);
  font-size: 12px;
  font-weight: 500;
}

.usage-metric-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  margin: 16px 0 18px;
}

.usage-metric {
  min-height: 132px;
  overflow-wrap: anywhere;
  padding: 18px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: linear-gradient(156deg, var(--surface) 46%, var(--el-color-primary-light-9));
}

.usage-metric span,
.usage-metric p {
  color: var(--ink-soft);
}

.usage-metric strong {
  display: block;
  margin: 12px 0 8px;
  color: var(--accent-dark);
  font-size: clamp(24px, 3vw, 36px);
  line-height: 1;
  letter-spacing: -0.05em;
}

.usage-metric p {
  margin: 0;
}

@media (max-width: 900px) {
  .usage-metric-grid {
    grid-template-columns: 1fr;
  }
}
</style>
