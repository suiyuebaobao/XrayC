<!-- 基础套餐创建沿用原有表单，后续授权单独进行，不触碰已有套餐额度。 -->
<script setup lang="ts">
import { ref } from 'vue';
import { ElMessage } from 'element-plus';
import { apiClient, type PlanInfo } from '@/services/api';
import PlanFormDialog from '@/views/plans/PlanFormDialog.vue';
import { emptyPlanForm } from '@/views/plans/format';
const visible = defineModel<boolean>({ required: true });
const emit = defineEmits<{ saved: [plan: PlanInfo] }>();
const form = ref(emptyPlanForm());
const saving = ref(false);
async function save() {
  if (!form.value.name.trim() || !form.value.currency.trim()) { ElMessage.warning('请填写套餐名称和币种'); return; }
  saving.value = true;
  try {
    const draft = form.value;
    const created = await apiClient.createAdminPlan({ name: draft.name.trim(), enabled: draft.enabled,
      trafficLimitGb: draft.trafficLimitGb, rateLimitMbps: Math.max(draft.rateLimitUpMbps, draft.rateLimitDownMbps),
      rateLimitUpMbps: draft.rateLimitUpMbps, rateLimitDownMbps: draft.rateLimitDownMbps,
      billingMultiplier: draft.multiplier, price: draft.price, currency: draft.currency,
      durationDays: draft.durationDays, sortWeight: draft.sortWeight });
    visible.value = false; emit('saved', created);
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : '创建套餐失败'); }
  finally { saving.value = false; }
}
</script>
<template><PlanFormDialog v-model="visible" v-model:form="form" mode="create" :saving="saving" @save="save" /></template>
