<!-- 主动推播使用独立局部保存，写入凭据不会回显或存到浏览器持久层。 -->
<script setup lang="ts">
import { onMounted, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { Bell } from '@element-plus/icons-vue';
import { maintenanceApi, type AlertInput, type AlertPreview } from '@/services/api/clients/maintenance';

const preview = ref<AlertPreview>();
const secret = ref('');
const clear = ref(false);
const busy = ref<'load' | 'save' | 'test'>();
const loadError = ref(false);
const tip = ref('');
watch(() => preview.value?.channel, () => { secret.value = ''; clear.value = false; tip.value = ''; });
async function load() {
  busy.value = 'load';
  loadError.value = false;
  try { preview.value = await maintenanceApi.readAlerts(); }
  catch { loadError.value = true; }
  finally { busy.value = undefined; }
}
onMounted(load);

async function submit(action: 'test' | 'save') {
  const current = preview.value;
  if (!current || busy.value) return;
  const telegram = current.channel === 'telegram';
  const configured = telegram ? current.telegram_bot_token_configured : current.webhook_url_configured;
  const key = telegram ? 'telegram_bot_token' : 'webhook_url';
  const payload: AlertInput = { enabled: current.enabled, channel: current.channel };
  if (telegram) payload.telegram_chat_id = current.telegram_chat_id.trim();
  if (clear.value) payload[telegram ? 'clear_telegram_bot_token' : 'clear_webhook_url'] = true;
  else if (secret.value.trim()) payload[key] = secret.value.trim();
  if (action === 'test' || current.enabled) {
    if (clear.value || (!payload[key] && !configured) || (telegram && !payload.telegram_chat_id)) {
      tip.value = telegram ? '请填写 Chat ID 和机器人凭据。' : '请填写公网 HTTPS Webhook 地址。';
      return;
    }
  }
  tip.value = '';
  busy.value = action;
  try {
    if (action === 'test') {
      const result = await maintenanceApi.testAlerts(payload);
      if (!result.sent) throw new Error();
      ElMessage.success('测试通知已发送，本次测试不更改设置');
    } else {
      preview.value = await maintenanceApi.saveAlerts(payload);
      clear.value = false;
      secret.value = '';
      ElMessage.success('告警推播设置已保存');
    }
  } catch (e) {
    tip.value = e instanceof Error ? e.message : '请求失败，请检查通道设置后重试。';
  } finally { busy.value = undefined; }
}
</script>
<template>
  <section class="alert-settings" v-loading="busy === 'load'" data-testid="alert-notifications">
    <header>
      <strong><el-icon><Bell /></el-icon> 主动告警推播</strong>
      <el-switch v-if="preview" v-model="preview.enabled" :disabled="!!busy" aria-label="启用主动告警推播" active-text="启用推播" />
    </header>
    <p>节点离线、证书异常或数据库备份失败时通知。故障恢复后再通知一次。</p>
    <el-alert v-if="loadError" title="未能读取推播设置" type="warning" :closable="false"><el-button @click="load">重试</el-button></el-alert>
    <el-form v-if="preview" :disabled="!!busy" label-position="top" @submit.prevent="submit('save')">
      <el-form-item label="通知通道">
        <el-radio-group v-model="preview.channel" aria-label="选择通知通道">
          <el-radio-button value="telegram">Telegram</el-radio-button>
          <el-radio-button value="webhook">HTTPS Webhook</el-radio-button>
        </el-radio-group>
      </el-form-item>
      <div class="alert-fields">
        <el-form-item v-if="preview.channel === 'telegram'" label="Chat ID">
          <el-input v-model="preview.telegram_chat_id" autocomplete="off" />
        </el-form-item>
        <el-form-item :label="preview.channel === 'telegram' ? 'Bot Token' : 'Webhook 地址'">
          <el-input v-model="secret" type="password" autocomplete="new-password" :disabled="clear"
            :placeholder="(preview.channel === 'telegram' ? preview.telegram_bot_token_configured : preview.webhook_url_configured)
              ? '已配置，留空保持不变' : (preview.channel === 'webhook' ? '公网 HTTPS 地址' : '请输入机器人凭据')" />
          <el-checkbox v-if="preview.channel === 'telegram' ? preview.telegram_bot_token_configured : preview.webhook_url_configured"
            v-model="clear" @change="secret = ''">清除此通道已保存的凭据</el-checkbox>
        </el-form-item>
      </div>
      <el-alert v-if="tip" :title="tip" type="warning" role="status" :closable="false" />
      <el-space wrap>
        <el-button type="primary" native-type="submit" :loading="busy === 'save'">保存推播设置</el-button>
        <el-button native-type="button" @click="submit('test')" :loading="busy === 'test'">发送测试通知</el-button>
      </el-space>
    </el-form>
  </section>
</template>
<style scoped>
.alert-settings { padding:20px; margin:16px 0; border:1px solid var(--el-color-primary-light-7); background:var(--el-color-primary-light-9); border-radius:14px; }
.alert-settings header { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; font-size:16px; }
.alert-settings p { color:var(--ink-soft); line-height:1.6; }
.alert-fields { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,270px),1fr)); gap:0 16px; }
.el-alert { margin-bottom:14px; }
</style>
