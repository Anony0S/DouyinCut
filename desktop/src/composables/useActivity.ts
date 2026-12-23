import { computed, onMounted, onUnmounted, ref, shallowRef, watch, type Ref } from 'vue'
import { apiJson } from '../api'
import { activityPreferences as prefs } from '../appearance'
import { useSessionStore } from '../stores/session'

export type ActivityJob = {
  id: string
  kind: string
  title: string
  state: string
  asset_id: string | null
  session_id?: string | null
  progress: number
  updated: number
}
export type Recording = {
  id: string
  session_id: string
  name: string
  started: number
  product_name: string | null
}
export type Activity = {
  time: number
  active: number
  jobs: ActivityJob[]
  paused: ActivityJob[]
  recent: ActivityJob[]
  recordings: Recording[]
}

export function elapsed(seconds: number) {
  const s = Math.max(0, Math.floor(seconds))
  return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60]
    .map(n => String(n).padStart(2, '0')).join(':')
}

export function newResults(previous: Activity | undefined, next: Activity) {
  if (!previous) return []
  // A retry can finish under the same job id. Removing a history row can
  // also bring an older result into the bounded list.
  return next.recent.filter(job =>
    (job.updated >= previous.time || previous.jobs.some(item => item.id === job.id)) &&
    !previous.recent.some(item => item.id === job.id && item.updated === job.updated && item.state === job.state))
}

export type UseActivityOptions = {
  active?: Ref<boolean>
  visible?: Ref<boolean>
  externalRevision?: Ref<number>
}

export function useActivity(options?: UseActivityOptions) {
  const session = useSessionStore()
  const data = shallowRef<Activity>()
  const pageVisible = ref(typeof document === 'undefined' ? true : !document.hidden)
  const isActive = computed(() => options?.active ? options.active.value : pageVisible.value)
  const isVisible = computed(() => options?.visible ? options.visible.value : isActive.value)
  const tracking = computed(() => prefs.value.jobs || prefs.value.results || prefs.value.recordings)
  const snapshot = computed(() => {
    const result = data.value
    if (!result) return
    return {
      ...result,
      active: prefs.value.jobs ? result.active : 0,
      jobs: prefs.value.jobs ? result.jobs : [],
      paused: prefs.value.jobs ? result.paused : [],
      recent: prefs.value.results ? result.recent : [],
      recordings: prefs.value.recordings ? result.recordings : [],
    }
  })
  const notice = shallowRef<ActivityJob[]>([])
  const unavailable = ref(false)
  const now = ref(Date.now() / 1000)
  const recordings = computed(() => snapshot.value?.recordings ?? [])
  let refreshTimer: number | undefined
  let clock: number | undefined
  let noticeTimer: number | undefined
  let request: AbortController | undefined
  let pending = false
  let mounted = false

  function dismiss() {
    window.clearTimeout(noticeTimer)
    notice.value = []
  }

  function schedule(delay: number) {
    window.clearTimeout(refreshTimer)
    if (!mounted || !isActive.value || !session.connected || !tracking.value) return
    refreshTimer = window.setTimeout(refresh, delay)
  }

  async function refresh() {
    if (request) { pending = true; return }
    const controller = new AbortController()
    request = controller
    const timeout = window.setTimeout(() => controller.abort(), 8000)
    try {
      const result = await apiJson<Activity>('/activity', { signal: controller.signal })
      if (!mounted || controller.signal.aborted) return
      const changes = prefs.value.results ? newResults(data.value, result) : []
      data.value = result
      now.value = Date.now() / 1000
      unavailable.value = false
      if (changes.length && (isVisible.value || isActive.value)) {
        dismiss()
        notice.value = changes
        noticeTimer = window.setTimeout(dismiss, changes.some(job => job.state === 'failed') ? 7000 : 4500)
      }
    } catch {
      if (mounted && tracking.value) unavailable.value = true
    } finally {
      window.clearTimeout(timeout)
      request = undefined
      // SSE wakes the panel for progress and status changes. The periodic
      // snapshot also covers recordings, which do not emit job events.
      schedule(pending ? 0 : 5000)
      pending = false
    }
  }

  function syncClock() {
    window.clearInterval(clock)
    if (!isVisible.value || !recordings.value.length || unavailable.value) return
    now.value = Date.now() / 1000
    clock = window.setInterval(() => { now.value = Date.now() / 1000 }, 1000)
  }
  function syncVisibility() {
    pageVisible.value = typeof document === 'undefined' ? true : !document.hidden
    if (!isActive.value) dismiss()
    syncClock()
    schedule(0)
  }
  async function retry() {
    try {
      await session.connect()
      schedule(0)
    } catch {
      unavailable.value = true
    }
  }
  watch(() => [session.connected, session.activityRevision, options?.externalRevision?.value ?? 0], () => schedule(80))
  watch(isActive, active => {
    if (!active) dismiss()
    syncClock()
    schedule(0)
  })
  watch(isVisible, syncClock)
  watch(() => prefs.value.results, dismiss)
  watch(tracking, enabled => {
    if (!enabled) {
      request?.abort()
      data.value = undefined
      unavailable.value = false
    }
    schedule(0)
  })
  watch(() => Boolean(recordings.value.length) && !unavailable.value, syncClock)
  onMounted(() => {
    mounted = true
    document.addEventListener('visibilitychange', syncVisibility)
    syncVisibility()
  })
  onUnmounted(() => {
    mounted = false
    request?.abort()
    document.removeEventListener('visibilitychange', syncVisibility)
    window.clearTimeout(refreshTimer)
    window.clearInterval(clock)
    window.clearTimeout(noticeTimer)
  })
  const offline = computed(() => tracking.value && (unavailable.value || (!session.connected && Boolean(session.error))))
  return { snapshot, tracking, notice, unavailable: offline, now, recordings, dismiss, retry }
}
