import { computed, onMounted, onUnmounted, ref, shallowRef, watch, type Ref } from 'vue'
import { apiJson } from '../api'
import { activityPreferences as prefs } from '../appearance'
import { updateCommand, type UpdateStatus } from '../services/updates'
import { useSessionStore } from '../stores/session'
import { useUpdateStatus } from './useUpdateStatus'

type Resources = {
  cpu_percent: number | null
  memory_percent: number | null
  free_bytes: number | null
}

const GiB = 1024 ** 3
export function resourceAlerts(sample?: Resources, previous?: Resources) {
  const disk = sample?.free_bytes != null && sample.free_bytes < 10 * GiB
  const memory = (sample?.memory_percent ?? 0) >= 90
  const cpu = (sample?.cpu_percent ?? 0) >= 90 && (previous?.cpu_percent ?? 0) >= 90
  const label = disk ? '磁盘空间不足' : memory ? '内存占用较高' : cpu ? 'CPU 占用较高' : ''
  return { disk, memory, cpu, label }
}

export function updateLabel(status?: UpdateStatus) {
  if (!status?.hasUpdate || !status.latestVersion) return ''
  if (status.phase === 'error') return '更新失败，查看详情'
  if (status.phase === 'installing') return '正在退出并安装'
  if (status.phase === 'downloading' && status.incremental && !status.planReady && !status.totalBytes) return '正在比对更新文件'
  if (status.phase === 'downloading' && status.planReady && !status.totalBytes) return '正在校验更新文件'
  if (status.phase === 'ready') return '更新已就绪'
  if (status.phase === 'available') return '发现新版本'
  if (status.phase === 'downloading') {
    const percent = status.totalBytes ? Math.min(100, Math.floor(status.downloadedBytes / status.totalBytes * 100)) : 0
    return status.totalBytes ? `下载更新 · ${percent}%` : '正在下载更新'
  }
  return ''
}

export function useActivityIndicators(options?: { active?: Ref<boolean> }) {
  const session = useSessionStore()
  const visible = ref(false)
  const isActive = computed(() => options?.active ? options.active.value : visible.value)
  const sample = shallowRef<Resources>()
  const alerts = shallowRef(resourceAlerts())
  const updateEnabled = computed(() => isActive.value && prefs.value.updates)
  const sharedUpdate = options?.active ? null : useUpdateStatus({ active: updateEnabled, trackVisibility: false })
  const floatingUpdate = shallowRef<UpdateStatus>()
  const update = computed<UpdateStatus | undefined>(() => {
    if (!updateEnabled.value) return undefined
    return sharedUpdate ? (sharedUpdate.status.value ?? undefined) : floatingUpdate.value
  })
  const version = computed(() => update.value?.latestVersion)
  const updatePhase = computed(() => update.value?.phase ?? 'idle')
  const updateText = computed(() => updateLabel(update.value))
  const percent = (value?: number | null) => value == null ? '—' : Math.round(value) + '%'
  const metrics = computed(() => {
    const free = sample.value?.free_bytes
    return [
      { name: 'CPU', value: percent(sample.value?.cpu_percent), warning: alerts.value.cpu },
      { name: '内存', value: percent(sample.value?.memory_percent), warning: alerts.value.memory },
      { name: '可用空间', value: free == null ? '—' : (free / GiB).toFixed(1) + ' GB', warning: alerts.value.disk },
    ]
  })

  function syncVisibility() { visible.value = !document.hidden }
  onMounted(() => {
    document.addEventListener('visibilitychange', syncVisibility)
    syncVisibility()
  })
  onUnmounted(() => document.removeEventListener('visibilitychange', syncVisibility))

  // Resource sampling stays independent of high-frequency job progress events.
  watch(() => isActive.value && prefs.value.resources && session.connected, (enabled, _, cleanup) => {
    if (!enabled) return
    let controller: AbortController | undefined
    let timer: number | undefined
    let timeout: number | undefined
    async function read() {
      const request = new AbortController()
      controller = request
      timeout = window.setTimeout(() => request.abort(), 8000)
      try {
        const next = await apiJson<Resources>('/activity/resources', { signal: request.signal })
        if (!controller) return
        alerts.value = resourceAlerts(next, sample.value)
        sample.value = next
      } catch {
        if (!controller) return
        sample.value = undefined
        alerts.value = resourceAlerts()
      } finally {
        window.clearTimeout(timeout)
      }
      timer = window.setTimeout(read, 15000)
    }
    cleanup(() => {
      controller?.abort()
      controller = undefined
      window.clearTimeout(timeout)
      window.clearTimeout(timer)
      sample.value = undefined
      alerts.value = resourceAlerts()
    })
    void read()
  })

  if (options?.active) {
    watch(() => updateEnabled.value, (enabled, _, cleanup) => {
      if (!enabled) return
      let stopped = false
      let timer: number | undefined
      async function read() {
        // Floating window runs in its own WebView and reads local updater state directly.
        const status = await updateCommand<UpdateStatus>('get_update_status').catch(() => undefined)
        if (stopped) return
        floatingUpdate.value = status
        timer = window.setTimeout(read, status?.phase === 'downloading' ? 2000 : 10000)
      }
      cleanup(() => {
        stopped = true
        window.clearTimeout(timer)
        floatingUpdate.value = undefined
      })
      void read()
    })
  }
  return { metrics, alerts, version, updatePhase, updateText }
}
