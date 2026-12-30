<!-- 简易模式允许在统一上游表单与节点本机出口之间选择，批量保存后原样回传所有出口 ID。 -->
<script setup lang="ts">
import type { AccessNodeSummary } from '@/services/api';
import ExitCreateBatchDialog from '../line-pool/ExitCreateBatchDialog.vue';

const visible = defineModel<boolean>({ required: true });
defineProps<{ nodes: AccessNodeSummary[]; nodeId?: string; singleOnly?: boolean }>();
const emit = defineEmits<{ saved: [ids: string[]]; local: [nodeId: string] }>();
</script>

<template>
  <ExitCreateBatchDialog v-model="visible" quick :nodes="nodes" :node-id="nodeId" :single-only="singleOnly"
    @saved="emit('saved', $event)" @local="emit('local', $event)" />
</template>
