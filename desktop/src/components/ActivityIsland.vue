<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '../api'
import { activityPreferences as prefs } from '../appearance'
import { elapsed, useActivity, type ActivityJob, type Recording } from '../composables/useActivity'
import { useActivityIndicators } from '../composables/useActivityIndicators'
import type { FloatingWorkbenchAction, HitRegion } from '../floating-island'
import { kindLabels, stateLabels, updatedTime } from '../presentation'
import { jobsApi } from '../services/jobs'
import { useJobsStore } from '../stores/jobs'
import { useSessionStore } from '../stores/session'
import { useWorkspace } from '../workspace'
import LiveIcon from './live/LiveIcon.vue'

const props = withDefaults(defineProps<{
  floating?: boolean
  active?: boolean
  visible?: boolean
  externalRevision?: number
}>(), {
  floating: false,
  active: undefined,
  visible: undefined,
  externalRevision: 0,
})

const emit = defineEmits<{
  stateChange: [payload: {
    hasActivity: boolean
    keepOpen: boolean
    expanded: boolean
    pinned: boolean
    split: boolean
    mode: string
    dragging: boolean
  }]
  dragStart: [centerX: number, width: number]
  dragMove: []
  dragEnd: []
  openWorkbench: [action: FloatingWorkbenchAction]
  contextMenu: [payload: { x: number; y: number }]
}>()

const floatingTakenOver = ref(false)
const returning = ref(false)
const pageVisible = ref(typeof document === 'undefined' ? true : !document.hidden)
const effectiveActive = computed(() =>
  props.active !== undefined ? props.active : (pageVisible.value && !floatingTakenOver.value))
const effectiveVisible = computed(() =>
  props.visible !== undefined ? props.visible : effectiveActive.value)
const externalRevisionRef = computed(() => props.externalRevision)

const { snapshot, tracking, now, recordings, notice, unavailable, dismiss, retry } = useActivity(
  props.floating
    ? { active: effectiveActive, visible: effectiveVisible, externalRevision: externalRevisionRef }
    : { active: effectiveActive, visible: effectiveVisible },
)
const { metrics, alerts, version, updatePhase, updateText } = useActivityIndicators(
  { active: effectiveActive },
)
const workspace = props.floating ? null : useWorkspace()
const route = props.floating ? null : useRoute()
const session = useSessionStore()
const jobs = props.floating ? null : useJobsStore()
const root = ref<HTMLElement>()
const shell = ref<HTMLElement>()
const recordingPill = ref<HTMLButtonElement>()
const trigger = ref<HTMLButtonElement>()
const expanded = ref(false)
const pinned = ref(false)
const acting = ref(false)
const dragging = ref(false)
let hoverTimer: number | undefined
let dragTimer: number | undefined
let dragFrame = 0
let dragPointerId: number | null = null
let dragStartX = 0
let dragStartY = 0
let dragElement: HTMLElement | null = null
let suppressClick = false
const blocked = computed(() => acting.value || session.busy || session.navigating)
const primary = computed(() => snapshot.value?.jobs[0])
const failure = computed(() => notice.value.find(job => job.state === 'failed'))
const mode = computed(() => {
  if (unavailable.value) return 'offline'
  if (notice.value.length) return failure.value ? 'failed' : 'succeeded'
  if (primary.value) return 'working'
  if (recordings.value.length) return 'recording'
  if (alerts.value.label) return 'warning'
  if (snapshot.value?.paused.length) return 'paused'
  return updateText.value ? 'update' : 'idle'
})
const hasActivity = computed(() =>
  notice.value.length > 0
  || Boolean(primary.value)
  || recordings.value.length > 0
  || Boolean(alerts.value.label)
  || updatePhase.value === 'downloading',
)
const split = computed(() => !expanded.value && !unavailable.value && recordings.value.length > 0
  && mode.value !== 'recording')
const recordingTime = computed(() => recordings.value.length ? elapsed(now.value - recordings.value[0].started) : '')
const taskGroups = computed(() => {
  if (!snapshot.value) return []
  const { active, jobs, paused } = snapshot.value
  return [
    { name: '进行中', total: active, items: jobs },
    { name: '已暂停', total: undefined, items: paused },
  ].filter(group => group.items.length)
})
const taskName = (job: ActivityJob) => kindLabels[job.kind] || '后台任务'
const percent = (job: ActivityJob) => Math.round(Math.min(1, Math.max(0, job.progress)) * 100)
const headline = computed(() => {
  if (unavailable.value) return '活动状态暂不可用'
  const count = notice.value.length
  if (count > 1) {
    const failed = notice.value.filter(job => job.state === 'failed').length
    return failed ? `${count} 项任务中 ${failed} 项失败` : `${count} 项任务已完成`
  }
  if (count) return taskName(notice.value[0]) + (failure.value ? '失败' : '已完成')
  if (primary.value) return taskName(primary.value)
  if (recordings.value.length) return `${recordings.value.length} 个直播间录制中`
  if (mode.value === 'warning') return alerts.value.label
  if (mode.value === 'paused') return '有任务已暂停'
  if (mode.value === 'update') return updateText.value
  return 'DouyinCut'
})
const status = computed(() => {
  if (mode.value === 'recording') return recordingTime.value
  if (mode.value === 'update') return 'v' + version.value
  if (mode.value !== 'working' || !primary.value) return ''
  const job = primary.value
  return job.state === 'running' ? percent(job) + '%' : stateLabels[job.state]
})

function close() {
  window.clearTimeout(hoverTimer)
  pinned.value = expanded.value = false
}
function enter() {
  if (dragging.value) return
  window.clearTimeout(hoverTimer)
  if (!expanded.value) hoverTimer = window.setTimeout(() => { expanded.value = true }, 300)
}
function leave() {
  if (dragging.value) return
  window.clearTimeout(hoverTimer)
  if (!pinned.value) hoverTimer = window.setTimeout(close, 180)
}
function toggle() {
  if (suppressClick) return
  if (pinned.value) return close()
  window.clearTimeout(hoverTimer)
  expanded.value = pinned.value = true
}
function openBoth() {
  if (suppressClick) return
  toggle()
  trigger.value?.focus({ preventScroll: true })
}
function onDoubleClick() {
  if (!props.floating || suppressClick) return
  close()
  emit('openWorkbench', { kind: 'restore' })
}
function onContextMenu(event: MouseEvent) {
  if (!props.floating) return
  event.preventDefault()
  window.clearTimeout(hoverTimer)
  emit('contextMenu', { x: event.clientX, y: event.clientY })
}
function onDragPointerDown(event: PointerEvent) {
  if (!props.floating || event.button !== 0) return
  dragPointerId = event.pointerId
  dragStartX = event.clientX
  dragStartY = event.clientY
  dragElement = event.currentTarget as HTMLElement | null
}
function onDragPointerMove(event: PointerEvent) {
  if (!props.floating || dragPointerId !== event.pointerId) return
  if (!dragging.value) {
    if (Math.hypot(event.clientX - dragStartX, event.clientY - dragStartY) < 5) return
    dragging.value = true
    window.clearTimeout(hoverTimer)
    try { dragElement?.setPointerCapture(event.pointerId) } catch { /* ignore */ }
    const rect = root.value!.getBoundingClientRect()
    emit('dragStart', rect.left + rect.width / 2, rect.width)
  }
  if (!dragFrame) {
    dragFrame = window.requestAnimationFrame(() => {
      dragFrame = 0
      if (dragging.value) emit('dragMove')
    })
  }
}
function finishDrag(event?: PointerEvent) {
  if (event && dragPointerId !== event.pointerId) return
  const wasDragging = dragging.value
  if (dragPointerId !== null && dragElement) {
    try {
      if (dragElement.hasPointerCapture(dragPointerId)) dragElement.releasePointerCapture(dragPointerId)
    } catch { /* ignore */ }
  }
  dragPointerId = null
  dragElement = null
  if (dragFrame) {
    window.cancelAnimationFrame(dragFrame)
    dragFrame = 0
  }
  if (!wasDragging) return
  dragging.value = false
  suppressClick = true
  window.clearTimeout(dragTimer)
  dragTimer = window.setTimeout(() => { suppressClick = false }, 80)
  emit('dragEnd')
}
function outside(event: Event) {
  if (!root.value?.contains(event.target as Node)) close()
}
function onKey(event: KeyboardEvent) {
  if (event.key !== 'Escape' || !expanded.value) return
  event.stopPropagation()
  if (root.value?.contains(document.activeElement)) trigger.value?.focus()
  close()
}
function onVisibility() {
  pageVisible.value = !document.hidden
  if (!props.floating && document.hidden) close()
}
function onFloatingActive(event: Event) {
  const detail = (event as CustomEvent<{ active?: boolean; returning?: boolean }>).detail
  returning.value = Boolean(detail?.returning)
  floatingTakenOver.value = Boolean(detail?.active)
  if (floatingTakenOver.value) close()
}
function measureHitRegions(): HitRegion[] {
  const regions: HitRegion[] = []
  const push = (el?: Element | null) => {
    if (!el) return
    const rect = el.getBoundingClientRect()
    if (rect.width > 1 && rect.height > 1) {
      regions.push({ x: rect.left, y: rect.top, width: rect.width, height: rect.height })
    }
  }
  push(shell.value)
  if (split.value) push(recordingPill.value)
  return regions
}
onMounted(() => {
  document.addEventListener('pointerdown', outside, true)
  document.addEventListener('focusin', outside)
  document.addEventListener('keydown', onKey, true)
  document.addEventListener('visibilitychange', onVisibility)
  if (!props.floating) {
    window.addEventListener('blur', close)
    window.addEventListener('douyincut-floating-active', onFloatingActive)
  }
})
onUnmounted(() => {
  window.clearTimeout(hoverTimer)
  window.clearTimeout(dragTimer)
  if (dragFrame) window.cancelAnimationFrame(dragFrame)
  document.removeEventListener('pointerdown', outside, true)
  document.removeEventListener('focusin', outside)
  document.removeEventListener('keydown', onKey, true)
  document.removeEventListener('visibilitychange', onVisibility)
  if (!props.floating) {
    window.removeEventListener('blur', close)
    window.removeEventListener('douyincut-floating-active', onFloatingActive)
  }
})
if (route) watch(() => route.fullPath, close)
if (props.floating) watch(() => props.visible, shown => { if (!shown) finishDrag() })
watch(
  [hasActivity, expanded, pinned, split, mode, dragging],
  () => {
    if (!props.floating) return
    emit('stateChange', {
      hasActivity: hasActivity.value,
      keepOpen: expanded.value || pinned.value || dragging.value,
      expanded: expanded.value,
      pinned: pinned.value,
      split: split.value,
      mode: mode.value,
      dragging: dragging.value,
    })
  },
  { immediate: true },
)

async function control(job: ActivityJob) {
  if (blocked.value) return
  if (props.floating) {
    acting.value = true
    try {
      await jobsApi.control(job.id, job.state === 'paused' ? 'resume' : 'pause')
      await retry()
    } catch {
      await retry()
    } finally {
      acting.value = false
    }
    return
  }
  await workspace!.controlJob(job, job.state === 'paused' ? 'resume' : 'pause')
  await retry()
}

async function showSettings(section: 'storage' | 'about' | 'update') {
  close()
  if (props.floating) {
    emit('openWorkbench', { kind: 'settings', section })
    return
  }
  session.openSettings(section)
}

async function showRecording(room?: Recording) {
  close()
  if (props.floating) {
    emit('openWorkbench', {
      kind: 'live-monitoring',
      roomId: room?.id,
      sessionId: room?.session_id,
    })
    return
  }
  if (route!.name !== 'live-monitoring') await workspace!.go('live-monitoring')
  if (room && route!.name === 'live-monitoring') {
    session.recordingTarget = { id: room.id, sessionId: room.session_id }
  }
}
async function showTask(job?: ActivityJob) {
  close()
  dismiss()
  if (job?.kind === 'finecut') {
    if (props.floating) {
      emit('openWorkbench', { kind: 'finecut', sessionId: job.session_id || undefined })
      return
    }
    return workspace!.openFinecut(job.session_id || undefined)
  }
  if (props.floating) {
    emit('openWorkbench', {
      kind: 'projects',
      assetId: job?.asset_id ?? undefined,
      title: job?.title || undefined,
      scope: job?.state === 'failed'
        ? 'attention'
        : job?.kind === 'live_product_clips'
          ? 'live_clips'
          : job?.asset_id
            ? 'project'
            : 'all',
    })
    return
  }
  if (job?.asset_id && job.state !== 'failed') return workspace!.openProject(job.asset_id)
  if (route!.name !== 'projects') await workspace!.goProjects()
  if (route!.name !== 'projects') return
  if (job?.asset_id) void jobs!.focusProject(job.asset_id, job.title)
  else void jobs!.setScope(job?.state === 'failed' ? 'attention' : job?.kind === 'live_product_clips' ? 'live_clips' : 'all')
  if (!jobs!.pinned || window.matchMedia('(max-width: 1160px)').matches) jobs!.drawerOpen = true
}
async function openDrafts() {
  close()
  dismiss()
  try { await api('/settings/jianying-drafts/open', 'POST') }
  catch (error) { if (!props.floating) session.report(error) }
}

defineExpose({ close, leave, measureHitRegions })
</script>

<template>
  <div ref="root" class="activity-island"
    :class="[mode, { expanded, split, 'is-floating': floating, 'is-dragging': dragging,
      'is-detached': floating && visible, 'is-returning': returning }]"
    @animationend.self="returning = false"
    @pointerenter="enter" @pointerleave="leave" @contextmenu="onContextMenu">
    <div ref="shell" class="island-shell">
      <button ref="trigger" class="island-trigger" type="button"
        :title="floating ? '悬停查看详情 · 拖动调整位置 · 双击打开主窗口 · 右键更多选项' : undefined"
        :aria-label="`动态任务栏，${headline} ${status}`" :aria-expanded="expanded"
        aria-controls="activity-panel"
        @pointerdown="onDragPointerDown" @pointermove="onDragPointerMove"
        @pointerup="finishDrag" @pointercancel="finishDrag"
        @click="toggle" @dblclick="onDoubleClick">
        <Transition name="island-shift">
          <span :key="expanded ? 'heading' : mode === 'update' ? mode : mode + headline" class="island-face">
            <LiveIcon v-if="expanded" name="layers" />
            <span v-else-if="mode === 'working' && primary" class="activity-ring"
              :style="{ '--progress': percent(primary) + '%' }" aria-hidden="true"></span>
            <span v-else-if="mode === 'recording' || mode === 'idle'" class="activity-wave" aria-hidden="true">
              <i v-for="n in 5" :key="n"></i>
            </span>
            <LiveIcon v-else-if="mode === 'paused'" name="pause" />
            <LiveIcon v-else-if="mode === 'update'" name="download" />
            <LiveIcon v-else :name="mode === 'succeeded' ? 'check' : 'alert'" />
            <strong>{{ expanded ? '动态任务栏' : headline }}</strong>
            <span v-if="expanded" class="island-hint" :class="{ warning: failure || (!notice.length && alerts.label) }">
              {{ notice.length ? headline : alerts.label || (pinned ? '已固定 · 点击收起' : '点击固定') }}
            </span>
            <template v-else>
              <b v-if="status">{{ status }}</b>
              <span v-if="mode === 'working' && snapshot && snapshot.active > 1" class="island-extra">+{{ snapshot.active - 1 }}</span>
              <span v-if="alerts.label && mode !== 'warning'" class="indicator-dot warning" :aria-label="alerts.label"></span>
              <span v-else-if="updateText && mode !== 'update'" class="indicator-dot" :aria-label="updateText"></span>
            </template>
            <LiveIcon :name="expanded ? 'chevron-up' : 'chevron-down'" class="island-chevron" />
          </span>
        </Transition>
      </button>
      <span class="sr-only" role="status">{{ notice.length ? headline : '' }}</span>
      <div id="activity-panel" class="island-fold" :inert="!expanded" :aria-hidden="!expanded">
        <div class="island-clip">
          <Transition name="island-detail">
            <section v-if="expanded" class="island-details" aria-label="任务和直播录制">
              <button v-if="prefs.resources" class="metrics" type="button" :disabled="blocked"
                title="工作目录所在磁盘 · 前往存储与目录" @click="showSettings('storage')">
                <span v-for="item in metrics" :key="item.name" :class="{ warning: item.warning }">
                  {{ item.name }} <b>{{ item.value }}</b>
                </span>
              </button>
              <button v-if="updateText" class="update-link" type="button" :disabled="blocked" @click="showSettings('about')">
                <LiveIcon name="download" />{{ updateText }} · v{{ version }} <span>查看更新</span>
              </button>
              <div class="island-scroll">
                <div v-if="!tracking" class="island-empty">已隐藏任务和录制信息</div>
                <div v-else-if="unavailable" class="island-empty">
                  <LiveIcon name="alert" />暂时无法同步活动
                  <button type="button" @click="retry">重试</button>
                </div>
                <div v-else-if="!snapshot" class="island-empty">正在同步活动…</div>
                <template v-else>
                  <div v-if="!taskGroups.length && !recordings.length && !snapshot.recent.length" class="island-empty">
                    <LiveIcon name="check" />暂无活动
                  </div>
                  <template v-for="group in taskGroups" :key="group.name">
                    <h3>{{ group.name }} <span v-if="group.total">{{ group.total }}</span></h3>
                    <div v-for="job in group.items" :key="job.id" class="result-row">
                      <button type="button" class="activity-row" :disabled="blocked" @click="showTask(job)">
                        <LiveIcon :name="job.kind === 'analyze' ? 'sparkles' : 'video'" />
                        <span class="row-copy">
                          <strong>{{ taskName(job) }}</strong>
                          <small v-if="job.title">{{ job.title }}</small>
                          <span class="mini-progress"><i :style="{ transform: `scaleX(${percent(job) / 100})` }"></i></span>
                        </span>
                        <b :class="{ queued: job.state !== 'running' }">
                          {{ job.state === 'running' ? percent(job) + '%' : stateLabels[job.state] }}
                        </b>
                      </button>
                      <button v-if="['running', 'queued', 'paused'].includes(job.state)" class="quick-control" type="button"
                        :disabled="blocked" :title="(job.state === 'paused' ? '恢复' : '暂停') + (job.title || taskName(job))"
                        @click="control(job)">
                        <LiveIcon :name="job.state === 'paused' ? 'play' : 'pause'" />
                        {{ job.state === 'paused' ? '恢复' : '暂停' }}
                      </button>
                    </div>
                    <button v-if="group.total && group.total > group.items.length" class="more-jobs" type="button"
                      :disabled="blocked" @click="showTask()">查看全部 {{ group.total }} 项任务</button>
                  </template>
                  <template v-if="recordings.length">
                    <h3>直播录制 <span>{{ recordings.length }}</span></h3>
                    <button v-for="room in recordings" :key="room.session_id" type="button"
                      class="activity-row" :disabled="blocked" @click="showRecording(room)">
                      <span class="record-dot"></span>
                      <span class="row-copy">
                        <strong>{{ room.name || '抖音直播间' }}</strong>
                        <small v-if="room.product_name">正在讲解 · {{ room.product_name }}</small>
                      </span>
                      <b>{{ elapsed(now - room.started) }}</b>
                    </button>
                  </template>
                  <template v-if="snapshot.recent.length">
                    <h3>最近结果</h3>
                    <div v-for="job in snapshot.recent.slice(0, 3)" :key="job.id" class="result-row" :class="job.state">
                      <button type="button" class="activity-row" :disabled="blocked" @click="showTask(job)">
                        <LiveIcon :name="job.state === 'failed' ? 'alert' : 'check'" />
                        <span class="row-copy">
                          <strong>{{ taskName(job) }} · {{ stateLabels[job.state] }}</strong>
                          <small>{{ updatedTime(job.updated) }} {{ job.title }}</small>
                        </span>
                      </button>
                      <button v-if="job.kind === 'jianying' && job.state === 'succeeded'" type="button"
                        class="draft-link" @click="openDrafts">打开目录 <LiveIcon name="external" /></button>
                    </div>
                  </template>
                </template>
              </div>
              <div class="island-footer">
                <button type="button" :disabled="blocked" @click="showRecording()"><LiveIcon name="radio" />直播监控</button>
                <button type="button" :disabled="blocked" @click="showTask()"><LiveIcon name="layers" />任务队列</button>
              </div>
            </section>
          </Transition>
        </div>
      </div>
    </div>
    <button ref="recordingPill" class="recording-pill" type="button" :inert="!split" :aria-hidden="!split"
      :aria-label="`${recordings.length} 个直播间录制中，${recordingTime}，展开动态任务栏`"
      aria-controls="activity-panel"
      @pointerdown="onDragPointerDown" @pointermove="onDragPointerMove"
      @pointerup="finishDrag" @pointercancel="finishDrag"
      @click="openBoth" @dblclick="onDoubleClick">
      <template v-if="recordings.length">
        <span class="record-dot"></span>
        <b>{{ recordings.length }} 路</b>
        <span class="recording-time">{{ recordingTime }}</span>
      </template>
    </button>
  </div>
</template>

<style scoped>
.activity-island {
  --glass: #f9fbff;
  --glass-border: rgb(49 77 136 / 17%);
  --glass-edge: #fff;
  --island-danger: #be324e;
  --island-ink: var(--accent-ink);
  --island-width: 152px;
  --secondary-width: 0px;
  --pill-gap: 0px;
  --resize: 290ms cubic-bezier(.2,.78,.25,1.06);
  display: flex;
  align-items: flex-start;
  gap: var(--pill-gap);
  position: absolute;
  top: 4px;
  left: 50%;
  transform: translate3d(-50%, 0, 0);
  width: calc(var(--island-width) + var(--secondary-width) + var(--pill-gap));
  max-width: calc(100vw - 306px);
  color: var(--text);
  font-size: 12px;
  line-height: 1.4;
  contain: layout style;
  transition: width var(--resize), gap var(--resize);
}
.activity-island.split { --secondary-width: 132px; --pill-gap: 6px; }
.island-shell { flex: 1; min-width: 0; }
/* Avoid sampling the titlebar boundary or re-rasterizing blur shadows on every frame as the pills resize. */
.island-shell, .recording-pill {
  border-radius: 16px;
  background: linear-gradient(120deg, color-mix(in srgb, var(--island-ink) 7%, transparent), transparent 65%), var(--glass);
  box-shadow: inset 0 0 0 1px var(--glass-border), inset 0 2px 0 var(--glass-edge), 0 2px 7px #152c5a14;
  overflow: hidden;
  transition: border-radius 210ms ease;
}
.recording-pill {
  --island-ink: var(--island-danger);
  height: 28px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 9px;
  flex: none;
  width: var(--secondary-width);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  transform: scale(.83);
  opacity: 0;
  transition: width var(--resize), transform var(--resize), opacity 125ms ease;
}
.split .recording-pill { transform: none; opacity: 1; }
.recording-pill b { color: var(--island-danger); font-weight: 600; }
.recording-time { color: var(--text-secondary); font-size: 11.5px; }
.indicator-dot {
  flex: none; width: 6px; height: 6px; border-radius: 50%; background: var(--accent-ink);
}
.indicator-dot.warning { background: var(--island-danger); }
:root[data-theme="dark"] .activity-island {
  --glass: #111524;
  --glass-border: #b7caff2e;
  --glass-edge: #c5d6ff09;
  --island-danger: #ff8c9d;
}
.activity-island.working { --island-width: 264px; }
.activity-island.paused { --island-width: 185px; }
.activity-island.update { --island-width: 238px; }
.activity-island.recording { --island-width: 249px; --island-ink: var(--island-danger); }
.activity-island.succeeded { --island-width: 222px; --island-ink: var(--mint-ink); }
.activity-island:is(.offline,.failed,.warning) { --island-width: 222px; --island-ink: var(--island-danger); }
.activity-island.expanded {
  --island-width: 410px;
  --island-ink: var(--accent-ink);
}
.expanded .island-shell {
  border-radius: 19px;
  box-shadow: inset 0 0 0 1px var(--glass-border), inset 0 2px 0 var(--glass-edge),
    0 14px 40px #0816302b, 0 3px 10px #08163015;
}
@media (max-width: 706px) {
  .activity-island:not(.is-floating) { left: calc(50% - 65px); max-width: calc(100vw - 174px); }
}
@media (max-width: 565px) {
  .activity-island:not(.is-floating).split { --secondary-width: 64px; }
  .activity-island:not(.is-floating) .recording-time { display: none; }
}
.activity-island.is-floating {
  top: var(--island-y);
  left: 0;
  transform: translate3d(clamp(10px, var(--island-anchor) - 50%, 100vw - 100% - 10px), 0, 0);
  max-width: calc(100% - 28px);
  transition: width var(--resize), gap var(--resize), opacity 160ms ease;
}
.is-floating:not(.is-detached) { visibility: hidden; }
.floating-stage:not(.is-menu-open) .activity-island.is-floating:not(:hover, .expanded, .is-dragging) {
  opacity: var(--island-opacity);
}
.upward .activity-island.is-floating {
  top: auto;
  bottom: calc(100% - var(--island-y) - 28px);
  align-items: flex-end;
}
.upward .is-floating .island-shell {
  display: flex;
  flex-direction: column-reverse;
}
.upward .is-floating .island-details {
  border-top: 0;
  border-bottom: 1px solid var(--glass-border);
}
.upward .is-floating .island-chevron { transform: rotate(180deg); }
.is-floating .island-details {
  max-height: min(calc(var(--island-room) - 40px), 100dvh - 56px);
  overflow-y: auto;
}
.is-floating .island-scroll {
  max-height: min(56dvh, max(80px, var(--island-room) - 160px));
}
.activity-island.is-floating .island-shell,
.activity-island.is-floating .recording-pill {
  box-shadow: inset 0 0 0 1px rgb(30 58 115 / 22%), inset 0 1.5px 0 #fff,
    0 4px 16px rgb(8 22 48 / 18%), 0 1px 4px rgb(8 22 48 / 12%);
}
.activity-island.is-floating.expanded .island-shell {
  box-shadow: inset 0 0 0 1px rgb(30 58 115 / 22%), inset 0 1.5px 0 #fff,
    0 16px 38px rgb(8 22 48 / 26%), 0 3px 10px rgb(8 22 48 / 16%);
}
:root[data-theme="dark"] .activity-island.is-floating .island-shell,
:root[data-theme="dark"] .activity-island.is-floating .recording-pill {
  box-shadow: inset 0 0 0 1px rgb(183 202 255 / 26%), inset 0 1.5px 0 rgb(255 255 255 / 9%),
    0 6px 20px rgb(0 0 0 / 42%), 0 1px 4px rgb(0 0 0 / 32%);
}
:root[data-theme="dark"] .activity-island.is-floating.expanded .island-shell {
  box-shadow: inset 0 0 0 1px rgb(183 202 255 / 26%), inset 0 1.5px 0 rgb(255 255 255 / 9%),
    0 18px 44px rgb(0 0 0 / 54%), 0 4px 12px rgb(0 0 0 / 36%);
}
.activity-island.is-floating .island-trigger,
.activity-island.is-floating .recording-pill {
  cursor: grab;
  user-select: none;
}
.activity-island.is-floating.is-dragging,
.activity-island.is-floating.is-dragging .island-trigger,
.activity-island.is-floating.is-dragging .recording-pill {
  cursor: grabbing;
}
.activity-island button { cursor: pointer; text-align: left; }
.activity-island button:disabled { opacity: .55; cursor: default; }
.activity-island button:focus-visible { outline: 2px solid var(--accent-ink); outline-offset: -3px; }
.live-icon { width: 15px; height: 15px; flex: none; }
.island-trigger { display: block; position: relative; width: 100%; height: 28px; border-radius: 16px; }
.island-face {
  position: absolute; inset: 0; display: flex; justify-content: center; align-items: center;
  gap: 9px; padding: 0 13px; white-space: nowrap;
}
.island-face > .live-icon:first-child { color: var(--island-ink); }
.island-face strong { text-overflow: ellipsis; overflow: hidden; font-weight: 620; }
.idle .island-face strong { letter-spacing: .02em; }
.island-face .island-chevron { width: 12px; height: 12px; color: var(--text-muted); }
.island-face b, .activity-row b { font-variant-numeric: tabular-nums; white-space: nowrap; font-weight: 600; }
.island-face b { color: var(--island-ink); }
.island-extra { font-size: 10px; color: var(--text-secondary); }
.island-hint { margin-left: auto; color: var(--text-muted); font-size: 11px; overflow: hidden; text-overflow: ellipsis; }
.island-hint.warning { color: var(--island-danger); }
.expanded .island-trigger { height: 40px; }
.expanded .island-face { padding: 0 17px; }
.expanded .island-face strong { font-size: 13px; }
.activity-wave { display: flex; align-items: center; gap: 2px; height: 16px; }
.activity-wave i { width: 2.5px; height: 5px; border-radius: 2px; background: var(--island-ink); }
.activity-wave i:nth-child(2) { height: 11px; animation-delay: -400ms; }
.activity-wave i:nth-child(3) { height: 15px; animation-delay: -220ms; }
.activity-wave i:nth-child(4) { height: 9px; animation-delay: -580ms; }
.activity-ring {
  height: 16px; width: 16px; flex: none; border-radius: 50%;
  background: conic-gradient(var(--island-ink) var(--progress), var(--accent-border) 0);
  mask: radial-gradient(closest-side, transparent 63%, black 70%);
}
.record-dot {
  display: inline-block; flex: none; width: 7px; height: 7px; border-radius: 50%;
  background: var(--island-danger); box-shadow: 0 0 0 4px color-mix(in srgb, var(--island-danger) 13%, transparent);
}
.island-fold { display: grid; grid-template-rows: 0fr; transition: grid-template-rows 245ms ease; }
.expanded .island-fold { grid-template-rows: 1fr; }
.island-clip { min-height: 0; overflow: hidden; }
.island-details { width: 100%; border-top: 1px solid var(--glass-border); }
.island-scroll { max-height: min(56dvh, 430px, 100dvh - 194px); padding: 6px 8px; overflow-y: auto; overscroll-behavior: contain; }
.metrics, .update-link {
  width: 100%; display: flex; align-items: center; gap: 8px; padding: 10px 17px;
  font-size: 11.5px; border-bottom: 1px solid var(--glass-border);
}
.metrics { justify-content: space-between; flex-wrap: wrap; color: var(--text-muted); }
.metrics b { color: var(--text); margin-left: 3px; font-weight: 590; font-variant-numeric: tabular-nums; }
.metrics .warning, .metrics .warning b { color: var(--island-danger); }
.update-link { color: var(--accent-ink); background: var(--accent-soft); font-weight: 550; }
.update-link span { margin-left: auto; }
.quick-control {
  display: inline-flex; align-items: center; gap: 3px; white-space: nowrap;
  border-radius: 8px; font-size: 11px; padding: 6px 9px; margin: 0 5px;
  color: var(--accent-ink); background: var(--accent-soft);
}
.quick-control .live-icon { width: 12px; height: 12px; }
.metrics:hover, .quick-control:hover, .update-link:hover { background: var(--navigation-hover); }
.island-empty { display: flex; align-items: center; gap: 9px; padding: 15px 10px; color: var(--text-secondary); }
.island-empty .live-icon { color: var(--mint-ink); }
.offline .island-empty .live-icon { color: var(--island-danger); }
.island-empty button, .more-jobs { color: var(--accent-ink); margin-left: auto; }
.more-jobs { padding: 8px 10px; }
h3 {
  display: flex; align-items: center; gap: 6px; margin: 0; padding: 8px 10px 3px;
  font-size: 11px; color: var(--text-muted); font-weight: 550;
}
h3 span { font-variant-numeric: tabular-nums; color: var(--accent-ink); }
.result-row, .activity-row { display: flex; width: 100%; align-items: center; border-radius: 10px; }
.activity-row { min-width: 0; gap: 11px; padding: 8px 10px; }
.activity-row:hover, .draft-link:hover, .island-footer button:hover { background: var(--navigation-hover); }
.activity-row .record-dot { margin: 0 4px; }
.activity-row .live-icon, .activity-row b { color: var(--accent-ink); }
.activity-row b.queued { color: var(--text-muted); font-weight: 500; }
.result-row.succeeded .live-icon { color: var(--mint-ink); }
.result-row.failed .live-icon, .result-row.failed strong { color: var(--island-danger); }
.row-copy { display: grid; gap: 2px; flex: 1; min-width: 0; }
.row-copy strong, .row-copy small { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.row-copy strong { font-weight: 560; }
.row-copy small { margin: 0; color: var(--text-muted); font-size: 11px; }
.mini-progress { height: 3px; margin-top: 5px; background: var(--accent-soft); border-radius: 5px; overflow: hidden; }
.mini-progress i { display: block; width: 100%; height: 100%; border-radius: inherit; background: var(--accent-ink); transform-origin: left center; transition: transform 250ms ease; }
.island-footer { border-top: 1px solid var(--glass-border); display: flex; gap: 6px; padding: 6px 8px; }
.island-footer button, .draft-link {
  display: flex; justify-content: center; align-items: center; gap: 6px; color: var(--text-secondary);
  white-space: nowrap; padding: 8px; border-radius: 10px;
}
.island-footer button { flex: 1; }
.draft-link { color: var(--accent-ink); }
.draft-link .live-icon { width: 12px; height: 12px; }
.island-shift-enter-active, .island-shift-leave-active { will-change: transform, opacity; transition: transform 155ms ease, opacity 125ms ease; }
.island-shift-enter-from { transform: translate3d(0, 7px, 0); opacity: 0; }
.island-shift-leave-to { transform: translate3d(0, -7px, 0); opacity: 0; }
.island-detail-enter-active { transition: opacity 150ms ease 65ms; }
.island-detail-leave-active { transition: opacity 160ms ease; }
.island-detail-enter-from, .island-detail-leave-to { opacity: 0; }
@media (prefers-reduced-motion: no-preference) {
  .activity-island.is-detached {
    --entry-y: -7px;
    animation: island-arrive 235ms cubic-bezier(.2,.78,.25,1);
  }
  .upward .activity-island.is-detached { --entry-y: 7px; }
  .activity-island.is-returning {
    --entry-y: 5px;
    animation: island-arrive 210ms cubic-bezier(.2,.78,.25,1);
  }
  .island-trigger { transition: height 180ms ease; }
  .recording .activity-wave i { animation-name: wave; animation-duration: 740ms; animation-iteration-count: infinite; animation-direction: alternate; }
  .record-dot { animation: pulse 1.65s ease-in-out infinite; }
  .succeeded .island-face > .live-icon:first-child { animation: done 360ms ease; }
}
@keyframes island-arrive {
  from { opacity: 0; translate: 0 var(--entry-y); scale: .94; }
  to { translate: 0 0; scale: 1; }
}
@keyframes wave { to { transform: scaleY(.45); } }
@keyframes pulse { 50% { opacity: .6; } }
@keyframes done { 0% { transform: scale(.6); } 65% { transform: scale(1.15); } }
@media (prefers-reduced-motion: reduce) {
  .activity-island, .activity-island * { transition: none !important; }
}
</style>
