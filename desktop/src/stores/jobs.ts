import { ref } from 'vue'
import { defineStore } from 'pinia'
import type { EnrichedJob } from '../api'
import { errorMessage } from '../error-message'
import { jobsApi, JOB_PAGE_SIZE, type JobCursor, type JobScope } from '../services/jobs'
import { getCachedWorkspaceLayout, preloadWorkspaceLayout, workspaceLayoutApi } from '../services/layout'

export const useJobsStore = defineStore('jobs', () => {
  const jobs = ref<EnrichedJob[]>([])
  const liveClipJobs = ref<EnrichedJob[]>([])
  const loading = ref(false)
  const loadingMore = ref(false)
  const hasMore = ref(false)
  const initialized = ref(false)
  const loadError = ref('')
  const scope = ref<JobScope>('all')
  const assetId = ref<string | null>(null)
  const assetTitle = ref('')
  const drawerOpen = ref(false)
  const initialLayout = getCachedWorkspaceLayout()
  const pinned = ref(Boolean(initialLayout?.projects_tasks_pinned))
  const layoutLoaded = ref(Boolean(initialLayout))

  let refreshing: Promise<void> | undefined
  let refreshingClips: Promise<void> | undefined
  let appending: Promise<void> | undefined
  let failedOperation: 'refresh' | 'more' = 'refresh'
  let filterRevision = 0
  let invalidationRevision = 0

  function invalidate() {
    invalidationRevision++
    initialized.value = false
  }

  async function loadLayout() {
    if (layoutLoaded.value) return
    const cached = getCachedWorkspaceLayout()
    if (cached) {
      pinned.value = Boolean(cached.projects_tasks_pinned)
      layoutLoaded.value = true
      return
    }
    try {
      const layout = await preloadWorkspaceLayout()
      pinned.value = Boolean(layout.projects_tasks_pinned)
      layoutLoaded.value = true
    } catch {
      // Keep default unpinned state if preferences cannot be read yet.
    }
  }

  async function setPinned(next: boolean) {
    pinned.value = next
    if (next) drawerOpen.value = false
    try {
      await workspaceLayoutApi.saveProjectsTasksPinned(next)
    } catch {
      // Still usable for this session even if saving preference fails transiently.
    }
  }

  function refreshLiveClips() {
    return refreshingClips ??= loadLiveClips().finally(() => { refreshingClips = undefined })
  }

  async function loadLiveClips() {
    try {
      const rows = await jobsApi.page(undefined, { scope: 'live_clips' })
      liveClipJobs.value = rows.filter(job =>
        ['queued', 'running', 'pause_requested', 'paused', 'cancel_requested', 'failed'].includes(job.state),
      ).slice(0, 5)
    } catch {
      // Non-blocking banner refresh.
    }
  }

  // Refresh visited pages atomically so status updates never collapse the loaded list.
  function load(reset = false): Promise<void> {
    if (refreshing && !reset) return refreshing
    const rev = filterRevision
    const invRev = invalidationRevision
    const options = { scope: assetId.value ? 'all' as JobScope : scope.value, assetId: assetId.value }
    refreshing = (async () => {
      if (appending) await appending
      loading.value = true
      try {
        const oldest = reset ? undefined : jobs.value.at(-1)
        const result: EnrichedJob[] = []
        let before: JobCursor | undefined
        let more = true
        while (more) {
          const page = await jobsApi.page(before, options)
          if (rev !== filterRevision) return
          const items = page.slice(0, JOB_PAGE_SIZE)
          result.push(...items)
          more = page.length > JOB_PAGE_SIZE
          before = items.at(-1)
          if (!oldest || !before || before.created < oldest.created ||
            (before.created === oldest.created && before.id <= oldest.id)) break
        }
        if (rev !== filterRevision) return
        jobs.value = result
        hasMore.value = more
        if (invRev === invalidationRevision) initialized.value = true
        loadError.value = ''
      } catch (cause) {
        if (rev !== filterRevision) return
        failedOperation = 'refresh'
        loadError.value = errorMessage(cause)
      } finally {
        if (rev === filterRevision) loading.value = false
      }
    })().finally(() => { if (rev === filterRevision) refreshing = undefined })
    return refreshing
  }

  async function ensureFresh() {
    if (initialized.value) return
    if (refreshing) {
      await refreshing
      if (initialized.value) return
    }
    await load()
  }

  // An event may arrive while opening the drawer or changing scope. That
  // request predates the change and cannot satisfy the final notification.
  async function refreshVisible() {
    const rev = filterRevision
    if (refreshing) await refreshing
    if (rev === filterRevision) await load()
  }

  function loadMore(): Promise<void> {
    if (appending) return appending
    if (refreshing || !hasMore.value) return Promise.resolve()
    const rev = filterRevision
    const options = { scope: assetId.value ? 'all' as JobScope : scope.value, assetId: assetId.value }
    loadingMore.value = true
    const before = jobs.value.at(-1)
    appending = (async () => {
      try {
        const page = await jobsApi.page(before, options)
        if (rev !== filterRevision) return
        const ids = new Set(jobs.value.map(job => job.id))
        jobs.value = [...jobs.value, ...page.slice(0, JOB_PAGE_SIZE).filter(job => !ids.has(job.id))]
        hasMore.value = page.length > JOB_PAGE_SIZE
        loadError.value = ''
      } catch (cause) {
        if (rev !== filterRevision) return
        failedOperation = 'more'
        loadError.value = errorMessage(cause)
      } finally {
        if (rev === filterRevision) loadingMore.value = false
      }
    })().finally(() => { appending = undefined })
    return appending
  }

  function setScope(nextScope: JobScope) {
    filterRevision++
    scope.value = nextScope
    assetId.value = null
    assetTitle.value = ''
    jobs.value = []
    hasMore.value = false
    initialized.value = false
    return load(true)
  }

  function focusProject(nextAssetId: string, title: string) {
    filterRevision++
    assetId.value = nextAssetId
    assetTitle.value = title
    jobs.value = []
    hasMore.value = false
    initialized.value = false
    if (!pinned.value) drawerOpen.value = true
    return load(true)
  }

  function clearProjectFocus() {
    if (!assetId.value) return Promise.resolve()
    filterRevision++
    assetId.value = null
    assetTitle.value = ''
    jobs.value = []
    hasMore.value = false
    initialized.value = false
    return load(true)
  }

  function retry() { return failedOperation === 'more' ? loadMore() : load() }

  return {
    jobs, liveClipJobs, loading, loadingMore, hasMore, initialized, loadError,
    scope, assetId, assetTitle, drawerOpen, pinned, layoutLoaded,
    loadLayout, setPinned, invalidate, ensureFresh, refreshLiveClips, refreshVisible, load, loadMore, setScope, focusProject, clearProjectFocus, retry,
  }
})
