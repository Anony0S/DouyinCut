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
      <RouterLink class="ui-btn ui-btn-secondary ui-btn-sm shrink-0" to="/live-monitoring">前往直播监控</RouterLink>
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
        <table class="w-full border-collapse text-left text-[13px]">
          <thead class="border-b border-[var(--app-border)] bg-[var(--surface-soft)] text-[12px] text-[var(--text-secondary)]">
            <tr>
              <th scope="col" class="px-3.5 py-2 font-medium">直播间</th>
              <th scope="col" class="px-3.5 py-2 font-medium">商品数</th>
              <th scope="col" class="px-3.5 py-2 font-medium">最近同步</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-[var(--app-border)]">
            <tr v-for="room in settings.rooms" :key="room.id">
              <th scope="row" class="px-3.5 py-2.5 font-medium">{{ room.name }}</th>
              <td class="px-3.5 py-2.5 tabular-nums">{{ room.synced_at ? room.count : '—' }}</td>
              <td class="px-3.5 py-2.5 whitespace-nowrap tabular-nums text-[var(--text-muted)]">{{ room.synced_at ? new Date(room.synced_at * 1000).toLocaleString() : '尚未同步' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="ui-surface-subtle m-0 px-4 py-3.5 text-[13px] text-[var(--text-muted)]">
        暂无直播间绑定达多多。
      </p>
    </div>
  </div>
</template>
