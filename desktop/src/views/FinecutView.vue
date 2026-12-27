<script setup lang="ts">
import { computed, nextTick, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useSessionStore } from '../stores/session'
import { useProjectsStore } from '../stores/projects'
import { cloudApi } from '../services/cloud'
import {
  effectiveRoleBinding,
  modelsApi,
  resolveBindingDisplay,
  type ModelHubState,
} from '../services/models'
import { jobsApi } from '../services/jobs'
import { getCachedWorkspaceLayout, preloadWorkspaceLayout, workspaceLayoutApi } from '../services/layout'
import { projectsApi } from '../services/projects'
import { writeClipboard } from '../clipboard'
import type { CloudConfig, VideoProject } from '../api'
import { provideOverlayPortal, useOverlayEntry } from '../composables/useOverlayStack'
import AppModal from '../components/ui/AppModal.vue'
import LiveIcon from '../components/live/LiveIcon.vue'
import SelectionSlider from '../components/SelectionSlider.vue'
import WorkspaceSplit from '../components/WorkspaceSplit.vue'
import FinecutActionModals, { type HandoffSnapshot } from '../components/finecut/FinecutActionModals.vue'
import FinecutBriefParams from '../components/finecut/FinecutBriefParams.vue'
import FinecutJobFeedbackCard from '../components/finecut/FinecutJobFeedbackCard.vue'
import FinecutProcessMessage from '../components/finecut/FinecutProcessMessage.vue'
import {
  activeSceneAt,
  blank,
  finecut,
  formatMillis,
  formatPublishBodyAndTags,
  formatPublishFullCopy,
  inferRevisionScope,
  libraryTrackDurationMs,
  libraryTrackLoudness,
  publishTitleOf,
  rangeValue,
  revisionBrief,
  sceneCaptionTexts,
  sceneLayoutLabel,
  sceneTimeline,
  versionEvidenceStatus,
  type Brief,
  type Detail,
  type FinecutSettings,
  type FinecutSkill,
  type LibraryTrack,
  type Run,
  type Session,
  type Source,
  type Version,
} from '../services/finecut'
import '../styles/finecut.css'

const props = withDefaults(defineProps<{ active?: boolean }>(), { active: true })

const session = useSessionStore()
const projectsStore = useProjectsStore()
const route = useRoute()
const router = useRouter()

const MUSIC_LABELS: Record<string, string> = {
  auto: '模型自动选择',
  pulse: '内置 · 轻快节奏 (pulse)',
  breeze: '内置 · 舒缓轻音 (breeze)',
  none: '保留原声，不配乐',
  library: '本地音乐目录 (library)',
  import: '自行导入音频',
  keep: '沿用原版配乐',
}

const TARGET_LABELS: Record<string, string> = {
  agent: 'Agent 智能工具',
  position: '当前位置',
  subtitle: '仅字幕',
  cover: '仅 3:4 封面',
  cover_redraw: '重绘封面底图',
  music: '仅配乐',
  all: '智能修改',
  review: '仅复审',
}

const STATE_LABELS: Record<string, string> = {
  queued: '排队中',
  running: '制作中',
  pause_requested: '暂停中',
  paused: '已暂停',
  cancel_requested: '取消中',
  cancelled: '已取消',
  failed: '执行失败',
  succeeded: '已完成',
  completed: '已完成',
  needs_confirmation: '待确认',
}

function displayState(state: string, question?: boolean) {
  return question && (state === 'succeeded' || state === 'completed') ? 'needs_confirmation' : state
}

// Core Data
type SourceProject = Pick<VideoProject, 'id' | 'duration_us' | 'name' | 'product_name'>
const knownProjects = ref<Record<string, SourceProject>>({})
const cloud = ref<CloudConfig | null>(null)
const modelHub = ref<ModelHubState | null>(null)

const effectiveFinecutModelLabel = computed(() => {
  if (brief.value.provider_id && brief.value.model_id) {
    const info = resolveBindingDisplay(modelHub.value, {
      provider_id: brief.value.provider_id,
      model_id: brief.value.model_id,
    })
    return info ? `${info.providerName} · ${info.modelLabel}` : brief.value.model_id
  }
  if (brief.value.model_id) return brief.value.model_id
  const binding = effectiveRoleBinding(modelHub.value, 'finecut')
  const info = resolveBindingDisplay(modelHub.value, binding)
  if (info) return `${info.providerName} · ${info.modelLabel}`
  return cloud.value?.planner_model || '默认模型'
})

async function refreshModelHub() {
  try {
    modelHub.value = await modelsApi.load()
  } catch {
    // Keep existing modelHub snapshot on transient errors.
  }
}

watch(() => session.settingsModalOpen, (open, wasOpen) => {
  if (wasOpen && !open) {
    void refreshModelHub()
    void loadSettings()
  }
})
const detail = ref<Detail | null>(null)
const recentSessions = ref<Session[]>([])
const recentPopoverOpen = ref(false)
const recentTrigger = ref<HTMLButtonElement | null>(null)
const recentCardRef = ref<HTMLElement | null>(null)

function toggleRecentPopover() {
  recentPopoverOpen.value = !recentPopoverOpen.value
}

function closeRecentPopover() {
  recentPopoverOpen.value = false
}

const recentFive = computed(() =>
  [...recentSessions.value]
    .sort((a, b) => (b.updated ?? b.created ?? 0) - (a.updated ?? a.created ?? 0))
    .slice(0, 5),
)

async function loadRecentSessions() {
  try {
    const list = await finecut.sessions()
    recentSessions.value = Array.isArray(list) ? list : []
  } catch {
    // Keep last loaded list silently.
  }
}

function formatRecentTime(ts?: number): string {
  if (!ts) return ''
  const ms = ts > 1e12 ? ts : ts * 1000
  const diffSec = Math.max(0, Math.floor((Date.now() - ms) / 1000))
  if (diffSec < 60) return '刚刚'
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}分钟前`
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}小时前`
  const d = new Date(ms)
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  return `${mm}-${dd}`
}

function recentDisplayTitle(item: Session): string {
  const raw = (item.product || item.source_name || '').trim()
  if (!raw) return '未命名精剪'
  const cleaned = raw
    .replace(/^商品片段[_\-\s]*\d+[_\-\s]*/u, '')
    .replace(/[_\-\s]*合并[_\-\s]*[0-9a-f]{6,}(?=\.[a-z0-9]+$|$)/iu, '')
    .replace(/\.(?:mp4|mov|mkv|avi|webm|flv|ts|m4v)$/iu, '')
    .trim()
  return cleaned || raw
}

function recentStateInfo(item: Session): { label: string; dot: string } {
  const st = displayState(item.state || '', Boolean(item.has_question))
  if (st === 'succeeded' || st === 'completed') {
    const vc = item.version_count || 0
    return { label: vc > 1 ? `已完成 · ${vc}版` : '已完成', dot: 'is-ok' }
  }
  if (['queued', 'running', 'pause_requested', 'cancel_requested'].includes(st)) {
    return { label: '制作中', dot: 'is-running' }
  }
  if (st === 'needs_confirmation') return { label: '待确认', dot: 'is-warn' }
  if (st === 'paused') return { label: '已暂停', dot: 'is-warn' }
  if (st === 'failed') return { label: '失败', dot: 'is-err' }
  if (st === 'cancelled') return { label: '已取消', dot: 'is-muted' }
  return { label: STATE_LABELS[st] || st, dot: 'is-muted' }
}

function openRecentSession(id: string) {
  closeRecentPopover()
  if (id === activeSessionId.value && !creating.value) {
    if (stageMode.value === 'review') openDetailPanel()
    return
  }
  void openSession(id)
}

function onRecentPointerDown(event: PointerEvent) {
  if (!recentPopoverOpen.value) return
  const target = event.target as Node | null
  if (!target) return
  if (recentCardRef.value?.contains(target)) return
  closeRecentPopover()
}

// Navigation & Layout State
const creating = ref(false) // true when adding a new work to an existing session
const panelOpen = ref(false) // progressive disclosure: single card -> dual card split
const userCollapsedKey = ref('') // tracks explicit user fold so polling does not force-reopen
const stagedIdea = ref('') // next-version idea drafted while a job is running
const activeWork = ref('')
const activeVersion = ref('')
const previewTab = ref<'video' | 'cover'>('video')
const showDouyinSafeZone = ref(false)
const selectedSourceIdx = ref(0)
const sourcePlayer = ref<HTMLVideoElement | null>(null)
const sourceAtMs = ref(0)
const rangeKey = ref(0)

// Input Brief & Isolated Per-Work Revision Drafts
const brief = ref<Brief>(blank())
const checks = ref<Record<string, { boundary: number | null; has_speech: boolean }>>({})
function scopeKey(src: Source) {
  return [src.id, src.start, src.end].join('/')
}
async function checkSource(src: Source) {
  const key = scopeKey(src)
  try {
    checkErrors.value[key] = false
    const result = await finecut.scope(src)
    checks.value[key] = result
  } catch {
    checkErrors.value[key] = true
  }
}

// Finecut v2 settings (configured in Cloud Settings -> Finecut Agent) & local library tracks
const settingsState = ref<FinecutSettings>({
  music_dir: '',
  export_dir: '',
})
const exporting = ref(false)
const overlayPortal = provideOverlayPortal()
const exportModalOpen = ref(false)
const exportTitleDraft = ref('')
const exportDirDraft = ref('')
const exportPickingDir = ref(false)
const exportBusy = computed(() => exporting.value || exportPickingDir.value)
const libraryTracks = ref<LibraryTrack[]>([])
const libraryScannedDir = ref('')
const libraryScanning = ref(false)
const libraryError = ref('')

// Copy feedback & version hover tip
const copiedKind = ref<'' | 'title' | 'body' | 'all'>('')
let copiedTimer: number | undefined
const composerFlash = ref(false)
let composerFlashTimer: number | undefined
const hoveredVersionTip = ref<{ title: string; desc: string; style: Record<string, string> } | null>(null)
let versionTipTimer: number | undefined

function hideVersionTip() {
  if (versionTipTimer !== undefined) {
    window.clearTimeout(versionTipTimer)
    versionTipTimer = undefined
  }
  hoveredVersionTip.value = null
}

function showVersionTip(ver: Version, event: Event) {
  hideVersionTip()
  const el = event.currentTarget as HTMLElement | null
  if (!el || typeof el.getBoundingClientRect !== 'function') return
  const title = `V${ver.revision} · ${ver.cut.angle}`
  const desc = (ver.cut.changes || ver.cut.title || '').trim()
  if (!title && !desc) return
  versionTipTimer = window.setTimeout(() => {
    versionTipTimer = undefined
    const rect = el.getBoundingClientRect()
    const vw = window.innerWidth || 1280
    const vh = window.innerHeight || 800
    const tipW = Math.min(380, vw - 24)
    const spaceRight = vw - rect.right - 16
    let left: number
    let top: number
    if (spaceRight >= tipW) {
      left = rect.right + 10
      top = Math.max(12, Math.min(rect.top, vh - 190))
    } else {
      left = Math.max(12, Math.min(rect.left, vw - tipW - 12))
      const preferBelow = rect.bottom + 140 <= vh - 12 || rect.top < 140
      top = preferBelow ? Math.min(vh - 120, rect.bottom + 8) : Math.max(12, rect.top - 130)
    }
    hoveredVersionTip.value = {
      title,
      desc,
      style: {
        top: `${Math.round(top)}px`,
        left: `${Math.round(left)}px`,
        width: `${Math.round(tipW)}px`,
      },
    }
  }, 180)
}

function focusComposerWithHighlight() {
  composerFlash.value = false
  if (composerFlashTimer !== undefined) window.clearTimeout(composerFlashTimer)
  void nextTick(() => {
    composerFlash.value = true
    composerTextarea.value?.focus()
    composerTextarea.value?.scrollIntoView?.({ block: 'nearest' })
    composerFlashTimer = window.setTimeout(() => {
      composerFlash.value = false
      composerFlashTimer = undefined
    }, 1400)
  })
}

const REVISION_MUSIC_CHOICES = [
  { id: 'keep', label: '沿用原版配乐' },
  { id: 'pulse', label: '轻快节奏 (pulse)' },
  { id: 'breeze', label: '舒缓轻音 (breeze)' },
  { id: 'none', label: '纯原声（不配乐）' },
  { id: 'library', label: '本地音乐目录' },
  { id: 'import', label: '自行导入音频' },
] as const

const drafts = ref<Record<string, { text: string; music: string; track: string }>>({})
const revisionMusicOpen = ref(false)
const revisionMusicUp = ref(true)
const revisionMusicStyle = ref<Record<string, string>>({})
const revisionMusicChipRef = ref<HTMLElement | null>(null)
const revisionMusicPopoverRef = ref<HTMLElement | null>(null)

function positionRevisionMusicPopover() {
  const anchor = revisionMusicChipRef.value
  if (!anchor || typeof window === 'undefined' || typeof anchor.getBoundingClientRect !== 'function') {
    revisionMusicStyle.value = {}
    return
  }
  const rect = anchor.getBoundingClientRect()
  const vw = window.innerWidth || 1280
  const vh = window.innerHeight || 800
  const width = Math.min(320, vw - 24)
  const left = Math.max(12, Math.min(rect.left, vw - width - 12))
  const popoverEl = revisionMusicPopoverRef.value
  if (popoverEl?.style) {
    popoverEl.style.width = `${Math.round(width)}px`
    popoverEl.style.maxHeight = 'none'
  }
  const measuredH = popoverEl?.offsetHeight || 250
  const spaceAbove = Math.max(0, rect.top - 20)
  const spaceBelow = Math.max(0, vh - rect.bottom - 20)
  const preferUp = spaceAbove >= measuredH || spaceAbove >= spaceBelow
  revisionMusicUp.value = preferUp
  if (Math.max(spaceAbove, spaceBelow) < 120) {
    revisionMusicStyle.value = {
      top: '12px',
      left: `${Math.round(left)}px`,
      width: `${Math.round(width)}px`,
      maxHeight: `${Math.max(40, Math.round(vh - 24))}px`,
    }
  } else if (preferUp) {
    revisionMusicStyle.value = {
      bottom: `${Math.round(vh - rect.top + 8)}px`,
      left: `${Math.round(left)}px`,
      width: `${Math.round(width)}px`,
      maxHeight: `${Math.round(spaceAbove)}px`,
    }
  } else {
    revisionMusicStyle.value = {
      top: `${Math.round(rect.bottom + 8)}px`,
      left: `${Math.round(left)}px`,
      width: `${Math.round(width)}px`,
      maxHeight: `${Math.round(spaceBelow)}px`,
    }
  }
}

async function toggleRevisionMusicPopover() {
  if (revisionMusicOpen.value) {
    revisionMusicOpen.value = false
    return
  }
  if (recentPopoverOpen.value) {
    closeRecentPopover()
    return
  }
  revisionMusicOpen.value = true
  await nextTick()
  positionRevisionMusicPopover()
}

function chooseRevisionMusic(id: string) {
  activeDraft.value.music = id
  if (id !== 'library') {
    activeDraft.value.track = ''
    revisionMusicOpen.value = false
  } else {
    void nextTick().then(positionRevisionMusicPopover)
  }
}

function onRevisionMusicPointerDown(event: PointerEvent) {
  if (!revisionMusicOpen.value) return
  const target = event.target as Node | null
  if (!target) return
  if (revisionMusicPopoverRef.value?.contains(target) || revisionMusicChipRef.value?.contains(target)) return
  revisionMusicOpen.value = false
}

function onRevisionMusicViewportChange() {
  if (revisionMusicOpen.value) positionRevisionMusicPopover()
}
const at = ref(0)
const pendingSeekSec = ref<number | null>(null)
const player = ref<HTMLVideoElement | null>(null)
const composerTextarea = ref<HTMLTextAreaElement | null>(null)
const continuingCheck = ref(false)
const composerHeight = ref<number | null>(null)
const resizingComposer = ref(false)
let resizeStartY = 0
let resizeStartHeight = 68

// Centered content & composer column width (edge-resizable in both single-card and dual-card modes)
const SINGLE_WIDTH_DEFAULT = 760
const SINGLE_WIDTH_MIN = 520
const SPLIT_CONTENT_WIDTH_MIN = 280
const SINGLE_WIDTH_MAX = 1280
const SINGLE_SIDE_PAD = 24
const singleBodyRef = ref<HTMLDivElement | null>(null)
const singleBodyWidth = ref(0)
const singleWidth = ref<number | null>(
  (() => {
    const raw = getCachedWorkspaceLayout()?.finecut_single_width
    return raw != null && Number.isFinite(raw) && raw >= SINGLE_WIDTH_MIN ? raw : null
  })(),
)
const splitContentWidth = ref<number | null>(null)
const resizingSingleWidth = ref(false)
let singleResizeSide: 'left' | 'right' = 'right'
let singleResizeStartX = 0
let singleResizeStartWidth = SINGLE_WIDTH_DEFAULT
let singleResizePointer: number | null = null
let singleResizeHandle: HTMLElement | null = null
let singleWidthAdjusted = false
let singleBodyObserver: ResizeObserver | undefined
let savingSingleWidth: Promise<unknown> = Promise.resolve()

const minContentWidth = computed(() => (isSplit.value ? SPLIT_CONTENT_WIDTH_MIN : SINGLE_WIDTH_MIN))

const maxSingleWidth = computed(() =>
  singleBodyWidth.value > 0
    ? Math.max(minContentWidth.value, Math.min(SINGLE_WIDTH_MAX, Math.floor(singleBodyWidth.value - SINGLE_SIDE_PAD * 2 - 12)))
    : SINGLE_WIDTH_MAX,
)

const effectiveSingleWidth = computed(() => {
  const desired = isSplit.value
    ? (splitContentWidth.value ?? singleWidth.value ?? SINGLE_WIDTH_DEFAULT)
    : (singleWidth.value ?? SINGLE_WIDTH_DEFAULT)
  return Math.min(maxSingleWidth.value, Math.max(minContentWidth.value, desired))
})

const canResizeSingleWidth = computed(
  () => singleBodyWidth.value === 0 || singleBodyWidth.value >= minContentWidth.value + SINGLE_SIDE_PAD * 2 + 12,
)

const singleColStyle = computed(() => ({
  '--fc-single-width': `${Math.round(isSplit.value ? effectiveSingleWidth.value : (singleWidth.value ?? SINGLE_WIDTH_DEFAULT))}px`,
}))

const recentOverlapsTop = computed(() => {
  if (stageMode.value === 'empty') return false
  if (isSplit.value) return true
  if (singleBodyWidth.value <= 0) return false
  return (singleBodyWidth.value - effectiveSingleWidth.value) / 2 < 148
})

let measureBodyRaf: number | undefined
function measureSingleBody() {
  if (!props.active) return
  const apply = () => {
    measureBodyRaf = undefined
    if (!props.active) return
    const w = singleBodyRef.value?.clientWidth ?? 0
    if (w > 0 && w !== singleBodyWidth.value) singleBodyWidth.value = w
  }
  if (typeof requestAnimationFrame !== 'function') {
    apply()
    return
  }
  if (measureBodyRaf !== undefined) return
  measureBodyRaf = requestAnimationFrame(apply)
}

function clampSingleWidth(value: number) {
  return Math.round(Math.min(maxSingleWidth.value, Math.max(minContentWidth.value, value)))
}

function persistSingleWidth(value: number | null) {
  singleWidthAdjusted = true
  const normalized = value === null ? null : clampSingleWidth(value)
  savingSingleWidth = savingSingleWidth
    .then(() => workspaceLayoutApi.saveFinecutSingleWidth(normalized))
    .catch(() => { /* Keep local adjustment for this session. */ })
}

function onSingleWidthMove(event: PointerEvent) {
  if (!resizingSingleWidth.value) return
  if (singleResizePointer !== null && event.pointerId !== undefined && event.pointerId !== singleResizePointer) return
  const dx = event.clientX - singleResizeStartX
  const delta = (singleResizeSide === 'right' ? dx : -dx) * 2
  const next = clampSingleWidth(singleResizeStartWidth + delta)
  if (isSplit.value) {
    splitContentWidth.value = next
  } else {
    singleWidth.value = next
  }
}

function finishSingleWidthResize(commit = true) {
  if (!resizingSingleWidth.value) return
  resizingSingleWidth.value = false
  const prevPointer = singleResizePointer
  singleResizePointer = null
  if (prevPointer !== null && singleResizeHandle?.hasPointerCapture?.(prevPointer)) {
    singleResizeHandle.releasePointerCapture(prevPointer)
  }
  singleResizeHandle = null
  window.removeEventListener('pointermove', onSingleWidthMove)
  window.removeEventListener('pointerup', onSingleWidthEnd)
  window.removeEventListener('pointercancel', onSingleWidthEnd)
  if (commit && !isSplit.value && singleWidth.value !== null) {
    persistSingleWidth(singleWidth.value)
  }
}

function onSingleWidthEnd(event: PointerEvent) {
  if (singleResizePointer !== null && event.pointerId !== undefined && event.pointerId !== singleResizePointer) return
  finishSingleWidthResize(true)
}

function startSingleWidthResize(event: PointerEvent, side: 'left' | 'right') {
  if ((event.button !== undefined && event.button !== 0) || !canResizeSingleWidth.value) return
  event.preventDefault?.()
  measureSingleBody()
  singleResizeSide = side
  singleResizeStartX = event.clientX
  singleResizeStartWidth = effectiveSingleWidth.value
  singleResizePointer = event.pointerId ?? null
  singleResizeHandle = (event.currentTarget as HTMLElement | null) ?? null
  if (singleResizePointer !== null && singleResizeHandle?.setPointerCapture) {
    try {
      singleResizeHandle.setPointerCapture(singleResizePointer)
    } catch { /* ignore capture failure */ }
  }
  resizingSingleWidth.value = true
  window.addEventListener('pointermove', onSingleWidthMove)
  window.addEventListener('pointerup', onSingleWidthEnd)
  window.addEventListener('pointercancel', onSingleWidthEnd)
}

function resetSingleWidth() {
  finishSingleWidthResize(false)
  if (isSplit.value) {
    splitContentWidth.value = null
    return
  }
  singleWidth.value = null
  persistSingleWidth(null)
}

function nudgeSingleWidthKey(event: KeyboardEvent) {
  if (!canResizeSingleWidth.value) return
  if (event.key === 'Enter' || event.key === 'Home') {
    event.preventDefault()
    resetSingleWidth()
    return
  }
  const step = event.shiftKey ? 60 : 24
  if (event.key === 'ArrowRight' || event.key === 'ArrowUp') {
    event.preventDefault()
    const next = clampSingleWidth(effectiveSingleWidth.value + step)
    if (isSplit.value) {
      splitContentWidth.value = next
    } else {
      singleWidth.value = next
      persistSingleWidth(next)
    }
  } else if (event.key === 'ArrowLeft' || event.key === 'ArrowDown') {
    event.preventDefault()
    const next = clampSingleWidth(effectiveSingleWidth.value - step)
    if (isSplit.value) {
      splitContentWidth.value = next
    } else {
      singleWidth.value = next
      persistSingleWidth(next)
    }
  }
}

function clampComposerHeight(height: number) {
  const maxHeight = Math.max(180, Math.min(420, Math.floor((window.innerHeight || 900) * 0.45)))
  return Math.round(Math.min(maxHeight, Math.max(68, height)))
}

function onComposerResizeMove(event: PointerEvent) {
  if (!resizingComposer.value) return
  const deltaUp = resizeStartY - event.clientY
  composerHeight.value = clampComposerHeight(resizeStartHeight + deltaUp)
}

function stopComposerResize() {
  if (!resizingComposer.value) return
  resizingComposer.value = false
  window.removeEventListener('pointermove', onComposerResizeMove)
  window.removeEventListener('pointerup', stopComposerResize)
  window.removeEventListener('pointercancel', stopComposerResize)
}

function startComposerResize(event: PointerEvent) {
  if (event.button !== 0) return
  event.preventDefault()
  const rect = composerTextarea.value?.getBoundingClientRect()
  resizeStartY = event.clientY
  resizeStartHeight = rect?.height ? Math.round(rect.height) : (composerHeight.value ?? 68)
  resizingComposer.value = true
  window.addEventListener('pointermove', onComposerResizeMove)
  window.addEventListener('pointerup', stopComposerResize)
  window.addEventListener('pointercancel', stopComposerResize)
}

function resetComposerHeight() {
  composerHeight.value = null
}

function nudgeComposerHeight(delta: number) {
  const base = composerHeight.value ?? Math.round(composerTextarea.value?.getBoundingClientRect().height || 68)
  composerHeight.value = clampComposerHeight(base + delta)
}

// Modals & Drawers
const pending = ref<Brief | null>(null)
const submitting = ref(false)
const trackFile = ref<File | null>(null)
const licensed = ref(false)
const unlockJob = ref<Run | null>(null)

const handing = ref<HandoffSnapshot | null>(null)
const handingBusy = ref(false)
const confirming = ref<Version | null>(null)
const confirmingBusy = ref(false)

// Polling & Background Job Tracking
let timer: number | undefined
let sessionReqId = 0
const following = ref('')
const knownVersionIds = ref<Set<string>>(new Set())

// Derived Computeds
const activeSessionId = computed(() => detail.value?.jobs[0]?.request.session || '')
const latestJob = computed<Run | null>(() => detail.value?.jobs[0] || null)
const runningJob = computed<Run | null>(() =>
  detail.value?.jobs.find((j) => ['queued', 'running', 'pause_requested', 'cancel_requested'].includes(j.state)) || null,
)
const activeJob = computed<Run | null>(() => runningJob.value || latestJob.value)
const activeFailedToolTrace = computed(() => {
  const job = activeJob.value
  if (!job) return null
  const traces = job.history.tool_traces || []
  for (let i = traces.length - 1; i >= 0; i -= 1) {
    if (traces[i]?.ok === false) return traces[i]
  }
  return null
})
const activeJobProducedVersion = computed(() => {
  const job = activeJob.value
  if (!job) return false
  return Boolean(detail.value?.versions.some((v) => v.job === job.id))
})
const activeQuestionIsToolFailure = computed(() => {
  const job = activeJob.value
  if (!job || job.error || !job.history.question) return false
  return !activeJobProducedVersion.value && Boolean(activeFailedToolTrace.value)
})
const activeState = computed(() => {
  if (activeQuestionIsToolFailure.value) return 'failed'
  return displayState(activeJob.value?.state || '', Boolean(activeJob.value?.history.question))
})
const sessionLocked = computed(() => Boolean(activeSessionId.value))

function jobForVersion(ver: Version): Run | null {
  return detail.value?.jobs.find((j) => j.id === ver.job) || null
}

const trailingRevisionJob = computed<Run | null>(() => {
  const job = activeJob.value
  if (!job || !currentWork.value) return null
  if (currentWork.value.items.some((v) => v.job === job.id)) return null
  return job
})

const works = computed(() => {
  const map = new Map<string, Version[]>()
  for (const item of detail.value?.versions || []) {
    const list = map.get(item.work) || []
    list.push(item)
    map.set(item.work, list)
  }
  return [...map.entries()].map(([id, items], index) => ({
    id,
    index: index + 1,
    items,
    latest: items[items.length - 1],
  }))
})

const currentWork = computed(() => works.value.find((w) => w.id === activeWork.value) || works.value[0] || null)
const current = computed<Version | null>(() => {
  const items = currentWork.value?.items || []
  return items.find((v) => v.id === activeVersion.value) || items[items.length - 1] || null
})
const currentScenes = computed(() => sceneTimeline(current.value?.cut.scenes))
const currentScene = computed(() => activeSceneAt(current.value?.cut.scenes, at.value))
const pendingScene = computed(() =>
  pending.value?.base ? activeSceneAt(current.value?.cut.scenes, pending.value.position) : null,
)
const currentJob = computed<Run | null>(() =>
  detail.value?.jobs.find((j) => j.id === current.value?.job) || latestJob.value,
)
const handedOffSet = computed(() => new Set(detail.value?.handed_off || []))
const isCurrentHandedOff = computed(() => Boolean(current.value && handedOffSet.value.has(current.value.id)))

function versionEvidenceInvalid(ver: Version | null | undefined): boolean {
  return Boolean(ver && versionEvidenceStatus(ver) === 'invalid')
}

function versionManualConfirmed(ver: Version | null | undefined): boolean {
  return Boolean(ver && versionEvidenceStatus(ver) === 'manual_confirmed')
}

function versionNeedsManualConfirm(ver: Version | null | undefined): boolean {
  return Boolean(ver && versionEvidenceStatus(ver) === 'needs_confirmation')
}

function versionCanHandoff(ver: Version | null | undefined): boolean {
  const status = versionEvidenceStatus(ver)
  return Boolean(ver && (status === 'approved' || status === 'manual_confirmed'))
}

function versionConfirmReason(ver: Version | null | undefined): string {
  if (!ver) return ''
  return (ver.evidence_gap || ver.reviews?.at(-1)?.summary || '本机核验未自动放行，需人工复核。').trim()
}

const currentNeedsManualConfirm = computed(() => versionNeedsManualConfirm(current.value))
const currentCanHandoff = computed(() => versionCanHandoff(current.value))

const draftKey = computed(() => `${activeSessionId.value || 'new'}:${currentWork.value?.id || 'none'}`)
const activeDraft = computed(() => {
  const key = draftKey.value
  if (!drafts.value[key]) {
    drafts.value[key] = { text: '', music: 'keep', track: '' }
  }
  return drafts.value[key]
})

const revisionMusicSummary = computed(() => {
  const m = activeDraft.value.music
  if (m === 'keep') return '配乐'
  if (m === 'library') {
    const picked = libraryTracks.value.find((t) => t.id === activeDraft.value.track)
    return picked ? (picked.name || picked.filename || '本地曲目') : '本地曲库'
  }
  const short: Record<string, string> = {
    pulse: '轻快',
    breeze: '舒缓',
    none: '无配乐',
    import: '自导入',
    auto: '自动配乐',
  }
  return short[m] || m
})

const currentPublishTitle = computed(() => publishTitleOf(current.value?.cut))
const currentPublishBodyAndTags = computed(() => formatPublishBodyAndTags(current.value?.cut))
const currentPublishFullCopy = computed(() => formatPublishFullCopy(current.value?.cut))
const selectedLibraryTrack = computed(() =>
  libraryTracks.value.find((t) => t.id === (revising.value ? activeDraft.value.track : brief.value.track)) || null,
)

const canUnlockActiveJob = computed(
  () => activeJob.value?.state === 'failed' && Boolean(activeJob.value.error && activeJob.value.error.includes('不确定')),
)

const PROGRESS_STAGE_NAMES = ['核对素材', '编排剪辑', '合成成片'] as const

const progressStageIndex = computed(() => {
  const job = activeJob.value
  // Only match worker event prefixes. Model evidence can mention later stages.
  let reached = -1
  for (const { label } of job?.history.events || []) {
    if (/^(核验素材|分析素材|排除辅助素材|素材\s*\d)/.test(label)) reached = 0
    else if (/^(Agent 决策|精剪工具|看片工具|规划作品|规划封面|规划修改|加载完整素材分析)/.test(label)) reached = 1
    else if (/^作品 \d+ · (剪辑与混音|AI 净化重绘封面背景|复用已缓存的 AI 封面背景|合成 3:4 封面|已完成|待查看|待确认)/.test(label)) reached = 2
  }
  return reached
})

const progressTitle = computed(() => PROGRESS_STAGE_NAMES[progressStageIndex.value] || '准备剪辑')

const selectedSourceIndex = computed(() => {
  const list = brief.value.sources
  if (!list.length) return -1
  return Math.min(Math.max(0, selectedSourceIdx.value), list.length - 1)
})

const selectedSource = computed<Source | null>(() => {
  const idx = selectedSourceIndex.value
  return idx >= 0 ? brief.value.sources[idx] || null : null
})

const stageMode = computed<'empty' | 'prepare' | 'progress' | 'review'>(() => {
  if (current.value && currentWork.value && !creating.value) return 'review'
  if (activeJob.value && !creating.value) return 'progress'
  if (brief.value.sources.length) return 'prepare'
  return 'empty'
})

const isSplit = computed(() => panelOpen.value && (stageMode.value === 'prepare' || stageMode.value === 'review'))
// Freeze the right card's stage while it slides out on collapse (e.g. clicking "另做一条")
// so the exiting card never flashes into another stage or remounts a <video> mid-animation.
const rightStageMode = ref<'empty' | 'prepare' | 'review'>('empty')
watch(
  [isSplit, stageMode],
  ([split, mode]) => {
    if (split && (mode === 'prepare' || mode === 'review')) rightStageMode.value = mode
  },
  { immediate: true },
)

const panelCollapseKey = computed(() => {
  if (stageMode.value === 'review' && current.value) return `review:${current.value.id}`
  if (stageMode.value === 'prepare' && selectedSource.value) return `prepare:${selectedSource.value.id}`
  return ''
})

function openDetailPanel() {
  if (stageMode.value !== 'prepare' && stageMode.value !== 'review') return
  userCollapsedKey.value = ''
  panelOpen.value = true
}

function collapseDetailPanel() {
  userCollapsedKey.value = panelCollapseKey.value
  panelOpen.value = false
  player.value?.pause?.()
  sourcePlayer.value?.pause?.()
}

function openSourceTrim(idx: number) {
  selectedSourceIdx.value = idx
  userCollapsedKey.value = ''
  panelOpen.value = true
}

const headerSubtitle = computed(() => {
  if (stageMode.value === 'empty') return ''
  if (stageMode.value === 'review' && current.value) {
    return current.value.product || current.value.cut.title
  }
  const prod = brief.value.product.trim()
  if (prod) return prod
  const first = brief.value.sources[0]
  return first ? sourceName(first.id) : ''
})

const latestEventLabel = computed(() => {
  const events = activeJob.value?.history.events || []
  return events.length ? events[events.length - 1].label : ''
})

const progressStepDisplay = computed(() => {
  const idx = progressStageIndex.value
  return Math.min(PROGRESS_STAGE_NAMES.length, Math.max(1, idx + 1))
})

const agentReplyTitle = computed(() => {
  const st = activeState.value
  if (st === 'needs_confirmation') return '有一处需要你核对'
  if (st === 'failed') return '本次剪辑遇到问题'
  if (st === 'cancelled') return '已取消本次剪辑'
  if (st === 'paused' || st === 'pause_requested') return '已暂停剪辑'
  const idx = progressStageIndex.value
  if (idx <= 0) return '正在核对素材与口播范围'
  if (idx === 1) return '正在为作品挑选镜头并编排'
  return '正在本地合成成片与封面'
})

const agentReplySummary = computed(() => {
  if (activeJob.value?.history.question) return activeJob.value.history.question
  if (activeJob.value?.error) return activeJob.value.error
  if (activeState.value === 'paused') return '点击恢复后将继续从当前阶段编排剪辑。'
  if (activeState.value === 'cancelled') return '已完成的作品会保留，你可以随时重新创作。'
  if (latestEventLabel.value) return latestEventLabel.value
  return '正在准备云端分析与看片，进度与工具调用会实时更新在下方。'
})

const activeSessionSources = computed<Source[]>(() =>
  brief.value.sources.length ? brief.value.sources : (activeJob.value?.request.sources || []),
)

const activeControllableJob = computed<Run | null>(() => {
  if (creating.value) return null
  const job = stageMode.value === 'progress'
    ? activeJob.value
    : revising.value
      ? trailingRevisionJob.value
      : null
  if (!job) return null
  return ['queued', 'running', 'pause_requested', 'paused', 'cancel_requested'].includes(job.state)
    ? job
    : null
})

const runDockStatusText = computed(() => {
  const job = activeControllableJob.value
  if (!job) return ''
  if (job.state === 'pause_requested') return '正在暂停，等待当前步骤完成…'
  if (job.state === 'cancel_requested') return '正在取消本次任务…'
  const isInitial = stageMode.value === 'progress'
  if (job.state === 'paused') {
    return isInitial
      ? `已暂停 · 第 ${progressStepDisplay.value} / ${PROGRESS_STAGE_NAMES.length} 步 · ${progressTitle.value}`
      : '修订已暂停，可随时恢复'
  }
  if (job.state === 'queued') {
    return isInitial
      ? `排队中 · 第 ${progressStepDisplay.value} / ${PROGRESS_STAGE_NAMES.length} 步`
      : '修订排队中…'
  }
  return isInitial
    ? `${progressTitle.value} · 第 ${progressStepDisplay.value} / ${PROGRESS_STAGE_NAMES.length} 步`
    : '正在调整成片…'
})

watch(
  [stageMode, () => activeJob.value?.id, activeState, () => current.value?.id],
  ([mode]) => {
    if (mode !== 'review') {
      if (mode === 'empty' || mode === 'progress') panelOpen.value = false
      return
    }
    const sig = panelCollapseKey.value
    if (userCollapsedKey.value !== sig) panelOpen.value = true
  },
  { immediate: true },
)

const unifiedStatus = computed<{ label: string; cls: string } | null>(() => {
  if (stageMode.value === 'review' && current.value) {
    if (runningJob.value) {
      return { label: STATE_LABELS[activeState.value] || activeState.value, cls: stateBadgeClass(activeState.value) }
    }
    return null
  }
  if (activeJob.value && stageMode.value === 'progress') {
    return { label: STATE_LABELS[activeState.value] || activeState.value, cls: stateBadgeClass(activeState.value) }
  }
  return null
})

watch(
  () => brief.value.sources.length,
  (len) => {
    if (!len) selectedSourceIdx.value = 0
    else if (selectedSourceIdx.value >= len) selectedSourceIdx.value = len - 1
  },
)

watch(
  () => selectedSource.value?.id,
  () => {
    sourceAtMs.value = selectedSource.value?.start ?? 0
  },
  { immediate: true },
)

// File imports stay in this conversation. The global importer opens the rough-cut project.
const filePicker = ref<HTMLInputElement | null>(null)
const dragging = ref(false)
const importing = ref('')
const importError = ref('')
const revising = computed(() => Boolean(current.value && !creating.value))
const composerMode = computed<'create' | 'stage-idea' | 'revise'>(() => {
  if (runningJob.value && !creating.value) return 'stage-idea'
  if (revising.value) return 'revise'
  return 'create'
})
const prompt = computed({
  get: () => {
    if (composerMode.value === 'stage-idea') return stagedIdea.value
    return revising.value ? activeDraft.value.text : brief.value.instructions
  },
  set: (value: string) => {
    if (composerMode.value === 'stage-idea') stagedIdea.value = value
    else if (revising.value) activeDraft.value.text = value
    else brief.value.instructions = value
  },
})
const busy = computed(() => Boolean(runningJob.value || importing.value || submitting.value))
const canStartCreate = computed(() =>
  Boolean(
    brief.value.product.trim() &&
    brief.value.sources.length &&
    brief.value.sources.every((src) => sourceAvailable(src.id)),
  ),
)
const checkErrors = ref<Record<string, boolean>>({})
watch([() => brief.value.sources.map(scopeKey), revising, () => !!runningJob.value], () => {
  if (revising.value || runningJob.value) return
  for (const src of brief.value.sources) {
    if (!checks.value[scopeKey(src)]) void checkSource(src)
  }
})
function clearComposerState() {
  dragging.value = false
  importError.value = importing.value = ''
}
async function importVideos(files: File[]) {
  dragging.value = false
  if (!files.length || busy.value || revising.value || pending.value) return
  importError.value = ''
  if (files.length + brief.value.sources.length > 8) {
    importError.value = '一次最多添加 8 段视频'
    return
  }
  const generation = sessionReqId
  try {
    for (const [i, file] of files.entries()) {
      if (!/\.(mp4|mov|m4v|avi|webm|mkv|flv|ts)$/i.test(file.name)) {
        throw new Error('请选择视频文件')
      }
      importing.value = `正在导入 ${i + 1}/${files.length} · ${file.name}`
      let job = await projectsApi.upload(file, { purpose: 'finecut' })
      while (generation === sessionReqId && ['running', 'queued'].includes(job.state)) {
        await new Promise(resolve => window.setTimeout(resolve, 650))
        if (generation !== sessionReqId) return
        job = await jobsApi.get(job.id)
      }
      if (generation !== sessionReqId) return
      if (job.state !== 'succeeded' || typeof job.result?.asset_id !== 'string') {
        throw new Error(job.error || '导入未完成，请在任务栏查看进度')
      }
      const { asset, draft } = await projectsApi.detail(job.result.asset_id)
      if (generation !== sessionReqId) return
      const item = { id: asset.id, name: asset.name, duration_us: asset.duration_us, product_name: draft.product_name }
      knownProjects.value[item.id] = item
      addAux(item)
    }
  } catch (cause) {
    if (generation === sessionReqId) importError.value = cause instanceof Error ? cause.message : '导入失败，请重新添加'
  } finally {
    if (generation === sessionReqId) importing.value = ''
  }
}
function selectFiles(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  void importVideos(files)
}
function dropFiles(event: DragEvent) {
  void importVideos(Array.from(event.dataTransfer?.files || []))
}
function preventFileNavigation(event: DragEvent) {
  if (event.dataTransfer?.types.includes('Files')) event.preventDefault()
}

async function submitPrompt() {
  if (composerMode.value === 'stage-idea') {
    if (!stagedIdea.value.trim()) return
    notify('已暂存修改想法，出片后将自动填入修改框')
    return
  }
  if (busy.value || pending.value) return
  if (revising.value) return void submitRevision()
  if (!canStartCreate.value) return
  const req = buildCreateBrief()
  if (!req) return
  // Music imports still require picking an audio file and explicit licensing confirmation.
  if (req.music === 'import') {
    pending.value = req
    trackFile.value = null
    licensed.value = false
    return
  }
  await submitAuthorizedRequest(req)
}
function notify(text: string) {
  session.message = ''
  queueMicrotask(() => {
    session.message = text
  })
}

// Asset Helpers
function projectInfo(id: string) {
  return knownProjects.value[id]
}

function sourceName(id: string) {
  return projectInfo(id)?.name || detail.value?.source_info?.[id]?.name || id
}

function sourceDurationUs(id: string) {
  return projectInfo(id)?.duration_us || detail.value?.source_info?.[id]?.duration_us || 0
}

function sourceAvailable(id: string) {
  const info = detail.value?.source_info?.[id]
  return info ? info.available : Boolean(projectInfo(id))
}

function formatSec(ms: number) {
  return (Math.max(0, ms) / 1000).toFixed(3)
}

function formatTime(epoch: number) {
  if (!epoch) return ''
  return new Date(epoch * 1000).toLocaleTimeString('zh-CN', { hour12: false })
}

function stateBadgeClass(state: string) {
  if (state === 'succeeded' || state === 'completed') return 'ui-badge-success'
  if (state === 'failed') return 'ui-badge-error'
  if (state === 'paused' || state === 'cancelled' || state === 'needs_confirmation') return 'ui-badge-warning'
  return 'ui-badge-accent'
}

function openCloudFinecutSettings() {
  session.openSettings('finecut')
}

function openFinecutSkillsManager() {
  session.openSkillsManager({ returnToSettings: false })
}

function openFinecutHistory() {
  void router.push({ name: 'projects', query: { kind: 'finecut' } })
}

const availableSkills = ref<FinecutSkill[]>([])
const activeDefaultSkillIds = ref<string[]>([])
let lastSyncedSkillDefaults: string[] = []
let skillsReqSeq = 0
let settingsReqSeq = 0
let skillsDefaultsEpoch = 0

function normalizeSkillIds(ids: string[] | undefined): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const raw of ids || []) {
    const id = String(raw || '').trim()
    if (id && !seen.has(id)) {
      seen.add(id)
      out.push(id)
    }
  }
  return out
}

function sameSkillSet(a: string[] | undefined, b: string[] | undefined): boolean {
  const left = normalizeSkillIds(a).sort()
  const right = normalizeSkillIds(b).sort()
  return left.length === right.length && left.every((id, idx) => id === right[idx])
}

function resolveEffectiveDefaultSkillIds(
  rawIds: string[] | undefined,
  catalog: FinecutSkill[],
): string[] {
  const cleaned = normalizeSkillIds(rawIds)
  if (!catalog.length) return cleaned
  const byId = new Map(catalog.map((s) => [s.id, s]))
  const picked = new Map<string, string>()
  const order: string[] = []
  const add = (id: string) => {
    const sk = byId.get(id)
    if (!sk || picked.has(sk.category)) return
    picked.set(sk.category, sk.id)
    order.push(sk.id)
  }
  for (const id of cleaned) add(id)
  for (const sk of catalog) {
    if (sk.default) add(sk.id)
  }
  return order
}

function fillMissingSkillCategories(
  selectedIds: string[],
  fallbackDefaults: string[],
  catalog: FinecutSkill[],
): string[] {
  const byId = new Map(catalog.map((s) => [s.id, s]))
  const picked = new Map<string, string>()
  const order: string[] = []
  const add = (id: string) => {
    const sk = byId.get(id)
    if (!sk || picked.has(sk.category)) return
    picked.set(sk.category, sk.id)
    order.push(sk.id)
  }
  for (const id of selectedIds) add(id)
  for (const id of fallbackDefaults) add(id)
  return order
}

function applySavedSettingsToBrief(
  target: Brief,
  saved: FinecutSettings,
  opts: { applySkills?: boolean } = {},
) {
  if (!target.music_dir && saved.music_dir) target.music_dir = saved.music_dir
  if (!target.session && opts.applySkills !== false) {
    const effectiveDefaults = activeDefaultSkillIds.value.length
      ? activeDefaultSkillIds.value
      : resolveEffectiveDefaultSkillIds(saved.default_skills, availableSkills.value)
    const curSkills = normalizeSkillIds(target.skills)
    if (
      effectiveDefaults.length
      && (!curSkills.length || (lastSyncedSkillDefaults.length && sameSkillSet(curSkills, lastSyncedSkillDefaults)))
    ) {
      target.skills = [...effectiveDefaults]
      lastSyncedSkillDefaults = [...effectiveDefaults]
    }
  }
  if (!target.session && !target.sources.length) {
    if (saved.default_target_duration && target.target_duration === 60) {
      target.target_duration = saved.default_target_duration
    }
    if (saved.default_duration_tolerance != null && target.duration_tolerance === 15) {
      target.duration_tolerance = saved.default_duration_tolerance
    }
    if (saved.default_count && target.count === 1) {
      target.count = saved.default_count
    }
    if (saved.default_music && target.music === 'auto') {
      target.music = saved.default_music
    }
  }
}

async function loadSkills(syncDefaults = false) {
  const reqSeq = ++skillsReqSeq
  try {
    const res = await finecut.listSkills()
    if (reqSeq !== skillsReqSeq) return
    const list = Array.isArray(res?.skills) ? res.skills : []
    availableSkills.value = list
    const prevEffective = [...activeDefaultSkillIds.value]
    const activeDefaults = Array.isArray(res?.active_default_ids)
      ? resolveEffectiveDefaultSkillIds(res.active_default_ids, list)
      : resolveEffectiveDefaultSkillIds(settingsState.value.default_skills, list)
    activeDefaultSkillIds.value = [...activeDefaults]
    skillsDefaultsEpoch++
    settingsState.value = {
      ...settingsState.value,
      default_skills: [...activeDefaults],
    }
    if (brief.value.session) return

    const validIds = new Set(list.map((s) => s.id))
    const curSkills = normalizeSkillIds(brief.value.skills)
    const currentValid = curSkills.filter((id) => validIds.has(id))
    const hadInvalid = currentValid.length !== curSkills.length
    const matchesPrevDefault = Boolean(
      (prevEffective.length && sameSkillSet(curSkills, prevEffective))
      || (lastSyncedSkillDefaults.length && sameSkillSet(curSkills, lastSyncedSkillDefaults)),
    )

    if (!curSkills.length) {
      brief.value.skills = [...activeDefaults]
      lastSyncedSkillDefaults = [...activeDefaults]
    } else if (syncDefaults && matchesPrevDefault) {
      brief.value.skills = [...activeDefaults]
      lastSyncedSkillDefaults = [...activeDefaults]
    } else if (!syncDefaults && lastSyncedSkillDefaults.length && sameSkillSet(curSkills, lastSyncedSkillDefaults)) {
      brief.value.skills = [...activeDefaults]
      lastSyncedSkillDefaults = [...activeDefaults]
    } else if (hadInvalid) {
      brief.value.skills = fillMissingSkillCategories(currentValid, activeDefaults, list)
    }
  } catch {
    // Keep empty skills list silently when endpoint is unavailable in minimal mocks.
  }
}

watch(
  () => session.skillsRevision,
  () => {
    void loadSkills(true)
  },
)

async function loadSettings() {
  const reqSeq = ++settingsReqSeq
  const capturedSkillsEpoch = skillsDefaultsEpoch
  void loadSkills(true)
  try {
    const loaded = await finecut.getSettings()
    if (reqSeq !== settingsReqSeq) return
    const skillsUpdatedDuringFetch = capturedSkillsEpoch !== skillsDefaultsEpoch
    const nextDefaults = skillsUpdatedDuringFetch
      ? [...activeDefaultSkillIds.value]
      : loaded.default_skills?.length
        ? resolveEffectiveDefaultSkillIds(loaded.default_skills, availableSkills.value)
        : [...activeDefaultSkillIds.value]
    settingsState.value = {
      ...loaded,
      default_skills: nextDefaults,
    }
    applySavedSettingsToBrief(brief.value, settingsState.value, {
      applySkills: !skillsUpdatedDuringFetch,
    })
    if (loaded.music_dir && !libraryTracks.value.length) {
      void scanMusicLibrary(true)
    }
  } catch {
    // Keep defaults when settings endpoint is unavailable in lightweight contexts.
  }
}

async function scanMusicLibrary(silent = false) {
  if (libraryScanning.value) return
  const dir = (settingsState.value.music_dir || brief.value.music_dir || '').trim()
  if (!dir) {
    if (!silent) libraryError.value = '请先在设置 → 智能精剪 中配置本地音乐目录'
    return
  }
  libraryError.value = ''
  libraryScanning.value = true
  try {
    const result = await finecut.scanMusicLibrary(dir)
    libraryTracks.value = result.tracks || []
    libraryScannedDir.value = result.directory || dir
    brief.value.music_dir = libraryScannedDir.value
    if (!silent) {
      notify(libraryTracks.value.length ? `已扫描到 ${libraryTracks.value.length} 首本地曲目` : '该目录未扫描到可用音频文件')
    }
  } catch (cause) {
    if (!silent) {
      libraryError.value = cause instanceof Error ? cause.message : '扫描本地音乐目录失败'
      session.report(cause)
    }
  } finally {
    libraryScanning.value = false
  }
}

function selectLibraryTrack(track: LibraryTrack) {
  const dir = libraryScannedDir.value || settingsState.value.music_dir.trim()
  brief.value.music_dir = dir
  if (revising.value) {
    activeDraft.value.music = 'library'
    activeDraft.value.track = track.id
    revisionMusicOpen.value = false
  } else {
    brief.value.music = 'library'
    brief.value.track = track.id
  }
  notify(`已选用曲目：${track.name || track.filename || track.id}`)
}

function applyVersionPosition(version: Version | null) {
  if (!version) {
    at.value = 0
    pendingSeekSec.value = null
    return
  }
  const pos = Math.max(0, Math.min(version.position || 0, Math.max(0, version.duration - 1)))
  at.value = pos
  pendingSeekSec.value = pos > 0 ? pos / 1000 : null
}

async function openSession(id: string, preferredVersion?: string) {
  clearComposerState()
  stopPoll()
  const reqId = ++sessionReqId
  creating.value = false
  try {
    const loaded = await finecut.get(id)
    if (reqId !== sessionReqId) return
    checks.value = {}
    detail.value = loaded
    knownVersionIds.value = new Set(loaded.versions.map((v) => v.id))
    const found = preferredVersion ? loaded.versions.find((v) => v.id === preferredVersion) : null
    if (found) {
      activeWork.value = found.work
      activeVersion.value = found.id
      applyVersionPosition(found)
    } else if (works.value.length) {
      const lastWork = works.value[works.value.length - 1]
      activeWork.value = lastWork.id
      activeVersion.value = lastWork.latest.id
      applyVersionPosition(lastWork.latest)
    } else {
      activeWork.value = ''
      activeVersion.value = ''
      applyVersionPosition(null)
    }
    const latest = loaded.jobs[0]
    if (latest) {
      brief.value = {
        ...blank(),
        instructions: !works.value.length ? latest.request.instructions : '',
        provider_id: latest.request.provider_id || '',
        model_id: latest.request.model_id || '',
        music_dir: latest.request.music_dir || settingsState.value.music_dir,
        count: latest.request.count,
        target_duration: latest.request.target_duration || 60,
        duration_tolerance: latest.request.duration_tolerance ?? 15,
        product: latest.request.product,
        facts: latest.request.facts,
        sources: latest.request.sources.map((s) => ({ ...s, confirmed: true })),
        session: latest.request.session,
        music: latest.request.music === 'keep' ? 'auto' : latest.request.music,
        track: latest.request.music === 'library' ? latest.request.track || '' : '',
        skills: Array.isArray(latest.request.skills) ? [...latest.request.skills] : [],
      }
    }
    if (runningJob.value) {
      following.value = runningJob.value.id
      panelOpen.value = works.value.length > 0
      userCollapsedKey.value = ''
      schedulePoll()
    } else {
      following.value = ''
      userCollapsedKey.value = ''
      panelOpen.value = works.value.length > 0 || ['needs_confirmation', 'failed', 'cancelled'].includes(activeState.value)
    }
  } catch (cause) {
    if (reqId === sessionReqId) session.report(cause)
  }
}

const LAST_SESSION_STORAGE_KEY = 'finecut:last-session'

function saveLastSession(sessionId: string, versionId: string) {
  if (typeof sessionStorage === 'undefined') return
  try {
    if (!sessionId) {
      sessionStorage.removeItem(LAST_SESSION_STORAGE_KEY)
    } else {
      sessionStorage.setItem(LAST_SESSION_STORAGE_KEY, JSON.stringify({ session: sessionId, version: versionId || '' }))
    }
  } catch {
    // Ignore storage quota / private mode failures
  }
}

function readLastSession(): { session: string; version: string } | null {
  if (typeof sessionStorage === 'undefined') return null
  try {
    const raw = sessionStorage.getItem(LAST_SESSION_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as { session?: unknown; version?: unknown }
    if (typeof parsed?.session === 'string' && parsed.session) {
      return { session: parsed.session, version: typeof parsed.version === 'string' ? parsed.version : '' }
    }
  } catch {
    // Ignore malformed storage data
  }
  return null
}

function startNewSession() {
  clearComposerState()
  stopPoll()
  ++sessionReqId
  following.value = ''
  creating.value = false
  panelOpen.value = false
  userCollapsedKey.value = ''
  stagedIdea.value = ''
  closeRecentPopover()
  void loadRecentSessions()
  detail.value = null
  activeWork.value = ''
  activeVersion.value = ''
  knownVersionIds.value = new Set()
  brief.value = blank()
  lastSyncedSkillDefaults = []
  applySavedSettingsToBrief(brief.value, settingsState.value)
  checks.value = {}
  at.value = 0
  pendingSeekSec.value = null
  previewTab.value = 'video'
  saveLastSession('', '')
}

function startExtraWork() {
  if (!detail.value?.jobs[0]) return
  player.value?.pause?.()
  sourcePlayer.value?.pause?.()
  const req = detail.value.jobs[0].request
  const continuing = !works.value.length
  creating.value = true
  panelOpen.value = false
  userCollapsedKey.value = ''
  brief.value = {
    ...blank(),
    product: req.product,
    facts: req.facts,
    sources: req.sources.map((s) => ({ ...s, confirmed: true })),
    session: req.session,
    instructions: continuing ? req.instructions : '',
    provider_id: continuing ? req.provider_id || '' : '',
    model_id: continuing ? req.model_id : '',
    music_dir: req.music_dir || settingsState.value.music_dir,
    count: continuing ? req.count : 1,
    target_duration: req.target_duration || 60,
    duration_tolerance: req.duration_tolerance ?? 15,
    music: continuing && req.music !== 'keep' ? req.music : 'auto',
    track: continuing && req.music === 'library' ? req.track || '' : '',
    skills: Array.isArray(req.skills) && req.skills.length
      ? [...req.skills]
      : [...activeDefaultSkillIds.value],
  }
}

function backToComplete() {
  if (!works.value.length) return
  creating.value = false
}

// Source Management (Main + Aux)
function chooseMain(project: SourceProject) {
  if (sessionLocked.value) return
  const end = Math.max(300, Math.floor(project.duration_us / 1000))
  const existingAux = brief.value.sources.slice(1).filter((s) => s.id !== project.id)
  brief.value.sources = [{ id: project.id, start: 0, end, confirmed: true }, ...existingAux.map((s) => ({ ...s, confirmed: true }))]
  if (!brief.value.product.trim()) {
    brief.value.product = (project.product_name || project.name || '').trim().slice(0, 200)
  }
}

function addAux(project: SourceProject) {
  if (!brief.value.sources.length) {
    chooseMain(project)
    return
  }
  if (brief.value.sources.some((s) => s.id === project.id)) {
    session.report('该视频已在本次素材范围中')
    return
  }
  if (brief.value.sources.length >= 8) {
    session.report('单次最多选择 8 段素材（1 段主视频 + 7 段辅助视频）')
    return
  }
  const end = Math.max(300, Math.floor(project.duration_us / 1000))
  brief.value.sources = [...brief.value.sources, { id: project.id, start: 0, end, confirmed: true }]
}

function removeSource(index: number) {
  if (index === 0 && sessionLocked.value) return
  brief.value.sources = brief.value.sources.filter((_, i) => i !== index)
  if (!index) {
    const next = brief.value.sources[0]
    brief.value.product = next ? (projectInfo(next.id)?.product_name || sourceName(next.id)).slice(0, 200) : ''
  }
}

function setRange(index: number, field: 'start' | 'end', raw: string) {
  const source = brief.value.sources[index]
  if (!source) return
  const durUs = sourceDurationUs(source.id)
  const parsed = Number(raw)
  const valid = rangeValue(source, field, parsed, durUs)
  if (valid === null) {
    session.report('素材起止范围需为有效秒数、时长不少于 0.3 秒且不超过原片时长')
    rangeKey.value++
    return
  }
  brief.value.sources = brief.value.sources.map((item, i) => (i === index ? { ...item, [field]: valid, confirmed: true } : item))
}

function onSourceTimeUpdate() {
  if (!sourcePlayer.value) return
  const sec = sourcePlayer.value.currentTime
  if (Number.isFinite(sec)) sourceAtMs.value = Math.max(0, Math.round(sec * 1000))
}

function markSourcePoint(field: 'start' | 'end') {
  const idx = selectedSourceIndex.value
  const src = selectedSource.value
  if (idx < 0 || !src) return
  const ms = sourcePlayer.value && Number.isFinite(sourcePlayer.value.currentTime)
    ? Math.max(0, Math.round(sourcePlayer.value.currentTime * 1000))
    : sourceAtMs.value
  const durMs = Math.max(300, Math.floor(sourceDurationUs(src.id) / 1000))
  const clamped = Math.min(durMs, Math.max(0, ms))
  setRange(idx, field, formatSec(clamped))
  notify(field === 'start' ? `已将入点设为 ${formatSec(clamped)}s` : `已将出点设为 ${formatSec(clamped)}s`)
}

function resetSourceRange() {
  const idx = selectedSourceIndex.value
  const src = selectedSource.value
  if (idx < 0 || !src) return
  const durMs = Math.max(300, Math.floor(sourceDurationUs(src.id) / 1000))
  brief.value.sources = brief.value.sources.map((item, i) =>
    i === idx ? { ...item, start: 0, end: durMs, confirmed: true } : item,
  )
  rangeKey.value++
  notify('已重置为完整素材区间')
}

function sourceRangePercent(ms: number, src: Source): number {
  const durMs = Math.max(1, Math.floor(sourceDurationUs(src.id) / 1000))
  return Math.max(0, Math.min(100, (ms / durMs) * 100))
}

// Cloud Authorization & Submission
function buildCreateBrief(): Brief | null {
  if (!brief.value.sources.length) {
    session.report('请先选择一个主视频项目')
    return null
  }
  if (!brief.value.product.trim()) {
    session.report('请填写商品名称')
    return null
  }
  const effectiveMusicDir = (brief.value.music_dir || settingsState.value.music_dir || '').trim()
  if (brief.value.music === 'library' && (!effectiveMusicDir || !brief.value.track.trim())) {
    session.report('请先在配乐菜单中选择一首本地音乐目录曲目（目录可在云端设置配置）')
    return null
  }
  return {
    ...brief.value,
    product: brief.value.product.trim(),
    facts: brief.value.facts.trim(),
    instructions: brief.value.instructions.trim(),
    music_dir: effectiveMusicDir,
    sources: brief.value.sources.map((s) => ({ ...s, confirmed: true })),
    base: '',
    target: 'all',
    position: 0,
    track: brief.value.music === 'library' ? brief.value.track.trim() : '',
    skills: [...(brief.value.skills || [])],
  }
}

const canRedrawCoverBackdrop = computed(
  () => settingsState.value.ai_cover_enabled !== false && Boolean(settingsState.value.image_model_ready),
)

async function submitRevision(overrideScope?: string, overrideText?: string) {
  if (!current.value || !currentJob.value) return
  const draft = activeDraft.value
  const msg = (overrideText !== undefined ? overrideText : draft.text).trim()
  const hasMusicChange = draft.music !== 'keep'
  const effectiveScope = overrideScope || inferRevisionScope(msg, hasMusicChange, canRedrawCoverBackdrop.value)
  if (effectiveScope === 'review' && (versionEvidenceInvalid(current.value) || current.value.evidence_gap)) {
    return session.report('原版证据不足或核验记录已失效，请核实并修改作品生成新版本')
  }
  if (!['music', 'review', 'cover', 'cover_redraw'].includes(effectiveScope) && !msg) {
    return session.report('请先输入修改要求')
  }
  const effectiveMusicDir = (currentJob.value.request.music_dir || brief.value.music_dir || settingsState.value.music_dir || '').trim()
  if (draft.music === 'library' && (!effectiveMusicDir || !draft.track.trim())) {
    return session.report('请先在配乐菜单中扫描本地曲库并选择一首曲目')
  }
  const pos = Math.max(0, Math.min(at.value, Math.max(0, current.value.duration - 1)))
  const parentReq: Brief = {
    ...currentJob.value.request,
    music_dir: effectiveMusicDir,
  }
  const fallbackMsg =
    effectiveScope === 'review'
      ? '仅复审当前视频和封面'
      : effectiveScope === 'cover_redraw'
        ? '重绘 3:4 封面 AI 棚拍底图'
        : effectiveScope === 'cover'
          ? '重新生成 3:4 独立封面'
          : `调整配乐为 ${MUSIC_LABELS[draft.music] || draft.music}`
  const req = revisionBrief(
    parentReq,
    current.value.id,
    effectiveScope === 'position' || effectiveScope === 'subtitle' ? pos : 0,
    effectiveScope,
    draft.music,
    msg || fallbackMsg,
    draft.track.trim(),
  )
  if (req.music === 'import') {
    pending.value = req
    trackFile.value = null
    licensed.value = false
    return
  }
  await submitAuthorizedRequest(req)
}

function closeDialog(force = false) {
  if (submitting.value && !force) return
  pending.value = null
  trackFile.value = null
  licensed.value = false
}

function onTrackPick(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] || null
  if (file && file.size > 60 * 1024 * 1024) {
    session.report('请导入 60 MB 以内的音频文件')
    input.value = ''
    trackFile.value = null
    return
  }
  trackFile.value = file
}

async function submitAuthorizedRequest(sourceReq: Brief) {
  if (submitting.value) return
  const req: Brief = { ...sourceReq, sources: sourceReq.sources.map((s) => ({ ...s })) }
  if (req.music === 'import') {
    if (!trackFile.value) return session.report('请选择需要导入的音乐文件')
    if (!licensed.value) return session.report('请先勾选商业使用许可确认')
  }
  submitting.value = true
  try {
    if (req.music === 'import' && trackFile.value) {
      const uploaded = await finecut.upload(trackFile.value)
      req.track = uploaded.id
    }
    const created = await finecut.start(req)
    const sessionId = created.payload.request.session
    const isRevision = Boolean(req.base)
    if (isRevision) {
      activeDraft.value.text = ''
      activeDraft.value.music = 'keep'
      activeDraft.value.track = ''
      revisionMusicOpen.value = false
    } else {
      brief.value.session = sessionId
    }
    closeDialog(true)
    creating.value = false
    following.value = created.id
    if (!isRevision) {
      panelOpen.value = false
      userCollapsedKey.value = ''
    }
    const reqId = ++sessionReqId
    const loaded = await finecut.get(sessionId)
    if (reqId !== sessionReqId) return
    detail.value = loaded
    knownVersionIds.value = new Set(loaded.versions.map((v) => v.id))
    const ready = loaded.versions.filter(v => v.job === created.id).at(-1)
    if (ready) {
      selectVersion(ready)
    } else if (['needs_confirmation', 'failed', 'cancelled'].includes(activeState.value)) {
      panelOpen.value = true
    }
    schedulePoll()
  } catch (cause) {
    session.report(cause)
  } finally {
    submitting.value = false
  }
}

async function confirmAuthorize() {
  if (!pending.value) return
  await submitAuthorizedRequest(pending.value)
}

async function continueAfterConfirmation(
  patch: Partial<Pick<Brief, 'skip_product_check' | 'allow_duration_overflow'>>,
  toast: string,
) {
  const job = activeJob.value
  if (!job || busy.value || submitting.value || continuingCheck.value) return
  continuingCheck.value = true
  try {
    const req: Brief = {
      ...job.request,
      sources: job.request.sources.map((s) => ({ ...s })),
      ...patch,
    }
    const created = await finecut.start(req)
    const sessionId = created.payload.request.session
    brief.value.session = sessionId
    creating.value = false
    following.value = created.id
    notify(toast)
    const reqId = ++sessionReqId
    const loaded = await finecut.get(sessionId)
    if (reqId !== sessionReqId) return
    detail.value = loaded
    knownVersionIds.value = new Set(loaded.versions.map((v) => v.id))
    const ready = loaded.versions.filter(v => v.job === created.id).at(-1)
    if (ready) selectVersion(ready)
    schedulePoll()
  } catch (cause) {
    session.report(cause)
  } finally {
    continuingCheck.value = false
  }
}

async function continueIgnoringProductCheck() {
  await continueAfterConfirmation({ skip_product_check: true }, '已确认同款，正在继续智能精剪…')
}

async function continueAllowingDurationOverflow() {
  await continueAfterConfirmation({ allow_duration_overflow: true }, '已确认保留超长版本，正在直接出片…')
}

function focusPromptEditor() {
  if (revising.value) startExtraWork()
  composerTextarea.value?.focus()
}

// Job Control & Polling
function stopPoll() {
  if (timer !== undefined) {
    window.clearTimeout(timer)
    timer = undefined
  }
}

function schedulePoll() {
  stopPoll()
  timer = window.setTimeout(() => void poll(), 1200)
}

async function poll() {
  const sid = activeSessionId.value
  if (!sid) return
  const reqId = sessionReqId
  try {
    const next = await finecut.get(sid)
    if (reqId !== sessionReqId || activeSessionId.value !== sid) return
    const prevIds = knownVersionIds.value
    const fresh = next.versions.filter((v) => !prevIds.has(v.id))
    detail.value = next
    knownVersionIds.value = new Set(next.versions.map((v) => v.id))
    if (reqId !== sessionReqId || activeSessionId.value !== sid) return

    if (fresh.length) {
      const newest = fresh[fresh.length - 1]
      const onSameWork = !activeWork.value || activeWork.value === newest.work || newest.job === following.value
      if (onSameWork && !creating.value) {
        activeWork.value = newest.work
        activeVersion.value = newest.id
        applyVersionPosition(newest)
        if (stagedIdea.value.trim() && !activeDraft.value.text.trim()) {
          activeDraft.value.text = stagedIdea.value.trim()
          stagedIdea.value = ''
        }
        userCollapsedKey.value = ''
        panelOpen.value = true
        notify(`已生成 V${newest.revision} · ${newest.cut.angle}`)
      } else {
        notify(`后台已生成新版本 V${newest.revision}（${newest.cut.angle}），已保留你当前预览`)
      }
    }

    if (runningJob.value) {
      schedulePoll()
    } else {
      following.value = ''
      void loadRecentSessions()
    }
  } catch (cause) {
    if (reqId === sessionReqId) {
      session.report(cause)
      if (runningJob.value) schedulePoll()
    }
  }
}

async function controlJob(job: Run, action: 'pause' | 'resume' | 'cancel' | 'retry') {
  try {
    await finecut.control(job.id, action)
    if (action === 'resume' || action === 'retry') following.value = job.id
    await poll()
  } catch (cause) {
    session.report(cause)
  }
}

async function confirmUnlock() {
  if (!unlockJob.value) return
  const target = unlockJob.value
  unlockJob.value = null
  try {
    await finecut.control(target.id, 'acknowledge')
    following.value = target.id
    notify('已记录人工核查并重新排队')
    await poll()
  } catch (cause) {
    session.report(cause)
  }
}

// Playback, Shot Anchors, Review Findings & Version Selection
function selectWork(workId: string) {
  const w = works.value.find((item) => item.id === workId)
  if (!w) return
  creating.value = false
  activeWork.value = w.id
  activeVersion.value = w.latest.id
  applyVersionPosition(w.latest)
  openDetailPanel()
}

function selectVersion(version: Version) {
  activeWork.value = version.work
  activeVersion.value = version.id
  applyVersionPosition(version)
  openDetailPanel()
}

function onVideoLoadedMetadata() {
  if (!player.value) return
  const target = pendingSeekSec.value ?? (at.value > 0 ? at.value / 1000 : null)
  pendingSeekSec.value = null
  if (target !== null && Number.isFinite(target)) {
    const clamped = Math.max(0, Math.min(target, Number.isFinite(player.value.duration) ? player.value.duration : target))
    player.value.currentTime = clamped
    at.value = Math.round(clamped * 1000)
  }
}

function onVideoTimeUpdate() {
  if (!player.value) return
  if (pendingSeekSec.value !== null) return
  at.value = Math.round(player.value.currentTime * 1000)
}

function onVideoPause() {
  onVideoTimeUpdate()
}

watch(previewTab, (tab) => {
  if (tab !== 'video') player.value?.pause?.()
})

function seekTo(ms: number) {
  const clamped = Math.max(0, Math.round(ms))
  at.value = clamped
  const sec = clamped / 1000
  previewTab.value = 'video'
  if (player.value && (player.value.readyState === undefined || player.value.readyState >= 1)) {
    pendingSeekSec.value = null
    player.value.currentTime = sec
  } else {
    pendingSeekSec.value = sec
  }
}

async function copyText(text: string, label: string) {
  try {
    await writeClipboard(text)
    notify(`已复制${label}`)
    return true
  } catch {
    session.report(`无法复制${label}`)
    return false
  }
}

async function copyPublish(kind: 'title' | 'body' | 'all') {
  if (!current.value) return
  const map = {
    title: { text: currentPublishTitle.value, label: '发布标题' },
    body: { text: currentPublishBodyAndTags.value, label: '文案与话题' },
    all: { text: currentPublishFullCopy.value, label: '完整发布文案' },
  } as const
  const picked = map[kind]
  if (!picked.text) return
  const ok = await copyText(picked.text, picked.label)
  if (ok) {
    copiedKind.value = kind
    if (copiedTimer !== undefined) window.clearTimeout(copiedTimer)
    copiedTimer = window.setTimeout(() => {
      copiedKind.value = ''
      copiedTimer = undefined
    }, 1800)
  }
}

function closeHandoff(force = false) {
  if (handingBusy.value && !force) return
  handing.value = null
}

function closeExportMenu() {
  // No dropdown menu; export buttons live directly below publish copy.
}

function desktopInvoke() {
  return (window as Window & { __TAURI_INTERNALS__?: { invoke?: (cmd: string, args?: Record<string, unknown>) => Promise<unknown> } })
    .__TAURI_INTERNALS__?.invoke
}

const hasDesktopPicker = computed(() => Boolean(desktopInvoke()))

async function saveExportDir(dir: string) {
  const cleaned = dir.trim()
  const updated = await finecut.saveSettings({
    music_dir: settingsState.value.music_dir || '',
    export_dir: cleaned,
    default_target_duration: settingsState.value.default_target_duration,
    default_duration_tolerance: settingsState.value.default_duration_tolerance,
    default_count: settingsState.value.default_count,
    default_music: settingsState.value.default_music,
    ai_cover_enabled: settingsState.value.ai_cover_enabled,
  })
  settingsState.value = {
    ...updated,
    default_skills: activeDefaultSkillIds.value.length
      ? [...activeDefaultSkillIds.value]
      : resolveEffectiveDefaultSkillIds(updated.default_skills, availableSkills.value),
  }
  return updated.export_dir || cleaned
}

function defaultExportTitle() {
  const raw = (currentPublishTitle.value || current.value?.cut.title || current.value?.product || '').trim()
  return raw.replace(/[<>:"/\\|?*\x00-\x1f]+/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 64)
}

function openExportModal() {
  closeExportMenu()
  if (!current.value || exporting.value) return
  exportTitleDraft.value = defaultExportTitle()
  exportDirDraft.value = (settingsState.value.export_dir || '').trim()
  exportModalOpen.value = true
}

function closeExportModal() {
  if (exportBusy.value) return
  exportModalOpen.value = false
}

async function pickExportDirForModal() {
  const invoke = desktopInvoke()
  if (!invoke || exportBusy.value) return
  exportPickingDir.value = true
  try {
    const initialDir = exportDirDraft.value.trim()
    const picked = await invoke('pick_finecut_export_dir', initialDir ? { initialDir } : undefined)
    if (typeof picked === 'string' && picked.trim()) {
      exportDirDraft.value = picked.trim()
    }
  } catch (cause) {
    session.report(cause)
  } finally {
    exportPickingDir.value = false
  }
}

async function submitExportModal() {
  if (!current.value || exportBusy.value) return
  const title = exportTitleDraft.value.trim()
  const dir = exportDirDraft.value.trim()
  if (!title) return session.report('请填写导出标题')
  if (!dir) return session.report('请设置导出文件夹')
  exporting.value = true
  try {
    const res = await finecut.exportVersion(current.value.id, {
      directory: dir,
      title,
      open_folder: true,
    })
    if (dir !== (settingsState.value.export_dir || '').trim()) {
      try {
        await saveExportDir(dir)
      } catch {
        // Export already succeeded; keep the user informed without overriding success toast.
      }
    }
    exportModalOpen.value = false
    notify(`已导出视频与封面至：${res.directory}`)
  } catch (cause) {
    session.report(cause)
  } finally {
    exporting.value = false
  }
}

// Explicit Manual Confirmation
function openConfirmModal(ver?: Version | null) {
  const target = ver ?? current.value
  if (!target || versionEvidenceInvalid(target)) return
  confirming.value = { ...target }
}

function closeConfirmModal(force = false) {
  if (confirmingBusy.value && !force) return
  confirming.value = null
}

async function submitConfirm() {
  if (!confirming.value || confirmingBusy.value) return
  const targetId = confirming.value.id
  confirmingBusy.value = true
  try {
    const res = await finecut.confirm(targetId)
    if (detail.value) {
      detail.value = {
        ...detail.value,
        versions: detail.value.versions.map((item) =>
          item.id === targetId
            ? {
                ...item,
                manual_confirmed: Boolean(res.manual_confirmed),
                manual_confirmed_at: res.manual_confirmed_at,
                evidence_status: res.evidence_status || (res.manual_confirmed ? 'manual_confirmed' : item.evidence_status),
              }
            : item,
        ),
      }
    }
    confirming.value = null
    notify('已记录人工核实确认，现在可交给抖音发布助手')
    void loadRecentSessions()
  } catch (cause) {
    session.report(cause)
  } finally {
    confirmingBusy.value = false
  }
}

// Frozen Handoff Snapshot
function openHandoffModal() {
  if (!current.value || !currentWork.value || versionEvidenceInvalid(current.value)) return
  if (versionNeedsManualConfirm(current.value)) {
    openConfirmModal(current.value)
    return
  }
  handing.value = {
    version: { ...current.value },
    workIndex: currentWork.value.index,
    alreadyHandedOff: handedOffSet.value.has(current.value.id),
    done: false,
    created: false,
  }
}

async function confirmHandoff() {
  if (!handing.value || handingBusy.value) return
  handingBusy.value = true
  try {
    const res = await finecut.handoff(handing.value.version.id)
    handing.value = {
      ...handing.value,
      done: true,
      created: res.created,
      alreadyHandedOff: true,
    }
    if (detail.value) {
      const nextSet = new Set(detail.value.handed_off || [])
      nextSet.add(handing.value.version.id)
      detail.value = { ...detail.value, handed_off: [...nextSet] }
    }
    notify(res.created ? '已交给抖音发布助手（本地登记，未上传发布）' : '该版本已在发布助手中，未重复创建')
  } catch (cause) {
    session.report(cause)
  } finally {
    handingBusy.value = false
  }
}

// Lifecycle & Route Query Handling

async function consumeFinecutHandoff() {
  const handoff = session.finecutHandoff
  if (!handoff) return
  session.finecutHandoff = null
  startNewSession()
  const generation = sessionReqId
  let assetId = handoff.assetId || ''
  try {
    if (!assetId && handoff.importJobId) {
      importing.value = '正在导入直播商品片段…'
      let job = await jobsApi.get(handoff.importJobId)
      while (generation === sessionReqId && ['running', 'queued'].includes(job.state)) {
        await new Promise((resolve) => window.setTimeout(resolve, 650))
        if (generation !== sessionReqId) return
        job = await jobsApi.get(job.id)
      }
      if (generation !== sessionReqId) return
      if (job.state !== 'succeeded') {
        throw new Error(job.error || '导入商品片段失败')
      }
      const result = job.result as { asset_id?: string; id?: string } | null
      assetId = result?.asset_id || result?.id || ''
      importing.value = ''
    }
    if (!assetId || generation !== sessionReqId) return
    const detailRes = await projectsApi.detail(assetId)
    if (generation !== sessionReqId) return
    const asset = detailRes.asset
    const entry: SourceProject = {
      id: asset.id,
      duration_us: asset.duration_us,
      name: asset.name,
      product_name: detailRes.draft?.product_name || handoff.productName || '',
    }
    knownProjects.value = { ...knownProjects.value, [asset.id]: entry }
    chooseMain(entry)
    if (handoff.productName?.trim() && !brief.value.product.trim()) {
      brief.value.product = handoff.productName.trim().slice(0, 200)
    }
    notify('已将直播商品片段载入智能精剪')
  } catch (cause) {
    if (generation === sessionReqId) {
      importing.value = ''
      importError.value = cause instanceof Error ? cause.message : String(cause)
      session.report(cause)
    }
  }
}

watch(
  () => session.finecutHandoff,
  (handoff) => {
    if (handoff) void consumeFinecutHandoff()
  },
)

watch(
  () => [activeSessionId.value, activeVersion.value] as const,
  ([sid, vid]) => {
    if (sid) saveLastSession(sid, vid)
  },
)

watch(
  () => projectsStore.lastDeletedFinecutSessionId,
  (deletedId) => {
    if (!deletedId) return
    if (activeSessionId.value === deletedId || brief.value.session === deletedId) {
      startNewSession()
    }
    void loadRecentSessions()
  },
)

watch(
  () => [route.query.session, route.query.version],
  ([sid, vid]) => {
    if (!props.active) return
    if (typeof sid === 'string' && sid) {
      void openSession(sid, typeof vid === 'string' ? vid : undefined)
    }
  },
)

// The detail pane keeps its player mounted and becomes a drawer only on narrow screens.
const drawerQuery = window.matchMedia?.('(max-width: 900px)')
const narrow = ref(false)
function syncDrawerMode() {
  narrow.value = !!drawerQuery?.matches
}

// Resizing while a dialog is open must not put the drawer above it in the Escape stack.
const drawerActive = computed(() =>
  props.active && narrow.value && isSplit.value &&
  !session.settingsModalOpen && !session.skillsManagerOpen && !exportModalOpen.value &&
  pending.value?.music !== 'import' && !handing.value && !confirming.value && !unlockJob.value,
)
useOverlayEntry(drawerActive, {
  kind: 'drawer',
  restoreFocus: false,
  onEscape: collapseDetailPanel,
})

useOverlayEntry(() => props.active && revisionMusicOpen.value, {
  kind: 'popover',
  container: () => revisionMusicPopoverRef.value,
  restoreFocus: false,
  onEscape() {
    revisionMusicOpen.value = false
    revisionMusicChipRef.value?.focus()
  },
})

useOverlayEntry(() => props.active && recentPopoverOpen.value, {
  kind: 'popover',
  container: () => recentCardRef.value,
  restoreFocus: false,
  onEscape() {
    closeRecentPopover()
    recentTrigger.value?.focus()
  },
})

let listenersAttached = false

function attachWindowListeners() {
  if (listenersAttached) return
  listenersAttached = true
  syncDrawerMode()
  drawerQuery?.addEventListener('change', syncDrawerMode)
  window.addEventListener('dragover', preventFileNavigation)
  window.addEventListener('drop', preventFileNavigation)
  window.addEventListener('pointerdown', onRevisionMusicPointerDown, true)
  window.addEventListener('pointerdown', onRecentPointerDown, true)
  window.addEventListener('resize', onRevisionMusicViewportChange)
  window.addEventListener('resize', measureSingleBody)
  window.addEventListener('scroll', onRevisionMusicViewportChange, true)
}

function detachWindowListeners() {
  if (!listenersAttached) return
  listenersAttached = false
  drawerQuery?.removeEventListener('change', syncDrawerMode)
  window.removeEventListener('dragover', preventFileNavigation)
  window.removeEventListener('drop', preventFileNavigation)
  window.removeEventListener('pointerdown', onRevisionMusicPointerDown, true)
  window.removeEventListener('pointerdown', onRecentPointerDown, true)
  window.removeEventListener('resize', onRevisionMusicViewportChange)
  window.removeEventListener('resize', measureSingleBody)
  window.removeEventListener('scroll', onRevisionMusicViewportChange, true)
}

onMounted(async () => {
  attachWindowListeners()
  measureSingleBody()
  if (typeof ResizeObserver !== 'undefined') {
    singleBodyObserver = new ResizeObserver(measureSingleBody)
    if (singleBodyRef.value) singleBodyObserver.observe(singleBodyRef.value)
  }
  void preloadWorkspaceLayout().then((layout) => {
    if (!singleWidthAdjusted && layout.finecut_single_width != null && Number.isFinite(layout.finecut_single_width) && layout.finecut_single_width >= SINGLE_WIDTH_MIN) {
      singleWidth.value = layout.finecut_single_width
    }
  }).catch(() => { /* Keep default width. */ })
  try {
    const [cloudRes] = await Promise.all([
      cloudApi.load().catch(() => null),
      refreshModelHub(),
      loadSettings(),
      loadRecentSessions(),
    ])
    cloud.value = cloudRes?.config || null
    const qSession = typeof route.query.session === 'string' ? route.query.session : ''
    const qVersion = typeof route.query.version === 'string' ? route.query.version : ''
    if (qSession) {
      await openSession(qSession, qVersion || undefined)
    } else if (session.finecutHandoff) {
      await consumeFinecutHandoff()
    } else {
      const saved = readLastSession()
      if (saved?.session) {
        await openSession(saved.session, saved.version || undefined)
        if (!detail.value?.jobs.length && !detail.value?.versions.length) {
          startNewSession()
        }
      }
    }
  } catch (cause) {
    session.report(cause)
  }
})

function handleActivate() {
  attachWindowListeners()
  void nextTick(() => measureSingleBody())
  void Promise.all([
    cloudApi.load().then((res) => { cloud.value = res?.config || null }).catch(() => null),
    refreshModelHub(),
    loadSettings(),
    loadRecentSessions(),
  ])
  const qSession = typeof route.query.session === 'string' ? route.query.session : ''
  const qVersion = typeof route.query.version === 'string' ? route.query.version : ''
  if (qSession && (qSession !== activeSessionId.value || (qVersion && qVersion !== activeVersion.value))) {
    void openSession(qSession, qVersion || undefined)
  } else if (session.finecutHandoff) {
    void consumeFinecutHandoff()
  }
}

function handleDeactivate() {
  player.value?.pause?.()
  sourcePlayer.value?.pause?.()
  hideVersionTip()
  revisionMusicOpen.value = false
  closeRecentPopover()
  detachWindowListeners()
}

watch(() => props.active, (isActive, wasActive) => {
  if (isActive === wasActive) return
  if (isActive) handleActivate()
  else handleDeactivate()
})

onActivated(handleActivate)

onDeactivated(handleDeactivate)

onUnmounted(() => {
  ++sessionReqId
  hideVersionTip()
  detachWindowListeners()
  stopComposerResize()
  finishSingleWidthResize(false)
  if (measureBodyRaf !== undefined && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(measureBodyRaf)
    measureBodyRaf = undefined
  }
  singleBodyObserver?.disconnect()
  stopPoll()
  if (copiedTimer !== undefined) {
    window.clearTimeout(copiedTimer)
    copiedTimer = undefined
  }
  if (composerFlashTimer !== undefined) {
    window.clearTimeout(composerFlashTimer)
    composerFlashTimer = undefined
  }
})
</script>

<template>
  <WorkspaceSplit
    storage-key="finecut"
    :single="!isSplit"
    :proportional="true"
    :default-ratio="0.36"
    :min-left="280"
    :min-right="360"
    :default-left="400"
    :separator-width="8"
    grid-class="fc-shell"
    aria-label="调整智能精剪与详情卡片宽度"
  >
    <template #left>
    <section
      class="fc-column ui-panel fc-left"
      aria-label="精剪助手"
      :class="{ 'is-dragging': dragging, 'is-single': !isSplit }"
      @dragover.prevent="dragging = !busy && !revising"
      @dragleave="!($event.currentTarget as HTMLElement).contains($event.relatedTarget as Node | null) && (dragging = false)"
      @drop.prevent="dropFiles"
    >
      <header class="fc-header">
        <div class="fc-header-brand">
          <h2><LiveIcon name="sparkles" />智能精剪</h2>
          <span v-if="headerSubtitle" class="fc-header-sub truncate" :title="headerSubtitle">
            {{ headerSubtitle }}
          </span>
        </div>
        <div v-if="stageMode !== 'empty'" class="flex items-center gap-1.5 shrink-0">
          <button
            type="button"
            class="ui-btn ui-btn-secondary ui-btn-sm"
            :disabled="!!importing || submitting"
            @click="startNewSession"
          >
            <LiveIcon name="plus" /><span>新建会话</span>
          </button>
        </div>
      </header>

      <input ref="filePicker" hidden type="file" multiple accept=".mp4,.mov,.mkv,.avi,.webm,.flv,.ts,.m4v" @change="selectFiles" />

      <!-- 审阅 / 另做一条：作品统一切换条 -->
      <div v-if="works.length" class="fc-work-switcher" role="tablist" aria-label="本会话作品列表">
        <button
          v-for="w in works"
          :key="w.id"
          type="button"
          role="tab"
          class="fc-work-pill"
          :class="{ 'is-active': !creating && currentWork?.id === w.id }"
          @click="selectWork(w.id)"
        >
          <span>作品 {{ w.index }}</span>
          <small>V{{ w.latest.revision }}</small>
        </button>
        <button
          type="button"
          class="fc-work-pill fc-work-pill-add"
          :class="{ 'is-active': creating }"
          :disabled="busy"
          @click="creating ? backToComplete() : startExtraWork()"
        >
          <LiveIcon name="plus" />
          <span>{{ creating ? '返回作品' : '另做一条' }}</span>
        </button>
        <button
          v-if="!isSplit && stageMode === 'review'"
          type="button"
          class="ui-btn ui-btn-soft ui-btn-sm ml-auto"
          @click="openDetailPanel"
        >
          <LiveIcon name="expand" /><span>展开作品</span>
        </button>
      </div>

      <!-- 主体区：单卡与双卡左侧共享居中列宽，均支持拖移左右边缘调整文字与输入框宽度 -->
      <div
        ref="singleBodyRef"
        class="fc-body-shell"
        :class="{ 'is-single': !isSplit, 'is-single-resizing': resizingSingleWidth }"
        :style="singleColStyle"
      >
        <template v-if="canResizeSingleWidth">
          <div
            class="fc-single-edge is-left"
            role="separator"
            aria-orientation="vertical"
            aria-label="拖动调整内容与输入框宽度"
            :aria-valuemin="minContentWidth"
            :aria-valuemax="maxSingleWidth"
            :aria-valuenow="Math.round(effectiveSingleWidth)"
            tabindex="0"
            title="拖动调整内容宽度；双击恢复默认"
            @pointerdown="startSingleWidthResize($event, 'left')"
            @dblclick="resetSingleWidth"
            @keydown="nudgeSingleWidthKey"
          ><span aria-hidden="true"></span></div>
          <div
            class="fc-single-edge is-right"
            role="separator"
            aria-orientation="vertical"
            aria-label="拖动调整内容与输入框宽度"
            :aria-valuemin="minContentWidth"
            :aria-valuemax="maxSingleWidth"
            :aria-valuenow="Math.round(effectiveSingleWidth)"
            tabindex="0"
            title="拖动调整内容宽度；双击恢复默认"
            @pointerdown="startSingleWidthResize($event, 'right')"
            @dblclick="resetSingleWidth"
            @keydown="nudgeSingleWidthKey"
          ><span aria-hidden="true"></span></div>
        </template>

        <!-- 左上角悬浮：最近 5 条精剪视频（默认收起胶囊，点击展开/收起，单卡与展开作品态均可见） -->
        <aside
          ref="recentCardRef"
          class="fc-float-recent-morph"
          :class="{ 'is-open': recentPopoverOpen, 'is-empty': !recentFive.length }"
          aria-label="最近精剪"
        >
          <div class="fc-recent-head" @click="toggleRecentPopover()">
            <button
              type="button"
              ref="recentTrigger"
              class="fc-recent-title-btn"
              :aria-expanded="recentPopoverOpen"
              @click.stop="toggleRecentPopover()"
            >
              <LiveIcon name="history" />
              <span>最近精剪</span>
            </button>
            <div class="fc-recent-head-right">
              <span v-if="recentFive.length" class="fc-recent-count" aria-hidden="true">{{ recentFive.length }}</span>
              <button
                type="button"
                class="fc-recent-more"
                :tabindex="recentPopoverOpen ? 0 : -1"
                :disabled="!!importing || submitting"
                title="前往视频项目查看全部精剪记录"
                @click.stop="closeRecentPopover(); openFinecutHistory()"
              >
                <span>更多</span>
                <span aria-hidden="true">→</span>
              </button>
            </div>
          </div>

          <div class="fc-recent-body-wrap" :aria-hidden="!recentPopoverOpen">
            <div class="fc-recent-body-inner">
              <div class="fc-recent-body-content">
                <div v-if="recentFive.length" class="fc-recent-list">
                  <button
                    v-for="item in recentFive"
                    :key="item.id"
                    type="button"
                    class="fc-recent-item"
                    :class="{ 'is-active': item.id === activeSessionId }"
                    :tabindex="recentPopoverOpen ? 0 : -1"
                    :disabled="!!importing || submitting"
                    @click="openRecentSession(item.id)"
                  >
                    <span class="fc-recent-thumb">
                      <img
                        v-if="item.cover_version_id"
                        :src="finecut.url(item.cover_version_id, 'cover')"
                        alt=""
                        loading="lazy"
                      />
                      <span v-else class="fc-recent-thumb-empty">
                        <LiveIcon :name="recentStateInfo(item).dot === 'is-running' ? 'sparkles' : 'video'" />
                      </span>
                      <span class="fc-recent-dot" :class="recentStateInfo(item).dot" aria-hidden="true"></span>
                    </span>
                    <span class="fc-recent-info">
                      <strong class="fc-recent-name" :title="item.product || item.source_name || '未命名精剪'">
                        {{ recentDisplayTitle(item) }}
                      </strong>
                      <span class="fc-recent-meta">
                        <span class="truncate">{{ recentStateInfo(item).label }}</span>
                        <span v-if="formatRecentTime(item.updated ?? item.created)" class="shrink-0 tabular-nums">
                          {{ formatRecentTime(item.updated ?? item.created) }}
                        </span>
                      </span>
                    </span>
                  </button>
                </div>
                <p v-else class="fc-recent-empty">暂无精剪记录</p>
              </div>
            </div>
          </div>
        </aside>

        <!-- 阶段 1A：空白页单卡入口（拖入或点击添加本地视频） -->
        <div v-if="stageMode === 'empty'" class="fc-empty-stage">
          <div class="fc-empty-inner">
            <div class="fc-empty-choices">
              <button
                type="button"
                class="fc-choice-card is-primary"
                :class="{ 'is-drop-active': dragging }"
                :disabled="busy"
                @click="filePicker?.click()"
              >
                <span class="fc-choice-icon is-primary"><LiveIcon name="upload" /></span>
                <strong>{{ dragging ? '松开即可添加视频' : '拖入视频，或点击添加' }}</strong>
                <span class="fc-muted">支持 MP4 / MOV / MKV 等格式，可添加多段同款素材</span>
              </button>
            </div>
            <p v-if="importing" role="status" class="text-xs fc-muted text-center m-0">{{ importing }}</p>
            <p v-if="importError" role="alert" class="text-xs text-error text-center m-0">{{ importError }}</p>
          </div>
        </div>

        <div v-else class="fc-stage-scroll" :class="{ 'is-single-flow': !isSplit, 'has-recent-top': recentOverlapsTop }" @scroll="hideVersionTip">
          <!-- 出片态：对话式制作过程 + 版本卡片时间线 -->
          <div v-if="revising && current" class="fc-lineage fc-single-col">
            <div v-for="ver in currentWork?.items" :key="ver.id" class="fc-lineage-step">
              <div
                v-if="jobForVersion(ver)?.request.instructions || ver.revision === 1"
                class="fc-prompt-bubble"
              >
                <div>{{ jobForVersion(ver)?.request.instructions || '按素材自动剪辑' }}</div>
                <div v-if="ver.revision === 1 && jobForVersion(ver)" class="fc-bubble-meta">
                  约 {{ jobForVersion(ver)!.request.target_duration || 60 }}s ·
                  {{ MUSIC_LABELS[jobForVersion(ver)!.request.music] || jobForVersion(ver)!.request.music }}
                </div>
              </div>

              <div class="fc-agent-reply">
                <span class="fc-agent-avatar" aria-hidden="true"><LiveIcon name="sparkles" /></span>
                <div class="fc-agent-body">
                  <FinecutProcessMessage :job="jobForVersion(ver)" />
                  <button
                    type="button"
                    class="fc-version-link"
                    :class="{ 'is-active': current.id === ver.id }"
                    @click="hideVersionTip(); selectVersion(ver)"
                    @mouseenter="showVersionTip(ver, $event)"
                    @mouseleave="hideVersionTip()"
                    @focus="showVersionTip(ver, $event)"
                    @blur="hideVersionTip()"
                  >
                    <img :src="finecut.url(ver.id, 'cover')" alt="" />
                    <span class="fc-version-info">
                      <span class="min-w-0">
                        <strong class="fc-version-title">V{{ ver.revision }} · {{ ver.cut.angle }}</strong>
                        <small class="fc-version-desc">{{ ver.cut.changes || ver.cut.title }}</small>
                      </span>
                      <span class="fc-version-foot">
                        <span v-if="versionManualConfirmed(ver)" class="ui-badge ui-badge-success ui-badge-xs">已人工核实</span>
                        <span v-else-if="versionNeedsManualConfirm(ver)" class="ui-badge ui-badge-warning ui-badge-xs">待人工核实</span>
                        <span v-else-if="versionEvidenceInvalid(ver)" class="ui-badge ui-badge-neutral ui-badge-xs">需生成新版</span>
                        <span v-if="!isSplit" class="ui-badge ui-badge-accent ui-badge-xs">查看成片</span>
                        <span v-else-if="current.id === ver.id" class="fc-version-state">当前预览</span>
                        <span v-else class="fc-version-state">切换查看</span>
                      </span>
                    </span>
                  </button>
                  <div
                    v-if="versionNeedsManualConfirm(ver)"
                    class="ui-alert ui-alert-warning mt-2"
                  >
                    <span class="min-w-0">
                      <strong>本机核验待确认：</strong>{{ versionConfirmReason(ver) }}
                    </span>
                    <button
                      type="button"
                      class="ui-btn ui-btn-soft ui-btn-xs shrink-0"
                      :disabled="confirmingBusy"
                      @click="openConfirmModal(ver)"
                    >
                      人工核实并放行
                    </button>
                  </div>
                  <div
                    v-else-if="versionEvidenceInvalid(ver)"
                    class="ui-alert ui-alert-info mt-2"
                  >
                    <span><strong>历史核验记录已失效：</strong>该版本需基于当前规则重新生成新版本后方可确认或交给发布助手；仍可预览、在下方提出修改生成新版，或在文件完整时导出。</span>
                  </div>
                </div>
              </div>
            </div>

            <!-- 尚未产出新版的最新修订回合（运行中 / 暂停 / 失败 / 待确认，统一留在左侧对话流） -->
            <div v-if="trailingRevisionJob" class="fc-lineage-step">
              <div class="fc-prompt-bubble">
                <div>{{ trailingRevisionJob.request.instructions || '按要求调整成片' }}</div>
              </div>
              <div class="fc-agent-reply">
                <span class="fc-agent-avatar" aria-hidden="true"><LiveIcon name="sparkles" /></span>
                <div class="fc-agent-body">
                  <FinecutJobFeedbackCard
                    :job="trailingRevisionJob"
                    :active-state="activeState"
                    :running="Boolean(runningJob)"
                    :is-revision="true"
                    :status-badge="unifiedStatus"
                    :title="agentReplyTitle"
                    :summary="agentReplySummary"
                    :progress-title="progressTitle"
                    :progress-step-display="progressStepDisplay"
                    :total-steps="PROGRESS_STAGE_NAMES.length"
                    :question-is-tool-failure="activeQuestionIsToolFailure"
                    :failed-tool-summary="activeFailedToolTrace?.summary || ''"
                    :can-unlock="canUnlockActiveJob"
                    :busy="busy"
                    :continuing-check="continuingCheck"
                    :show-steps="false"
                    @control="controlJob(trailingRevisionJob, $event)"
                    @recreate="startExtraWork"
                    @unlock="unlockJob = trailingRevisionJob"
                    @continue-overflow="continueAllowingDurationOverflow"
                    @continue-product-check="continueIgnoringProductCheck"
                    @focus-prompt="focusPromptEditor"
                  />
                </div>
              </div>
            </div>
          </div>

        <!-- 首次制作中 / 待确认 / 失败 / 已取消：全部在左侧单栏对话流与内联卡片完成 -->
        <div v-else-if="stageMode === 'progress' && activeJob" class="fc-session-feed fc-single-col">
          <div class="fc-prompt-bubble">
            <div>{{ activeJob.request.instructions || '按素材自动剪辑' }}</div>
            <div class="fc-bubble-meta">
              约 {{ activeJob.request.target_duration || 60 }}s · {{ activeJob.request.count }} 条 ·
              {{ MUSIC_LABELS[activeJob.request.music] || activeJob.request.music }} ·
              {{ activeSessionSources.length }} 段素材
            </div>
          </div>

          <div class="fc-agent-reply">
            <span class="fc-agent-avatar" aria-hidden="true"><LiveIcon name="sparkles" /></span>
            <div class="fc-agent-body">
              <FinecutJobFeedbackCard
                :job="activeJob"
                :active-state="activeState"
                :running="Boolean(runningJob)"
                :is-revision="false"
                :status-badge="unifiedStatus"
                :title="agentReplyTitle"
                :summary="agentReplySummary"
                :progress-title="progressTitle"
                :progress-step-display="progressStepDisplay"
                :total-steps="PROGRESS_STAGE_NAMES.length"
                :question-is-tool-failure="activeQuestionIsToolFailure"
                :failed-tool-summary="activeFailedToolTrace?.summary || ''"
                :can-unlock="canUnlockActiveJob"
                :busy="busy"
                :continuing-check="continuingCheck"
                :show-steps="true"
                @control="controlJob(activeJob, $event)"
                @recreate="startExtraWork"
                @unlock="unlockJob = activeJob"
                @continue-overflow="continueAllowingDurationOverflow"
                @continue-product-check="continueIgnoringProductCheck"
                @focus-prompt="focusPromptEditor"
              />
              <div v-if="activeSessionSources.length" class="fc-agent-thumbs">
                <div v-for="(src, idx) in activeSessionSources.slice(0, 4)" :key="src.id" class="fc-agent-thumb-item">
                  <img
                    loading="lazy"
                    :src="'/api/v1/assets/' + encodeURIComponent(src.id) + '/thumbnail'"
                    :alt="sourceName(src.id)"
                  />
                  <span class="fc-agent-thumb-tag">{{ idx ? `补充 ${idx}` : '主视频' }}</span>
                  <small class="truncate">{{ sourceName(src.id) }}</small>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- 准备态 / 另做一条：结构化素材清单 -->
        <div v-else class="fc-material-zone fc-single-col">
          <div class="fc-section-head">
            <span class="fc-section-label">
              {{ creating ? '本会话已选素材' : '本次素材' }}
              <span v-if="brief.sources.length" class="fc-muted font-normal">({{ brief.sources.length }}/8)</span>
            </span>
            <div class="flex items-center gap-1">
              <button
                type="button"
                class="ui-btn ui-btn-ghost ui-btn-xs"
                :disabled="busy || brief.sources.length >= 8"
                @click="filePicker?.click()"
              >
                <LiveIcon name="plus" />本地视频
              </button>
            </div>
          </div>

          <div class="fc-attachments">
            <article
              v-for="(src, idx) in brief.sources"
              :key="src.id"
              class="fc-file"
              :class="{ 'is-selected': isSplit && idx === selectedSourceIndex && stageMode === 'prepare' }"
              @click="selectedSourceIdx = idx"
            >
              <div class="flex items-center gap-2.5">
                <img
                  class="fc-thumb"
                  loading="lazy"
                  :src="'/api/v1/assets/' + encodeURIComponent(src.id) + '/thumbnail'"
                  :alt="sourceName(src.id)"
                />
                <div class="min-w-0 flex-1">
                  <div class="flex items-center gap-1.5">
                    <span class="ui-badge ui-badge-xs shrink-0" :class="idx ? 'ui-badge-neutral' : 'ui-badge-accent'">
                      {{ idx ? `补充 ${idx}` : '主视频' }}
                    </span>
                    <span class="truncate font-medium" :title="sourceName(src.id)">{{ sourceName(src.id) }}</span>
                  </div>
                  <div class="fc-file-meta">
                    <span>区间 {{ formatMillis(src.start) }} – {{ formatMillis(src.end) }}</span>
                    <span>·</span>
                    <span>原片 {{ formatSec(Math.floor(sourceDurationUs(src.id) / 1000)) }}s</span>
                  </div>
                </div>
                <button
                  type="button"
                  class="ui-btn ui-btn-soft ui-btn-xs shrink-0"
                  :disabled="!sourceAvailable(src.id)"
                  @click.stop="openSourceTrim(idx)"
                >
                  预览 / 裁剪
                </button>
                <button
                  v-if="idx || !sessionLocked"
                  type="button"
                  class="ui-btn ui-btn-ghost ui-btn-xs ui-btn-icon shrink-0"
                  :disabled="busy"
                  :aria-label="'移除' + sourceName(src.id)"
                  @click.stop="removeSource(idx)"
                >
                  <LiveIcon name="close" />
                </button>
              </div>

              <div v-if="!sourceAvailable(src.id)" class="text-error text-xs font-medium">
                原文件不可用，请恢复原件
              </div>
              <template v-else-if="checks[scopeKey(src)]">
                <div v-if="checks[scopeKey(src)].boundary != null" class="ui-alert ui-alert-warning">
                  <span>{{ formatSec(checks[scopeKey(src)].boundary!) }}s 附近提及换款词（仅供参考，可直接开剪）</span>
                  <button
                    v-if="checks[scopeKey(src)].boundary! >= src.start + 300"
                    type="button"
                    class="ui-btn ui-btn-soft ui-btn-xs shrink-0"
                    @click.stop="setRange(idx, 'end', formatSec(checks[scopeKey(src)].boundary!))"
                  >
                    截到此处
                  </button>
                </div>
                <div v-else class="fc-file-status">
                  <LiveIcon name="check" />{{ checks[scopeKey(src)].has_speech ? '已有本地转写，可直接开剪' : '可直接开剪' }}
                </div>
              </template>
              <button v-else-if="checkErrors[scopeKey(src)]" type="button" class="ui-btn ui-btn-secondary ui-btn-xs" @click.stop="checkSource(src)">
                重新核对本地转写
              </button>
              <div v-else class="fc-file-status fc-muted">正在检查所选范围…</div>
            </article>
          </div>

          <p class="m-0 text-xs fc-muted">
            主视频提供讲解与主画面，可继续添加同款补充镜头，点击「预览 / 裁剪」可按需截取有效区间。
          </p>
          <p v-if="importing" role="status" class="text-xs fc-muted truncate m-0">{{ importing }}</p>
          <p v-if="importError" role="alert" class="text-xs text-error m-0">{{ importError }}</p>
        </div>
      </div>

      <div class="fc-composer-dock" :class="{ 'is-centered': !isSplit }">
        <div class="fc-composer-inner fc-single-col">
        <div
          v-if="activeControllableJob"
          class="fc-run-dock"
          :class="{ 'is-paused': activeControllableJob.state === 'paused' }"
          role="region"
          aria-label="当前任务控制"
        >
          <div class="fc-run-dock-status">
            <span
              v-if="activeControllableJob.state !== 'paused'"
              class="ui-spinner ui-spinner-xs shrink-0"
              aria-hidden="true"
            ></span>
            <LiveIcon v-else name="pause" class="fc-run-dock-icon is-paused shrink-0" />
            <span class="truncate">{{ runDockStatusText }}</span>
          </div>
          <div class="fc-run-dock-actions">
            <button
              v-if="['queued', 'running'].includes(activeControllableJob.state)"
              type="button"
              class="ui-btn ui-btn-xs ui-btn-secondary"
              @click="controlJob(activeControllableJob, 'pause')"
            >
              <LiveIcon name="pause" />暂停
            </button>
            <button
              v-if="activeControllableJob.state === 'paused'"
              type="button"
              class="ui-btn ui-btn-primary ui-btn-xs"
              @click="controlJob(activeControllableJob, 'resume')"
            >
              <LiveIcon name="play" />恢复
            </button>
            <button
              v-if="['queued', 'running', 'paused', 'pause_requested'].includes(activeControllableJob.state)"
              type="button"
              class="ui-btn ui-btn-xs ui-btn-ghost-danger"
              @click="controlJob(activeControllableJob, 'cancel')"
            >
              <LiveIcon name="stop" />取消
            </button>
          </div>
        </div>
        <form
          class="fc-compose-capsule"
          :class="{ 'is-resizing': resizingComposer, 'is-highlighted': composerFlash }"
          autocomplete="off"
          novalidate
          @submit.prevent="submitPrompt"
          @keydown.enter="($event.target as HTMLElement).tagName === 'INPUT' && $event.preventDefault()"
        >
          <div
            class="fc-capsule-resize"
            role="separator"
            tabindex="0"
            aria-orientation="horizontal"
            aria-label="向上拖动调整输入框高度"
            title="向上拖动调整高度，双击恢复默认"
            @pointerdown="startComposerResize"
            @dblclick="resetComposerHeight"
            @keydown.up.prevent="nudgeComposerHeight(24)"
            @keydown.down.prevent="nudgeComposerHeight(-24)"
            @keydown.home.prevent="resetComposerHeight"
          >
            <span class="fc-capsule-resize-pill" aria-hidden="true"></span>
          </div>
          <div v-if="composerMode === 'create' && brief.sources.length" class="fc-capsule-product">
            <label for="fc-product-name" class="fc-product-label">
              {{ sessionLocked ? '商品（已锁定）' : '商品名称' }}
              <span v-if="!sessionLocked" class="text-error" aria-hidden="true">*</span>
            </label>
            <input
              id="fc-product-name"
              v-model="brief.product"
              autocomplete="off"
              class="ui-input fc-product-input"
              maxlength="200"
              placeholder="必填：商品名称，添加视频后自动识别"
              :disabled="busy || sessionLocked"
            />
          </div>

          <div class="fc-composer-input-wrap">
            <textarea
              ref="composerTextarea"
              v-model="prompt"
              rows="3"
              maxlength="2000"
              autocomplete="off"
              :style="composerHeight ? { height: `${composerHeight}px` } : undefined"
              :disabled="submitting || !!importing"
              :aria-label="composerMode === 'revise' ? '修改要求' : composerMode === 'stage-idea' ? '暂存下一版想法' : '剪辑要求'"
              :placeholder="
                composerMode === 'stage-idea'
                  ? '剪辑中可先记下修改想法，出片后将自动填入修改框…'
                  : composerMode === 'revise' && current
                    ? `基于 V${current.revision} 修改：直接告诉 Agent 想怎么改（画面、字幕、封面、文案都行），按 Ctrl+Enter 发送…`
                    : '说说你想怎么剪（可选），例如：开头突出上身效果，多展示面料与细节'
              "
              @keydown.ctrl.enter.prevent="submitPrompt"
              @keydown.meta.enter.prevent="submitPrompt"
            ></textarea>
          </div>

          <div class="fc-composer-bar">
            <div class="fc-composer-tools">
              <template v-if="composerMode === 'create'">
                <FinecutBriefParams
                  :active="props.active"
                  :brief="brief"
                  :busy="busy"
                  :cloud="cloud"
                  :model-hub="modelHub"
                  :settings-state="settingsState"
                  :library-tracks="libraryTracks"
                  :library-scanning="libraryScanning"
                  :library-error="libraryError"
                  :selected-library-track="selectedLibraryTrack"
                  :available-skills="availableSkills"
                  @open-cloud-settings="openCloudFinecutSettings"
                  @open-skills-manager="openFinecutSkillsManager"
                  @open-model-providers="session.openSettings('model-providers')"
                  @select-track="selectLibraryTrack"
                  @rescan-library="scanMusicLibrary(false)"
                />
              </template>
              <template v-else-if="composerMode === 'stage-idea'">
                <span class="text-xs fc-muted">
                  {{ stagedIdea.trim() ? '已输入下一版想法，不会影响本次剪辑' : '暂存想法仅保留在当前会话，不会影响本次剪辑' }}
                </span>
              </template>
              <template v-else>
                <button
                  ref="revisionMusicChipRef"
                  type="button"
                  class="param-chip fc-chip-compact"
                  :class="{ 'is-open': revisionMusicOpen, 'is-active': activeDraft.music !== 'keep' }"
                  :aria-expanded="revisionMusicOpen"
                  aria-controls="finecut-revision-music-popover"
                  :disabled="busy"
                  title="更换或导入本版配乐"
                  @click="toggleRevisionMusicPopover"
                >
                  <LiveIcon name="music" />
                  <strong class="truncate max-w-[78px]">{{ revisionMusicSummary }}</strong>
                  <span class="param-chip-caret" aria-hidden="true">▾</span>
                </button>

                <div
                  id="finecut-revision-music-popover"
                  ref="revisionMusicPopoverRef"
                  role="dialog"
                  aria-label="选择本版配乐"
                  class="workspace-popover param-popover ui-panel-overlay fc-param-popover"
                  :class="{ 'is-open': revisionMusicOpen, 'is-up': revisionMusicUp }"
                  :style="revisionMusicStyle"
                  :aria-hidden="!revisionMusicOpen"
                >
                  <div class="param-popover-body">
                    <div class="flex items-center justify-between gap-2 mb-2">
                      <span class="text-xs font-semibold text-base-content">本版配乐</span>
                      <button
                        type="button"
                        class="ui-btn ui-btn-ghost ui-btn-xs"
                        @click="revisionMusicOpen = false; openCloudFinecutSettings()"
                      >
                        管理曲库 →
                      </button>
                    </div>
                    <div class="grid grid-cols-2 gap-1.5">
                      <button
                        v-for="opt in REVISION_MUSIC_CHOICES"
                        :key="opt.id"
                        type="button"
                        class="ui-btn ui-btn-xs fc-music-choice"
                        :aria-pressed="activeDraft.music === opt.id"
                        :class="activeDraft.music === opt.id ? 'ui-btn-primary' : 'ui-btn-ghost'"
                        :disabled="busy"
                        @click="chooseRevisionMusic(opt.id)"
                      >
                        {{ opt.label }}
                      </button>
                    </div>
                    <div v-if="activeDraft.music === 'library'" class="mt-2.5 pt-2 border-t border-base-300/70">
                      <div v-if="!settingsState.music_dir" class="text-[11px] text-base-content/70 flex items-center justify-between gap-2">
                        <span>尚未配置本地音乐目录</span>
                        <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" @click="revisionMusicOpen = false; openCloudFinecutSettings()">
                          前往配置 →
                        </button>
                      </div>
                      <template v-else>
                        <div class="flex items-center justify-between gap-2 mb-1.5 text-[11px] text-base-content/65">
                          <span class="truncate">{{ settingsState.music_dir }}</span>
                          <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" :disabled="libraryScanning" @click="scanMusicLibrary(false)">
                            {{ libraryScanning ? '扫描中…' : '刷新' }}
                          </button>
                        </div>
                        <div v-if="libraryError" class="text-[11px] text-error mb-1">{{ libraryError }}</div>
                        <div v-if="libraryTracks.length" class="fc-track-list">
                          <button
                            v-for="track in libraryTracks"
                            :key="track.id"
                            type="button"
                            class="fc-track-item"
                            :class="{ 'is-selected': activeDraft.track === track.id }"
                            @click="selectLibraryTrack(track)"
                          >
                            <span class="truncate font-medium">{{ track.name || track.filename || track.id }}</span>
                            <span class="fc-muted shrink-0">
                              {{ libraryTrackDurationMs(track) != null ? formatMillis(libraryTrackDurationMs(track)!) : '-' }}
                              <template v-if="libraryTrackLoudness(track) != null">
                                · {{ libraryTrackLoudness(track)!.toFixed(1) }} dB
                              </template>
                            </span>
                          </button>
                        </div>
                        <p v-else class="m-0 text-[11px] text-base-content/60">未扫描到可用曲目，请检查目录或点击刷新。</p>
                      </template>
                    </div>
                  </div>
                </div>

                <button
                  type="button"
                  class="param-chip fc-chip-compact"
                  :disabled="busy"
                  title="在设置中配置精剪默认参数、本地音乐库与导出目录"
                  @click="revisionMusicOpen = false; openCloudFinecutSettings()"
                >
                  <LiveIcon name="settings" />
                  <strong>设置</strong>
                </button>
              </template>
            </div>
            <button
              v-if="composerMode === 'stage-idea'"
              type="submit"
              class="ui-btn ui-btn-soft ui-btn-sm"
              :disabled="!stagedIdea.trim()"
            >
              <LiveIcon name="plus" />
              <span>暂存想法</span>
            </button>
            <button
              v-else
              type="submit"
              class="ui-btn ui-btn-primary ui-btn-sm"
              title="按 Ctrl+Enter 快速提交"
              :disabled="busy || (composerMode === 'revise' ? (!prompt.trim() && activeDraft.music === 'keep') : !canStartCreate)"
            >
              <LiveIcon name="sparkles" />
              <span>{{ submitting ? '提交中' : composerMode === 'revise' ? '生成新版' : '开始剪辑' }}</span>
            </button>
          </div>
        </form>
        <p v-if="composerMode === 'create'" class="fc-billing-hint" :class="{ 'is-centered': !isSplit }">
          <LiveIcon name="info" />
          <span v-if="!brief.sources.length">先添加视频，也可以先写好剪辑要求；开始剪辑时将按服务商账单计费。</span>
          <span v-else>点击「开始剪辑」即授权本次云端处理（{{ effectiveFinecutModelLabel }}），费用按服务商账单按量结算。</span>
        </p>
        </div>
      </div>
      </div>
    </section>
    </template>

    <template #right>
    <section
      class="fc-column ui-panel fc-right"
      aria-label="剪辑结果"
    >
      <!-- 右侧仅展示结果标题栏（素材预览或成片预览，不显示进度、提示与任务控制） -->
      <header class="fc-header fc-stage-bar">
        <div class="fc-stage-title-wrap">
          <h2>
            <LiveIcon :name="rightStageMode === 'review' ? 'play' : 'video'" />
            <span class="truncate">
              <template v-if="rightStageMode === 'review' && current">
                {{ current.cut.title }}
              </template>
              <template v-else-if="rightStageMode === 'prepare' && selectedSource">
                素材预览 · {{ sourceName(selectedSource.id) }}
              </template>
            </span>
          </h2>
          <span v-if="rightStageMode === 'review' && current" class="ui-badge ui-badge-neutral ui-badge-xs shrink-0">
            作品 {{ currentWork?.index }} · V{{ current.revision }}
          </span>
        </div>

        <div class="fc-stage-actions">
          <button
            v-if="rightStageMode === 'prepare'"
            type="button"
            class="ui-btn ui-btn-secondary ui-btn-sm"
            title="收起右侧预览卡片"
            @click="collapseDetailPanel"
          >
            <LiveIcon name="collapse" /><span>收起</span>
          </button>
        </div>
      </header>

      <!-- 阶段 1B：准备态大素材预览与范围裁切 -->
      <div v-if="rightStageMode === 'prepare' && selectedSource" class="fc-prepare-stage">
        <div v-if="brief.sources.length > 1" class="fc-prepare-tabs" role="tablist" aria-label="切换预览素材">
          <button
            v-for="(src, idx) in brief.sources"
            :key="src.id"
            type="button"
            role="tab"
            class="fc-prepare-tab"
            :class="{ 'is-active': idx === selectedSourceIndex }"
            @click="selectedSourceIdx = idx"
          >
            <span>{{ idx ? `补充 ${idx}` : '主视频' }}</span>
            <small class="truncate max-w-[140px]">{{ sourceName(src.id) }}</small>
          </button>
        </div>

        <div class="fc-theater-stage fc-prepare-player">
          <video
            ref="sourcePlayer"
            :key="selectedSource.id"
            class="fc-video-frame"
            controls
            playsinline
            preload="metadata"
            :poster="'/api/v1/assets/' + encodeURIComponent(selectedSource.id) + '/thumbnail'"
            :src="'/api/v1/assets/' + encodeURIComponent(selectedSource.id) + '/media#t=' + selectedSource.start / 1000 + ',' + selectedSource.end / 1000"
            @timeupdate="onSourceTimeUpdate"
            @seeked="onSourceTimeUpdate"
          />
        </div>

        <fieldset :disabled="busy" class="fc-prepare-range-bar" :key="scopeKey(selectedSource) + rangeKey">
          <div class="fc-range-visual">
            <div class="fc-range-track" aria-hidden="true">
              <div
                class="fc-range-selection"
                :style="{
                  left: `${sourceRangePercent(selectedSource.start, selectedSource)}%`,
                  width: `${Math.max(1, sourceRangePercent(selectedSource.end, selectedSource) - sourceRangePercent(selectedSource.start, selectedSource))}%`,
                }"
              ></div>
              <div
                class="fc-range-playhead"
                :style="{ left: `${sourceRangePercent(sourceAtMs, selectedSource)}%` }"
              ></div>
              <div
                v-if="checks[scopeKey(selectedSource)]?.boundary != null"
                class="fc-range-boundary"
                :style="{ left: `${sourceRangePercent(checks[scopeKey(selectedSource)].boundary!, selectedSource)}%` }"
                :title="`疑似换款：${formatSec(checks[scopeKey(selectedSource)].boundary!)}s`"
              ></div>
            </div>
            <div class="fc-range-mark-actions">
              <span class="fc-muted tabular-nums text-xs">播放头 {{ formatMillis(sourceAtMs) }}</span>
              <div class="flex items-center gap-1.5 flex-wrap">
                <button type="button" class="ui-btn ui-btn-soft ui-btn-xs" @click="markSourcePoint('start')">
                  <LiveIcon name="pin" />设为入点
                </button>
                <button type="button" class="ui-btn ui-btn-soft ui-btn-xs" @click="markSourcePoint('end')">
                  <LiveIcon name="pin" />设为出点
                </button>
                <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" @click="resetSourceRange">
                  重置整段
                </button>
              </div>
            </div>
          </div>

          <div class="fc-source-range">
            <label class="fc-range-field">
              <span class="fc-muted">起 (秒)</span>
              <input
                type="number"
                step="0.001"
                min="0"
                autocomplete="off"
                class="ui-input ui-input-sm"
                :value="formatSec(selectedSource.start)"
                @change="setRange(selectedSourceIndex, 'start', ($event.target as HTMLInputElement).value)"
              />
            </label>
            <label class="fc-range-field">
              <span class="fc-muted">止 (秒)</span>
              <input
                type="number"
                step="0.001"
                min="0.3"
                autocomplete="off"
                class="ui-input ui-input-sm"
                :value="formatSec(selectedSource.end)"
                @change="setRange(selectedSourceIndex, 'end', ($event.target as HTMLInputElement).value)"
              />
            </label>
            <span class="fc-muted tabular-nums">
              有效 {{ formatMillis(selectedSource.end - selectedSource.start) }} / 原片 {{ formatSec(Math.floor(sourceDurationUs(selectedSource.id) / 1000)) }}s
            </span>
          </div>

          <div
            v-if="checks[scopeKey(selectedSource)]?.boundary != null"
            class="ui-alert ui-alert-warning"
          >
            <span>
              <LiveIcon name="alert" class="inline mr-1" />
              {{ formatSec(checks[scopeKey(selectedSource)].boundary!) }} 秒附近口播提及换款相关词（仅供参考，不影响开剪；如片尾确为下一款可点右侧截断）。
            </span>
            <button
              v-if="checks[scopeKey(selectedSource)].boundary! >= selectedSource.start + 300"
              type="button"
              class="ui-btn ui-btn-soft ui-btn-xs shrink-0"
              @click="setRange(selectedSourceIndex, 'end', formatSec(checks[scopeKey(selectedSource)].boundary!))"
            >
              截到此处
            </button>
          </div>
        </fieldset>
      </div>

      <!-- 阶段 3：出片预览与交付舞台 -->
      <div v-else-if="rightStageMode === 'review' && current && currentWork && activeJob" :key="activeJob.id + '-review'" class="fc-output">
        <div class="fc-theater-tabs">
          <div class="fc-pill-tabs" role="tablist" aria-label="成片预览切换">
            <SelectionSlider :selection="previewTab" />
            <button
              type="button"
              role="tab"
              class="fc-pill-tab"
              :class="{ 'is-active': previewTab === 'video' }"
              :aria-selected="previewTab === 'video'"
              @click="previewTab = 'video'"
            >
              <LiveIcon name="video" />9:16 成片
            </button>
            <button
              type="button"
              role="tab"
              class="fc-pill-tab"
              :class="{ 'is-active': previewTab === 'cover' }"
              :aria-selected="previewTab === 'cover'"
              @click="previewTab = 'cover'"
            >
              <LiveIcon name="image" />3:4 封面
            </button>
          </div>
          <div class="ml-auto flex items-center gap-2 shrink-0">
            <button
              v-if="previewTab === 'video'"
              type="button"
              class="ui-btn ui-btn-xs"
              :class="showDouyinSafeZone ? 'ui-btn-soft is-active' : 'ui-btn-secondary'"
              :aria-pressed="showDouyinSafeZone"
              title="叠加抖音 20:9 全面屏裁剪与带货界面遮挡参考线"
              @click="showDouyinSafeZone = !showDouyinSafeZone"
            >
              <span>抖音安全区</span>
            </button>
            <button
              type="button"
              class="ui-btn ui-btn-secondary ui-btn-xs"
              title="收起右侧详情卡片"
              @click="collapseDetailPanel"
            >
              <LiveIcon name="collapse" /><span>收起</span>
            </button>
          </div>
        </div>

        <div class="fc-output-main-host">
        <div
          class="fc-output-main"
          :class="{
            'is-video': previewTab === 'video',
            'is-cover': previewTab === 'cover',
          }"
        >
        <div class="fc-theater-wrapper">
          <div class="fc-theater-container">
            <div class="fc-theater-stage">
              <div class="fc-media-box">
                <video
                  :key="current.id"
                  ref="player"
                  class="fc-video-frame is-portrait"
                  :class="{ 'is-view-hidden': previewTab !== 'video' }"
                  :src="finecut.url(current.id, 'video')"
                  controls
                  playsinline
                  @loadedmetadata="onVideoLoadedMetadata"
                  @timeupdate="onVideoTimeUpdate"
                  @pause="onVideoPause"
                  @seeked="onVideoTimeUpdate"
                />
                <div
                  v-if="previewTab === 'video' && showDouyinSafeZone"
                  class="fc-safezone-overlay"
                  aria-hidden="true"
                >
                  <div class="fc-sz-crop-left" />
                  <div class="fc-sz-crop-right" />
                  <div class="fc-sz-top"><span>顶部状态 / 返回栏</span></div>
                  <div class="fc-sz-right-ui"><span>互动栏</span></div>
                  <div class="fc-sz-bottom"><span>底部文案 · 小黄车遮挡区</span></div>
                  <div class="fc-sz-frame"><span class="fc-sz-badge">抖音安全区</span></div>
                </div>
                <img
                  class="fc-cover-frame"
                  :class="{ 'is-view-hidden': previewTab !== 'cover' }"
                  :src="finecut.url(current.id, 'cover')"
                  :alt="current.cut.cover.title"
                />
              </div>
            </div>
          </div>
        </div>

        <!-- 右侧详情区：仅展示成片结果（发布文案、封面文案与交付按钮），过程与提示统一在左侧对话流 -->
        <aside class="fc-theater-sidebar" aria-label="发布文案与交付">
          <div class="fc-sidebar-scroll">
            <div class="fc-detail-pane">
              <div class="fc-publish-card">
                <div class="fc-publish-head">
                  <span class="text-xs font-semibold">推荐标题与文案</span>
                  <div class="flex gap-1">
                    <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" @click="copyPublish('title')">
                      {{ copiedKind === 'title' ? '已复制' : '仅标题' }}
                    </button>
                    <button type="button" class="ui-btn ui-btn-soft ui-btn-xs" @click="copyPublish('all')">
                      <LiveIcon name="copy" />{{ copiedKind === 'all' ? '已复制' : '全部复制' }}
                    </button>
                  </div>
                </div>
                <div class="fc-publish-title">{{ currentPublishTitle }}</div>
                <p v-if="current.cut.publish_body" class="fc-publish-body">{{ current.cut.publish_body }}</p>
                <div v-if="current.cut.hashtags?.length" class="fc-hashtag-row">
                  <span v-for="tag in current.cut.hashtags" :key="tag" class="fc-hashtag-pill">{{ tag }}</span>
                </div>
              </div>

              <div v-if="current.cut.cover" class="fc-cover-meta-card">
                <div class="fc-publish-head mb-1.5">
                  <span class="text-xs font-semibold">3:4 封面四层文案</span>
                  <div class="flex gap-1">
                    <button
                      v-if="canRedrawCoverBackdrop"
                      type="button"
                      class="ui-btn ui-btn-ghost ui-btn-xs"
                      :disabled="busy || !!runningJob"
                      title="保留当前实拍帧与封面文案，跳过规划模型直接重绘 AI 棚拍底图"
                      @click="submitRevision('cover_redraw', '重绘 3:4 封面 AI 棚拍底图')"
                    >
                      重绘底图
                    </button>
                    <button
                      type="button"
                      class="ui-btn ui-btn-soft ui-btn-xs"
                      :disabled="busy || !!runningJob"
                      title="轻量重新挑选封面实拍帧与排版，不重剪视频"
                      @click="submitRevision('cover', '重新挑选清晰实拍帧并优化 3:4 封面排版')"
                    >
                      换帧重做
                    </button>
                  </div>
                </div>
                <div class="fc-cover-layers">
                  <span v-if="current.cut.cover.brand_kicker">眉标：{{ current.cut.cover.brand_kicker }}</span>
                  <span v-if="current.cut.cover.headline || current.cut.cover.title">主标：{{ current.cut.cover.headline || current.cut.cover.title }}</span>
                  <span v-if="current.cut.cover.subheadline">副标：{{ current.cut.cover.subheadline }}</span>
                  <span v-if="current.cut.cover.caption_note">注记：{{ current.cut.cover.caption_note }}</span>
                </div>
              </div>

              <!-- 交付操作按钮组 -->
              <div class="fc-delivery-section">
                <div class="fc-delivery-actions">
                  <button
                    v-if="currentNeedsManualConfirm"
                    type="button"
                    class="ui-btn ui-btn-primary ui-btn-md fc-delivery-btn"
                    :disabled="confirmingBusy"
                    @click="openConfirmModal(current)"
                  >
                    <LiveIcon name="check" />
                    <span>人工核实后交接</span>
                  </button>
                  <button
                    v-else-if="currentCanHandoff"
                    type="button"
                    class="ui-btn ui-btn-primary ui-btn-md fc-delivery-btn"
                    @click="openHandoffModal"
                  >
                    <LiveIcon name="upload" />
                    <span>{{ isCurrentHandedOff ? '已交给发布助手' : '交给发布助手' }}</span>
                  </button>
                  <button
                    type="button"
                    class="ui-btn ui-btn-soft ui-btn-md fc-delivery-btn"
                    :disabled="exporting"
                    @click="openExportModal()"
                  >
                    <span v-if="exporting" class="ui-spinner ui-spinner-xs" aria-hidden="true"></span>
                    <LiveIcon v-else name="download" />
                    <span>{{ exporting ? '正在导出…' : '导出成片与封面' }}</span>
                  </button>
                </div>
              </div>
            </div>
          </div>
        </aside>
        </div>
        </div>

        <!-- 底部全宽横向可视化分镜条 -->
        <div v-if="current.cut.scenes?.length" class="fc-scene-strip-wrap">
          <div class="fc-scene-strip-head">
            <span class="text-xs font-semibold">分镜时间条（{{ current.cut.scenes.length }} 镜）</span>
            <span class="text-xs fc-muted">点击任意分镜可跳转预览</span>
          </div>
          <div class="fc-scene-strip" aria-label="分镜时间条">
            <button
              v-for="(scene, idx) in current.cut.scenes"
              :key="idx"
              type="button"
              class="fc-scene-pill"
              :class="{ 'is-active': currentScene?.index === idx, 'has-voice': !!scene.voice }"
              :style="{ flexGrow: Math.max(1, Math.round((scene.duration || 1000) / 500)) }"
              :title="sceneCaptionTexts(scene).join(' / ') || scene.evidence"
              @click="seekTo(currentScenes[idx]?.start || 0)"
            >
              <span class="fc-scene-pill-head">
                <strong>#{{ idx + 1 }} {{ formatMillis(currentScenes[idx]?.start || 0) }}</strong>
                <LiveIcon v-if="scene.voice" name="mic" />
              </span>
              <span class="fc-scene-pill-sub">{{ sceneLayoutLabel(scene.layout, scene.panels?.length) }}</span>
            </button>
          </div>
        </div>
      </div>
    </section>
    </template>
  </WorkspaceSplit>
    <div v-if="isSplit" class="fc-drawer-backdrop" aria-hidden="true" @click="collapseDetailPanel"></div>
    <!-- Keep the portal outside the resizable panes and their clipping contexts. -->
    <div ref="overlayPortal" class="ui-overlay-portal-host fc-overlay-host contents"></div>
    <FinecutActionModals
      :active="props.active"
      :pending="pending"
      :pending-scene-index="pendingScene ? pendingScene.index : null"
      :cloud="cloud"
      :submitting="submitting"
      :licensed="licensed"
      :music-labels="MUSIC_LABELS"
      :target-label="TARGET_LABELS[pending?.target || ''] || pending?.target || ''"
      :source-name="sourceName"
      :format-sec="formatSec"
      :handing="handing"
      :handing-busy="handingBusy"
      :confirming="confirming"
      :confirming-busy="confirmingBusy"
      :unlock-job="unlockJob"
      @close-auth="closeDialog()"
      @authorize="confirmAuthorize"
      @track-pick="onTrackPick"
      @update:licensed="licensed = $event"
      @close-handoff="closeHandoff($event)"
      @confirm-handoff="confirmHandoff"
      @close-confirm="closeConfirmModal()"
      @submit-confirm="submitConfirm"
      @close-unlock="unlockJob = null"
      @confirm-unlock="confirmUnlock"
    />

    <Transition name="app-popover">
      <div
        v-if="hoveredVersionTip"
        class="fc-version-hover-tip"
        role="tooltip"
        :style="hoveredVersionTip.style"
      >
        <strong>{{ hoveredVersionTip.title }}</strong>
        <p v-if="hoveredVersionTip.desc">{{ hoveredVersionTip.desc }}</p>
      </div>
    </Transition>

    <AppModal
      :open="props.active && exportModalOpen"
      title="导出成片与封面"
      aria-labelledby="fc-export-modal-title"
      body-class="fc-modal-scroll"
      :closable="!exportBusy"
      @close="closeExportModal"
    >
      <template #icon><LiveIcon name="download" /></template>
      <label class="fc-field">
        <span>导出标题</span>
        <input
          v-model="exportTitleDraft"
          type="text"
          maxlength="120"
          autocomplete="off"
          class="ui-input ui-input-sm w-full"
          placeholder="输入导出子文件夹与文件标题"
          :disabled="exportBusy"
          @keydown.enter.prevent="submitExportModal"
        />
      </label>
      <div class="fc-field">
        <span>导出文件夹</span>
        <div class="flex items-center gap-2">
          <input
            v-model="exportDirDraft"
            type="text"
            maxlength="500"
            autocomplete="off"
            class="ui-input ui-input-sm flex-1 min-w-0"
            placeholder="例如 D:\Exports\Finecut"
            :disabled="exportBusy"
            @keydown.enter.prevent="submitExportModal"
          />
          <button
            v-if="hasDesktopPicker"
            type="button"
            class="ui-btn ui-btn-soft ui-btn-sm shrink-0"
            :disabled="exportBusy"
            @click="pickExportDirForModal"
          >
            <LiveIcon name="folder" />选择文件夹
          </button>
        </div>
      </div>
      <p class="m-0 text-xs fc-muted">
        将在所选目录下自动新建以标题命名的独立子文件夹，保存 9:16 成片与 3:4 封面；下次导出将默认记住该文件夹。
      </p>
      <template #footer>
        <button type="button" class="ui-btn ui-btn-secondary ui-btn-sm" :disabled="exportBusy" @click="closeExportModal">
          取消
        </button>
        <button
          type="button"
          class="ui-btn ui-btn-primary ui-btn-sm"
          :disabled="exportBusy || !exportTitleDraft.trim() || !exportDirDraft.trim()"
          @click="submitExportModal"
        >
          <span v-if="exporting" class="ui-spinner ui-spinner-xs" aria-hidden="true"></span>
          {{ exporting ? '正在导出…' : '开始导出' }}
        </button>
      </template>
    </AppModal>
</template>