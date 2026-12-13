import { computed, nextTick, onUnmounted, ref, watch, type Ref } from 'vue'
import type { TranscriptSentence } from '../stores/project'

type Row = { line: TranscriptSentence; index: number; selected: boolean }
const estimate = 84
const gap = 6

function rowAt(offsets: number[], y: number) {
  let low = 0, high = offsets.length - 1
  while (low + 1 < high) {
    const mid = (low + high) >>> 1
    if (offsets[mid] <= y) low = mid
    else high = mid
  }
  return low
}

export function useTranscriptWindow(box: Ref<HTMLElement | null>, rows: Ref<Row[]>) {
  const scroll = ref(0), viewport = ref(0), revision = ref(0)
  let width = 0
  let heights = new WeakMap<TranscriptSentence, number>()
  const offsets = computed(() => {
    void revision.value
    const result = [0]
    for (const { line } of rows.value) {
      result.push(result[result.length - 1] + (heights.get(line) ?? estimate) + gap)
    }
    return result
  })
  // A pixel scroll inside the same window need not rerender the workspace.
  const buffer = computed(() => Math.max(viewport.value, 480))
  const firstRow = computed(() => rowAt(offsets.value, scroll.value - buffer.value))
  const endRow = computed(() => Math.min(rows.value.length,
    rowAt(offsets.value, scroll.value + viewport.value + buffer.value) + 1))
  const range = computed(() => {
    const prefix = offsets.value
    const start = firstRow.value, end = endRow.value
    return {
      items: rows.value.slice(start, end),
      style: {
        paddingTop: prefix[start] + 'px',
        paddingBottom: (prefix[rows.value.length] - prefix[end]) + 'px',
        gap: gap + 'px',
      },
    }
  })

  let pendingScroll: HTMLElement | null = null
  function onScroll() {
    pendingScroll = null
    scroll.value = box.value?.scrollTop ?? 0
  }

  // Measure a whole batch before changing the spacers. Keep the first visible
  // sentence at the same pixel when wrapped rows above it change height.
  function measure() {
    const el = box.value
    if (!el) return
    const old = offsets.value
    // A spacer update can change the window and trigger another post-flush
    // measurement before nextTick. Accumulate against the pending position.
    const y = pendingScroll === el ? scroll.value : el.scrollTop
    const anchor = rowAt(old, y)
    const items = range.value.items
    viewport.value = el.clientHeight
    let changed = width !== el.clientWidth
    if (changed) {
      width = el.clientWidth
      heights = new WeakMap()
    }
    const nodes = el.querySelectorAll<HTMLElement>('.roughcut-asr-item')
    nodes.forEach((node, i) => {
      const row = items[i]
      const height = node.getBoundingClientRect().height
      if (row && height && heights.get(row.line) !== height) {
        heights.set(row.line, height)
        changed = true
      }
    })
    if (!changed) return
    revision.value++
    const delta = offsets.value[anchor] - old[anchor]
    if (delta) {
      scroll.value = y + delta
      if (pendingScroll === el) return
      pendingScroll = el
      void nextTick(() => {
        if (el === box.value && pendingScroll === el) {
          el.scrollTop = scroll.value
          onScroll()
        }
      })
    }
  }

  let observer: ResizeObserver | undefined
  watch([box, firstRow, endRow, rows], () => {
    observer?.disconnect()
    const el = box.value
    if (!el) return
    observer ??= new ResizeObserver(measure)
    observer.observe(el)
    el.querySelectorAll('.roughcut-asr-item').forEach(node => observer!.observe(node))
    measure()
  }, { flush: 'post' })
  watch(box, onScroll, { flush: 'post' })
  onUnmounted(() => observer?.disconnect())

  async function locate(first: number, last: number, smooth: boolean, current: () => boolean) {
    const el = box.value
    if (!el || !rows.value[first]) return
    const target = () => {
      const prefix = offsets.value
      const height = prefix[last + 1] - prefix[first] - gap
      return prefix[first] + 3 - (height <= el.clientHeight * 0.72
        ? (el.clientHeight - height) / 2 : Math.max(16, el.clientHeight * 0.2))
    }
    if (Math.abs(target() - el.scrollTop) > el.clientHeight) {
      // Bring distant rows into the measured window before centering.
      el.scrollTop = target()
      onScroll()
      await nextTick()
      await nextTick()
    }
    if (current() && box.value === el && rows.value[last]) {
      el.scrollTo({ top: target(), behavior: smooth ? 'smooth' : 'auto' })
      onScroll()
    }
  }
  return { range, onScroll, locate }
}
