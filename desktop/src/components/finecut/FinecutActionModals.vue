<script setup lang="ts">
import { RouterLink } from 'vue-router'
import type { CloudConfig } from '../../api'
import {
  finecut,
  formatMillis,
  publishTitleOf,
  type Brief,
  type Run,
  type Version,
} from '../../services/finecut'
import AppModal from '../ui/AppModal.vue'
import LiveIcon from '../live/LiveIcon.vue'

export type HandoffSnapshot = {
  version: Version
  workIndex: number
  alreadyHandedOff: boolean
  done: boolean
  created: boolean
}

defineProps<{
  active: boolean
  pending: Brief | null
  pendingSceneIndex: number | null
  cloud: CloudConfig | null
  submitting: boolean
  licensed: boolean
  musicLabels: Record<string, string>
  targetLabel: string
  sourceName: (id: string) => string
  formatSec: (ms: number) => string
  handing: HandoffSnapshot | null
  handingBusy: boolean
  confirming: Version | null
  confirmingBusy: boolean
  unlockJob: Run | null
}>()

defineEmits<{
  'close-auth': []
  authorize: []
  'track-pick': [event: Event]
  'update:licensed': [value: boolean]
  'close-handoff': [force?: boolean]
  'confirm-handoff': []
  'close-confirm': []
  'submit-confirm': []
  'close-unlock': []
  'confirm-unlock': []
}>()
</script>

<template>
  <AppModal
    :open="active && pending?.music === 'import'"
    title="导入本地配乐"
    aria-labelledby="fc-import-audio-title"
    body-class="fc-modal-scroll"
    :closable="!submitting"
    @close="$emit('close-auth')"
  >
    <template #icon><LiveIcon name="music" /></template>
    <div class="ui-surface-subtle flex flex-col gap-2 p-3">
      <label class="fc-field">
        <span>选择导入音频（MP3 / WAV / FLAC，60 MB 以内）</span>
        <input
          type="file"
          accept=".mp3,.wav,.flac,audio/*"
          :disabled="submitting"
          class="fc-audio-file"
          @change="$emit('track-pick', $event)"
        />
      </label>
      <label class="flex items-start gap-2 text-xs cursor-pointer">
        <input
          :checked="licensed"
          :disabled="submitting"
          type="checkbox"
          class="ui-checkbox ui-checkbox-xs mt-0.5"
          @change="$emit('update:licensed', ($event.target as HTMLInputElement).checked)"
        />
        <span>我确认已获得该音频用于本商品短视频配乐的合法商业使用与混音许可。</span>
      </label>
    </div>
    <template #footer>
      <button type="button" class="ui-btn ui-btn-secondary ui-btn-sm" :disabled="submitting" @click="$emit('close-auth')">取消</button>
      <button type="button" class="ui-btn ui-btn-primary ui-btn-sm" :disabled="submitting" @click="$emit('authorize')">
        <span v-if="submitting" class="ui-spinner ui-spinner-xs" aria-hidden="true"></span>
        导入并提交
      </button>
    </template>
  </AppModal>

  <AppModal
    :open="active && handing !== null"
    :title="handing?.done ? '已登记至抖音发布助手' : '核对选定版本并交给发布助手'"
    aria-labelledby="fc-handoff-title"
    body-class="fc-modal-scroll"
    :closable="!handingBusy"
    @close="$emit('close-handoff')"
  >
    <template #icon><LiveIcon name="upload" /></template>
    <div v-if="handing?.done" class="ui-alert fc-handoff-success">
      {{ handing.created ? '已完成本地唯一登记（按版本去重）。' : '该版本此前已在发布助手中，未重复创建卡片。' }}
      选择发布账号、上传视频、挂载商品和最终点击发布均由你手动完成。
    </div>
    <div v-if="handing" class="fc-handoff-preview">
      <img :src="finecut.url(handing.version.id, 'cover')" :alt="handing.version.cut.cover.title" />
      <div class="flex flex-col gap-1 min-w-0 text-xs">
        <div class="font-bold text-sm">
          {{ handing.version.product }} · 作品 {{ handing.workIndex }} V{{ handing.version.revision }}
        </div>
        <div><strong>推荐标题：</strong>{{ publishTitleOf(handing.version.cut) }}</div>
        <div v-if="handing.version.cut.publish_body" class="fc-muted">{{ handing.version.cut.publish_body }}</div>
        <div v-if="handing.version.cut.hashtags?.length" class="fc-hashtag-row">
          <span v-for="tag in handing.version.cut.hashtags" :key="tag" class="fc-hashtag-pill">{{ tag }}</span>
        </div>
        <div><strong>3:4 封面：</strong>{{ handing.version.cut.cover.headline || handing.version.cut.cover.title }}</div>
        <div>
          <strong>角度 / 配乐：</strong>{{ handing.version.cut.angle }} · {{ musicLabels[handing.version.cut.music] || handing.version.cut.music }}
        </div>
        <div class="fc-muted">已冻结此版本快照，不受后台其他新修订影响。</div>
      </div>
    </div>
    <div class="ui-alert ui-alert-info">
      <span>交接仅将选定版本的 9:16 成片与 3:4 独立封面登记到本地「抖音发布」页面，<strong>不会自动上传、不会自动绑定账号、也不会自动发布</strong>。</span>
    </div>
    <template #footer>
      <button type="button" class="ui-btn ui-btn-secondary ui-btn-sm" :disabled="handingBusy" @click="$emit('close-handoff')">关闭</button>
      <RouterLink v-if="handing?.done && !handingBusy" to="/publish" class="ui-btn ui-btn-primary ui-btn-sm" @click="$emit('close-handoff', true)">
        前往抖音发布页
      </RouterLink>
      <button v-else type="button" class="ui-btn ui-btn-primary ui-btn-sm" :disabled="handingBusy" @click="$emit('confirm-handoff')">
        <span v-if="handingBusy" class="ui-spinner ui-spinner-xs" aria-hidden="true"></span>
        确认交给发布助手
      </button>
    </template>
  </AppModal>

  <AppModal
    :open="active && confirming !== null"
    title="人工核实并确认放行"
    aria-labelledby="fc-confirm-title"
    body-class="fc-modal-scroll text-xs leading-relaxed"
    :closable="!confirmingBusy"
    @close="$emit('close-confirm')"
  >
    <template #icon><LiveIcon name="check" /></template>
    <div v-if="confirming" class="ui-alert ui-alert-warning">
      <span>
        <strong>V{{ confirming.revision }} · {{ confirming.cut.angle }} 待确认原因：</strong>
        {{ confirming.evidence_gap || confirming.reviews?.at(-1)?.summary || '本机核验未自动放行，需人工复核。' }}
      </span>
    </div>
    <p class="m-0">
      点击「确认无误并放行」表示你已亲自观看本版 <strong>9:16 成片</strong> 与 <strong>3:4 独立封面</strong>，确认画面、原声、字幕及商品表述均符合实际，允许将该版本交给「抖音发布助手」（交接仍不自动上传或发布）。
    </p>
    <template #footer>
      <button type="button" class="ui-btn ui-btn-secondary ui-btn-sm" :disabled="confirmingBusy" @click="$emit('close-confirm')">取消</button>
      <button type="button" class="ui-btn ui-btn-primary ui-btn-sm" :disabled="confirmingBusy" @click="$emit('submit-confirm')">
        <span v-if="confirmingBusy" class="ui-spinner ui-spinner-xs" aria-hidden="true"></span>
        确认无误并放行
      </button>
    </template>
  </AppModal>

  <AppModal
    :open="active && unlockJob !== null"
    title="确认已核查云端服务商记录"
    aria-labelledby="fc-unlock-title"
    body-class="fc-modal-scroll"
    danger
    @close="$emit('close-unlock')"
  >
    <template #icon><LiveIcon name="alert" /></template>
    <p class="text-xs leading-relaxed m-0">
      上一次云端请求在等待响应时发生超时或中断，服务商可能已经执行并计费。为防止重复扣费，系统已锁定该请求。请先登录云端服务商控制台核查后，再确认解锁并重新排队。
    </p>
    <template #footer>
      <button type="button" class="ui-btn ui-btn-secondary ui-btn-sm" @click="$emit('close-unlock')">取消</button>
      <button type="button" class="ui-btn ui-btn-danger ui-btn-sm" @click="$emit('confirm-unlock')">我已核查，解锁并重试</button>
    </template>
  </AppModal>
</template>
