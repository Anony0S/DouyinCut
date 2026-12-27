<script setup lang="ts">
import { onActivated, onMounted, onUnmounted, ref, watch } from 'vue'

const props = defineProps<{
  selection: unknown
  vertical?: boolean
  fullWidth?: boolean
  layout?: unknown
}>()
const slider = ref<HTMLElement>()
let observer: ResizeObserver | undefined
let resizeFrame = 0
let previousRow: number | undefined

function position(animate = false) {
  const mark = slider.value
  const group = mark?.parentElement
  if (!mark || !group) return
  const button = group.querySelector<HTMLElement>('button[aria-current="page"], button[aria-selected="true"], button[aria-pressed="true"], [role="button"][aria-pressed="true"]')
  if (!button) {
    mark.hidden = true
    previousRow = undefined
    return
  }

  // Keep the last selection painted while a hidden WebView has no layout.
  if (!button.offsetWidth || !button.offsetHeight) return

  // Offset coordinates follow CSS zoom and scrolling, including the sidebar tooltip wrapper.
  let x = 0
  let y = 0
  for (let node: HTMLElement | null = button; node && node !== group; node = node.offsetParent as HTMLElement | null) {
    x += node.offsetLeft
    y += node.offsetTop
    if (node !== button) {
      x += node.clientLeft
      y += node.clientTop
    }
  }
  const transform = `translate3d(${x}px, ${y}px, 0)`
  const width = props.fullWidth ? '100%' : `${button.offsetWidth}px`
  const height = `${button.offsetHeight}px`
  const style = mark.style
  if (!mark.hidden && style.transform === transform && style.width === width && style.height === height) return
  // A wrapped filter row should not sweep diagonally across unrelated options.
  mark.classList.toggle('is-sliding', animate && previousRow !== undefined && (props.vertical || previousRow === y))
  mark.hidden = false
  Object.assign(style, { transform, width, height })
  previousRow = y
}

function schedulePosition() {
  if (typeof requestAnimationFrame !== 'function') {
    position()
    return
  }
  if (resizeFrame) return
  resizeFrame = requestAnimationFrame(() => {
    resizeFrame = 0
    position()
  })
}

function onTransitionEnd(event: TransitionEvent) {
  if (event.propertyName === 'transform') {
    slider.value?.classList.remove('is-sliding')
  }
}

onMounted(() => {
  const group = slider.value?.parentElement
  if (!group) return
  position()
  observer = new ResizeObserver(schedulePosition)
  observer.observe(group)
  // Dynamic lists signal changes through layout instead of observing every row.
  if (props.layout === undefined) {
    for (const button of group.querySelectorAll('button')) observer.observe(button)
  }
})
onActivated(() => {
  position(false)
})
watch([() => props.selection, () => props.layout], ([selection], [previous]) => {
  // Refreshing the rows can coincide with selecting a new recording session.
  // Only a change of selection should animate, never a layout update alone.
  position(selection !== previous)
}, { flush: 'post' })
onUnmounted(() => {
  if (resizeFrame && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(resizeFrame)
    resizeFrame = 0
  }
  observer?.disconnect()
})
</script>

<template>
  <span ref="slider" class="selection-slider" aria-hidden="true" @transitionend="onTransitionEnd" />
</template>
