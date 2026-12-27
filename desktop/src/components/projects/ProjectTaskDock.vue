<script setup lang="ts">
import SelectionSlider from '../SelectionSlider.vue'
import { computed, nextTick, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import type { Job } from '../../api'
import type { JobScope } from '../../services/jobs'
import { useJobsStore } from '../../stores/jobs'
import { useSessionStore } from '../../stores/session'
import { useOverlayEntry } from '../../composables/useOverlayStack'
import { jobStateTone, kindLabels, stateLabels, updatedTime } from '../../presentation'
import JobErrorDetails from '../JobErrorDetails.vue'
import LiveIcon from '../live/LiveIcon.vue'
import AppButton from '../ui/AppButton.vue'
import AppBadge from '../ui/AppBadge.vue'

const props = defineProps<{
  narrowViewport: boolean
  highlightedAssetId: string | null
}>()

const emit = defineEmits<{
  controlJob: [job: Job, action: string]
  selectAsset: [assetId: string]
  openAsset: [assetId: string]
}>()

const jobsStore = useJobsStore()
const session = useSessionStore()
const {
  jobs, loading, loadingMore, hasMore, initialized, loadError,
  scope, assetId, assetTitle, drawerOpen, pinned,
} = storeToRefs(jobsStore)
const { busy, activeJobs, attentionJobs, liveClipsActive, liveClipsAttention } = storeToRefs(session)

const scrollArea = ref<HTMLElement | null>(null)
const dockRef = ref<HTMLElement | null>(null)
const showBackToTop = ref(false)
const viewActive = ref(true)
let savedScrollTop = 0
let resizeObserver: ResizeObserver | undefined
let mounted = true

const isPinnedEffective = computed(() => pinned.value && !props.narrowViewport)
const isDrawerOpen = computed(() => viewActive.value && !isPinnedEffective.value && drawerOpen.value)
const isVisible = computed(() => viewActive.value && (isPinnedEffective.value || isDrawerOpen.value))

const tabs: { value: JobScope; label: string }[] = [
  { value: 'all', label: '全部' },
  { value: 'active', label: '进行中' },
  { value: 'attention', label: '失败 / 暂停' },
  { value: 'live_clips', label: '直播切分' },
]

const progressPercent = (progress: number) => Math.round(Math.max(0, Math.min(1, progress)) * 100)

function tabCount(tab: JobScope): number | null {
  if (tab === 'active') return activeJobs.value || null
  if (tab === 'attention') return attentionJobs.value || null
  if (tab === 'live_clips') return (liveClipsActive.value + liveClipsAttention.value) || null
  return null
}

function checkScroll() {
  const element = scrollArea.value
  if (!element || !mounted || !viewActive.value || !isVisible.value) return
  if (element.isConnected === false || element.clientHeight <= 0 || element.scrollHeight <= 0) return
  savedScrollTop = element.scrollTop
  showBackToTop.value = element.scrollTop > 240
  if (
    initialized.value && hasMore.value && !loading.value && !loadingMore.value && !loadError.value &&
    element.scrollHeight - element.scrollTop - element.clientHeight < 240
  ) {
    void jobsStore.loadMore()
  }
}

function backToTop() {
  scrollArea.value?.scrollTo({
    top: 0,
    behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
  })
}

function closeDrawer() {
  jobsStore.drawerOpen = false
}

async function togglePin() {
  if (props.narrowViewport) return
  const next = !pinned.value
  await jobsStore.setPinned(next)
  if (next && !initialized.value) void jobsStore.load(true)
}

// Only floating drawer mode joins the overlay Escape stack; pinned side-column stays non-modal.
useOverlayEntry(isDrawerOpen, {
  kind: 'drawer',
  lockScroll: false,
  restoreFocus: true,
  container: () => dockRef.value,
  onEscape: () => {
    closeDrawer()
    return true
  },
})

// Keep the visible job row anchored when an SSE event inserts newer jobs above it.
watch(jobs, async () => {
  const element = scrollArea.value
  if (!element || !viewActive.value || !isVisible.value || element.isConnected === false || element.scrollTop < 50) return
  const top = element.getBoundingClientRect().top
  const anchor = Array.from(element.querySelectorAll<HTMLElement>('[data-job-id]'))
    .find(row => row.getBoundingClientRect().bottom > top)
  if (!anchor) return
  const id = anchor.dataset.jobId
  const offset = anchor.getBoundingClientRect().top
  await nextTick()
  const row = Array.from(element.querySelectorAll<HTMLElement>('[data-job-id]'))
    .find(row => row.dataset.jobId === id)
  if (mounted && viewActive.value && isVisible.value && row) element.scrollTop += row.getBoundingClientRect().top - offset
})

watch([scope, assetId], () => {
  savedScrollTop = 0
  if (scrollArea.value) scrollArea.value.scrollTop = 0
})

watch([loading, loadingMore], async () => {
  if (!viewActive.value || !isVisible.value) return
  await nextTick()
  checkScroll()
})

watch(isVisible, visible => {
  if (visible) {
    void jobsStore.ensureFresh()
    void nextTick(() => {
      if (scrollArea.value && savedScrollTop > 0) {
        scrollArea.value.scrollTop = savedScrollTop
      }
      checkScroll()
    })
  }
}, { immediate: true })

onMounted(() => {
  resizeObserver = new ResizeObserver(checkScroll)
  if (scrollArea.value) resizeObserver.observe(scrollArea.value)
})

onActivated(() => {
  viewActive.value = true
})

onDeactivated(() => {
  viewActive.value = false
  if (drawerOpen.value) jobsStore.drawerOpen = false
})

onUnmounted(() => {
  mounted = false
  resizeObserver?.disconnect()
})
</script>

<template>
  <Transition name="task-dock-fade">
    <div
      v-if="isDrawerOpen"
      class="task-dock-backdrop"
      aria-hidden="true"
      @click="closeDrawer"
    ></div>
  </Transition>

  <Transition :name="isPinnedEffective ? 'task-dock-none' : 'task-dock-slide'">
    <aside
      v-show="isVisible"
      ref="dockRef"
      class="task-dock"
      :class="{
        'ui-panel is-pinned': isPinnedEffective,
        'ui-panel-overlay is-drawer': !isPinnedEffective,
        'is-open': isDrawerOpen,
      }"
      aria-label="后台任务队列"
    >
    <div class="task-dock-head">
      <div class="task-dock-title">
        <h2>任务队列</h2>
        <AppBadge :tone="activeJobs ? 'info' : 'neutral'" size="sm">
          {{ activeJobs }} 进行中
        </AppBadge>
      </div>
      <div class="task-dock-head-actions">
        <AppButton
          v-if="!narrowViewport"
          variant="secondary"
          size="xs"
          class="task-dock-pin-btn"
          :active="pinned"
          :title="pinned ? '取消固定，切回抽屉模式' : '固定到右侧常驻显示'"
          :aria-pressed="pinned"
          @click="togglePin"
        >
          <LiveIcon name="pin" />
          <span>{{ pinned ? '已固定' : '固定右侧' }}</span>
        </AppButton>
        <AppButton
          v-if="!isPinnedEffective"
          variant="ghost"
          size="xs"
          icon
          aria-label="关闭任务栏"
          title="关闭任务栏"
          @click="closeDrawer"
        >
          <LiveIcon name="close" />
        </AppButton>
      </div>
    </div>

    <div v-if="assetId" class="task-dock-scope-bar">
      <span :title="assetTitle || assetId">仅看：{{ assetTitle || assetId }}</span>
      <AppButton variant="secondary" size="xs" @click="jobsStore.clearProjectFocus()">查看全部</AppButton>
    </div>

    <div v-else class="task-dock-tabs" role="tablist" aria-label="任务筛选">
      <SelectionSlider :selection="scope" />
      <button
        v-for="tab in tabs"
        :key="tab.value"
        type="button"
        role="tab"
        class="task-dock-tab"
        :class="{ 'is-active': scope === tab.value }"
        :aria-selected="scope === tab.value"
        @click="jobsStore.setScope(tab.value)"
      >
        <span>{{ tab.label }}</span>
        <span v-if="tabCount(tab.value)" class="task-dock-tab-count">{{ tabCount(tab.value) }}</span>
      </button>
    </div>

    <div
      ref="scrollArea"
      class="task-dock-scroll"
      tabindex="0"
      aria-label="任务流水列表"
      :aria-busy="loading || loadingMore"
      @scroll.passive="checkScroll"
    >
      <div v-if="!jobs.length && !loadError" class="task-dock-empty">
        <span v-if="loading || !initialized" class="ui-spinner ui-spinner-sm" aria-hidden="true"></span>
        <span>{{ loading || !initialized ? '正在加载后台任务…' : '当前筛选下暂无任务' }}</span>
      </div>

      <article
        v-for="job in jobs"
        :key="job.id"
        :data-job-id="job.id"
        class="ui-surface-subtle task-dock-item"
        :class="{
          'is-linked': Boolean(job.asset_id && job.asset_id === highlightedAssetId),
          'is-failed': job.state === 'failed',
          'is-paused': job.state === 'paused',
        }"
        @click="job.asset_id ? emit('selectAsset', job.asset_id) : undefined"
      >
        <div class="task-dock-item-top">
          <div class="task-dock-item-kind">
            <strong>{{ kindLabels[job.kind] || job.kind }}</strong>
            <AppBadge :tone="jobStateTone(job.state)" size="xs">
              {{ stateLabels[job.state] || job.state }}
            </AppBadge>
          </div>
          <span class="task-dock-pct">{{ progressPercent(job.progress) }}%</span>
        </div>

        <div v-if="job.display_title" class="task-dock-item-proj-row">
          <span class="task-dock-item-proj" :title="job.display_title">{{ job.display_title }}</span>
          <button
            v-if="job.asset_id"
            type="button"
            class="task-dock-open-link"
            :disabled="busy"
            @click.stop="emit('openAsset', job.asset_id)"
          >
            打开
          </button>
        </div>

        <progress
          class="ui-progress task-dock-progress"
          :class="{
            'ui-progress-error': job.state === 'failed',
            'ui-progress-warning': job.state === 'paused',
            'ui-progress-success': job.state === 'succeeded',
          }"
          :value="progressPercent(job.progress)"
          max="100"
          :aria-label="`${kindLabels[job.kind] || job.kind}进度`"
        ></progress>

        <div v-if="job.error" class="task-dock-error-line" @click.stop>
          <JobErrorDetails :key="`${job.id}-${job.attempts}`" :job-id="job.id" />
          <p class="error-text">{{ job.error }}</p>
        </div>

        <div class="task-dock-item-foot" @click.stop>
          <div class="task-dock-item-meta">
            <span :title="job.id">{{ job.id.slice(-8) }}</span>
            <time :datetime="new Date(job.created * 1000).toISOString()">{{ updatedTime(job.created) }}</time>
          </div>
          <div class="task-dock-item-actions">
            <AppButton
              v-if="['queued', 'running'].includes(job.state)"
              variant="secondary"
              size="xs"
              :disabled="busy"
              @click="emit('controlJob', job, 'pause')"
            >暂停</AppButton>
            <AppButton
              v-if="job.state === 'paused'"
              variant="soft"
              size="xs"
              :disabled="busy"
              @click="emit('controlJob', job, 'resume')"
            >恢复</AppButton>
            <AppButton
              v-if="job.state === 'failed' && job.error?.includes('请求结果不确定')"
              variant="primary"
              size="xs"
              :disabled="busy"
              title="确认已核查云端请求记录后，解除防重复提交保护"
              @click="emit('controlJob', job, 'acknowledge_asr_uncertain')"
            >已核查重试</AppButton>
            <AppButton
              v-else-if="job.state === 'failed'"
              variant="primary"
              size="xs"
              :disabled="busy"
              @click="emit('controlJob', job, 'retry')"
            >重试</AppButton>
            <AppButton
              v-if="['queued', 'running', 'paused', 'pause_requested'].includes(job.state)"
              variant="ghost"
              size="xs"
              :disabled="busy"
              @click="emit('controlJob', job, 'cancel')"
            >取消</AppButton>
          </div>
        </div>
      </article>

      <div v-if="loadError" class="task-dock-load-state" role="alert">
        <p>{{ loadError }}</p>
        <AppButton variant="secondary" size="xs" :disabled="loading || loadingMore" @click="jobsStore.retry()">重试加载</AppButton>
      </div>
      <div v-else-if="jobs.length" class="task-dock-load-state" role="status" aria-live="polite">
        <template v-if="loadingMore">
          <span class="ui-spinner ui-spinner-xs" aria-hidden="true"></span>
          <span>正在加载更多…</span>
        </template>
        <AppButton v-else-if="hasMore" variant="ghost" size="xs" :disabled="loading" @click="jobsStore.loadMore()">加载更多</AppButton>
        <span v-else>已加载全部 {{ jobs.length }} 项</span>
      </div>
    </div>

    <div class="task-dock-footer">
      <span>已加载 {{ jobs.length }} 项 · 每次 20 条</span>
      <AppButton v-if="showBackToTop" variant="secondary" size="xs" @click="backToTop">↑ 回到顶部</AppButton>
    </div>
    </aside>
  </Transition>
</template>
