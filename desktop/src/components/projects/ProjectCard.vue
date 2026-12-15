<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { duration, seconds, type ProjectPrimaryJob, type VideoProject } from '../../api'
import { kindLabels, projectStatusLabels, stateLabels, updatedTime } from '../../presentation'
import type { ProjectSort } from '../../services/projects'
import ConfirmPopover from '../ConfirmPopover.vue'
import JobErrorDetails from '../JobErrorDetails.vue'
import LiveIcon from '../live/LiveIcon.vue'

const props = defineProps<{
  project: VideoProject
  sort?: ProjectSort
  busy: boolean
  loading: boolean
  highlighted: boolean
  taskFocused: boolean
}>()

const emit = defineEmits<{
  open: [assetId: string]
  delete: [assetId: string]
  select: [assetId: string]
  inspectTasks: [project: VideoProject]
  controlJob: [job: ProjectPrimaryJob, action: string]
}>()

const coverFailed = ref(false)
const thumbFailed = ref(false)

watch(
  () => [props.project.id, props.project.latest_cover_id],
  () => {
    coverFailed.value = false
    thumbFailed.value = false
  },
)

const coverUrl = computed(() =>
  props.project.latest_cover_id && !coverFailed.value
    ? `/api/v1/assets/${encodeURIComponent(props.project.id)}/covers/${encodeURIComponent(props.project.latest_cover_id)}/media`
    : '',
)

const thumbUrl = computed(() =>
  !coverUrl.value && !thumbFailed.value
    ? `/api/v1/assets/${encodeURIComponent(props.project.id)}/thumbnail`
    : '',
)

const thumbBadge = computed(() => {
  if (coverUrl.value) return '3:4 封面'
  if (thumbUrl.value) return '视频帧'
  return ''
})

const statusBadgeClass = computed(() => {
  return ({
    completed: 'badge-success',
    processing: 'badge-info',
    failed: 'badge-error',
    paused: 'badge-warning',
  } as Record<string, string>)[props.project.status] || 'badge-ghost'
})

const primaryJob = computed(() => props.project.primary_job)
const primaryActive = computed(() =>
  Boolean(primaryJob.value && ['queued', 'running', 'pause_requested', 'cancel_requested'].includes(primaryJob.value.state)),
)
const primaryPaused = computed(() => primaryJob.value?.state === 'paused')
const primaryFailed = computed(() => primaryJob.value?.state === 'failed')
const progressPercent = computed(() => {
  const value = primaryJob.value?.progress ?? 0
  return Math.round(Math.max(0, Math.min(1, value)) * 100)
})

const pipelineStages = computed(() => {
  const job = primaryJob.value
  const stageState = (kind: string, done: boolean): 'done' | 'active' | 'paused' | 'failed' | 'idle' => {
    if (job && job.kind === kind) {
      if (['queued', 'running', 'pause_requested', 'cancel_requested'].includes(job.state)) return 'active'
      if (job.state === 'paused') return 'paused'
      if (job.state === 'failed') return 'failed'
    }
    return done ? 'done' : 'idle'
  }
  const hasPlan = props.project.plan_count > 0 || props.project.status === 'completed'
  return [
    { key: 'import', label: '导入', state: 'done' as const },
    { key: 'analyze', label: '粗剪', state: stageState('analyze', hasPlan) },
    { key: 'cover', label: '封面', state: stageState('cover', Boolean(props.project.latest_cover_id)) },
    { key: 'jianying', label: '草稿', state: stageState('jianying', props.project.has_jianying_draft) },
  ]
})

const idleSummary = computed(() => {
  if (props.project.plan_count > 0) {
    const parts = [`${props.project.plan_count} 套方案`]
    if (props.project.latest_plan_prompt_name) parts.push(props.project.latest_plan_prompt_name)
    if (props.project.has_jianying_draft) parts.push('已生成剪映草稿')
    else if (props.project.status === 'completed') parts.push('拼接预览就绪')
    return parts.join(' · ')
  }
  if (props.project.status === 'cancelled') return '上次任务已取消，可重新开始粗剪'
  return '已导入素材 · 尚未开始 ASR 粗剪'
})

const displayTime = computed(() =>
  props.sort === 'updated'
    ? props.project.updated_at
    : (props.project.created_at ?? props.project.updated_at),
)

const displayTimeTitle = computed(() => {
  const created = props.project.created_at ?? props.project.updated_at
  const parts = [`添加于 ${updatedTime(created)}`]
  if (props.project.updated_at && props.project.updated_at !== created) {
    parts.push(`最近更新 ${updatedTime(props.project.updated_at)}`)
  }
  return parts.join(' · ')
})

function onCardClick() {
  emit('select', props.project.id)
}
</script>

<template>
  <article
    class="project-card"
    :class="{
      'is-running': project.status === 'processing',
      'is-failed': project.status === 'failed',
      'is-paused': project.status === 'paused',
      'is-highlighted': highlighted,
    }"
    :data-project-id="project.id"
    @click="onCardClick"
  >
    <div class="project-card-top">
      <button
        type="button"
        class="project-card-thumb"
        :title="`进入「${project.product_name || project.name}」粗剪`"
        :disabled="busy"
        @click.stop="emit('open', project.id)"
      >
        <img
          v-if="coverUrl"
          :src="coverUrl"
          :alt="project.product_name || project.name"
          loading="lazy"
          @error="coverFailed = true"
        />
        <img
          v-else-if="thumbUrl"
          :src="thumbUrl"
          :alt="project.product_name || project.name"
          loading="lazy"
          @error="thumbFailed = true"
        />
        <span v-else class="project-card-thumb-fallback" aria-hidden="true">
          <LiveIcon name="video" />
        </span>
        <span v-if="thumbBadge" class="project-card-thumb-tag">{{ thumbBadge }}</span>
        <span class="project-card-thumb-dur">{{ duration(project.duration_us) }}</span>
      </button>

      <div class="project-card-info">
        <div class="project-card-head">
          <h3
            class="project-card-title"
            :class="{ 'is-placeholder': !project.product_name }"
            :title="project.product_name || '尚未填写商品名称'"
          >
            {{ project.product_name || '尚未填写商品名称' }}
          </h3>
          <span class="badge badge-sm project-card-status" :class="statusBadgeClass">
            {{ projectStatusLabels[project.status] || project.status }}
          </span>
        </div>

        <div class="project-card-filename" :title="project.name">{{ project.name }}</div>

        <div class="project-card-metrics">
          <span class="project-source-tag" :title="project.source_monitor_name || '本地导入'">
            {{ project.source_monitor_name || '本地导入' }}
          </span>
          <span class="project-output-metric">
            成片 <strong>{{ project.output_duration_us === null ? '—' : `${seconds(project.output_duration_us)} 秒` }}</strong>
          </span>
        </div>
      </div>
    </div>

    <!-- Fixed-height task/pipeline slot to prevent card height jitter during SSE updates -->
    <div
      class="project-task-slot"
      :class="{
        'slot-running': primaryActive,
        'slot-paused': primaryPaused,
        'slot-failed': primaryFailed,
      }"
      @click.stop
    >
      <template v-if="primaryJob && primaryActive">
        <div class="task-slot-head">
          <span class="task-slot-label">
            <span class="task-pulse-dot" aria-hidden="true"></span>
            <span class="task-slot-kind">{{ kindLabels[primaryJob.kind] || primaryJob.kind }}</span>
            <span class="task-slot-state-text">{{ stateLabels[primaryJob.state] || primaryJob.state }}</span>
          </span>
          <span class="task-slot-pct">{{ progressPercent }}%</span>
        </div>
        <progress
          class="progress progress-primary project-slot-progress"
          :value="progressPercent"
          max="100"
          :aria-label="`${kindLabels[primaryJob.kind] || primaryJob.kind}进度`"
        ></progress>
        <div class="task-slot-sub">
          <span>检查点支持暂停</span>
          <div class="task-slot-ctrls">
            <button
              v-if="['queued', 'running'].includes(primaryJob.state)"
              type="button"
              class="btn btn-xs"
              :disabled="busy"
              @click="emit('controlJob', primaryJob, 'pause')"
            >暂停</button>
            <button
              v-if="['queued', 'running', 'pause_requested'].includes(primaryJob.state)"
              type="button"
              class="btn btn-ghost btn-xs"
              :disabled="busy"
              @click="emit('controlJob', primaryJob, 'cancel')"
            >取消</button>
          </div>
        </div>
      </template>

      <template v-else-if="primaryJob && primaryPaused">
        <div class="task-slot-head">
          <span class="task-slot-label is-warning">
            <LiveIcon name="pause" />
            <span class="task-slot-kind">{{ kindLabels[primaryJob.kind] || primaryJob.kind }} · 已暂停</span>
          </span>
          <span class="task-slot-pct is-warning">{{ progressPercent }}%</span>
        </div>
        <progress
          class="progress progress-warning project-slot-progress"
          :value="progressPercent"
          max="100"
          :aria-label="`${kindLabels[primaryJob.kind] || primaryJob.kind}已暂停进度`"
        ></progress>
        <div class="task-slot-sub">
          <span>保留当前检查点进度</span>
          <div class="task-slot-ctrls">
            <button type="button" class="btn btn-xs btn-soft btn-primary" :disabled="busy" @click="emit('controlJob', primaryJob, 'resume')">恢复</button>
            <button type="button" class="btn btn-ghost btn-xs" :disabled="busy" @click="emit('controlJob', primaryJob, 'cancel')">取消</button>
          </div>
        </div>
      </template>

      <template v-else-if="primaryJob && primaryFailed">
        <div class="task-slot-head">
          <span class="task-slot-label is-error">
            <JobErrorDetails :key="`${primaryJob.id}-${primaryJob.attempts}`" :job-id="primaryJob.id" />
            <span class="task-slot-kind">{{ kindLabels[primaryJob.kind] || primaryJob.kind }}失败</span>
          </span>
          <div class="task-slot-ctrls">
            <button
              v-if="primaryJob.error?.includes('请求结果不确定')"
              type="button"
              class="btn btn-xs btn-primary"
              :disabled="busy"
              title="确认已核查云端请求记录后，解除防重复提交保护"
              @click="emit('controlJob', primaryJob, 'acknowledge_asr_uncertain')"
            >已核查重试</button>
            <button
              v-else
              type="button"
              class="btn btn-xs btn-primary"
              :disabled="busy"
              @click="emit('controlJob', primaryJob, 'retry')"
            >重试</button>
          </div>
        </div>
        <p class="task-slot-error-text" :title="primaryJob.error || '任务执行失败'">
          {{ primaryJob.error || '任务执行失败，请点击左侧图标查看详情' }}
        </p>
      </template>

      <template v-else>
        <div class="project-pipeline" aria-label="项目制作阶段">
          <template v-for="(stage, idx) in pipelineStages" :key="stage.key">
            <span class="pipe-step" :class="`is-${stage.state}`">
              {{ stage.state === 'done' ? '✓' : stage.state === 'active' ? '●' : stage.state === 'failed' ? '!' : '○' }}
              {{ stage.label }}
            </span>
            <span v-if="idx < pipelineStages.length - 1" class="pipe-sep" aria-hidden="true">›</span>
          </template>
        </div>
        <div class="task-slot-sub">
          <span class="task-slot-summary" :title="idleSummary">{{ idleSummary }}</span>
        </div>
      </template>
    </div>

    <div class="project-card-foot" @click.stop>
      <div class="project-card-foot-meta">
        <time :datetime="new Date(displayTime * 1000).toISOString()" :title="displayTimeTitle">{{ updatedTime(displayTime) }}</time>
        <button
          type="button"
          class="project-task-count-btn"
          :class="{ 'is-active': taskFocused }"
          :title="`在右侧任务栏查看「${project.product_name || project.name}」的全部任务`"
          @click="emit('inspectTasks', project)"
        >
          {{ project.task_count }} 条任务
        </button>
      </div>
      <div class="project-card-foot-actions">
        <button
          type="button"
          class="btn btn-xs"
          :class="project.status === 'pending' ? 'btn-primary' : 'btn-soft btn-primary'"
          :disabled="busy"
          @click="emit('open', project.id)"
        >
          {{ project.status === 'pending' ? '开始粗剪' : '进入粗剪' }}
        </button>
        <ConfirmPopover
          :title="`删除项目“${project.product_name || project.name}”？`"
          message="将删除本机导入副本、项目资料、ASR 对话、粗剪方案及本地产物；原始视频文件和 OSS 临时 ASR 音频会保留。此操作不可撤销。"
          :confirm-action="() => emit('delete', project.id)"
          :disabled="busy || loading"
          v-slot="{ open, expanded, popoverId }"
        >
          <button
            type="button"
            class="btn btn-ghost btn-xs project-delete-btn"
            :disabled="busy || loading"
            :aria-expanded="expanded"
            :aria-controls="popoverId"
            aria-haspopup="dialog"
            @click="open"
          >
            删除
          </button>
        </ConfirmPopover>
      </div>
    </div>
  </article>
</template>
