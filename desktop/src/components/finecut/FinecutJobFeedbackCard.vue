<script setup lang="ts">
import { computed } from 'vue'
import type { Run } from '../../services/finecut'
import JobErrorDetails from '../JobErrorDetails.vue'
import LiveIcon from '../live/LiveIcon.vue'
import FinecutProcessMessage from './FinecutProcessMessage.vue'

export type ProgressStepItem = {
  label: string
  status: 'done' | 'active' | 'warning' | 'error' | 'pending'
}

const props = withDefaults(defineProps<{
  job: Run
  activeState: string
  running: boolean
  isRevision?: boolean
  statusBadge?: { label: string; cls: string } | null
  title: string
  summary?: string
  progressTitle: string
  progressStepDisplay: number
  progressSteps: ProgressStepItem[]
  progressStoppedEarly: boolean
  totalSteps: number
  questionIsToolFailure: boolean
  failedToolSummary?: string
  canUnlock: boolean
  busy: boolean
  continuingCheck: boolean
  showSteps?: boolean
}>(), {
  isRevision: false,
  statusBadge: null,
  summary: '',
  failedToolSummary: '',
  showSteps: false,
})

const emit = defineEmits<{
  control: [action: 'pause' | 'resume' | 'cancel' | 'retry']
  recreate: []
  unlock: []
  'continue-overflow': []
  'continue-product-check': []
  'focus-prompt': []
}>()

const showPause = computed(() => ['queued', 'running'].includes(props.job.state))
const showResume = computed(() => props.job.state === 'paused')
const showCancel = computed(() => ['queued', 'running', 'paused', 'pause_requested'].includes(props.job.state))
const showRetry = computed(() => props.job.state === 'failed')
const showRecreate = computed(() => props.job.state === 'cancelled')

const hasTopControls = computed(() =>
  showPause.value || showResume.value || showCancel.value || showRecreate.value,
)

const stepStageHeading = computed(() =>
  `${props.progressTitle}${props.activeState === 'needs_confirmation' ? '待确认' : ''}`,
)
</script>

<template>
  <div class="fc-job-feedback">
    <!-- 状态标题与进度控制行（统一留在左侧对话流） -->
    <div class="fc-job-head">
      <div class="flex items-center gap-2 min-w-0 flex-wrap">
        <span v-if="running" class="loading loading-spinner loading-xs text-primary shrink-0" aria-hidden="true"></span>
        <strong class="text-sm truncate">{{ title }}</strong>
        <span v-if="statusBadge" class="badge badge-xs shrink-0" role="status" :class="statusBadge.cls">
          {{ statusBadge.label }}
        </span>
        <span v-if="showSteps" class="text-[11px] fc-muted tabular-nums shrink-0">
          第 {{ progressStepDisplay }} / {{ totalSteps }} 步
        </span>
      </div>

      <div v-if="hasTopControls" class="fc-job-actions">
        <button
          v-if="showPause"
          type="button"
          class="btn btn-xs btn-warning btn-soft"
          @click="emit('control', 'pause')"
        >
          <LiveIcon name="pause" />暂停
        </button>
        <button
          v-if="showResume"
          type="button"
          class="btn btn-xs btn-primary"
          @click="emit('control', 'resume')"
        >
          <LiveIcon name="play" />恢复
        </button>
        <button
          v-if="showCancel"
          type="button"
          class="btn btn-xs btn-error btn-soft"
          @click="emit('control', 'cancel')"
        >
          <LiveIcon name="stop" />取消
        </button>
        <button
          v-if="showRecreate"
          type="button"
          class="btn btn-xs btn-primary"
          @click="emit('recreate')"
        >
          <LiveIcon name="plus" />重新创作
        </button>
      </div>
    </div>

    <!-- 首次精剪阶段进度条（内嵌左侧对话卡片） -->
    <div v-if="showSteps" class="fc-inline-steps-card">
      <div class="fc-inline-steps-top">
        <span class="text-xs font-semibold">{{ stepStageHeading }}</span>
        <span v-if="progressStoppedEarly && progressSteps.length < totalSteps" class="text-[11px] fc-muted">
          已在当前阶段停止
        </span>
      </div>
      <ul class="steps steps-horizontal w-full fc-steps" aria-label="剪辑阶段进度">
        <li
          v-for="(step, idx) in progressSteps"
          :key="step.label"
          class="step"
          :class="{
            'step-primary': step.status === 'done' || step.status === 'active',
            'step-warning': step.status === 'warning',
            'step-error': step.status === 'error',
          }"
          :data-content="step.status === 'done' ? '✓' : step.status === 'error' ? '!' : step.status === 'warning' ? '?' : String(idx + 1)"
        >
          {{ step.label }}
        </li>
      </ul>
    </div>

    <p
      v-if="summary && !job.error && !job.history.question && !(job.history.events?.length)"
      class="fc-agent-summary"
    >
      {{ summary }}
    </p>

    <!-- 可折叠过程时间线 + 工具调用记录 + 模型调用统计 -->
    <FinecutProcessMessage
      :job="job"
      :running="running"
      :default-open="running || activeState === 'failed' || activeState === 'needs_confirmation'"
      :status-label="title"
      :hide-lead-spinner="running"
    />

    <!-- Codex 风格内联询问 / 待确认 / 工具未生效卡片 -->
    <div
      v-if="job.history.question"
      class="fc-ask-card"
      :class="questionIsToolFailure ? 'is-error' : 'is-warning'"
    >
      <div class="fc-ask-head">
        <LiveIcon name="alert" class="shrink-0" />
        <strong>
          {{ questionIsToolFailure ? (isRevision ? '本次修改未生效' : '本次剪辑未生效') : '需要你的确认' }}
        </strong>
      </div>
      <p v-if="questionIsToolFailure && failedToolSummary" class="fc-ask-meta">
        {{ failedToolSummary }}
      </p>
      <p v-else-if="job.history.reply_summary" class="fc-ask-meta">
        {{ job.history.reply_summary }}
      </p>
      <p class="fc-ask-body">{{ job.history.question }}</p>
      <div class="fc-ask-actions">
        <button
          v-if="!questionIsToolFailure && job.history.confirm_action === 'allow_duration_overflow'"
          type="button"
          class="btn btn-xs btn-primary"
          :disabled="busy || continuingCheck"
          @click="emit('continue-overflow')"
        >
          <span v-if="continuingCheck" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
          <LiveIcon v-else name="check" />保留超长版本并出片
        </button>
        <button
          v-else-if="!questionIsToolFailure"
          type="button"
          class="btn btn-xs btn-primary"
          :disabled="busy || continuingCheck"
          @click="emit('continue-product-check')"
        >
          <span v-if="continuingCheck" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
          <LiveIcon v-else name="check" />确认是同款，继续剪辑
        </button>
        <button
          type="button"
          class="btn btn-xs btn-ghost"
          :disabled="busy"
          @click="emit('focus-prompt')"
        >
          补充要求后重试
        </button>
      </div>
    </div>

    <!-- Codex 风格内联执行失败卡片 -->
    <div v-if="job.error" class="fc-ask-card is-error">
      <div class="fc-ask-head">
        <div class="flex items-center gap-1.5 min-w-0">
          <LiveIcon name="alert" class="shrink-0" />
          <strong>{{ isRevision ? '本次修改未生效' : '执行失败' }}</strong>
        </div>
        <JobErrorDetails v-if="job.has_error_detail" :job-id="job.id" />
      </div>
      <p class="fc-ask-body">{{ job.error }}</p>
      <div class="fc-ask-actions">
        <button
          v-if="showRetry"
          type="button"
          class="btn btn-xs btn-primary"
          :disabled="busy"
          @click="emit('control', 'retry')"
        >
          <LiveIcon name="refresh" />重试
        </button>
        <button
          v-if="canUnlock"
          type="button"
          class="btn btn-xs btn-warning btn-outline"
          :disabled="busy"
          @click="emit('unlock')"
        >
          <LiveIcon name="shield" />核查云端请求
        </button>
        <button
          type="button"
          class="btn btn-xs btn-ghost"
          :disabled="busy"
          @click="emit('focus-prompt')"
        >
          调整要求
        </button>
      </div>
    </div>
  </div>
</template>
