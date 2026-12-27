<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { productPlatformApi, type CatalogStatus } from '../../services/productPlatform'
import type { LiveMonitor } from '../../services/liveMonitoring'
import AppButton from '../ui/AppButton.vue'
import LiveIcon from './LiveIcon.vue'

const props = defineProps<{ monitor: LiveMonitor; busy: boolean }>()
const emit = defineEmits<{ synced: [] }>()
const updating = ref(false)
const status = ref<CatalogStatus>(), error = ref('')
const syncing = computed(() => status.value?.state === 'running' || status.value?.state === 'queued')
const buttonLabel = computed(() => {
  if (status.value?.state === 'queued') return '等待更新…'
  if (status.value?.state === 'running') {
    return `更新中 ${status.value.downloaded} / ${status.value.total ?? '—'}`
  }
  if (updating.value) return '更新中…'
  return '更新商品'
})
const syncedTitle = computed(() =>
  status.value?.synced_at
    ? `上次同步：${new Date(status.value.synced_at * 1000).toLocaleString()}`
    : '达多多商品列表尚未同步',
)
const bindingKey = computed(() => JSON.stringify(props.monitor.product_platform))
let active = true
let readVersion = 0
let timer: ReturnType<typeof setInterval> | undefined

async function readStatus() {
  if (!active || updating.value) return
  const version = ++readVersion
  const previousSyncedAt = status.value?.synced_at ?? null
  const hadStatus = status.value !== undefined
  try {
    const result = await productPlatformApi.catalogStatus(props.monitor.id)
    if (active && version === readVersion) {
      status.value = result
      if (hadStatus && result.synced_at && result.synced_at !== previousSyncedAt) {
        emit('synced')
      }
    }
  } catch (cause) {
    if (active && version === readVersion && !status.value) {
      error.value = cause instanceof Error ? cause.message : '读取商品目录状态失败'
    }
  }
}

async function update() {
  updating.value = true
  error.value = ''
  ++readVersion
  const key = bindingKey.value
  try {
    const result = await productPlatformApi.updateCatalog(props.monitor.id)
    if (active && key === bindingKey.value) status.value = result
  } catch (cause) {
    if (active && key === bindingKey.value) error.value = cause instanceof Error ? cause.message : '更新商品失败'
  } finally { updating.value = false }
}

watch(bindingKey, () => {
  ++readVersion
  status.value = undefined
  error.value = ''
  void readStatus()
})
function startPolling() {
  if (timer !== undefined) return
  active = true
  void readStatus()
  timer = setInterval(readStatus, 2500)
}
function stopPolling() {
  active = false
  readVersion++
  clearInterval(timer)
  timer = undefined
}
onMounted(startPolling)
onActivated(startPolling)
onDeactivated(stopPolling)
onUnmounted(stopPolling)
</script>

<template>
  <div class="live-toolbar-platform-wrap" role="group" aria-label="直播间商品平台">
    <div class="live-toolbar-group is-right">
      <span v-if="status?.synced_at" class="live-toolbar-meta" :title="syncedTitle">
        {{ status.count }} 件商品
      </span>
      <span v-else-if="status && !syncing" class="live-toolbar-meta" :title="syncedTitle">
        尚未同步
      </span>
      <AppButton
        variant="secondary"
        size="xs"
        :disabled="busy || updating || syncing"
        :title="syncedTitle"
        @click="update">
        <LiveIcon name="refresh" :class="{ 'is-spinning': syncing || updating }" />
        <span :role="syncing ? 'status' : undefined">{{ buttonLabel }}</span>
      </AppButton>
    </div>
    <p v-if="error || status?.error" class="live-toolbar-error" role="alert">
      <span>{{ error || status?.error }}</span>
    </p>
  </div>
</template>
