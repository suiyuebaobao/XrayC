<!-- 线路新增弹窗按需加载，父页面保存草稿及提交结果。 -->
<script setup lang="ts">
import { useRouter } from 'vue-router';
import type { AccessEntrySummary, ExitEndpointSummary } from '@/services/api';
const router = useRouter();
const createOpen = defineModel<boolean>({ required: true });
defineProps<{ form: { entryId: string; exitId: string; name: string }; availableEntries: AccessEntrySummary[]; availableExits: ExitEndpointSummary[]; saving: boolean }>();
const emit = defineEmits<{ create: [] }>();
function createLine() { emit('create'); }
</script>
<template>
  <el-dialog v-model="createOpen" title="建立订阅线路" width="min(540px, 94vw)">
    <p class="line-dialog-intro">选择现有入口和出口，建立一条用户可以订阅的线路。</p>
    <el-alert
      v-if="!availableEntries.length || !availableExits.length"
      title="需要先准备已启用的入口和出口"
      type="info"
      :closable="false"
      show-icon
    />
    <el-form label-position="top" class="line-create-form" @submit.prevent="createLine"
      ><el-form-item label="线路名称" required
        ><el-input v-model="form.name" placeholder="例如：日本 · 日常线路" maxlength="128" /></el-form-item
      ><el-form-item label="接入入口" required
        ><el-select v-model="form.entryId" placeholder="选择入口" filterable
          ><el-option
            v-for="entry in availableEntries"
            :key="entry.id"
            :value="entry.id"
            :label="`${entry.name} · ${entry.accessNodeName}`" /></el-select></el-form-item
      ><el-form-item label="出口线路" required
        ><el-select v-model="form.exitId" placeholder="选择出口" filterable
          ><el-option
            v-for="exit in availableExits"
            :key="exit.id"
            :value="exit.id"
            :label="exit.name || exit.resourceName" /></el-select></el-form-item
    ></el-form>
    <div class="line-dialog-links">
      <el-button link type="primary" @click="router.push({ path: '/admin/access-entries', query: { action: 'create' } })"
        >创建新入口</el-button
      ><el-button link type="primary" @click="router.push('/admin/line-pool')">管理出口</el-button>
    </div>
    <template #footer
      ><el-button @click="createOpen = false">取消</el-button
      ><el-button type="primary" :loading="saving" :disabled="!form.entryId || !form.exitId" @click="createLine"
        >建立线路</el-button
      ></template
    >
  </el-dialog>
</template>
<style scoped src="../../styles/lines-workspace.css"></style>
