<!-- 使用浏览器本地生成的图片，关闭时销毁弹窗，重置订阅后不复用旧二维码。 -->
<script setup lang="ts">
defineProps<{ image: string }>();
const visible = defineModel<boolean>({ required: true });
</script>
<template>
  <el-dialog v-model="visible" title="手机扫码导入" width="min(392px, 94vw)" align-center destroy-on-close>
    <div class="scan">
      <img v-if="image" :src="image" alt="个人订阅二维码" width="300" height="300" />
      <p>在手机代理客户端选择「扫码导入」。</p>
      <small>二维码含个人订阅凭据，请勿分享或截图转发。</small>
    </div>
  </el-dialog>
</template>
<style scoped>
.scan { text-align:center; color:var(--ink); }
.scan img { display:block; width:min(300px,100%); margin:auto; height:auto; }
.scan small { color:var(--ink-soft); }
</style>
