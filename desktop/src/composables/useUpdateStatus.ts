import { computed, onUnmounted, ref, watch, type Ref } from 'vue'
import { desktopUpdatesAvailable, updateCommand, type UpdateStatus } from '../services/updates'

const ACTIVE_POLL_PHASES = new Set<UpdateStatus['phase']>(['checking', 'downloading'])
const POLL_INTERVAL_MS = 750

const status = ref<UpdateStatus | null>(null)
const error = ref('')
const commandBusy = ref(false)

const subscribers = new Set<symbol>()
const visibilitySubscribers = new Set<symbol>()
let windowListenerAttached = false
let visibilityListenerAttached = false
let pollTimer: ReturnType<typeof setTimeout> | undefined
let refreshSeq = 0
let inFlightRefresh: Promise<UpdateStatus | null> | null = null

function clearPollTimer() {
  if (pollTimer !== undefined) {
    (typeof window !== 'undefined' ? window.clearTimeout : clearTimeout)(pollTimer)
    pollTimer = undefined
  }
}

function shouldPoll(): boolean {
  if (subscribers.size === 0 || !desktopUpdatesAvailable()) return false
  if (typeof document !== 'undefined' && document.hidden) return false
  const phase = status.value?.phase
  return Boolean(phase && ACTIVE_POLL_PHASES.has(phase))
}

function schedulePollIfNeeded() {
  clearPollTimer()
  if (!shouldPoll()) return
  const schedule = typeof window !== 'undefined' ? window.setTimeout : setTimeout
  pollTimer = schedule(() => {
    pollTimer = undefined
    void refreshUpdateStatus()
  }, POLL_INTERVAL_MS)
}

function onNativeStatusChanged() {
  if (subscribers.size === 0) return
  void refreshUpdateStatus()
}

function onVisibilityChange() {
  if (subscribers.size === 0) return
  if (typeof document !== 'undefined' && document.hidden) {
    clearPollTimer()
  } else {
    void refreshUpdateStatus()
  }
}

function attachListeners(trackVisibility: boolean) {
  if (!windowListenerAttached && typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    windowListenerAttached = true
    window.addEventListener('douyincut-update-status-changed', onNativeStatusChanged)
  }
  if (
    trackVisibility &&
    !visibilityListenerAttached &&
    typeof document !== 'undefined' &&
    typeof document.addEventListener === 'function'
  ) {
    visibilityListenerAttached = true
    document.addEventListener('visibilitychange', onVisibilityChange)
  }
}

function detachUnusedListeners() {
  if (windowListenerAttached && subscribers.size === 0) {
    windowListenerAttached = false
    if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
      window.removeEventListener('douyincut-update-status-changed', onNativeStatusChanged)
    }
  }
  if (visibilityListenerAttached && visibilitySubscribers.size === 0) {
    visibilityListenerAttached = false
    if (typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }
}

export async function refreshUpdateStatus(options?: { reportError?: boolean }): Promise<UpdateStatus | null> {
  if (!desktopUpdatesAvailable()) return null
  if (inFlightRefresh) return inFlightRefresh
  const seq = ++refreshSeq
  const request = (async () => {
    try {
      const next = await updateCommand<UpdateStatus>('get_update_status')
      if (seq === refreshSeq && subscribers.size > 0) {
        status.value = next
        if (options?.reportError) error.value = ''
      }
      return next
    } catch (cause) {
      if (seq === refreshSeq && subscribers.size > 0 && options?.reportError) {
        error.value = String(cause)
      }
      return null
    } finally {
      inFlightRefresh = null
      if (seq === refreshSeq) schedulePollIfNeeded()
    }
  })()
  inFlightRefresh = request
  return request
}

export async function performUpdateCommand(command: string, args?: Record<string, unknown>): Promise<void> {
  if (commandBusy.value) return
  commandBusy.value = true
  error.value = ''
  try {
    await updateCommand(command, args)
  } catch (cause) {
    if (subscribers.size > 0) error.value = String(cause)
  } finally {
    await refreshUpdateStatus({ reportError: !error.value })
    commandBusy.value = false
  }
}

export function resetSharedUpdateStatusForTests() {
  clearPollTimer()
  subscribers.clear()
  visibilitySubscribers.clear()
  detachUnusedListeners()
  refreshSeq++
  inFlightRefresh = null
  status.value = null
  error.value = ''
  commandBusy.value = false
}

export function useUpdateStatus(options?: {
  active?: Ref<boolean>
  reportError?: boolean
  trackVisibility?: boolean
}) {
  const token = Symbol('update-status-subscriber')
  const isActive = computed(() => (options?.active ? options.active.value : true))
  const trackVisibility = options?.trackVisibility ?? true

  function subscribe() {
    if (subscribers.has(token)) return
    subscribers.add(token)
    if (trackVisibility) visibilitySubscribers.add(token)
    attachListeners(trackVisibility)
    if (desktopUpdatesAvailable()) {
      void refreshUpdateStatus({ reportError: options?.reportError })
    }
  }

  function unsubscribe() {
    if (!subscribers.delete(token)) return
    visibilitySubscribers.delete(token)
    if (subscribers.size === 0) {
      clearPollTimer()
    }
    detachUnusedListeners()
  }

  watch(
    isActive,
    (active) => {
      if (active) subscribe()
      else unsubscribe()
    },
    { immediate: true },
  )

  onUnmounted(() => {
    unsubscribe()
  })

  return {
    status,
    error,
    commandBusy,
    refresh: () => refreshUpdateStatus({ reportError: options?.reportError }),
    perform: performUpdateCommand,
  }
}
