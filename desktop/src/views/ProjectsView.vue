<script setup lang="ts">
import SelectionSlider from '../components/SelectionSlider.vue'
import { computed, nextTick, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useRoute, useRouter } from 'vue-router'
import type { Job, PendingImportJob, ProjectPrimaryJob, VideoProject } from '../api'
import { useSessionStore } from '../stores/session'
import { useProjectStore } from '../stores/project'
import { useProjectsStore, projectFilter } from '../stores/projects'
import { useJobsStore } from '../stores/jobs'
import { PROJECT_PAGE_SIZE, type ProjectSort } from '../services/projects'
import type { Session as FinecutSession } from '../services/finecut'
import { kindLabels, stateLabels, updatedTime } from '../presentation'
import { useWorkspace } from '../workspace'
import { useVideoImport } from '../composables/useVideoImport'
import ProjectCard from '../components/projects/ProjectCard.vue'
import FinecutSessionCard from '../components/projects/FinecutSessionCard.vue'
import ProjectTaskDock from '../components/projects/ProjectTaskDock.vue'
import JobErrorDetails from '../components/JobErrorDetails.vue'
import LiveIcon from '../components/live/LiveIcon.vue'
import AppButton from '../components/ui/AppButton.vue'
import AppBadge from '../components/ui/AppBadge.vue'

const session = useSessionStore()
const project = useProjectStore()
const list = useProjectsStore()
const jobsStore = useJobsStore()
const route = useRoute()
const router = useRouter()
const workspace = useWorkspace()

const { busy, connected, pendingImportId, activeJobs, liveClipsActive, liveClipsAttention } = storeToRefs(session)
const { projectPage, finecutSessions, loading: projectLoading, hasLoaded: projectsHasLoaded, loadedFilterKey, error: projectError } = storeToRefs(list)
const { pinned: dockPinned, drawerOpen: dockDrawerOpen, assetId: dockAssetId, liveClipJobs } = storeToRefs(jobsStore)

type ProjectKindFilter = 'all' | 'roughcut' | 'finecut'
const searchInput = ref<HTMLInputElement>()
const gridScrollRef = ref<HTMLElement | null>(null)
const viewActive = ref(true)
let savedGridScrollTop = 0
let lastRouteFilterKey = ''
const projectSearch = ref('')
const projectStatus = ref('all')
const projectSort = ref<ProjectSort>('created')
const projectKind = ref<ProjectKindFilter>('all')
const highlightedAssetId = ref<string | null>(null)
const narrowQuery = window.matchMedia('(max-width: 1160px)')
const narrowViewport = ref(narrowQuery.matches)

const appliedSearch = computed(() => list.filter.search)
const { chooseNewVideo } = useVideoImport()
const hasFilters = computed(() => Boolean(appliedSearch.value) || projectStatus.value !== 'all' || projectKind.value !== 'all')
const importDisabled = computed(() => busy.value || !connected.value || Boolean(pendingImportId.value))
const blockingLoading = computed(() =>
  projectLoading.value && (!projectsHasLoaded.value || loadedFilterKey.value !== JSON.stringify(list.filter)),
)

const isPinnedEffective = computed(() => dockPinned.value && !narrowViewport.value)

function finecutMatchesStatus(item: FinecutSession, st: string): boolean {
  if (st === 'all') return true
  if (st === 'processing') return ['queued', 'running', 'pause_requested', 'cancel_requested'].includes(item.state)
  if (st === 'attention') return ['failed', 'paused'].includes(item.state) || (Boolean(item.has_question) && ['succeeded', 'completed'].includes(item.state))
  if (st === 'completed') return ['succeeded', 'completed'].includes(item.state) && !item.has_question
  if (st === 'cancelled') return item.state === 'cancelled'
  return false
}

const filteredFinecutSessions = computed<FinecutSession[]>(() => {
  if (projectKind.value === 'roughcut') return []
  const q = appliedSearch.value.trim().toLowerCase()
  const matched = finecutSessions.value.filter(item => {
    if (!finecutMatchesStatus(item, projectStatus.value)) return false
    if (!q) return true
    return (
      (item.product || '').toLowerCase().includes(q)
      || (item.source_name || '').toLowerCase().includes(q)
    )
  })
  return [...matched].sort((a, b) => {
    const ta = projectSort.value === 'updated' ? (a.updated ?? a.created) : a.created
    const tb = projectSort.value === 'updated' ? (b.updated ?? b.created) : b.created
    return tb - ta
  })
})

const visibleFinecutSessions = computed<FinecutSession[]>(() => {
  if (projectKind.value === 'finecut') return filteredFinecutSessions.value
  return projectPage.value.page === 1 ? filteredFinecutSessions.value : []
})

type UnifiedCardEntry =
  | { kind: 'project'; sortTime: number; project: VideoProject }
  | { kind: 'finecut'; sortTime: number; session: FinecutSession }

const unifiedCards = computed<UnifiedCardEntry[]>(() => {
  const entries: UnifiedCardEntry[] = []
  if (projectKind.value !== 'finecut') {
    for (const p of projectPage.value.items) {
      entries.push({
        kind: 'project',
        sortTime: projectSort.value === 'updated' ? p.updated_at : (p.created_at ?? p.updated_at),
        project: p,
      })
    }
  }
  for (const s of visibleFinecutSessions.value) {
    entries.push({
      kind: 'finecut',
      sortTime: projectSort.value === 'updated' ? (s.updated ?? s.created) : s.created,
      session: s,
    })
  }
  return entries.sort((a, b) => b.sortTime - a.sortTime)
})

const showPendingImports = computed(() => projectKind.value !== 'finecut')

const statusChips = computed(() => {
  const counts = projectPage.value.status_counts
  const pendingImportActive = projectPage.value.pending_imports.filter(job =>
    ['queued', 'running', 'pause_requested', 'cancel_requested'].includes(job.state),
  ).length
  const pendingImportAttention = projectPage.value.pending_imports.filter(job =>
    ['failed', 'paused'].includes(job.state),
  ).length
  const base = [
    { value: 'all', label: '全部', dot: '', count: counts.all + projectPage.value.pending_imports.length },
    { value: 'processing', label: '进行中', dot: 'info', count: counts.processing + pendingImportActive },
    { value: 'attention', label: '失败 / 暂停', dot: 'error', count: counts.attention + pendingImportAttention },
    { value: 'pending', label: '待剪辑', dot: 'muted', count: counts.pending },
    { value: 'completed', label: '已完成', dot: 'success', count: counts.completed },
  ]
  if (counts.cancelled > 0 || projectStatus.value === 'cancelled') {
    base.push({ value: 'cancelled', label: '已取消', dot: 'muted', count: counts.cancelled })
  }
  return base
})

const visiblePendingImports = computed<PendingImportJob[]>(() => {
  if (projectPage.value.page !== 1) return []
  const st = projectStatus.value
  return projectPage.value.pending_imports.filter(job => {
    if (st === 'all') return true
    if (st === 'processing') return ['queued', 'running', 'pause_requested', 'cancel_requested'].includes(job.state)
    if (st === 'attention') return ['failed', 'paused'].includes(job.state)
    if (st === 'failed') return job.state === 'failed'
    if (st === 'paused') return job.state === 'paused'
    return false
  })
})

const showLiveClipStrip = computed(() =>
  !isPinnedEffective.value && (liveClipsActive.value > 0 || liveClipsAttention.value > 0) && liveClipJobs.value.length > 0,
)

const primaryLiveClipJob = computed(() => liveClipJobs.value[0] || null)

const progressPercent = (progress: number) => Math.round(Math.max(0, Math.min(1, progress)) * 100)

function onViewportChange(event: MediaQueryListEvent) {
  narrowViewport.value = event.matches
}

async function filterProjects() {
  const query: Record<string, string | undefined> = {
    ...(projectSearch.value.trim() ? { search: projectSearch.value.trim() } : {}),
    ...(projectStatus.value !== 'all' ? { status: projectStatus.value } : {}),
    ...(projectSort.value === 'updated' ? { sort: 'updated' } : {}),
    ...(projectKind.value !== 'all' ? { kind: projectKind.value } : {}),
  }
  await router.push({ name: 'projects', query })
}

async function selectStatus(nextStatus: string) {
  projectStatus.value = nextStatus
  await filterProjects()
}

async function selectSort(nextSort: ProjectSort) {
  if (projectSort.value === nextSort) return
  projectSort.value = nextSort
  await filterProjects()
}

async function selectKind(nextKind: ProjectKindFilter) {
  if (projectKind.value === nextKind) return
  projectKind.value = nextKind
  await filterProjects()
}

async function clearSearch() {
  if (!projectSearch.value && !appliedSearch.value) return
  projectSearch.value = ''
  searchInput.value?.focus()
  await filterProjects()
}

async function resetFilters() {
  projectSearch.value = ''
  projectKind.value = 'all'
  searchInput.value?.focus()
  await selectStatus('all')
}

async function retryProjects() {
  await workspace.refreshProjects(list.filter, true)
}

async function changeProjectPage(page: number) {
  await workspace.goProjects({ ...list.filter, page })
}

const openProject = workspace.openProject

function openFinecutSession(sessionId: string) {
  void router.push({ name: 'finecut', query: { session: sessionId } })
}

async function deleteProject(id: string) {
  await session.act(async () => {
    const result = await list.remove(id)
    if (project.assetId === id) project.clear()
    if (dockAssetId.value === id) void jobsStore.clearProjectFocus()
    if (highlightedAssetId.value === id) highlightedAssetId.value = null
    session.message = result.cleanup_pending.length
      ? '项目记录已删除，部分本地文件暂时无法清理；OSS 临时音频未删除'
      : '视频项目及其本地产物已删除；OSS 临时音频未删除'
  })
}

async function deleteFinecutSession(sessionId: string) {
  await session.act(async () => {
    const result = await list.removeFinecutSession(sessionId)
    session.message = result.cleanup_pending.length
      ? '精剪项目记录已删除，部分本地文件暂时无法清理；源视频项目与原始文件已保留'
      : '精剪项目及其本地成片与封面已删除；源视频项目与原始文件已保留'
  })
}

async function handleControlJob(job: Pick<Job, 'id' | 'kind'> | ProjectPrimaryJob | PendingImportJob, action: string) {
  await workspace.controlJob(job, action)
}

function toggleTaskDockButton() {
  if (isPinnedEffective.value) {
    void jobsStore.setPinned(false)
    return
  }
  dockDrawerOpen.value = !dockDrawerOpen.value
}

function inspectProjectTasks(project: VideoProject) {
  highlightedAssetId.value = project.id
  if (dockAssetId.value === project.id && (isPinnedEffective.value || dockDrawerOpen.value)) {
    void jobsStore.clearProjectFocus()
    return
  }
  void jobsStore.focusProject(project.id, project.product_name || project.name)
}

function openLiveClipTasks() {
  void jobsStore.setScope('live_clips')
  if (!isPinnedEffective.value) dockDrawerOpen.value = true
}

function selectAssetFromDock(assetId: string) {
  highlightedAssetId.value = assetId
  const card = document.querySelector<HTMLElement>(`.project-card[data-project-id="${CSS.escape(assetId)}"]`)
  card?.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block: 'nearest' })
}

function onGridScroll() {
  if (!viewActive.value || !gridScrollRef.value) return
  savedGridScrollTop = gridScrollRef.value.scrollTop
}

function syncFromRoute() {
  if (route.name && route.name !== 'projects') return
  const filter = projectFilter(route.query)
  const nextKind: ProjectKindFilter =
    route.query.kind === 'finecut' || route.query.kind === 'roughcut' ? route.query.kind : 'all'
  const nextKey = `${JSON.stringify(filter)}:${nextKind}`
  if (lastRouteFilterKey && lastRouteFilterKey !== nextKey) {
    savedGridScrollTop = 0
    if (gridScrollRef.value) gridScrollRef.value.scrollTop = 0
  }
  lastRouteFilterKey = nextKey
  projectSearch.value = filter.search
  projectStatus.value = filter.status
  projectSort.value = filter.sort ?? 'created'
  projectKind.value = nextKind
  void workspace.refreshProjects(filter)
}

watch(
  () => route.query,
  () => {
    if (!viewActive.value) return
    syncFromRoute()
  },
  { immediate: true },
)

watch([liveClipsActive, liveClipsAttention, isPinnedEffective], ([active, attention, pinned]) => {
  if (viewActive.value && !pinned && (active > 0 || attention > 0)) {
    void jobsStore.refreshLiveClips()
  }
}, { immediate: true })

onMounted(() => {
  narrowQuery.addEventListener('change', onViewportChange)
  void jobsStore.loadLayout()
})

onActivated(() => {
  viewActive.value = true
  void jobsStore.loadLayout()
  syncFromRoute()
  if (!isPinnedEffective.value && (liveClipsActive.value > 0 || liveClipsAttention.value > 0)) {
    void jobsStore.refreshLiveClips()
  }
  void nextTick(() => {
    if (gridScrollRef.value && savedGridScrollTop > 0) {
      gridScrollRef.value.scrollTop = savedGridScrollTop
    }
  })
})

onDeactivated(() => {
  viewActive.value = false
})

onUnmounted(() => {
  narrowQuery.removeEventListener('change', onViewportChange)
})
</script>

<template>
  <div class="projects-workspace" :class="{ 'has-pinned-dock': isPinnedEffective }">
    <section class="ui-panel projects-panel">
      <div class="projects-panel-body">
        <div class="projects-header">
          <div class="projects-toolbar-top">
            <h1 class="page-title"><LiveIcon name="folder" />视频项目</h1>

            <form class="project-toolbar-actions" autocomplete="off" @submit.prevent="filterProjects">
              <div class="project-search-box">
                <LiveIcon name="search" />
                <input
                  ref="searchInput"
                  v-model="projectSearch"
                  @keydown.esc="!$event.isComposing && clearSearch()"
                  class="ui-input ui-input-sm"
                  aria-label="搜索视频、商品名称或直播间"
                  placeholder="搜索商品、视频或直播间"
                  maxlength="200"
                />
                <button
                  v-if="projectSearch || appliedSearch"
                  type="button"
                  class="project-search-clear"
                  aria-label="清空搜索"
                  @click="clearSearch"
                >
                  <LiveIcon name="close" />
                </button>
              </div>
              <AppButton variant="soft" size="sm" type="submit" :disabled="busy || blockingLoading">搜索</AppButton>
              <AppButton
                variant="secondary"
                size="sm"
                class="projects-dock-toggle-btn"
                :active="isPinnedEffective || dockDrawerOpen"
                :aria-expanded="isPinnedEffective || dockDrawerOpen"
                @click="toggleTaskDockButton"
              >
                <LiveIcon :name="isPinnedEffective ? 'pin' : 'clock'" />
                <span>{{ isPinnedEffective ? '已固定任务栏' : '任务流水' }}</span>
                <AppBadge v-if="activeJobs > 0" tone="info" size="xs" pill>{{ activeJobs }}</AppBadge>
              </AppButton>
              <AppButton
                variant="primary"
                size="sm"
                :disabled="importDisabled"
                @click="chooseNewVideo"
              >
                <LiveIcon name="plus" />
                {{ pendingImportId ? '正在导入…' : '新建视频项目' }}
              </AppButton>
            </form>
          </div>

          <div class="projects-filter-row">
            <div class="project-status-chips" role="tablist" aria-label="项目状态筛选">
              <SelectionSlider :selection="projectStatus" />
              <button
                v-for="chip in statusChips"
                :key="chip.value"
                type="button"
                role="tab"
                class="project-status-chip"
                :class="{ 'is-active': projectStatus === chip.value }"
                :aria-selected="projectStatus === chip.value"
                @click="selectStatus(chip.value)"
              >
                <span v-if="chip.dot" class="project-chip-dot" :class="`dot-${chip.dot}`" aria-hidden="true"></span>
                <span>{{ chip.label }}</span>
                <span class="project-chip-count">{{ chip.count }}</span>
              </button>
            </div>
            <div class="projects-filter-end">
              <AppButton v-if="hasFilters" variant="ghost" size="xs" @click="resetFilters">
                <LiveIcon name="close" />清除筛选
              </AppButton>
              <div class="projects-sort-toggle" role="group" aria-label="项目类型筛选">
                <SelectionSlider :selection="projectKind" />
                <button
                  type="button"
                  class="projects-segment-btn"
                  :aria-pressed="projectKind === 'all'"
                  @click="selectKind('all')"
                >
                  全部
                </button>
                <button
                  type="button"
                  class="projects-segment-btn"
                  :aria-pressed="projectKind === 'roughcut'"
                  @click="selectKind('roughcut')"
                >
                  粗剪
                </button>
                <button
                  type="button"
                  class="projects-segment-btn"
                  :aria-pressed="projectKind === 'finecut'"
                  @click="selectKind('finecut')"
                >
                  精剪<template v-if="finecutSessions.length"> {{ finecutSessions.length }}</template>
                </button>
              </div>
              <div class="projects-sort-toggle" role="group" aria-label="项目排序方式">
                <SelectionSlider :selection="projectSort" />
                <button
                  type="button"
                  class="projects-segment-btn"
                  :aria-pressed="projectSort === 'created'"
                  title="按项目添加时间倒序（最新添加在前）"
                  @click="selectSort('created')"
                >
                  添加时间
                </button>
                <button
                  type="button"
                  class="projects-segment-btn"
                  :aria-pressed="projectSort === 'updated'"
                  title="按最近活动时间倒序（最近更新在前）"
                  @click="selectSort('updated')"
                >
                  最近更新
                </button>
              </div>
            </div>
          </div>
        </div>

        <p v-if="pendingImportId" class="hint projects-import-hint" role="status">
          视频正在导入，完成后会自动进入智能粗剪。
        </p>

        <!-- Non-project live clip activity strip (hidden when right dock is pinned to avoid duplicate info) -->
        <div
          v-if="showLiveClipStrip && primaryLiveClipJob"
          class="projects-system-strip"
          :class="{ 'is-failed': primaryLiveClipJob.state === 'failed', 'is-paused': primaryLiveClipJob.state === 'paused' }"
          role="status"
        >
          <div class="system-strip-main">
            <AppBadge
              :tone="primaryLiveClipJob.state === 'failed' ? 'error' : primaryLiveClipJob.state === 'paused' ? 'warning' : 'info'"
              size="sm"
            >
              直播切分
            </AppBadge>
            <strong class="system-strip-title" :title="primaryLiveClipJob.display_title || '商品片段切分任务'">
              {{ primaryLiveClipJob.display_title || '商品片段切分任务' }}
            </strong>
            <span class="system-strip-meta">
              {{ stateLabels[primaryLiveClipJob.state] || primaryLiveClipJob.state }}
              <template v-if="liveClipJobs.length > 1"> · 共 {{ liveClipJobs.length }} 项切分任务</template>
            </span>
          </div>
          <div class="system-strip-controls">
            <div v-if="['queued', 'running', 'pause_requested'].includes(primaryLiveClipJob.state)" class="system-strip-progress">
              <span>{{ progressPercent(primaryLiveClipJob.progress) }}%</span>
              <progress class="ui-progress" :value="progressPercent(primaryLiveClipJob.progress)" max="100"></progress>
            </div>
            <AppButton
              v-if="['queued', 'running'].includes(primaryLiveClipJob.state)"
              variant="secondary"
              size="xs"
              :disabled="busy"
              @click="handleControlJob(primaryLiveClipJob, 'pause')"
            >暂停</AppButton>
            <AppButton
              v-else-if="primaryLiveClipJob.state === 'paused'"
              variant="soft"
              size="xs"
              :disabled="busy"
              @click="handleControlJob(primaryLiveClipJob, 'resume')"
            >恢复</AppButton>
            <AppButton
              v-else-if="primaryLiveClipJob.state === 'failed'"
              variant="primary"
              size="xs"
              :disabled="busy"
              @click="handleControlJob(primaryLiveClipJob, 'retry')"
            >重试</AppButton>
            <AppButton variant="soft" size="xs" @click="openLiveClipTasks">
              查看全部
            </AppButton>
          </div>
        </div>

        <div v-if="projectError" class="ui-alert ui-alert-error project-load-error" role="alert">
          <span>{{ projectError }}</span>
          <AppButton variant="secondary" size="sm" :disabled="projectLoading" @click="retryProjects">重试</AppButton>
        </div>

        <div ref="gridScrollRef" class="project-grid-scroll" :aria-busy="projectLoading" @scroll.passive="onGridScroll">
          <div
            v-if="(showPendingImports && visiblePendingImports.length) || unifiedCards.length"
            class="project-card-grid"
          >
            <!-- Pending/Failed pre-project import virtual cards -->
            <template v-if="showPendingImports">
            <article
              v-for="imp in visiblePendingImports"
              :key="imp.id"
              class="ui-card project-card is-importing"
              :class="{ 'is-failed': imp.state === 'failed', 'is-paused': imp.state === 'paused' }"
            >
              <div class="project-card-top">
                <div class="project-card-thumb is-import-thumb">
                  <span class="project-card-thumb-fallback" aria-hidden="true">
                    <span v-if="['queued', 'running'].includes(imp.state)" class="ui-spinner ui-spinner-sm"></span>
                    <LiveIcon v-else name="upload" />
                  </span>
                  <span class="project-card-thumb-tag">{{ imp.state === 'failed' ? '导入失败' : '导入中' }}</span>
                  <span class="project-card-thumb-dur">探测中</span>
                </div>

                <div class="project-card-info">
                  <div class="project-card-head">
                    <h3 class="project-card-title" :title="imp.product_name || imp.filename || '正在导入视频'">
                      {{ imp.product_name || imp.filename || '正在导入视频' }}
                    </h3>
                    <AppBadge
                      class="project-card-status"
                      :tone="imp.state === 'failed' ? 'error' : imp.state === 'paused' ? 'warning' : 'info'"
                      size="sm"
                    >
                      {{ stateLabels[imp.state] || imp.state }}
                    </AppBadge>
                  </div>
                  <div class="project-card-filename" :title="imp.filename">{{ imp.filename || `任务 ${imp.id.slice(-8)}` }}</div>
                  <div class="project-card-metrics">
                    <span class="project-source-tag">{{ imp.source_monitor_name || '本地导入' }}</span>
                    <span v-if="imp.auto_roughcut" class="project-output-metric"><strong>完成后自动粗剪</strong></span>
                  </div>
                </div>
              </div>

              <div
                class="ui-surface-subtle project-task-slot"
                :class="{
                  'slot-running': ['queued', 'running', 'pause_requested', 'cancel_requested'].includes(imp.state),
                  'slot-paused': imp.state === 'paused',
                  'slot-failed': imp.state === 'failed',
                }"
              >
                <template v-if="imp.state === 'failed'">
                  <div class="task-slot-head">
                    <span class="task-slot-label is-error">
                      <JobErrorDetails :key="`${imp.id}-${imp.attempts}`" :job-id="imp.id" />
                      <span class="task-slot-kind">{{ kindLabels[imp.kind] || imp.kind }}失败</span>
                    </span>
                    <div class="task-slot-ctrls">
                      <AppButton variant="primary" size="xs" :disabled="busy" @click="handleControlJob(imp, 'retry')">重试</AppButton>
                    </div>
                  </div>
                  <p class="task-slot-error-text" :title="imp.error || '导入失败'">{{ imp.error || '视频导入失败' }}</p>
                </template>
                <template v-else>
                  <div class="task-slot-head">
                    <span class="task-slot-label">
                      <span v-if="imp.state !== 'paused'" class="task-pulse-dot" aria-hidden="true"></span>
                      <span class="task-slot-kind">{{ imp.auto_roughcut ? '素材导入（将自动粗剪）' : '素材导入与探测' }}</span>
                    </span>
                    <span class="task-slot-pct" :class="{ 'is-warning': imp.state === 'paused' }">{{ progressPercent(imp.progress) }}%</span>
                  </div>
                  <progress
                    class="ui-progress project-slot-progress"
                    :class="{ 'ui-progress-warning': imp.state === 'paused' }"
                    :value="progressPercent(imp.progress)"
                    max="100"
                  ></progress>
                  <div class="task-slot-sub">
                    <span>{{ imp.state === 'paused' ? '导入已暂停' : '完成后自动建档' }}</span>
                    <div class="task-slot-ctrls">
                      <AppButton v-if="['queued', 'running'].includes(imp.state)" variant="secondary" size="xs" :disabled="busy" @click="handleControlJob(imp, 'pause')">暂停</AppButton>
                      <AppButton v-if="imp.state === 'paused'" variant="soft" size="xs" :disabled="busy" @click="handleControlJob(imp, 'resume')">恢复</AppButton>
                      <AppButton v-if="['queued', 'running', 'paused', 'pause_requested'].includes(imp.state)" variant="ghost" size="xs" :disabled="busy" @click="handleControlJob(imp, 'cancel')">取消</AppButton>
                    </div>
                  </div>
                </template>
              </div>

              <div class="project-card-foot">
                <div class="project-card-foot-meta">
                  <time :datetime="new Date(imp.created * 1000).toISOString()">{{ updatedTime(imp.created) }}</time>
                </div>
                <div class="project-card-foot-actions">
                  <AppButton variant="secondary" size="xs" disabled>等待导入完成</AppButton>
                </div>
              </div>
            </article>
            </template>

            <!-- Unified Video Project & Finecut Agent History Cards -->
            <template v-for="entry in unifiedCards" :key="entry.kind === 'project' ? `p:${entry.project.id}` : `f:${entry.session.id}`">
              <ProjectCard
                v-if="entry.kind === 'project'"
                :project="entry.project"
                :sort="projectSort"
                :busy="busy"
                :loading="blockingLoading"
                :highlighted="highlightedAssetId === entry.project.id"
                :task-focused="dockAssetId === entry.project.id && (isPinnedEffective || dockDrawerOpen)"
                @open="openProject"
                @delete="deleteProject"
                @select="highlightedAssetId = $event"
                @inspect-tasks="inspectProjectTasks"
                @control-job="handleControlJob"
              />
              <FinecutSessionCard
                v-else
                :item="entry.session"
                :sort="projectSort"
                :busy="busy"
                :loading="blockingLoading"
                @open="openFinecutSession"
                @delete="deleteFinecutSession"
              />
            </template>
          </div>

          <div v-else class="project-empty-state">
            <span v-if="projectLoading" class="ui-spinner ui-spinner-md" aria-hidden="true"></span>
            <span v-if="projectLoading" role="status">正在加载视频项目…</span>
            <template v-else-if="!projectError">
              <span class="workspace-empty-icon" aria-hidden="true">
                <LiveIcon :name="hasFilters ? 'search' : 'video'" />
              </span>
              <template v-if="hasFilters">
                <strong>没有符合条件的视频项目</strong>
                <span>换个关键词，或清除筛选查看全部项目。</span>
                <AppButton variant="secondary" size="sm" class="project-reset" @click="resetFilters">清除筛选</AppButton>
              </template>
              <template v-else>
                <strong>创建第一个视频项目</strong>
                <span>导入本地视频，或从直播监控中选择商品片段进行粗剪。</span>
                <div class="project-empty-actions">
                  <AppButton variant="primary" size="md" :disabled="importDisabled" @click="chooseNewVideo">
                    <LiveIcon name="upload" />{{ pendingImportId ? '正在导入…' : '导入本地视频' }}
                  </AppButton>
                  <AppButton variant="secondary" size="md" @click="workspace.go('live-monitoring')">
                    <LiveIcon name="radio" />前往直播监控
                  </AppButton>
                </div>
              </template>
            </template>
          </div>
        </div>

        <div v-if="projectKind !== 'finecut' && (projectPage.total || projectPage.pages > 1)" class="project-pagination">
          <span>共 {{ projectPage.total }} 个项目 · 每页 {{ PROJECT_PAGE_SIZE }} 条</span>
          <div class="ui-btn-group">
            <AppButton variant="secondary" size="sm" :disabled="busy || blockingLoading || projectPage.page <= 1" @click="changeProjectPage(projectPage.page - 1)">上一页</AppButton>
            <AppButton variant="secondary" size="sm" class="is-current" aria-current="page" disabled>第 {{ projectPage.page }} / {{ projectPage.pages }} 页</AppButton>
            <AppButton variant="secondary" size="sm" :disabled="busy || blockingLoading || projectPage.page >= projectPage.pages" @click="changeProjectPage(projectPage.page + 1)">下一页</AppButton>
          </div>
        </div>
      </div>
    </section>

    <ProjectTaskDock
      :narrow-viewport="narrowViewport"
      :highlighted-asset-id="highlightedAssetId"
      @control-job="handleControlJob"
      @select-asset="selectAssetFromDock"
      @open-asset="openProject"
    />
  </div>
</template>
