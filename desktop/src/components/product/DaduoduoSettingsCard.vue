<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { productPlatformApi, type DaduoduoSettings } from '../../services/productPlatform'

const settings = ref<DaduoduoSettings>()
const error = ref('')

onMounted(async () => {
  try {
    settings.value = await productPlatformApi.daduoduoSettings()
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '读取达多多目录状态失败'
  }
})
</script>

<template>
  <div class="card-body w-full max-w-4xl gap-4 px-4 py-5 sm:px-[22px]">
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 class="m-0 text-[15px]! font-semibold">达多多</h2>
        <p class="mt-1 mb-0 text-[13px] text-[var(--text-muted)]">在直播间的「绑定平台」中填写 ipId 即可同步本地商品目录。</p>
      </div>
      <RouterLink class="btn btn-sm btn-outline shrink-0" to="/live-monitoring">前往直播监控</RouterLink>
    </div>
    <div v-if="error" class="alert alert-soft alert-error py-2.5 text-[13px]" role="alert">{{ error }}</div>
    <p v-else-if="!settings" class="m-0 text-[13px] text-[var(--text-muted)]" role="status">正在读取商品目录…</p>
    <div v-else-if="settings.rooms.length" class="overflow-x-auto rounded-lg border border-[var(--app-border)]">
      <table class="table table-sm text-[13px]">
        <thead class="bg-[var(--surface-soft)]">
          <tr><th scope="col">直播间</th><th scope="col">商品数</th><th scope="col">最近同步</th></tr>
        </thead>
        <tbody>
          <tr v-for="room in settings.rooms" :key="room.id">
            <th scope="row" class="font-medium">{{ room.name }}</th>
            <td>{{ room.synced_at ? room.count : '—' }}</td>
            <td class="whitespace-nowrap">{{ room.synced_at ? new Date(room.synced_at * 1000).toLocaleString() : '尚未同步' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else class="m-0 rounded-lg border border-[var(--app-border)] bg-[var(--surface-soft)] px-4 py-3 text-[13px] text-[var(--text-muted)]">
      暂无直播间绑定达多多。
    </p>
  </div>
</template>
