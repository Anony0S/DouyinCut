<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { duration } from '../api'
import ConfirmPopover from '../components/ConfirmPopover.vue'
import WindowTitlebar from '../components/WindowTitlebar.vue'
import LiveIcon from '../components/live/LiveIcon.vue'
import AppBadge from '../components/ui/AppBadge.vue'
import AppButton from '../components/ui/AppButton.vue'
import {
  finecutClipBadge,
  formatBytes,
  formatLiveTime,
  formatOffset,
  periodPlatformBadge,
  productClipBadge,
  productPeriodColor,
} from '../components/live/presentation'
import {
  liveMonitoringApi,
  openProjectInWorkbench,
  type LiveCrossSessionMergeClip,
  type LiveCrossSessionMergeMissingSource,
  type LiveProductPeriodSearchItem,
} from '../services/liveMonitoring'

const props = defineProps<{ monitorId: string }>()

const invoke = (window as Window & {
  __TAURI_INTERNALS__?: { invoke: (command: string, args?: { pinned: boolean }) => Promise<boolean> }
}).__TAURI_INTERNALS__?.invoke

type ToastItem = { id: number; kind: 'success' | 'error'; text: string }
const toasts = ref<ToastItem[]>([])
let toastSeq = 0
function pushToast(kind: 'success' | 'error', text: string) {
  const id = ++toastSeq
  toasts.value = [...toasts.value.slice(-3), { id, kind, text }]
  setTimeout(() => dismissToast(id), kind === 'error' ? 9000 : 6000)
}
function dismissToast(id: number) {
  toasts.value = toasts.value.filter(item => item.id !== id)
}

const pinned = ref(false)
const pinBusy = ref(false)
const pinTitle = computed(() => pinned.value ? '取消窗口置顶' : '置顶窗口')

const monitorName = ref('')
const keyword = ref('')
const daysFilter = ref<number | null>(null)
const minDurationFilter = ref(0)
const onlyAvailable = ref(true)
const sortBy = ref<'time_desc' | 'duration_desc' | 'time_asc'>('time_desc')
const PAGE_SIZE = 80
const offset = ref(0)

const searchLoading = ref(false)
const searchError = ref('')
const totalPeriods = ref(0)
const periods = ref<LiveProductPeriodSearchItem[]>([])
const searchListRef = ref<HTMLElement>()

const mergesLoading = ref(false)
const mergesError = ref('')
const merges = ref<LiveCrossSessionMergeClip[]>([])
const visiblePathId = ref<string | null>(null)

const selectedMap = ref<Record<string, LiveProductPeriodSearchItem>>({})
const mergeName = ref('')
const mergeNameEdited = ref(false)
const mergeBusy = ref(false)
const actionBusyId = ref<string | null>(null)
const pendingConfirmation = ref<{
  missingSources: LiveCrossSessionMergeMissingSource[]
  availableCount: number
  periodIds: string[]
  productName: string
} | null>(null)

const selectedList = computed(() =>
  Object.values(selectedMap.value).sort((a, b) => a.started - b.started || a.id.localeCompare(b.id)),
)
const selectedCount = computed(() => selectedList.value.length)
const selectedSessionCount = computed(() => new Set(selectedList.value.map(item => item.session_id)).size)
const selectedAvailableSeconds = computed(() =>
  selectedList.value.reduce((sum, item) => sum + item.available_seconds, 0),
)
const hasMultiplePromotions = computed(() =>
  new Set(selectedList.value.map(item => item.promotion_id).filter(Boolean)).size > 1,
)
const hasActiveMerge = computed(() =>
  merges.value.some(item => item.status === 'processing' || item.status === 'importing'),
)

const pageNumber = computed(() => totalPeriods.value ? Math.floor(offset.value / PAGE_SIZE) + 1 : 0)
const pageCount = computed(() => totalPeriods.value ? Math.ceil(totalPeriods.value / PAGE_SIZE) : 0)

const mergeablePeriods = computed(() => periods.value.filter(item => item.can_merge))
const allVisibleSelected = computed(() =>
  mergeablePeriods.value.length > 0
  && mergeablePeriods.value.every(item => Boolean(selectedMap.value[item.id])),
)
const someVisibleSelected = computed(() =>
  !allVisibleSelected.value
  && mergeablePeriods.value.some(item => Boolean(selectedMap.value[item.id])),
)

function toggleSelectAllVisible(checked: boolean) {
  const next = { ...selectedMap.value }
  if (checked) {
    for (const item of mergeablePeriods.value) next[item.id] = item
  } else {
    for (const item of periods.value) delete next[item.id]
  }
  selectedMap.value = next
}

watch(selectedList, list => {
  pendingConfirmation.value = null
  if (!list.length) {
    mergeName.value = ''
    mergeNameEdited.value = false
    return
  }
  if (!mergeNameEdited.value || !mergeName.value.trim()) {
    const firstNamed = list.find(item => item.product_name.trim())?.product_name.trim() || ''
    mergeName.value = firstNamed || list[0]?.promotion_id || ''
  }
})

let searchReqId = 0
async function loadPeriods(nextOffset = 0) {
  if (!props.monitorId) return
  const reqId = ++searchReqId
  offset.value = nextOffset
  searchLoading.value = true
  searchError.value = ''
  if (searchListRef.value) searchListRef.value.scrollTop = 0
  try {
    const result = await liveMonitoringApi.searchPeriods(props.monitorId, {
      keyword: keyword.value.trim(),
      days: daysFilter.value,
      min_duration_seconds: minDurationFilter.value,
      only_available: onlyAvailable.value,
      sort: sortBy.value,
      limit: PAGE_SIZE,
      offset: nextOffset,
    })
    if (reqId !== searchReqId) return
    monitorName.value = result.monitor_name
    totalPeriods.value = result.total
    periods.value = result.items
    // Refresh selected snapshots if they appear in current results.
    let changed = false
    const updated = { ...selectedMap.value }
    for (const item of result.items) {
      if (updated[item.id]) {
        updated[item.id] = item
        changed = true
      }
    }
    if (changed) selectedMap.value = updated
  } catch (cause) {
    if (reqId !== searchReqId) return
    searchError.value = cause instanceof Error ? cause.message : '搜索商品讲解失败，请重试'
  } finally {
    if (reqId === searchReqId) searchLoading.value = false
  }
}

let mergesReqId = 0
async function loadMerges(silent = false) {
  if (!props.monitorId) return
  const reqId = ++mergesReqId
  if (!silent) mergesLoading.value = true
  try {
    const result = await liveMonitoringApi.listCrossSessionMerges(props.monitorId)
    if (reqId !== mergesReqId) return
    monitorName.value = result.monitor_name || monitorName.value
    merges.value = result.items
    mergesError.value = ''
  } catch (cause) {
    if (reqId !== mergesReqId) return
    if (!silent || !merges.value.length) {
      mergesError.value = cause instanceof Error ? cause.message : '读取合并历史失败'
    }
  } finally {
    if (reqId === mergesReqId && !silent) mergesLoading.value = false
  }
}

async function refreshAll() {
  await Promise.all([loadPeriods(offset.value), loadMerges(false)])
}

function toggleSelect(item: LiveProductPeriodSearchItem, checked: boolean) {
  if (checked && !item.can_merge) return
  const next = { ...selectedMap.value }
  if (checked) next[item.id] = item
  else delete next[item.id]
  selectedMap.value = next
}

function clearSelection() {
  selectedMap.value = {}
  pendingConfirmation.value = null
}

function onMergeNameInput(value: string) {
  mergeName.value = value
  mergeNameEdited.value = true
}

function formatDateTimeRange(started: number, ended: number | null) {
  const startText = formatLiveTime(started)
  if (ended === null) return `${startText} – 至今`
  const startDate = new Date(started * 1000)
  const endDate = new Date(ended * 1000)
  const sameDay = startDate.getFullYear() === endDate.getFullYear()
    && startDate.getMonth() === endDate.getMonth()
    && startDate.getDate() === endDate.getDate()
  return `${startText} – ${formatLiveTime(ended, sameDay)}`
}

function formatSecondsText(seconds: number) {
  const safe = Math.max(0, Math.round(seconds))
  const hours = Math.floor(safe / 3600)
  const mins = Math.floor((safe % 3600) / 60)
  const secs = safe % 60
  if (hours > 0) return `${hours}:${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
  return `${mins}:${String(secs).padStart(2, '0')}`
}

function periodStateInfo(item: LiveProductPeriodSearchItem) {
  if (item.mapping_error) return { label: '映射异常', color: 'ui-badge-error', tip: item.mapping_error }
  if (!item.can_merge) {
    if (item.has_recording_sources) return { label: '待封存', color: 'ui-badge-warning', tip: '录制中，待分段封存后可合并' }
    if (item.has_missing_sources) return { label: '源已清理', color: 'ui-badge-neutral', tip: '对应录制文件已缺失或被清理' }
    return { label: '不可切分', color: 'ui-badge-neutral', tip: '该次讲解不足 1 秒或无可用录制来源' }
  }
  if (item.has_missing_sources) return { label: '部分缺失', color: 'ui-badge-warning', tip: '部分录制分段缺失，合并时可确认仅拼可用部分' }
  if (item.has_recording_sources) return { label: '部分待封存', color: 'ui-badge-info', tip: '已封存部分可合并，未封存尾段暂跳过' }
  return { label: '可合并', color: 'ui-badge-success', tip: '已封存，可直接合并' }
}

async function openSourceSegment(item: LiveProductPeriodSearchItem) {
  const source = item.first_ready_source
  if (!source) return
  actionBusyId.value = `source:${item.id}`
  try {
    await liveMonitoringApi.openSegment(source.segment_id, false)
    pushToast(
      'success',
      `已用系统播放器打开录制源；该讲解起始于文件内 ${formatOffset(source.clip_start, 0)} 处，可手动跳转查看`,
    )
  } catch (cause) {
    pushToast('error', cause instanceof Error ? cause.message : '打开源录制片段失败')
  } finally {
    actionBusyId.value = null
  }
}

async function submitMerge(confirmedMissingSources: string[] = []) {
  if (mergeBusy.value || !props.monitorId) return
  const periodIds = pendingConfirmation.value?.periodIds ?? selectedList.value.map(item => item.id)
  const targetName = pendingConfirmation.value?.productName ?? mergeName.value.trim()
  if (periodIds.length < 2) return
  mergeBusy.value = true
  try {
    const result = await liveMonitoringApi.createCrossSessionMerge(
      props.monitorId,
      periodIds,
      targetName,
      confirmedMissingSources,
    )
    if ('missing_sources' in result && result.state === 'confirmation_required') {
      pendingConfirmation.value = {
        missingSources: result.missing_sources,
        availableCount: result.available_count,
        periodIds,
        productName: targetName,
      }
      return
    }
    pendingConfirmation.value = null
    if ('message' in result) {
      pushToast('error', result.message)
      return
    }
    selectedMap.value = {}
    mergeName.value = ''
    mergeNameEdited.value = false
    pushToast('success', `已提交 ${periodIds.length} 段讲解的跨场次合并任务，可在右侧查看进度`)
    await loadMerges(false)
  } catch (cause) {
    pushToast('error', cause instanceof Error ? cause.message : '提交跨场次合并失败')
  } finally {
    mergeBusy.value = false
  }
}

function confirmMissingAndMerge() {
  if (!pendingConfirmation.value) return
  const keys = Array.from(new Set(
    pendingConfirmation.value.missingSources.map(source => `${source.period_id}:${source.segment_id}`),
  ))
  void submitMerge(keys)
}

function uniqueSessionCount(clip: LiveCrossSessionMergeClip) {
  return new Set(clip.source_periods.map(source => source.session_id)).size
}

async function openMergeClipFile(clip: LiveCrossSessionMergeClip, reveal: boolean) {
  actionBusyId.value = `open:${clip.id}:${reveal}`
  try {
    await liveMonitoringApi.openProductClip(clip.id, reveal)
    if (reveal) pushToast('success', '已在文件夹中显示合并成品')
  } catch (cause) {
    pushToast('error', cause instanceof Error ? cause.message : '打开合并成品失败')
  } finally {
    actionBusyId.value = null
  }
}

function shouldShowMergeProjectBadge(clip: LiveCrossSessionMergeClip) {
  return !(clip.status === 'imported' && clip.project_status === 'finecut_only' && Boolean(finecutClipBadge(clip.finecut_status)))
}

async function importMergeClip(clip: LiveCrossSessionMergeClip) {
  actionBusyId.value = `import:${clip.id}`
  try {
    const result = await liveMonitoringApi.importProductClip(clip.id)
    if ('asset_id' in result) {
      await openProjectInWorkbench(result.asset_id)
      pushToast(
        'success',
        result.promoted_to_project
          ? '已转入粗剪视频项目，并在主工作台打开'
          : '已在主工作台打开对应视频项目',
      )
    } else {
      pushToast('success', '已提交导入剪辑任务，完成后可点击“打开项目”进入粗剪')
    }
    await loadMerges(true)
  } catch (cause) {
    await loadMerges(true)
    pushToast('error', cause instanceof Error ? cause.message : '导入剪辑失败')
  } finally {
    actionBusyId.value = null
  }
}

async function openMergeProject(assetId: string) {
  try {
    await openProjectInWorkbench(assetId)
  } catch (cause) {
    pushToast('error', cause instanceof Error ? cause.message : '无法跳转到主工作台')
  }
}

async function deleteMergeClip(clip: LiveCrossSessionMergeClip) {
  try {
    const result = await liveMonitoringApi.deleteProductClip(clip.id)
    pushToast(
      'success',
      result.project_file_retained
        ? '跨场次合并记录已删除；已导入项目和文件保留'
        : result.file_deleted
          ? '跨场次合并成品及本地文件已删除'
          : '跨场次合并记录已删除；本地文件原已不存在',
    )
    await loadMerges(true)
  } catch (cause) {
    pushToast('error', cause instanceof Error ? cause.message : '删除合并记录失败')
    throw cause
  }
}

function deleteConfirmMessage(clip: LiveCrossSessionMergeClip) {
  const name = clip.product_name || clip.promotion_id || '该商品'
  if (clip.project_status === 'project_missing') {
    return `只删除“${name}”的跨场次合并记录，保留片段文件。`
  }
  if (clip.project_status === 'finecut_only') {
    return `只删除“${name}”的跨场次合并记录，已有精剪会话和素材文件会保留。`
  }
  return clip.status === 'imported'
    ? `只删除“${name}”的跨场次合并记录，已导入的视频项目和素材文件会保留。`
    : `将删除“${name}”的跨场次合并记录及其本地 MP4 文件。`
}

async function updatePin(value?: boolean) {
  if (!invoke || pinBusy.value) return
  pinBusy.value = true
  try {
    pinned.value = await invoke('live_product_search_always_on_top', value === undefined ? undefined : { pinned: value })
  } catch {
    pushToast('error', '无法更新窗口置顶状态，请重试')
  } finally {
    pinBusy.value = false
  }
}

let pollTimer: ReturnType<typeof setTimeout> | undefined
function schedulePoll() {
  clearTimeout(pollTimer)
  const delay = hasActiveMerge.value ? 2500 : 10000
  pollTimer = setTimeout(async () => {
    if (!document.hidden && props.monitorId) {
      await loadMerges(true)
    }
    schedulePoll()
  }, delay)
}

function onVisibilityChange() {
  if (!document.hidden && props.monitorId) {
    void loadMerges(true)
  }
}

watch(hasActiveMerge, () => schedulePoll())

onMounted(() => {
  void updatePin()
  void refreshAll()
  schedulePoll()
  document.addEventListener('visibilitychange', onVisibilityChange)
})

onBeforeUnmount(() => {
  clearTimeout(pollTimer)
  document.removeEventListener('visibilitychange', onVisibilityChange)
})
</script>

<template>
  <div class="app-canvas h-dvh overflow-hidden pt-[var(--titlebar-height)]">
    <WindowTitlebar title="跨场次商品搜索与合并 · DouyinCut">
      <template #controls>
        <button
          v-if="invoke"
          type="button"
          class="app-titlebar-btn app-titlebar-btn-pin"
          :class="{ 'app-titlebar-btn-active': pinned }"
          aria-label="窗口置顶"
          :aria-pressed="pinned"
          :title="pinTitle"
          :disabled="pinBusy"
          @click="updatePin(!pinned)">
          <LiveIcon name="pin" :class="{ '-rotate-45': !pinned }" />
        </button>
      </template>
    </WindowTitlebar>

    <div v-if="toasts.length" class="fixed right-4 top-[calc(var(--titlebar-height)+12px)] z-50 flex flex-col items-end gap-2">
      <div
        v-for="item in toasts"
        :key="item.id"
        role="status"
        class="ui-alert max-w-md shadow-md text-sm"
        :class="item.kind === 'error'
          ? 'ui-alert-error'
          : 'border-[var(--ui-status-success-border)] bg-[var(--ui-status-success-bg)] text-[var(--ui-status-success-text)]'">
        <span>{{ item.text }}</span>
        <AppButton variant="ghost" size="xs" icon aria-label="关闭提示" @click="dismissToast(item.id)">
          <LiveIcon name="close" />
        </AppButton>
      </div>
    </div>

    <div role="main" class="mx-auto flex h-full max-w-[110rem] flex-col gap-3 px-4 py-3.5">
      <header class="flex shrink-0 flex-wrap items-center justify-between gap-2.5">
        <div class="flex min-w-0 flex-wrap items-center gap-2.5">
          <div class="grid size-9 shrink-0 place-items-center rounded-xl bg-[var(--mint-tint)] text-[var(--mint-ink)]">
            <LiveIcon name="search" class="size-5" />
          </div>
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-2">
              <h1 class="search-title">跨场次商品搜索与合并</h1>
              <span v-if="monitorName" class="ui-badge max-w-64 truncate" :title="monitorName">
                {{ monitorName }}
              </span>
            </div>
            <p class="text-xs text-base-content/60">
              搜索当前直播间历史所有场次的商品讲解，勾选多段按时间正序自动拼接
            </p>
          </div>
        </div>
        <div class="ml-auto flex items-center gap-2">
          <AppButton variant="secondary" size="sm" :disabled="searchLoading || mergesLoading"
            @click="refreshAll">
            <LiveIcon name="refresh" :class="{ 'animate-spin': searchLoading || mergesLoading }" />
            刷新
          </AppButton>
        </div>
      </header>

      <p v-if="!monitorId" role="alert" class="ui-alert ui-alert-error">
        请在直播监控页选择直播间后打开跨场次商品搜索窗口。
      </p>

      <div v-else class="grid min-h-0 flex-1 grid-cols-1 gap-3.5 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        <!-- 左侧：跨场次商品讲解搜索与勾选 -->
        <section class="ui-panel min-h-0 overflow-hidden" aria-label="全量场次商品搜索">
          <div class="flex shrink-0 flex-col gap-2.5 border-b border-base-300 p-3.5">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-2">
                <LiveIcon name="bag" class="size-4 text-primary" />
                <h2 class="text-sm font-semibold">全量场次讲解搜索</h2>
                <span class="ui-badge tabular-nums">{{ totalPeriods }} 条</span>
              </div>
              <AppBadge v-if="selectedCount" tone="accent" class="tabular-nums">
                已勾选 {{ selectedCount }} 段
              </AppBadge>
            </div>

            <form class="flex items-center gap-2" autocomplete="off" @submit.prevent="loadPeriods(0)">
              <label for="cross-search-keyword" class="sr-only">搜索商品名或商品 ID</label>
              <div class="relative min-w-0 flex-1">
                <LiveIcon name="search" class="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-base-content/55" />
                <input
                  id="cross-search-keyword"
                  v-model="keyword"
                  type="search"
                  class="ui-input ui-input-sm pl-8"
                  maxlength="200"
                  placeholder="输入商品名称关键词或商品 ID，留空查看全部" />
              </div>
              <AppButton type="submit" variant="primary" size="sm" class="shrink-0 px-4" :disabled="searchLoading">
                搜索
              </AppButton>
            </form>

            <div class="search-filters flex flex-wrap items-center gap-2 text-xs">
              <label
                class="inline-flex items-center gap-1.5 text-base-content/80"
                :class="mergeablePeriods.length ? 'cursor-pointer' : 'cursor-not-allowed opacity-50'">
                <input
                  type="checkbox"
                  class="ui-checkbox ui-checkbox-xs"
                  :checked="allVisibleSelected"
                  :indeterminate="someVisibleSelected"
                  :disabled="!mergeablePeriods.length || searchLoading"
                  aria-label="全选当前列表可合并讲解"
                  @change="toggleSelectAllVisible(($event.target as HTMLInputElement).checked)" />
                <span>全选</span>
              </label>

              <select
                v-model="daysFilter"
                class="ui-select ui-select-xs"
                aria-label="时间范围"
                @change="loadPeriods(0)">
                <option :value="null">全部时间</option>
                <option :value="7">近 7 天</option>
                <option :value="30">近 30 天</option>
                <option :value="90">近 90 天</option>
              </select>

              <select
                v-model.number="minDurationFilter"
                class="ui-select ui-select-xs"
                aria-label="最小时长"
                @change="loadPeriods(0)">
                <option :value="0">不限时长</option>
                <option :value="15">至少 15 秒</option>
                <option :value="30">至少 30 秒</option>
                <option :value="60">至少 1 分钟</option>
                <option :value="180">至少 3 分钟</option>
              </select>

              <select
                v-model="sortBy"
                class="ui-select ui-select-xs"
                aria-label="排序方式"
                @change="loadPeriods(0)">
                <option value="time_desc">最新优先</option>
                <option value="duration_desc">时长最长优先</option>
                <option value="time_asc">最早优先</option>
              </select>

              <label class="ml-auto inline-flex cursor-pointer items-center gap-1.5 text-base-content/80">
                <input
                  v-model="onlyAvailable"
                  type="checkbox"
                  class="ui-checkbox ui-checkbox-xs"
                  @change="loadPeriods(0)" />
                <span>仅看可合并</span>
              </label>
            </div>
          </div>

          <!-- 搜索结果滚动列表 -->
          <div
            ref="searchListRef"
            class="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto overscroll-contain p-3 [scrollbar-gutter:stable]"
            role="region"
            aria-label="搜索结果列表"
            :aria-busy="searchLoading">
            <div v-if="searchLoading" class="py-12 text-center text-sm text-base-content/65">
              <span class="ui-spinner ui-spinner-sm" aria-hidden="true"></span>
              <p class="mt-2">正在搜索历史场次讲解…</p>
            </div>
            <div v-else-if="searchError" role="alert" class="ui-alert ui-alert-error text-sm">
              <span>{{ searchError }}</span>
              <AppButton variant="secondary" size="xs" @click="loadPeriods(offset)">重试</AppButton>
            </div>
            <template v-else-if="periods.length">
              <article
                v-for="item in periods"
                :key="item.id"
                class="flex items-start gap-2.5 rounded-xl border p-2.5 transition-colors"
                :class="selectedMap[item.id]
                  ? 'border-primary/50 bg-primary/5'
                  : 'border-base-300 bg-[var(--card-bg)] hover:bg-base-200/40'">
                <input
                  type="checkbox"
                  class="ui-checkbox ui-checkbox-sm mt-1 shrink-0"
                  :checked="Boolean(selectedMap[item.id])"
                  :disabled="!item.can_merge"
                  :title="item.can_merge ? '勾选加入合并' : periodStateInfo(item).tip"
                  :aria-label="`勾选 ${item.product_name || item.promotion_id}`"
                  @change="toggleSelect(item, ($event.target as HTMLInputElement).checked)" />

                <span
                  class="mt-1.5 h-8 w-1 shrink-0 rounded-full"
                  :style="{ backgroundColor: productPeriodColor(item.promotion_id || item.id) }"
                  aria-hidden="true" />

                <div class="min-w-0 flex-1">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <strong class="truncate text-sm font-semibold" :title="item.product_name || item.promotion_id">
                      {{ item.product_name || `商品 ${item.promotion_id}` }}
                    </strong>
                    <span
                      v-if="item.clip_used"
                      class="ui-badge ui-badge-success ui-badge-xs shrink-0 gap-1"
                      title="该讲解已切出商品片段">
                      <LiveIcon name="check" class="size-3" />
                      <span>已切分</span>
                    </span>
                    <span
                      class="ui-badge ui-badge-xs shrink-0"
                      :class="periodStateInfo(item).color"
                      :title="periodStateInfo(item).tip">
                      {{ periodStateInfo(item).label }}
                    </span>
                    <span
                      v-if="periodPlatformBadge(item.platform_product)"
                      class="ui-badge ui-badge-xs shrink-0"
                      :class="periodPlatformBadge(item.platform_product)!.color"
                      :title="periodPlatformBadge(item.platform_product)!.title">
                      {{ periodPlatformBadge(item.platform_product)!.label }}
                    </span>
                  </div>

                  <div class="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-base-content/65 tabular-nums">
                    <span>{{ formatDateTimeRange(item.started, item.ended) }}</span>
                    <span>讲解 {{ formatSecondsText(item.duration_seconds) }}</span>
                    <span v-if="item.can_merge && Math.abs(item.available_seconds - item.duration_seconds) >= 2">
                      可切 {{ formatSecondsText(item.available_seconds) }}
                    </span>
                    <span class="text-base-content/50">ID {{ item.promotion_id }}</span>
                  </div>

                  <p v-if="item.mapping_error" class="mt-1 text-xs text-error">
                    {{ item.mapping_error }}
                  </p>
                </div>

                <div class="flex shrink-0 items-center gap-1">
                  <AppButton
                    variant="secondary"
                    size="xs"
                    :disabled="!item.first_ready_source || actionBusyId === `source:${item.id}`"
                    :title="item.first_ready_source
                      ? `用系统默认播放器打开源录制文件（起始于文件内 ${formatOffset(item.first_ready_source.clip_start, 0)}）`
                      : '暂无已封存可用的录制源文件'"
                    @click="openSourceSegment(item)">
                    <LiveIcon name="play" />
                    打开源片段
                  </AppButton>
                </div>
              </article>
            </template>
            <div v-else class="flex flex-1 flex-col items-center justify-center gap-1.5 py-12 text-center text-base-content/60">
              <LiveIcon name="search" class="size-8 opacity-40" />
              <strong class="text-sm text-base-content/80">没有匹配的商品讲解记录</strong>
              <p class="text-xs">可以调整关键词、时间范围或关闭“仅看可合并”重试</p>
            </div>
          </div>

          <!-- 分页条 -->
          <div
            v-if="pageCount > 1"
            class="flex shrink-0 items-center justify-between border-t border-base-300 px-3.5 py-2 text-xs">
            <AppButton variant="secondary" size="xs" :disabled="searchLoading || offset <= 0"
              @click="loadPeriods(Math.max(0, offset - PAGE_SIZE))">
              上一页
            </AppButton>
            <span class="text-base-content/65 tabular-nums">第 {{ pageNumber }} / {{ pageCount }} 页（共 {{ totalPeriods }} 条）</span>
            <AppButton variant="secondary" size="xs" :disabled="searchLoading || offset + PAGE_SIZE >= totalPeriods"
              @click="loadPeriods(offset + PAGE_SIZE)">
              下一页
            </AppButton>
          </div>

          <!-- 缺失来源二次确认区 -->
          <div v-if="pendingConfirmation" class="shrink-0 border-t border-warning/40 bg-warning/10 p-3 text-xs">
            <p class="font-semibold text-warning-content">
              有 {{ pendingConfirmation.missingSources.length }} 处录制来源缺失或已清理（剩余 {{ pendingConfirmation.availableCount }} 段可用），是否跳过缺失仅合并可用来源？
            </p>
            <ul class="mt-1.5 max-h-24 list-disc space-y-0.5 overflow-y-auto pl-4 text-base-content/80">
              <li v-for="(source, idx) in pendingConfirmation.missingSources" :key="`${source.period_id}:${source.segment_id}:${idx}`">
                {{ formatLiveTime(source.period_started) }}（{{ source.product_name || '商品讲解' }}，分段 #{{ source.segment_index }}：{{ source.state === 'deleted' ? '已清理' : source.state === 'missing' ? '文件缺失' : '录制异常' }}）
              </li>
            </ul>
            <div class="mt-2 flex items-center justify-end gap-2">
              <AppButton variant="ghost" size="xs" :disabled="mergeBusy" @click="pendingConfirmation = null">
                取消
              </AppButton>
              <AppButton variant="primary" size="xs" :disabled="mergeBusy" @click="confirmMissingAndMerge">
                只合并可用来源
              </AppButton>
            </div>
          </div>

          <!-- 底部固定合并操作区 -->
          <div class="flex shrink-0 flex-col gap-2 border-t border-base-300 bg-base-200/40 p-3">
            <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div class="flex flex-wrap items-center gap-2 tabular-nums">
                <span class="font-semibold">
                  已选 {{ selectedCount }} 段
                </span>
                <span v-if="selectedCount" class="text-base-content/70">
                  涉及 {{ selectedSessionCount }} 场 · 预计可合并 {{ formatSecondsText(selectedAvailableSeconds) }}
                </span>
                <span v-else class="text-base-content/55">
                  请至少勾选 2 段讲解后按时间正序自动拼接
                </span>
                <AppBadge v-if="hasMultiplePromotions" tone="info" size="xs">
                  包含多个商品 ID，将按所填名称合并
                </AppBadge>
              </div>
              <AppButton v-if="selectedCount" variant="ghost" size="xs" :disabled="mergeBusy" @click="clearSelection">
                清空已选
              </AppButton>
            </div>

            <div class="flex flex-wrap items-center gap-2">
              <label for="cross-merge-name" class="sr-only">成品商品名称</label>
              <input
                id="cross-merge-name"
                autocomplete="off"
                :value="mergeName"
                type="text"
                maxlength="200"
                class="ui-input ui-input-sm min-w-0 flex-1"
                :disabled="!selectedCount || mergeBusy"
                placeholder="合并成品商品名称（可自定义，默认取首个勾选商品名）"
                @input="onMergeNameInput(($event.target as HTMLInputElement).value)" />
              <AppButton
                variant="primary"
                size="sm"
                class="shrink-0 px-4"
                :disabled="selectedCount < 2 || mergeBusy"
                @click="submitMerge()">
                <span v-if="mergeBusy" class="ui-spinner ui-spinner-xs" aria-hidden="true"></span>
                合并所选片段（{{ selectedCount }}）
              </AppButton>
            </div>
          </div>
        </section>

        <!-- 右侧：跨场次合并历史 -->
        <section class="ui-panel min-h-0 overflow-hidden" aria-label="跨场次合并历史">
          <div class="flex shrink-0 items-center justify-between gap-2 border-b border-base-300 p-3.5">
            <div class="flex items-center gap-2">
              <LiveIcon name="layers" class="size-4 text-primary" />
              <h2 class="text-sm font-semibold">跨场次合并历史</h2>
              <span class="ui-badge tabular-nums">{{ merges.length }}</span>
            </div>
            <span class="text-xs text-base-content/55">独立保存，不随删场次清理</span>
          </div>

          <div
            class="flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto overscroll-contain p-3 [scrollbar-gutter:stable]"
            role="region"
            aria-label="合并历史列表"
            :aria-busy="mergesLoading">
            <div v-if="mergesLoading && !merges.length" class="py-12 text-center text-sm text-base-content/65">
              <span class="ui-spinner ui-spinner-sm" aria-hidden="true"></span>
              <p class="mt-2">正在加载合并历史…</p>
            </div>
            <div v-else-if="mergesError" role="alert" class="ui-alert ui-alert-error text-sm">
              <span>{{ mergesError }}</span>
              <AppButton variant="secondary" size="xs" @click="loadMerges(false)">重试</AppButton>
            </div>
            <template v-else-if="merges.length">
              <article
                v-for="clip in merges"
                :key="clip.id"
                class="ui-card gap-2 p-3">
                <div class="flex items-start justify-between gap-2">
                  <div class="min-w-0 flex-1">
                    <div class="flex flex-wrap items-center gap-1.5">
                      <strong class="truncate text-sm font-semibold" :title="clip.product_name || clip.promotion_id">
                        {{ clip.product_name || (clip.promotion_id ? `商品 ${clip.promotion_id}` : '跨场次合并片段') }}
                      </strong>
                      <span
                        v-if="shouldShowMergeProjectBadge(clip)"
                        class="ui-badge ui-badge-xs shrink-0"
                        :class="productClipBadge(clip).color">
                        {{ productClipBadge(clip).label }}
                      </span>
                      <span
                        v-if="finecutClipBadge(clip.finecut_status, false)"
                        class="ui-badge ui-badge-xs shrink-0"
                        :class="finecutClipBadge(clip.finecut_status, false)!.badgeColor"
                        :title="finecutClipBadge(clip.finecut_status, false)!.title">
                        {{ finecutClipBadge(clip.finecut_status, false)!.label }}
                      </span>
                    </div>

                    <div class="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-base-content/65 tabular-nums">
                      <span>{{ formatLiveTime(clip.created) }}</span>
                      <span v-if="clip.duration_us">{{ duration(clip.duration_us) }}</span>
                      <span v-if="clip.size_bytes">{{ formatBytes(clip.size_bytes) }}</span>
                      <span
                        v-if="clip.path"
                        class="relative inline-flex items-center">
                        <AppButton
                          variant="ghost"
                          size="xs"
                          icon
                          aria-label="查看文件位置"
                          title="查看文件位置"
                          :aria-expanded="visiblePathId === clip.id"
                          @click="visiblePathId = visiblePathId === clip.id ? null : clip.id"
                          @keydown.esc="visiblePathId = null">
                          <LiveIcon name="folder" />
                        </AppButton>
                        <span
                          v-if="visiblePathId === clip.id"
                          class="ui-panel-overlay absolute left-1/2 top-[calc(100%+6px)] z-50 w-max max-w-xs -translate-x-1/2 break-all px-2.5 py-1.5 text-left text-[11px]"
                          role="tooltip">
                          <code>{{ clip.path }}</code>
                        </span>
                      </span>
                    </div>
                  </div>
                </div>

                <!-- 生成进度条 -->
                <div v-if="clip.status === 'processing'" class="flex items-center gap-2 text-xs text-base-content/70">
                  <progress
                    class="ui-progress flex-1"
                    :value="Math.round((clip.job?.progress ?? 0) * 100)"
                    max="100" />
                  <span class="tabular-nums">{{ Math.round((clip.job?.progress ?? 0) * 100) }}%</span>
                </div>

                <!-- 来源讲解明细 -->
                <details class="ui-surface-subtle px-2.5 py-1.5 text-xs">
                  <summary class="cursor-pointer select-none font-medium text-base-content/80">
                    合并自 {{ uniqueSessionCount(clip) }} 场 · {{ clip.source_periods.length }} 次讲解
                  </summary>
                  <ul class="mt-1.5 space-y-1 border-t border-base-300/70 pt-1.5 text-base-content/75">
                    <li
                      v-for="(source, idx) in clip.source_periods"
                      :key="`${clip.id}-${source.period_id}-${idx}`"
                      class="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 tabular-nums">
                      <span class="truncate">{{ formatDateTimeRange(source.started, source.ended) }}</span>
                      <span class="text-base-content/55">
                        {{ formatSecondsText(source.duration_seconds) }}
                        <template v-if="source.product_name && source.product_name !== clip.product_name">
                          · {{ source.product_name }}
                        </template>
                      </span>
                    </li>
                  </ul>
                </details>

                <p v-if="clip.error" class="text-xs text-error break-words">
                  {{ clip.error }}
                </p>

                <!-- 操作按钮 -->
                <div class="flex flex-wrap items-center justify-end gap-1.5 pt-0.5">
                  <AppButton
                    v-if="clip.status !== 'failed' && clip.status !== 'processing'"
                    variant="ghost"
                    size="xs"
                    :disabled="actionBusyId === `open:${clip.id}:false`"
                    title="用系统默认播放器打开"
                    @click="openMergeClipFile(clip, false)">
                    <LiveIcon name="play" />
                    打开文件
                  </AppButton>
                  <AppButton
                    v-if="clip.status !== 'processing'"
                    variant="ghost"
                    size="xs"
                    :disabled="actionBusyId === `open:${clip.id}:true`"
                    title="在文件夹中显示"
                    @click="openMergeClipFile(clip, true)">
                    <LiveIcon name="folder" />
                    所在文件夹
                  </AppButton>
                  <AppButton
                    v-if="clip.status === 'completed'"
                    variant="primary"
                    size="xs"
                    :disabled="actionBusyId === `import:${clip.id}`"
                    @click="importMergeClip(clip)">
                    <LiveIcon name="arrow" />
                    导入剪辑
                  </AppButton>
                  <AppButton
                    v-else-if="clip.status === 'importing'"
                    variant="ghost"
                    size="xs"
                    disabled>
                    <LiveIcon name="refresh" class="animate-spin" />
                    导入中…
                  </AppButton>
                  <AppButton
                    v-else-if="clip.status === 'imported' && clip.asset_id && clip.project_status === 'finecut_only'"
                    variant="secondary"
                    size="xs"
                    :disabled="actionBusyId === `import:${clip.id}`"
                    title="加入粗剪视频项目并在主工作台打开"
                    @click="importMergeClip(clip)">
                    <LiveIcon name="arrow" />
                    转去粗剪
                  </AppButton>
                  <AppButton
                    v-else-if="clip.status === 'imported' && clip.asset_id && clip.project_status !== 'project_missing'"
                    variant="secondary"
                    size="xs"
                    @click="openMergeProject(clip.asset_id)">
                    <LiveIcon name="external" />
                    打开项目
                  </AppButton>
                  <ConfirmPopover
                    v-if="!['processing', 'importing'].includes(clip.status)"
                    :title="`删除“${clip.product_name || clip.promotion_id || '跨场次合并片段'}”？`"
                    :message="deleteConfirmMessage(clip)"
                    :confirm-action="() => deleteMergeClip(clip)"
                    v-slot="{ open, expanded, popoverId }">
                    <AppButton
                      variant="ghost-danger"
                      size="xs"
                      :aria-expanded="expanded"
                      :aria-controls="popoverId"
                      aria-haspopup="dialog"
                      @click="open">
                      <LiveIcon name="trash" />
                      删除
                    </AppButton>
                  </ConfirmPopover>
                </div>
              </article>
            </template>
            <div v-else class="flex flex-1 flex-col items-center justify-center gap-1.5 py-12 text-center text-base-content/60">
              <LiveIcon name="layers" class="size-8 opacity-40" />
              <strong class="text-sm text-base-content/80">暂无跨场次合并记录</strong>
              <p class="text-xs">在左侧搜索并勾选至少 2 段讲解后点击合并，结果将展示在这里</p>
            </div>
          </div>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped>
.search-title {
  margin: 0;
  font-size: 20px;
  line-height: 1.4;
  letter-spacing: -0.3px;
}

.search-filters .ui-select {
  width: auto;
  min-width: 9.5em;
}
</style>
