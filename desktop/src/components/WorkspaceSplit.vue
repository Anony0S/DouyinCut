<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, useId, watch } from 'vue'
import { getCachedWorkspaceLayout, preloadWorkspaceLayout, workspaceLayoutApi } from '../services/layout'

// The packaged workbench is served from a new loopback port on every launch, so WebView
// storage (scoped to that origin) does not survive a restart. Widths are saved with the
// work directory instead. `rememberedByKey` keeps each split pane across page visits.
const rememberedByKey: Record<'roughcut' | 'finecut', number | null | undefined> = {
  roughcut: undefined,
  finecut: undefined,
}
const rememberedRatioByKey: Record<'roughcut' | 'finecut', number | null | undefined> = {
  roughcut: undefined,
  finecut: undefined,
}
let saving: Promise<unknown> = Promise.resolve()

const props = withDefaults(defineProps<{
  storageKey?: 'roughcut' | 'finecut'
  minLeft?: number
  minRight?: number
  defaultLeft?: number
  separatorWidth?: number
  gridClass?: string
  ariaLabel?: string
  single?: boolean
  proportional?: boolean
  defaultRatio?: number
}>(), {
  storageKey: 'roughcut',
  minLeft: 230,
  minRight: 360,
  defaultLeft: 280,
  separatorWidth: 16,
  gridClass: 'roughcut-grid',
  ariaLabel: '调整素材与预览卡片宽度',
  single: false,
  proportional: false,
  defaultRatio: 0.36,
})

function initialSavedWidth(): number | null {
  const remembered = rememberedByKey[props.storageKey]
  const raw = remembered !== undefined
    ? remembered
    : (props.storageKey === 'finecut'
        ? getCachedWorkspaceLayout()?.finecut_left_width
        : getCachedWorkspaceLayout()?.left_width)
  return raw != null && Number.isFinite(raw) && raw >= props.minLeft ? raw : null
}

const root = ref<HTMLDivElement | null>(null), left = ref<HTMLDivElement | null>(null)
const width = ref<number | null>(initialSavedWidth()), available = ref(0), stacked = ref(false), dragging = ref(false)
const ratio = ref<number | null>(rememberedRatioByKey[props.storageKey] ?? null)
const id = useId()
const trackSpace = computed(() => Math.max(0, available.value - props.separatorWidth))
const maximumLeft = computed(() =>
  available.value > 0
    ? Math.max(props.minLeft, available.value - props.minRight - props.separatorWidth)
    : Number.POSITIVE_INFINITY,
)
const boundedWidth = computed(() => {
  if (props.proportional && trackSpace.value > 0) {
    const effectiveRatio = ratio.value ?? props.defaultRatio
    return Math.min(maximumLeft.value, Math.max(props.minLeft, trackSpace.value * effectiveRatio))
  }
  return Math.min(maximumLeft.value, Math.max(props.minLeft, width.value ?? defaultWidth()))
})
const rightRendered = ref(!props.single)
const splitPhase = ref<'single' | 'entering' | 'split' | 'leaving'>(props.single ? 'single' : 'split')
const leavingRightWidth = ref(0)
let animTimer: number | undefined
let animRaf1: number | undefined
let animRaf2: number | undefined

function cancelSplitAnim() {
  if (animTimer !== undefined && typeof window !== 'undefined') {
    window.clearTimeout(animTimer)
    animTimer = undefined
  }
  if (typeof cancelAnimationFrame === 'function') {
    if (animRaf1 !== undefined) cancelAnimationFrame(animRaf1)
    if (animRaf2 !== undefined) cancelAnimationFrame(animRaf2)
  }
  animRaf1 = undefined
  animRaf2 = undefined
}

function prefersReducedMotion() {
  return typeof window !== 'undefined'
    && typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

watch(
  () => props.single,
  (isSingle) => {
    cancelSplitAnim()
    measure()
    const canAnimate = !stacked.value
      && available.value > 0
      && typeof requestAnimationFrame === 'function'
      && !prefersReducedMotion()
    if (!canAnimate) {
      rightRendered.value = !isSingle
      splitPhase.value = isSingle ? 'single' : 'split'
      leavingRightWidth.value = 0
      return
    }
    if (!isSingle) {
      leavingRightWidth.value = 0
      rightRendered.value = true
      splitPhase.value = 'entering'
      animRaf1 = requestAnimationFrame(() => {
        animRaf1 = undefined
        animRaf2 = requestAnimationFrame(() => {
          animRaf2 = undefined
          splitPhase.value = 'split'
          measure()
        })
      })
    } else if (rightRendered.value) {
      const rightEl = root.value?.querySelector<HTMLElement>('.workspace-pane-right')
      const measured = rightEl?.getBoundingClientRect().width || Math.max(props.minRight, available.value - boundedWidth.value - props.separatorWidth)
      leavingRightWidth.value = Math.round(measured)
      splitPhase.value = 'leaving'
      animTimer = window.setTimeout(() => {
        animTimer = undefined
        rightRendered.value = false
        splitPhase.value = 'single'
        leavingRightWidth.value = 0
      }, 200)
    } else {
      splitPhase.value = 'single'
    }
  },
)

const rootStyle = computed(() => {
  if (stacked.value || props.single) return {}
  if (props.proportional) {
    const r = Number((ratio.value ?? props.defaultRatio).toFixed(6))
    const maxExpr = `max(${props.minLeft}px, calc(100% - ${props.minRight + props.separatorWidth}px))`
    return {
      '--workspace-left-width': `clamp(${props.minLeft}px, calc((100% - ${props.separatorWidth}px) * ${r}), ${maxExpr})`,
    }
  }
  return width.value === null ? {} : { '--workspace-left-width': `${boundedWidth.value}px` }
})

const rightPaneStyle = computed(() =>
  splitPhase.value === 'leaving' && leavingRightWidth.value > 0
    ? { width: `${leavingRightWidth.value}px` }
    : {},
)
let observer: ResizeObserver | undefined
let measureFrame = 0
let pointer: number | null = null, startX = 0, startWidth = 0
let handle: HTMLElement | null = null
let mounted = false, adjusted = false

function defaultWidth() {
  if (!root.value || typeof getComputedStyle !== 'function') return props.defaultLeft
  return Number.parseFloat(getComputedStyle(root.value).getPropertyValue('--workspace-default-left')) || props.defaultLeft
}
function syncRatioFromWidth() {
  if (!props.proportional || trackSpace.value <= 0) return
  if (ratio.value === null && width.value !== null) {
    const next = Math.min(0.85, Math.max(0.15, width.value / trackSpace.value))
    ratio.value = next
    rememberedRatioByKey[props.storageKey] = next
  }
}
function scheduleMeasure() {
  if (typeof requestAnimationFrame !== 'function') {
    measure()
    return
  }
  if (measureFrame) return
  measureFrame = requestAnimationFrame(() => {
    measureFrame = 0
    measure()
  })
}
function measure() {
  available.value = root.value?.clientWidth ?? 0
  stacked.value = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia('(max-width: 850px)').matches
    : false
  syncRatioFromWidth()
  if (stacked.value) finishDrag()
}
function remember() {
  const value = width.value === null && ratio.value === null ? null : Math.round(boundedWidth.value)
  adjusted = true
  rememberedByKey[props.storageKey] = value
  rememberedRatioByKey[props.storageKey] = ratio.value
  const saveFn = props.storageKey === 'finecut'
    ? () => workspaceLayoutApi.saveFinecutLeftWidth(value)
    : () => workspaceLayoutApi.save(value)
  // One request at a time, so a slow earlier save cannot overwrite a later width.
  saving = saving.then(saveFn).catch(() => { /* Still adjustable for this session. */ })
}
function restore(value: number | null | undefined) {
  width.value = value != null && Number.isFinite(value) && value >= props.minLeft ? value : null
  if (width.value === null) {
    ratio.value = null
    rememberedRatioByKey[props.storageKey] = null
  } else {
    syncRatioFromWidth()
  }
}
function setLeftWidth(nextPx: number) {
  const clamped = Math.min(maximumLeft.value, Math.max(props.minLeft, nextPx))
  width.value = clamped
  if (props.proportional && trackSpace.value > 0) {
    ratio.value = clamped / trackSpace.value
  }
}
function startDrag(event: PointerEvent) {
  if (event.button !== 0 || stacked.value || pointer !== null) return
  measure()
  pointer = event.pointerId; startX = event.clientX
  startWidth = left.value?.getBoundingClientRect().width ?? boundedWidth.value
  handle = event.currentTarget as HTMLElement
  if (handle?.setPointerCapture) {
    try { handle.setPointerCapture(pointer) } catch { /* fallback to window listeners */ }
  }
  dragging.value = true
  if (typeof window !== 'undefined') {
    window.addEventListener('pointermove', moveDrag)
    window.addEventListener('pointerup', endDrag)
    window.addEventListener('pointercancel', endDrag)
  }
  event.preventDefault()
}
function moveDrag(event: PointerEvent) {
  if (!dragging.value || event.pointerId !== pointer) return
  setLeftWidth(startWidth + event.clientX - startX)
}
function finishDrag() {
  const previous = pointer
  pointer = null; dragging.value = false
  if (typeof window !== 'undefined') {
    window.removeEventListener('pointermove', moveDrag)
    window.removeEventListener('pointerup', endDrag)
    window.removeEventListener('pointercancel', endDrag)
  }
  if (previous !== null && handle?.hasPointerCapture?.(previous)) {
    try { handle.releasePointerCapture(previous) } catch { /* ignore */ }
  }
  handle = null
  if (previous !== null) remember()
}
function endDrag(event: PointerEvent) {
  if (event.pointerId === pointer) finishDrag()
}
function resetWidth() { finishDrag(); width.value = null; ratio.value = null; remember() }
function resizeWithKey(event: KeyboardEvent) {
  if (stacked.value) return
  const step = event.shiftKey ? 50 : 20
  const actions: Record<string, number> = {
    ArrowLeft: boundedWidth.value - step, ArrowRight: boundedWidth.value + step,
    Home: props.minLeft, End: maximumLeft.value,
  }
  if (event.key === 'Enter') { event.preventDefault(); resetWidth(); return }
  if (!(event.key in actions)) return
  event.preventDefault()
  setLeftWidth(actions[event.key])
  remember()
}
onMounted(() => {
  mounted = true
  const cached = rememberedByKey[props.storageKey]
  if (cached !== undefined) restore(cached)
  else if (getCachedWorkspaceLayout()) {
    const layout = getCachedWorkspaceLayout()!
    const saved = props.storageKey === 'finecut' ? (layout.finecut_left_width ?? null) : layout.left_width
    rememberedByKey[props.storageKey] = saved
    restore(saved)
  } else {
    void preloadWorkspaceLayout().then(layout => {
      const saved = props.storageKey === 'finecut' ? (layout.finecut_left_width ?? null) : layout.left_width
      // An adjustment made while this was loading is newer than the saved width.
      if (rememberedByKey[props.storageKey] === undefined) rememberedByKey[props.storageKey] = saved
      if (mounted && !adjusted) restore(rememberedByKey[props.storageKey])
    }).catch(() => { /* Use the default width; the next visit reads it again. */ })
  }
  measure()
  if (typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(scheduleMeasure)
    if (root.value) observer.observe(root.value)
  }
  if (typeof window !== 'undefined') window.addEventListener('resize', scheduleMeasure)
})
onUnmounted(() => {
  mounted = false
  cancelSplitAnim()
  finishDrag()
  if (measureFrame && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(measureFrame)
    measureFrame = 0
  }
  observer?.disconnect()
  if (typeof window !== 'undefined') window.removeEventListener('resize', scheduleMeasure)
})
</script>

<template>
  <div
    ref="root"
    :class="[
      gridClass,
      {
        'is-resizing': dragging,
        'is-single': single,
        'is-entering': splitPhase === 'entering',
        'is-leaving': splitPhase === 'leaving',
      },
    ]"
    :style="rootStyle"
  >
    <div :id="`${id}-left`" ref="left" class="workspace-pane workspace-pane-left"><slot name="left"/></div>
    <div v-if="!single" class="workspace-splitter" role="separator" aria-orientation="vertical"
      :aria-label="ariaLabel" :aria-controls="`${id}-left ${id}-right`"
      :aria-valuemin="minLeft" :aria-valuemax="Number.isFinite(maximumLeft) ? Math.round(maximumLeft) : Math.max(minLeft, Math.round(boundedWidth))" :aria-valuenow="Math.round(boundedWidth)"
      :aria-valuetext="`左侧宽度 ${Math.round(boundedWidth)} 像素`" :tabindex="stacked ? -1 : 0"
      title="拖动调整左右宽度；双击恢复默认；方向键微调"
      @pointerdown="startDrag" @pointermove="moveDrag" @pointerup="endDrag" @pointercancel="endDrag"
      @dblclick="resetWidth" @keydown="resizeWithKey"><span/></div>
    <div v-if="rightRendered" :id="`${id}-right`" class="workspace-pane workspace-pane-right" :style="rightPaneStyle"><slot name="right"/></div>
  </div>
</template>
