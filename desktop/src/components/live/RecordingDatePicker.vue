<script setup lang="ts">
import { computed, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue'
import AppButton from '../ui/AppButton.vue'

type CalendarDateElement = HTMLElement & {
  value: string
  getDayParts?: (date: Date) => string
}

const props = defineProps<{
  value: string
  max: string
  disabled: boolean
  loadDates?: (window: { start: number; end: number }) => Promise<string[]>
  cacheVersion?: number
}>()
const emit = defineEmits<{ change: [date: string] }>()
const dropdown = ref<HTMLDetailsElement>()
const trigger = ref<HTMLElement>()
const calendar = ref<CalendarDateElement>()
const open = ref(false)
const visibleMonth = ref('')
const monthDates = ref<Record<string, string[]>>({})
const loadedMonths = new Set<string>()
const pendingMonths = new Set<string>()
let requestGeneration = 0

function formatUtcDate(date: Date) {
  return `${String(date.getUTCFullYear()).padStart(4, '0')}-${String(date.getUTCMonth() + 1).padStart(2, '0')}-${String(date.getUTCDate()).padStart(2, '0')}`
}

function activeMonth() {
  const source = props.value || props.max
  return /^\d{4}-\d{2}/.test(source) ? source.slice(0, 7) : ''
}

function monthWindow(yearMonth: string) {
  const [yearText, monthText] = yearMonth.split('-')
  const year = Number(yearText)
  const month = Number(monthText)
  const start = new Date(year, month - 1, 1, 0, 0, 0, 0)
  const end = new Date(year, month, 1, 0, 0, 0, 0)
  return { start: start.getTime() / 1000, end: end.getTime() / 1000 }
}

const recordedDates = computed(() => {
  const dates = new Set<string>()
  for (const list of Object.values(monthDates.value)) {
    for (const item of list) dates.add(item)
  }
  return dates
})

const dayParts = computed(() => {
  const dates = recordedDates.value
  return (date: Date) => (dates.has(formatUtcDate(date)) ? 'recorded' : '')
})

watch([dayParts, calendar], ([fn, el]) => {
  if (el) el.getDayParts = fn
}, { immediate: true })

async function ensureMonthLoaded(yearMonth: string, force = false) {
  if (!props.loadDates || !/^\d{4}-\d{2}$/.test(yearMonth)) return
  if (!force && (loadedMonths.has(yearMonth) || pendingMonths.has(yearMonth))) return
  if (pendingMonths.has(yearMonth)) return
  const generation = requestGeneration
  pendingMonths.add(yearMonth)
  try {
    const dates = await props.loadDates(monthWindow(yearMonth))
    if (generation !== requestGeneration) return
    monthDates.value = { ...monthDates.value, [yearMonth]: dates }
    loadedMonths.add(yearMonth)
  } catch {
    // Recording markers are a visual hint; failures must not block date selection.
  } finally {
    pendingMonths.delete(yearMonth)
  }
}

watch(() => props.value, () => {
  const month = activeMonth()
  if (month) visibleMonth.value = month
}, { immediate: true })

watch(() => props.cacheVersion, () => {
  requestGeneration++
  loadedMonths.clear()
  pendingMonths.clear()
  monthDates.value = {}
  if (open.value) void ensureMonthLoaded(visibleMonth.value || activeMonth(), true)
})

function close(restoreFocus = false) {
  if (dropdown.value) dropdown.value.open = false
  open.value = false
  if (restoreFocus) trigger.value?.focus()
}
function changeDate(event: Event) {
  const el = event.target as CalendarDateElement
  const date = el.value
  // Keep the applied value until the page successfully loads the new window.
  el.value = props.value || props.max
  if (props.disabled || !date || date > props.max) return
  close(true)
  emit('change', date)
}
function onFocusDay(event: Event) {
  const detail = (event as CustomEvent<Date | string>).detail
  if (!detail) return
  const month = detail instanceof Date
    ? formatUtcDate(detail).slice(0, 7)
    : typeof detail === 'string' && /^\d{4}-\d{2}/.test(detail) ? detail.slice(0, 7) : ''
  if (!month) return
  visibleMonth.value = month
  if (open.value) void ensureMonthLoaded(month)
}
function clear() {
  if (props.disabled) return
  close(true)
  emit('change', '')
}
function toggle() {
  if (props.disabled && dropdown.value?.open) close()
  open.value = dropdown.value?.open ?? false
  if (open.value) {
    const month = visibleMonth.value || activeMonth()
    if (month) {
      visibleMonth.value = month
      void ensureMonthLoaded(month, true)
    }
  }
}
function outside(event: PointerEvent) {
  if (open.value && !dropdown.value?.contains(event.target as Node)) close()
}
function escape(event: KeyboardEvent) {
  if (event.key === 'Escape' && open.value) {
    event.preventDefault()
    close(true)
  }
}
onMounted(() => {
  window.addEventListener('pointerdown', outside)
  window.addEventListener('keydown', escape)
})
onDeactivated(() => close())
onUnmounted(() => {
  window.removeEventListener('pointerdown', outside)
  window.removeEventListener('keydown', escape)
})
</script>

<template>
  <details ref="dropdown" class="ui-dropdown ui-dropdown-end ui-dropdown-bottom" @toggle="toggle">
    <summary ref="trigger" class="ui-btn ui-btn-secondary ui-btn-sm date-picker-trigger" aria-label="录制日期"
      :aria-expanded="open" :aria-disabled="disabled" :tabindex="disabled ? -1 : undefined"
      @click="disabled && $event.preventDefault()">
      {{ value || max }}
      <span aria-hidden="true">▾</span>
    </summary>
    <div class="ui-dropdown-content recording-calendar z-50 mt-2 w-max max-w-[calc(100vw-2rem)] p-2"
      :inert="disabled || undefined" :aria-busy="disabled">
      <calendar-date ref="calendar" class="ui-calendar" aria-label="录制日期" locale="zh-CN"
        :value="value || max" :max="max" :focused-date="value || max" :first-day-of-week="1"
        :getDayParts="dayParts" @change="changeDate" @focusday="onFocusDay">
        <span slot="previous" aria-label="上个月">‹</span>
        <span slot="next" aria-label="下个月">›</span>
        <calendar-month />
      </calendar-date>
      <div class="border-t border-base-300 pt-2 text-right">
        <AppButton variant="ghost" size="sm" :disabled="disabled || !value"
          aria-label="清空日期" @click="clear">清空日期</AppButton>
      </div>
    </div>
  </details>
</template>
