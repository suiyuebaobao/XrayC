<!-- 当前入口的绑定列表，编辑删除仍由入口页面处理。 -->
<script setup lang="ts">
import type { AccessEntryExitBindingSummary } from '@/services/api';
defineProps<{ entryName?: string; selectedBindings: AccessEntryExitBindingSummary[] }>();
const emit = defineEmits<{ remove: [row: AccessEntryExitBindingSummary] }>();
</script>
<template>
<el-card shadow="never" class="entry-card">
    <template #header>
      <div class="card-header">
        <strong>已绑定线路</strong>
        <span class="muted-text">{{ entryName || '请选择入口' }}</span>
      </div>
    </template>
    <el-table :data="selectedBindings" row-key="id" stripe>
      <el-table-column label="绑定名称" min-width="220">
        <template #default="{ row }: { row: AccessEntryExitBindingSummary }">
          {{ row.name || row.exitEndpointName || row.id }}
        </template>
      </el-table-column>
      <el-table-column label="出口线路" min-width="220">
        <template #default="{ row }: { row: AccessEntryExitBindingSummary }">
          {{ row.exitEndpointName || row.exitEndpointId }}
        </template>
      </el-table-column>
      <el-table-column label="状态" width="90">
        <template #default="{ row }: { row: AccessEntryExitBindingSummary }">
          <el-tag :type="row.enabled ? 'success' : 'info'" effect="plain">{{ row.enabled ? '启用' : '停用' }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="90" fixed="right">
        <template #default="{ row }: { row: AccessEntryExitBindingSummary }">
          <el-button text type="danger" @click="emit('remove', row)" >删除</el-button>
        </template>
      </el-table-column>
    </el-table>
  </el-card>
</template>
<style scoped>
.entry-card { margin-bottom: 16px; }
.card-header { display:flex; justify-content:space-between; align-items:center; gap:12px; }
.muted-text { color:var(--ink-soft); }
</style>
