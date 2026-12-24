<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { toolTraceLabel, type Run } from '../../services/finecut'
import LiveIcon from '../live/LiveIcon.vue'

const props = withDefaults(defineProps<{
  job?: Run | null
  running?: boolean
  defaultOpen?: boolean
  statusLabel?: string
  hideLeadSpinner?: boolean
}>(), {
  job: null,
  running: false,
  defaultOpen: false,
  statusLabel: '',
  hideLeadSpinner: false,
})

const open = ref(props.defaultOpen)
let userToggled = false

watch(
  () => props.running,
  (isRunning) => {
    if (!userToggled) open.value = isRunning || props.defaultOpen
  },
)

function toggle() {
  userToggled = true
  open.value = !open.value
}

const rawEvents = computed(() => props.job?.history.events || [])
const traces = computed(() => props.job?.history.tool_traces || [])
const usage = computed(() => props.job?.history.usage || [])

// When structured tool_traces are displayed below, drop mirrored "看片工具 · ..." / "精剪工具 · ..." lines
// from the phase timeline so each tool invocation is only rendered once.
const TOOL_EVENT_PREFIX = /^(?:看片工具|精剪工具)\s*·/
const events = computed(() => {
  if (!traces.value.length) return rawEvents.value
  return rawEvents.value.filter((ev) => !TOOL_EVENT_PREFIX.test(ev.label))
})

const hasProcess = computed(
  () => rawEvents.value.length > 0 || traces.value.length > 0 || usage.value.length > 0 || props.running,
)

const totalMs = computed(() => usage.value.reduce((acc, u) => acc + (u.ms || 0), 0))
const totalInput = computed(() => usage.value.reduce((acc, u) => acc + (u.input || 0), 0))
const totalOutput = computed(() => usage.value.reduce((acc, u) => acc + (u.output || 0), 0))

function formatDuration(ms: number): string {
  if (!ms || ms <= 0) return ''
  if (ms < 1000) return `${Math.round(ms)}ms`
  return `${(ms / 1000).toFixed(1)}s`
}

function formatTokens(n: number): string {
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`
  return String(n)
}

function formatClock(epoch: number): string {
  if (!epoch) return ''
  return new Date(epoch * 1000).toLocaleTimeString('zh-CN', { hour12: false })
}

const hasFailedTrace = computed(() => traces.value.some((t) => t.ok === false))

const tone = computed<'running' | 'ok' | 'warn' | 'err'>(() => {
  if (props.running) return 'running'
  const st = props.job?.state || ''
  if (st === 'failed') return 'err'
  if (props.job?.history.question && hasFailedTrace.value) return 'err'
  if (st === 'paused' || st === 'cancelled' || props.job?.history.question) return 'warn'
  return 'ok'
})

const summaryHeadline = computed(() => {
  const metaParts: string[] = []
  if (events.value.length) metaParts.push(`${events.value.length} 步`)
  if (traces.value.length) metaParts.push(`${traces.value.length} 次工具`)
  const dur = formatDuration(totalMs.value)
  if (dur) metaParts.push(dur)

  if (props.running) {
    // When expanded, avoid echoing the latest timeline row right above itself.
    if (open.value) {
      return metaParts.length ? `执行过程 · ${metaParts.join(' · ')}` : '执行过程'
    }
    const last = rawEvents.value[rawEvents.value.length - 1]?.label
    return last || props.statusLabel || '正在分析素材并编排剪辑…'
  }
  const parts: string[] = []
  if (props.statusLabel && !open.value) parts.push(props.statusLabel)
  else if (open.value) parts.push('执行过程')
  else if (tone.value === 'err') parts.push('执行失败')
  else if (tone.value === 'warn') parts.push(props.job?.history.question ? '待确认' : '已停止')
  else parts.push('已完成过程')

  parts.push(...metaParts)
  return parts.join(' · ')
})
</script>

<template>
  <div v-if="hasProcess" class="fc-chat-proc" :class="[`is-${tone}`, { 'is-open': open }]">
    <button
      type="button"
      class="fc-chat-proc-toggle"
      :aria-expanded="open"
      @click="toggle"
    >
      <span v-if="!(tone === 'running' && hideLeadSpinner)" class="fc-chat-proc-lead" aria-hidden="true">
        <span v-if="tone === 'running'" class="loading loading-spinner loading-xs text-primary"></span>
        <LiveIcon v-else-if="tone === 'ok'" name="check" />
        <LiveIcon v-else name="alert" />
      </span>
      <span class="fc-chat-proc-summary truncate">{{ summaryHeadline }}</span>
      <span class="fc-chat-proc-caret" aria-hidden="true">▸</span>
    </button>

    <div v-if="open" class="fc-chat-proc-body">
      <ol v-if="events.length" class="fc-chat-timeline">
        <li
          v-for="(ev, idx) in events"
          :key="idx"
          :class="{ 'is-latest': running && idx === events.length - 1 }"
        >
          <span class="fc-chat-dot" aria-hidden="true"></span>
          <span class="fc-chat-time">{{ formatClock(ev.time) }}</span>
          <span class="fc-chat-text">{{ ev.label }}</span>
        </li>
      </ol>

      <div v-if="traces.length" class="fc-chat-traces">
        <div class="fc-chat-subhead">工具调用</div>
        <ul class="fc-chat-trace-list">
          <li v-for="(trace, tIdx) in traces" :key="tIdx" class="fc-chat-trace-row">
            <span
              class="fc-chat-trace-tag"
              :class="trace.ok === false ? 'is-err' : ''"
            >
              {{ toolTraceLabel(trace.tool) }}
            </span>
            <span class="fc-chat-trace-msg">{{ trace.summary }}</span>
            <span class="fc-chat-trace-meta">
              <span v-if="trace.cached" class="fc-chat-cached">缓存</span>
              <span>{{ trace.ms }}ms</span>
            </span>
          </li>
        </ul>
      </div>

      <div v-if="usage.length" class="fc-chat-usage">
        <span>{{ usage.length }} 次调用</span>
        <span v-if="totalInput || totalOutput">
          输入 {{ formatTokens(totalInput) }} / 输出 {{ formatTokens(totalOutput) }}
        </span>
        <span v-if="totalMs">{{ formatDuration(totalMs) }}</span>
      </div>
    </div>
  </div>
</template>
