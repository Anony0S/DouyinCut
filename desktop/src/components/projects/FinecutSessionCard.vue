<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { updatedTime, type UiStatusTone } from '../../presentation'
import type { ProjectSort } from '../../services/projects'
import { finecut, formatMillis, type Session } from '../../services/finecut'
import ConfirmPopover from '../ConfirmPopover.vue'
import LiveIcon from '../live/LiveIcon.vue'
import AppButton from '../ui/AppButton.vue'
import AppBadge from '../ui/AppBadge.vue'

const props = defineProps<{
  item: Session
  sort?: ProjectSort
  busy: boolean
  loading?: boolean
}>()

const emit = defineEmits<{
  open: [sessionId: string]
  delete: [sessionId: string]
}>()

const coverFailed = ref(false)
const thumbFailed = ref(false)

watch(
  () => [props.item.id, props.item.cover_version_id, props.item.asset_id],
  () => {
    coverFailed.value = false
    thumbFailed.value = false
  },
)

const coverUrl = computed(() =>
  props.item.cover_version_id && !coverFailed.value
    ? finecut.url(props.item.cover_version_id, 'cover')
    : '',
)

const thumbUrl = computed(() =>
  !coverUrl.value && props.item.asset_id && !thumbFailed.value
    ? `/api/v1/assets/${encodeURIComponent(props.item.asset_id)}/thumbnail`
    : '',
)

const effectiveState = computed(() => {
  const s = props.item.state
  if (props.item.has_question && (s === 'succeeded' || s === 'completed')) return 'needs_confirmation'
  return s
})

const isRunning = computed(() =>
  ['queued', 'running', 'pause_requested', 'cancel_requested'].includes(props.item.state),
)
const isPaused = computed(() => props.item.state === 'paused')
const isFailed = computed(() => props.item.state === 'failed')

const statusLabel = computed(() => {
  const labels: Record<string, string> = {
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
  return labels[effectiveState.value] || props.item.state
})

const statusTone = computed<UiStatusTone>(() => {
  return ({
    succeeded: 'success',
    completed: 'success',
    needs_confirmation: 'warning',
    queued: 'info',
    running: 'info',
    pause_requested: 'info',
    cancel_requested: 'info',
    paused: 'warning',
    failed: 'error',
  } as Record<string, UiStatusTone>)[effectiveState.value] || 'neutral'
})

const outputSecondsLabel = computed(() => {
  if (typeof props.item.duration_ms === 'number' && props.item.duration_ms > 0) {
    return `${(props.item.duration_ms / 1000).toFixed(1)} 秒`
  }
  return '—'
})

const thumbDurLabel = computed(() => {
  if (typeof props.item.duration_ms === 'number' && props.item.duration_ms > 0) {
    return formatMillis(props.item.duration_ms)
  }
  return `${props.item.source_count || 1} 素材`
})

const pipelineStages = computed(() => {
  const hasVersions = (props.item.version_count || 0) > 0
  const hasApproved = (props.item.approved_count || 0) > 0
  return [
    { key: 'source', label: '素材', state: 'done' as const },
    {
      key: 'cut',
      label: '精剪',
      state: isRunning.value ? 'active' : isFailed.value ? 'failed' : hasVersions ? 'done' : 'idle',
    },
    {
      key: 'review',
      label: '审片',
      state: hasApproved
        ? 'done'
        : hasVersions && effectiveState.value === 'needs_confirmation'
          ? 'paused'
          : 'idle',
    },
  ]
})

const summaryText = computed(() => {
  const works = props.item.work_count || 0
  const versions = props.item.version_count || 0
  const approved = props.item.approved_count || 0
  if (works > 0) {
    const parts = [`${works} 条作品`, `${versions} 个版本`]
    parts.push(approved > 0 ? `${approved} 版可交接` : '待核实确认')
    return parts.join(' · ')
  }
  if (effectiveState.value === 'needs_confirmation') return '等待补充信息或核实素材'
  if (props.item.state === 'cancelled') return '上次精剪已取消，可进入重新创作'
  return '智能精剪历史会话'
})

const displayTime = computed(() =>
  props.sort === 'updated'
    ? (props.item.updated ?? props.item.created)
    : props.item.created,
)

const displayTimeTitle = computed(() => {
  const parts = [`创建于 ${updatedTime(props.item.created)}`]
  if (props.item.updated && props.item.updated !== props.item.created) {
    parts.push(`最近更新 ${updatedTime(props.item.updated)}`)
  }
  return parts.join(' · ')
})
</script>

<template>
  <article
    class="ui-card project-card"
    :class="{
      'is-running': isRunning,
      'is-failed': isFailed,
      'is-paused': isPaused,
    }"
    :data-finecut-session-id="item.id"
  >
    <div class="project-card-top">
      <button
        type="button"
        class="project-card-thumb"
        :title="`进入「${item.product || '精剪会话'}」智能精剪`"
        :disabled="busy"
        @click.stop="emit('open', item.id)"
      >
        <img
          v-if="coverUrl"
          :src="coverUrl"
          :alt="item.product"
          loading="lazy"
          @error="coverFailed = true"
        />
        <img
          v-else-if="thumbUrl"
          :src="thumbUrl"
          :alt="item.product"
          loading="lazy"
          @error="thumbFailed = true"
        />
        <span v-else class="project-card-thumb-fallback" aria-hidden="true">
          <LiveIcon name="sparkles" />
        </span>
        <span class="project-card-thumb-tag">{{ coverUrl ? '精剪封面' : '精剪' }}</span>
        <span class="project-card-thumb-dur">{{ thumbDurLabel }}</span>
      </button>

      <div class="project-card-info">
        <div class="project-card-head">
          <h3 class="project-card-title" :title="item.product || '未命名精剪会话'">
            {{ item.product || '未命名精剪会话' }}
          </h3>
          <AppBadge class="project-card-status" :tone="statusTone" size="sm">
            {{ statusLabel }}
          </AppBadge>
        </div>

        <div class="project-card-filename" :title="item.source_name || `会话 ${item.id.slice(-8)}`">
          {{ item.source_name || `精剪会话 · ${item.id.slice(-8)}` }}
        </div>

        <div class="project-card-metrics">
          <span class="project-source-tag project-finecut-tag">
            <LiveIcon name="sparkles" />智能精剪
          </span>
          <span class="project-output-metric">
            成片 <strong>{{ outputSecondsLabel }}</strong>
          </span>
        </div>
      </div>
    </div>

    <div
      class="ui-surface-subtle project-task-slot"
      :class="{
        'slot-running': isRunning,
        'slot-paused': isPaused,
        'slot-failed': isFailed,
      }"
      @click.stop
    >
      <template v-if="isRunning">
        <div class="task-slot-head">
          <span class="task-slot-label">
            <span class="task-pulse-dot" aria-hidden="true"></span>
            <span class="task-slot-kind">智能精剪</span>
            <span class="task-slot-state-text">{{ statusLabel }}</span>
          </span>
        </div>
        <div class="task-slot-sub">
          <span class="task-slot-summary">主动看片、渲染或独立审片中，点击进入查看实时进度</span>
        </div>
      </template>

      <template v-else-if="isFailed">
        <div class="task-slot-head">
          <span class="task-slot-label is-error">
            <LiveIcon name="alert" />
            <span class="task-slot-kind">精剪执行失败</span>
          </span>
        </div>
        <div class="task-slot-sub">
          <span class="task-slot-summary">已保留缓存与已完成作品，可进入查看详情或重试</span>
        </div>
      </template>

      <template v-else>
        <div class="project-pipeline" aria-label="精剪阶段">
          <template v-for="(stage, idx) in pipelineStages" :key="stage.key">
            <span class="pipe-step" :class="`is-${stage.state}`">
              {{ stage.state === 'done' ? '✓' : stage.state === 'active' ? '●' : stage.state === 'failed' ? '!' : stage.state === 'paused' ? '◐' : '○' }}
              {{ stage.label }}
            </span>
            <span v-if="idx < pipelineStages.length - 1" class="pipe-sep" aria-hidden="true">›</span>
          </template>
        </div>
        <div class="task-slot-sub">
          <span class="task-slot-summary" :title="summaryText">{{ summaryText }}</span>
        </div>
      </template>
    </div>

    <div class="project-card-foot" @click.stop>
      <div class="project-card-foot-meta">
        <time :datetime="new Date(displayTime * 1000).toISOString()" :title="displayTimeTitle">
          {{ updatedTime(displayTime) }}
        </time>
        <span class="whitespace-nowrap">{{ item.source_count || 1 }} 条素材</span>
      </div>
      <div class="project-card-foot-actions">
        <AppButton
          variant="soft"
          size="xs"
          :disabled="busy"
          @click="emit('open', item.id)"
        >
          进入精剪
        </AppButton>
        <ConfirmPopover
          :title="`删除精剪项目“${item.product || '未命名精剪会话'}”？`"
          message="将删除该精剪会话记录、精剪成片与封面及发布交接记录，并清理仅该精剪使用的素材副本；普通粗剪项目、原始视频文件与已导出文件夹会保留。此操作不可撤销。"
          :confirm-action="() => emit('delete', item.id)"
          :disabled="busy || Boolean(loading)"
          v-slot="{ open, expanded, popoverId }"
        >
          <AppButton
            variant="ghost-danger"
            size="xs"
            :disabled="busy || Boolean(loading)"
            :aria-expanded="expanded"
            :aria-controls="popoverId"
            aria-haspopup="dialog"
            @click="open"
          >
            删除
          </AppButton>
        </ConfirmPopover>
      </div>
    </div>
  </article>
</template>
