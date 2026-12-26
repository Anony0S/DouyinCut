<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import type { LiveSession, LiveSessionSummary } from '../../services/liveMonitoring'

type SessionTiming = Pick<LiveSessionSummary, 'status' | 'started' | 'ended' | 'end_time_source'>
import ConfirmPopover from '../ConfirmPopover.vue'
import SelectionSlider from '../SelectionSlider.vue'
import LiveIcon from './LiveIcon.vue'
import { formatBytes, formatLiveTime } from './presentation'
import RecordingDatePicker from './RecordingDatePicker.vue'
import AppButton from '../ui/AppButton.vue'
import { matchesMainWindowSize } from '../../window-preferences'

const props = defineProps<{
  sessions: LiveSessionSummary[]
  selectedId: string
  selectedSession: LiveSession | undefined
  start: number
  end: number
  now: number
  date: string
  maxDate: string
  loading: boolean
  busy: boolean
  label: string
  emptyMessage: string
  onDeleteSession: (id: string) => Promise<void>
  loadRecordingDates?: (window: { start: number; end: number }) => Promise<string[]>
  recordingDatesVersion?: number
}>()
const emit = defineEmits<{ select: [id: string]; 'date-change': [date: string] }>()
function readCompactViewport() {
  if (typeof window === 'undefined') return false
  if (typeof document !== 'undefined' && document.hidden) return false
  const width = typeof window.innerWidth === 'number' ? window.innerWidth : 0
  const height = typeof window.innerHeight === 'number' ? window.innerHeight : 0
  if (!width || !height) return false
  return width <= 1480 || height <= 920
}
const compactViewport = ref(readCompactViewport())
const userTrackExpanded = ref<boolean | null>(null)
let compactTimer: ReturnType<typeof setTimeout> | undefined
let compactSuspended = false
let compactRevision = 0
function cancelCompactCheck() {
  compactRevision++
  if (compactTimer !== undefined) clearTimeout(compactTimer)
  compactTimer = undefined
}
function suspendCompactViewport() {
  cancelCompactCheck()
  compactSuspended = true
}
function resumeCompactViewport() {
  compactSuspended = false
  scheduleCompactViewport()
}
function scheduleCompactViewport() {
  cancelCompactCheck()
  if (compactSuspended) return
  if (typeof document !== 'undefined' && document.hidden) return
  const width = typeof window !== 'undefined' && typeof window.innerWidth === 'number' ? window.innerWidth : 0
  const height = typeof window !== 'undefined' && typeof window.innerHeight === 'number' ? window.innerHeight : 0
  if (!width || !height) return
  const revision = compactRevision
  compactTimer = setTimeout(async () => {
    compactTimer = undefined
    if (compactSuspended || (typeof document !== 'undefined' && document.hidden)) return
    const matchesWindow = await matchesMainWindowSize()
    if (revision !== compactRevision || !matchesWindow) return
    const next = readCompactViewport()
    if (next !== compactViewport.value) {
      compactViewport.value = next
      userTrackExpanded.value = null
    }
  }, 100)
}
const trackCollapsed = computed(() => {
  if (!props.selectedSession) return false
  if (userTrackExpanded.value !== null) return !userTrackExpanded.value
  return compactViewport.value && props.sessions.length <= 1
})
function toggleTrack() {
  userTrackExpanded.value = trackCollapsed.value
}
onMounted(() => {
  if (typeof window !== 'undefined') {
    window.addEventListener('resize', scheduleCompactViewport)
    window.addEventListener('blur', suspendCompactViewport)
    window.addEventListener('focus', resumeCompactViewport)
    window.addEventListener('douyincut-window-hiding', suspendCompactViewport)
    window.addEventListener('douyincut-window-restored', resumeCompactViewport)
  }
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', scheduleCompactViewport)
  }
})
onUnmounted(() => {
  cancelCompactCheck()
  if (typeof window !== 'undefined') {
    window.removeEventListener('resize', scheduleCompactViewport)
    window.removeEventListener('blur', suspendCompactViewport)
    window.removeEventListener('focus', resumeCompactViewport)
    window.removeEventListener('douyincut-window-hiding', suspendCompactViewport)
    window.removeEventListener('douyincut-window-restored', resumeCompactViewport)
  }
  if (typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', scheduleCompactViewport)
  }
})
const chronological = computed(() => [...props.sessions].sort((a, b) => a.started - b.started || a.id.localeCompare(b.id)))
function previousDay() {
  if (props.loading) return
  const day = new Date(`${props.date || props.maxDate}T12:00:00`)
  day.setDate(day.getDate() - 1)
  emit('date-change', `${String(day.getFullYear()).padStart(4, '0')}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`)
}
function nextDay() {
  if (props.loading || !props.date) return
  const day = new Date(`${props.date}T12:00:00`)
  day.setDate(day.getDate() + 1)
  const nextDate = `${String(day.getFullYear()).padStart(4, '0')}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`
  if (nextDate <= props.maxDate) emit('date-change', nextDate)
}
const ticks = computed(() => Array.from({ length: 5 }, (_, index) => {
  const instant = new Date(props.start * 1000)
  instant.setHours(index * 6, 0, 0, 0)
  const timestamp = index === 4 ? props.end : instant.getTime() / 1000
  return {
    position: (timestamp - props.start) / (props.end - props.start) * 100,
    label: `${String(index * 6).padStart(2, '0')}:00`,
  }
}))
function position(item: SessionTiming) {
  const start = Math.max(props.start, item.started)
  const end = Math.min(props.end, item.status === 'recording' ? props.now : item.ended ?? item.started)
  return { left: `${(start - props.start) / (props.end - props.start) * 100}%`, width: `${Math.max(0, end - start) / (props.end - props.start) * 100}%` }
}
function duration(item: SessionTiming) {
  const seconds = Math.max(0, Math.floor((item.status === 'recording' ? props.now : item.ended ?? item.started) - item.started))
  const hours = Math.floor(seconds / 3600), minutes = Math.floor(seconds / 60) % 60
  return [hours ? `${hours} 小时` : '', minutes ? `${minutes} 分钟` : '', seconds % 60 ? `${seconds % 60} 秒` : ''].filter(Boolean).join(' ') || '不足 1 秒'
}
function state(item: SessionTiming) {
  if (item.status === 'recording') return '录制中'
  if (item.status !== 'failed') return '已结束'
  return item.end_time_source === 'recovery_check' ? '异常结束，结束时间可能晚于实际停录时间' : '异常结束'
}
function summary(item: SessionTiming) {
  return `${formatLiveTime(item.started)} — ${item.status === 'recording' ? '至今' : formatLiveTime(item.ended)} · ${duration(item)} · ${state(item)}`
}
function deleteCounts(item: LiveSession) {
  const segments = item.segments.filter(segment => segment.status !== 'imported')
  const clips = item.product_clips.filter(clip => clip.status !== 'imported')
  return {
    items: segments.length + clips.length,
    bytes: [...segments, ...clips].reduce((total, file) => total + file.size_bytes, 0),
  }
}
function deleteMessage(item: LiveSession) {
  const counts = deleteCounts(item)
  const labels = [segmentsLabel(item), clipsLabel(item)].filter((_, index) => {
    const source = index === 0 ? item.segments : item.product_clips
    return source.some(file => file.status !== 'imported')
  })
  const files = counts.items
    ? `将删除 ${labels.join('、')}（共 ${counts.items} 项，约 ${formatBytes(counts.bytes)}）`
    : '将删除本场的讲解记录；没有待清理的未导入视频文件'
  return `${files}。已导入的视频项目及其素材会保留。此操作无法撤销。`
}
function deleteSession(item: LiveSession | undefined) {
  return item ? props.onDeleteSession(item.id) : Promise.resolve()
}
function segmentsLabel(item: LiveSession) {
  return `${item.segments.filter(segment => segment.status !== 'imported').length} 个未导入录制视频文件`
}
function clipsLabel(item: LiveSession) {
  return `${item.product_clips.filter(clip => clip.status !== 'imported').length} 个未导入商品片段`
}
</script>

<template>
  <section class="ui-panel live-recording-timeline" :class="{ 'is-track-collapsed': trackCollapsed }" aria-label="录制时间线">
    <div class="live-recording-timeline-heading">
      <div class="live-recording-timeline-top">
        <div class="live-recording-timeline-title">
          <slot name="room" />
          <h3>录制场次</h3>
          <span class="text-base-content/60">{{ label }} · {{ sessions.length }} 场</span>
        </div>
        <div class="live-recording-timeline-controls">
          <AppButton variant="ghost" size="xs" :disabled="loading"
            aria-label="前一天" @click="previousDay">前一天</AppButton>
          <RecordingDatePicker :value="date" :max="maxDate" :disabled="loading"
            :load-dates="loadRecordingDates" :cache-version="recordingDatesVersion"
            @change="emit('date-change', $event)" />
          <AppButton variant="ghost" size="xs" :disabled="loading || !date || date >= maxDate"
            aria-label="后一天" @click="nextDay">后一天</AppButton>
          <AppButton variant="ghost" size="xs" :disabled="loading || !date"
            aria-label="回到今天" @click="$emit('date-change', '')">回到今天</AppButton>
          <span v-if="loading" role="status" class="live-sr-only">正在读取…</span>
        </div>
      </div>
      <div v-if="selectedSession" class="live-recording-timeline-summary" aria-live="polite">
        <div class="live-recording-timeline-summary-info">
          <span>当前选择：</span>
          <span>{{ formatLiveTime(selectedSession.started) }} — {{ selectedSession.status === 'recording' ? '至今' : formatLiveTime(selectedSession.ended) }}</span>
          <span class="live-recording-timeline-duration">{{ duration(selectedSession) }}</span>
          <span class="text-base-content/60">· {{ state(selectedSession) }}</span>
        </div>
        <div class="live-recording-timeline-summary-actions">
          <AppButton
            variant="ghost"
            size="xs"
            class="live-timeline-track-toggle shrink-0"
            :aria-expanded="!trackCollapsed"
            :title="trackCollapsed ? '展开 24 小时录制场次时间轴' : '收起 24 小时录制场次时间轴'"
            @click="toggleTrack">
            <LiveIcon :name="trackCollapsed ? 'chevron-down' : 'chevron-up'" />
            {{ trackCollapsed ? '展开场次轴' : '收起场次轴' }}
          </AppButton>
          <ConfirmPopover
            :key="selectedSession.id"
            :title="`删除录制场次「${formatLiveTime(selectedSession.started)}」？`"
            :message="deleteMessage(selectedSession)"
            confirm-label="确定删除场次"
            :confirm-action="() => deleteSession(selectedSession)"
            :disabled="busy || loading || selectedSession.status === 'recording'"
            v-slot="{ open, expanded, popoverId }">
            <AppButton variant="ghost-danger" size="xs" class="shrink-0"
              :disabled="busy || loading || selectedSession.status === 'recording'"
              :title="selectedSession.status === 'recording' ? '录制中的场次不能删除' : '删除当前录制场次'"
              :aria-label="`删除录制场次：${summary(selectedSession)}`"
              :aria-expanded="expanded" :aria-controls="popoverId" aria-haspopup="dialog"
              @click="open">
              <LiveIcon name="trash" />
              删除场次
            </AppButton>
          </ConfirmPopover>
        </div>
      </div>
    </div>
    <div class="live-recording-timeline-scroll">
      <div class="live-recording-timeline-chart">
        <div class="live-recording-timeline-ticks" aria-hidden="true">
          <span v-for="tick in ticks" :key="tick.position" :style="{ left: `${tick.position}%` }">{{ tick.label }}</span>
        </div>
        <div class="live-recording-timeline-track" role="group" aria-label="选择录制场次">
          <SelectionSlider :key="start" :selection="selectedId" :layout="sessions" />
          <button v-for="item in chronological" :key="item.id" type="button"
            class="live-recording-timeline-period"
            :class="{ 'is-selected': item.id === selectedId, 'is-recording': item.status === 'recording' }"
            :style="position(item)" :aria-label="`选择录制场次：${summary(item)}`"
            :aria-pressed="item.id === selectedId"
            @click="$emit('select', item.id)">
            <span v-if="item.started < start" class="live-recording-timeline-continuation" aria-label="开始于窗口之前">‹</span>
            <span class="live-sr-only">{{ state(item) }}</span>
            <span v-if="(item.status === 'recording' ? now : item.ended ?? item.started) > end" class="live-recording-timeline-continuation" aria-label="结束于窗口之后">›</span>
          </button>
        </div>
      </div>
    </div>
    <slot />
    <p v-if="!selectedSession" class="live-recording-timeline-empty text-base-content/60">{{ emptyMessage }}</p>
  </section>
</template>
