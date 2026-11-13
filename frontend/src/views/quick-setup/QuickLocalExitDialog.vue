<!-- 本机出口走现有节点专用 API 与协议护栏，保存后仅登记出口。 -->
<script setup lang="ts">
import { watch } from 'vue';
import { ElMessage } from 'element-plus';
import LocalExitLinesDialog from '@/views/access-lines/LocalExitLinesDialog.vue';
import { useAccessLinesPage } from '@/views/access-lines/useAccessLinesPage';
const visible = defineModel<boolean>({ required: true });
const props = defineProps<{ nodeId: string }>();
const emit = defineEmits<{ saved: [ids: string[]] }>();
const manager = useAccessLinesPage();
const { localExitDialogOpen, localExitForm, localExitNode, localExitNodeUsedPorts, saving } = manager;
let opened = false;
watch(manager.loading, (loading) => {
  if (loading || opened) return;
  opened = true;
  const node = manager.relayNodes.value.find((item) => item.id === props.nodeId);
  if (!node) { ElMessage.error('节点已不存在，请刷新后重试'); visible.value = false; return; }
  manager.openLocalExitLinesDialog(node);
});
watch(localExitDialogOpen, (open, previous) => { if (previous && !open && !saving.value) visible.value = false; });
async function save() {
  const result = await manager.saveLocalExitLines();
  if (result) { emit('saved', result.createdLines.map((item) => item.exitEndpointId)); visible.value = false; }
}
</script>
<template>
  <LocalExitLinesDialog v-model="localExitDialogOpen" v-model:form="localExitForm" :node="localExitNode"
    :used-ports="localExitNodeUsedPorts" :saving="saving" @save="save" @changed="manager.load" />
</template>
