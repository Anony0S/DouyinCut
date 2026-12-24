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
import LiveIcon from '../live/LiveIcon.vue'

export type HandoffSnapshot = {
  version: Version
  workIndex: number
  alreadyHandedOff: boolean
  done: boolean
  created: boolean
}

defineProps<{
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
  <!-- MODAL 1: LOCAL AUDIO IMPORT (ONLY WHEN music === 'import') -->
  <Transition name="app-modal">
    <div v-if="pending && pending.music === 'import'" class="modal modal-open" role="presentation">
      <section class="modal-box fc-modal-box" role="dialog" aria-modal="true" aria-labelledby="fc-import-audio-title">
        <div class="flex items-center justify-between gap-2">
          <h2 id="fc-import-audio-title" class="dialog-title">
            <LiveIcon name="music" />导入本地配乐
          </h2>
          <button
            type="button"
            class="btn btn-xs btn-ghost btn-square dialog-close"
            aria-label="关闭"
            :disabled="submitting"
            @click="$emit('close-auth')"
          >
            <LiveIcon name="close" />
          </button>
        </div>
        <div class="fc-modal-scroll">
          <div class="fc-notice flex flex-col gap-2">
            <label class="fc-field">
              <span>选择导入音频（MP3 / WAV / FLAC，60 MB 以内）</span>
              <input
                type="file"
                accept=".mp3,.wav,.flac,audio/*"
                class="file-input file-input-sm file-input-bordered w-full"
                @change="$emit('track-pick', $event)"
              />
            </label>
            <label class="flex items-start gap-2 text-xs cursor-pointer">
              <input
                :checked="licensed"
                type="checkbox"
                class="checkbox checkbox-xs checkbox-primary mt-0.5"
                @change="$emit('update:licensed', ($event.target as HTMLInputElement).checked)"
              />
              <span>我确认已获得该音频用于本商品短视频配乐的合法商业使用与混音许可。</span>
            </label>
          </div>
        </div>
        <div class="modal-action mt-0">
          <button type="button" class="btn btn-sm" :disabled="submitting" @click="$emit('close-auth')">取消</button>
          <button type="button" class="btn btn-sm btn-primary" :disabled="submitting" @click="$emit('authorize')">
            <span v-if="submitting" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
            导入并提交
          </button>
        </div>
      </section>
      <div class="modal-backdrop" @click="$emit('close-auth')"></div>
    </div>
  </Transition>

  <!-- MODAL 2: FROZEN HANDOFF CONFIRMATION -->
  <Transition name="app-modal">
    <div v-if="handing" class="modal modal-open" role="presentation">
      <section class="modal-box fc-modal-box" role="dialog" aria-modal="true" aria-labelledby="fc-handoff-title">
        <div class="flex items-center justify-between gap-2">
          <h2 id="fc-handoff-title" class="dialog-title">
            <LiveIcon name="upload" />
            <span>{{ handing.done ? '已登记至抖音发布助手' : '核对选定版本并交给发布助手' }}</span>
          </h2>
          <button
            type="button"
            class="btn btn-xs btn-ghost btn-square dialog-close"
            aria-label="关闭"
            :disabled="handingBusy"
            @click="$emit('close-handoff')"
          >
            <LiveIcon name="close" />
          </button>
        </div>
        <div class="fc-modal-scroll">
          <div v-if="handing.done" class="fc-notice is-success">
            {{ handing.created ? '已完成本地唯一登记（按版本去重）。' : '该版本此前已在发布助手中，未重复创建卡片。' }}
            选择发布账号、上传视频、挂载商品和最终点击发布均由你手动完成。
          </div>
          <div class="fc-handoff-preview">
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
          <div class="fc-notice">
            交接仅将选定版本的 9:16 成片与 3:4 独立封面登记到本地「抖音发布」页面，<strong>不会自动上传、不会自动绑定账号、也不会自动发布</strong>。
          </div>
        </div>
        <div class="modal-action mt-0">
          <button type="button" class="btn btn-sm" :disabled="handingBusy" @click="$emit('close-handoff')">关闭</button>
          <RouterLink v-if="handing.done" to="/publish" class="btn btn-sm btn-primary" @click="$emit('close-handoff', true)">
            前往抖音发布页
          </RouterLink>
          <button v-else type="button" class="btn btn-sm btn-primary" :disabled="handingBusy" @click="$emit('confirm-handoff')">
            <span v-if="handingBusy" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
            确认交给发布助手
          </button>
        </div>
      </section>
      <div class="modal-backdrop" @click="$emit('close-handoff')"></div>
    </div>
  </Transition>

  <!-- MODAL 2.5: MANUAL CONFIRMATION -->
  <Transition name="app-modal">
    <div v-if="confirming" class="modal modal-open" role="presentation">
      <section class="modal-box fc-modal-box" role="dialog" aria-modal="true" aria-labelledby="fc-confirm-title">
        <div class="flex items-center justify-between gap-2">
          <h2 id="fc-confirm-title" class="dialog-title">
            <LiveIcon name="check" />人工核实并确认放行
          </h2>
          <button
            type="button"
            class="btn btn-xs btn-ghost btn-square dialog-close"
            aria-label="关闭"
            :disabled="confirmingBusy"
            @click="$emit('close-confirm')"
          >
            <LiveIcon name="close" />
          </button>
        </div>
        <div class="fc-modal-scroll text-xs leading-relaxed">
          <div class="fc-notice is-warning">
            <strong>V{{ confirming.revision }} · {{ confirming.cut.angle }} 待确认原因：</strong>
            {{ confirming.evidence_gap || confirming.reviews?.at(-1)?.summary || '本机核验未自动放行，需人工复核。' }}
          </div>
          <p class="m-0">
            点击「确认无误并放行」表示你已亲自观看本版 <strong>9:16 成片</strong> 与 <strong>3:4 独立封面</strong>，确认画面、原声、字幕及商品表述均符合实际，允许将该版本交给「抖音发布助手」（交接仍不自动上传或发布）。
          </p>
        </div>
        <div class="modal-action mt-0">
          <button type="button" class="btn btn-sm" :disabled="confirmingBusy" @click="$emit('close-confirm')">取消</button>
          <button type="button" class="btn btn-sm btn-success" :disabled="confirmingBusy" @click="$emit('submit-confirm')">
            <span v-if="confirmingBusy" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
            确认无误并放行
          </button>
        </div>
      </section>
      <div class="modal-backdrop" @click="$emit('close-confirm')"></div>
    </div>
  </Transition>

  <!-- MODAL 3: UNLOCK UNCERTAIN CLOUD REQUEST -->
  <Transition name="app-modal">
    <div v-if="unlockJob" class="modal modal-open" role="presentation">
      <section class="modal-box fc-modal-box" role="dialog" aria-modal="true" aria-labelledby="fc-unlock-title">
        <h2 id="fc-unlock-title" class="dialog-title is-danger">
          <LiveIcon name="alert" />确认已核查云端服务商记录
        </h2>
        <p class="text-xs leading-relaxed m-0">
          上一次云端请求在等待响应时发生超时或中断，服务商可能已经执行并计费。为防止重复扣费，系统已锁定该请求。请先登录云端服务商控制台核查后，再确认解锁并重新排队。
        </p>
        <div class="modal-action mt-0">
          <button type="button" class="btn btn-sm" @click="$emit('close-unlock')">取消</button>
          <button type="button" class="btn btn-sm btn-warning" @click="$emit('confirm-unlock')">我已核查，解锁并重试</button>
        </div>
      </section>
      <div class="modal-backdrop" @click="$emit('close-unlock')"></div>
    </div>
  </Transition>
</template>
