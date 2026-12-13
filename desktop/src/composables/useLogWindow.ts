import { computed, nextTick, onUnmounted, ref, watch, type Ref } from 'vue'

// Measure wrapped lines in small batches. Offscreen batches keep their last
// height as an estimate while the sidebar changes the available width.
const batchSize = 24
const estimatedLineHeight = 24
const overscan = 900

export function useLogWindow<T>(viewer: Ref<HTMLElement | undefined>, rows: Ref<T[]>) {
  const heights = new Map<number, number>()
  const revision = ref(0)
  const top = ref(0)
  const viewport = ref(0)
  const pinned = ref(true)
  const offsets = computed(() => {
    void revision.value
    const count = rows.value.length
    const result = [0]
    for (let i = 0; i < count; i += batchSize) {
      const estimate = Math.min(batchSize, count - i) * estimatedLineHeight
      result.push(result[result.length - 1] + (heights.get(i) ?? estimate))
    }
    return result
  })
  function batchAt(y: number) {
    const end = offsets.value.findIndex(offset => offset > y)
    return Math.max(0, end < 0 ? offsets.value.length - 2 : end - 1)
  }
  const total = computed(() => offsets.value.at(-1) ?? 0)
  const y = computed(() => pinned.value ? total.value - viewport.value : top.value)
  const first = computed(() => batchAt(y.value - overscan))
  const end = computed(() => batchAt(y.value + viewport.value + overscan) + 1)
  const batches = computed(() => {
    const result = []
    for (let i = first.value * batchSize; i < end.value * batchSize && i < rows.value.length; i += batchSize) {
      result.push({ start: i, items: rows.value.slice(i, i + batchSize) })
    }
    return result
  })
  // Separate spacers let the browser anchor to a real visible line while
  // batches enter above it. Changing an ancestor's padding disables anchoring.
  const leading = computed(() => offsets.value[first.value])
  const trailing = computed(() => total.value - (offsets.value[end.value] ?? 0))

  function onScroll() {
    const el = viewer.value
    if (!el?.clientHeight) return
    // Width changes can wrap more lines before the next ResizeObserver
    // callback. A larger scrollHeight alone isn't the reader scrolling up.
    pinned.value = (pinned.value && el.scrollTop >= top.value) ||
      el.scrollHeight - el.clientHeight - el.scrollTop <= 2
    top.value = el.scrollTop
  }

  function measure() {
    const el = viewer.value
    if (!el?.clientHeight) return
    viewport.value = el.clientHeight
    let changed = false
    el.querySelectorAll<HTMLElement>('.logs-batch').forEach(node => {
      const start = Number(node.dataset.start)
      // offsetHeight uses the same CSS pixels as scrollTop, including with UI zoom.
      const height = node.offsetHeight
      if (height && heights.get(start) !== height) {
        heights.set(start, height)
        changed = true
      }
    })
    if (changed) revision.value++
    // A scrollTop write during wheel inertia cancels it. Only drive the
    // viewport ourselves when following the tail.
    if (!pinned.value) return
    void nextTick(() => {
      if (!pinned.value || el !== viewer.value || !el.clientHeight) return
      el.scrollTop = el.scrollHeight
      top.value = el.scrollTop
    })
  }

  let observer: ResizeObserver | undefined
  watch([viewer, batches], () => {
    observer?.disconnect()
    const el = viewer.value
    if (!el) return
    observer ??= new ResizeObserver(measure)
    observer.observe(el)
    el.querySelectorAll('.logs-batch').forEach(node => observer!.observe(node))
    measure()
  }, { flush: 'post' })
  onUnmounted(() => observer?.disconnect())

  function reset(atEnd: boolean) {
    heights.clear()
    revision.value++
    pinned.value = atEnd
    top.value = 0
    if (!atEnd && viewer.value) viewer.value.scrollTop = 0
  }

  async function locate(row: number) {
    const batch = Math.floor(row / batchSize)
    if (batch >= first.value && batch < end.value) return
    pinned.value = false
    top.value = offsets.value[batch]
    await nextTick()
    if (viewer.value) viewer.value.scrollTop = top.value
  }

  function restore() {
    const el = viewer.value
    if (el) el.scrollTop = pinned.value ? el.scrollHeight : top.value
  }

  return { batches, leading, trailing, onScroll, reset, locate, pinned, restore }
}
