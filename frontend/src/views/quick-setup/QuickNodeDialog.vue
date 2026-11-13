<!-- 直接复用三种 Agent 接入与部署任务逻辑；关闭时清空本次凭证。 -->
<script setup lang="ts">
import { ref, watch } from 'vue';
import NodeOnboardingDialog from '@/views/access-lines/NodeOnboardingDialog.vue';
import { useAccessLinesPage } from '@/views/access-lines/useAccessLinesPage';
const visible = defineModel<boolean>({ required: true });
const emit = defineEmits<{ saved: [nodeId: string, queued: boolean] }>();
const manager = useAccessLinesPage();
const { nodeForm, oneClickInstallForm, installGuide, saving } = manager;
const method = ref<'choose' | 'automatic' | 'manual' | 'existing'>('choose');
function choose(value: typeof method.value) {
  method.value = value;
  if (value === 'automatic') manager.openOneClickInstallDialog();
  if (value === 'manual') manager.openInstallGuideDialog();
  if (value === 'existing') manager.openCreateNodeDialog();
}
async function save() {
  const id = await manager.saveRelayNode();
  if (id) { visible.value = false; emit('saved', id, false); }
}
async function install() {
  const result = await manager.submitOneClickInstall();
  if (result) { visible.value = false; emit('saved', result.accessNodeId, result.status !== 'succeeded'); }
}
watch(visible, (open) => {
  if (open) method.value = 'choose';
  else {
    nodeForm.value.agentToken = '';
    oneClickInstallForm.value.sshPassword = '';
    oneClickInstallForm.value.sshPrivateKey = '';
    oneClickInstallForm.value.cfApiToken = '';
    installGuide.value = null;
  }
});
</script>
<template>
  <NodeOnboardingDialog v-model="visible" v-model:node-form="nodeForm" v-model:install-form="oneClickInstallForm"
    :method="method" :saving="saving" :install-guide="installGuide" @choose="choose"
    @save="save" @install="install" @generate="manager.generateAgentInstallGuide" />
</template>
