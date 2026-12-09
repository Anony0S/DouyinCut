<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { productPlatformApi, type DaduoduoSettings } from '../../services/productPlatform'
import LiveIcon from '../live/LiveIcon.vue'

const emit = defineEmits<{ statusChange: [hint: { label: string; ok: boolean }] }>()
const settings = ref<DaduoduoSettings>()
const error = ref('')

onMounted(async () => {
  try {
    settings.value = await productPlatformApi.daduoduoSettings()
    const count = settings.value.rooms.length
    emit('statusChange', { label: count ? `${count} 间` : '未绑定', ok: count > 0 })
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '读取达多多目录状态失败'
  }
})
</script>

<template>
  <div class="w-full min-w-0">
    <div class="settings-card-header">
      <div class="settings-card-title-group">
        <div class="settings-service-icon is-platform" aria-hidden="true">
          <LiveIcon name="bag" />
        </div>
        <div class="min-w-0">
          <h2>达多多</h2>
          <p>在直播间的「绑定平台」中填写 ipId 即可同步本地商品目录。</p>
        </div>
      </div>
      <RouterLink class="btn btn-sm btn-outline settings-btn-outline shrink-0" to="/live-monitoring">前往直播监控</RouterLink>
    </div>

    <div class="settings-card-body">
      <div v-if="error" class="settings-test-result is-err" role="alert">
        <div class="settings-test-result-main">
          <LiveIcon name="alert" />
          <span>{{ error }}</span>
        </div>
      </div>
      <p v-else-if="!settings" class="m-0 text-[13px] text-[var(--text-muted)]" role="status">正在读取商品目录…</p>
      <div v-else-if="settings.rooms.length" class="overflow-x-auto rounded-[9px] border border-[var(--app-border)]">
        <table class="table table-sm text-[13px]">
          <thead class="bg-[var(--surface-soft)]">
            <tr><th scope="col">直播间</th><th scope="col">商品数</th><th scope="col">最近同步</th></tr>
          </thead>
          <tbody>
            <tr v-for="room in settings.rooms" :key="room.id">
              <th scope="row" class="font-medium">{{ room.name }}</th>
              <td class="tabular-nums">{{ room.synced_at ? room.count : '—' }}</td>
              <td class="whitespace-nowrap tabular-nums text-[var(--text-muted)]">{{ room.synced_at ? new Date(room.synced_at * 1000).toLocaleString() : '尚未同步' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="m-0 rounded-[9px] border border-[var(--app-border)] bg-[var(--surface-soft)] px-4 py-3.5 text-[13px] text-[var(--text-muted)]">
        暂无直播间绑定达多多。
      </p>
    </div>
  </div>
</template>
