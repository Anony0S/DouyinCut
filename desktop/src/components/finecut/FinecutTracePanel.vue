<script setup lang="ts">
import { toolTraceLabel, type ToolTrace } from '../../services/finecut'

defineProps<{
  traces: ToolTrace[]
  running: boolean
  open: boolean
}>()

defineEmits<{
  'update:open': [value: boolean]
}>()
</script>

<template>
  <div v-if="traces.length" class="fc-trace-panel">
    <button
      type="button"
      class="fc-trace-toggle"
      :aria-expanded="open"
      @click="$emit('update:open', !open)"
    >
      <span class="flex items-center gap-2 min-w-0">
        <span v-if="running" class="loading loading-spinner loading-xs text-primary"></span>
        <span>
          {{
            running
              ? `Agent 正在主动看片与自检（已调用 ${traces.length} 次）`
              : `已完成 ${traces.length} 次主动看片与构图自检`
          }}
        </span>
      </span>
      <span class="text-xs fc-muted shrink-0">{{ open ? '收起过程' : '展开过程' }}</span>
    </button>
    <ul v-if="open" class="fc-trace-list">
      <li v-for="(trace, tIdx) in traces" :key="tIdx" class="fc-trace-item">
        <span class="badge badge-xs badge-soft" :class="trace.ok === false ? 'badge-error' : 'badge-primary'">
          {{ toolTraceLabel(trace.tool) }}
        </span>
        <span class="fc-trace-summary">{{ trace.summary }}</span>
        <span class="fc-trace-meta">
          <span v-if="trace.cached" class="badge badge-xs badge-ghost">缓存</span>
          <span>{{ trace.ms }}ms</span>
        </span>
      </li>
    </ul>
  </div>
</template>
