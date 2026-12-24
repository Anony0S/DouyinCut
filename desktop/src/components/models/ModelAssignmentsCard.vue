<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useSessionStore } from '../../stores/session'
import LiveIcon from '../live/LiveIcon.vue'
import ModelSelectMenu from './ModelSelectMenu.vue'
import {
  modelsApi,
  resolveBindingDisplay,
  type ModelAssignments,
  type ModelHubState,
  type ModelRuntimeSettings,
} from '../../services/models'

type SectionStatus = 'ready' | 'partial' | 'empty'

const props = defineProps<{
  hub: ModelHubState | null
}>()

const emit = defineEmits<{
  'hub-updated': [hub: ModelHubState]
  'meta-change': [meta: { status: SectionStatus; dirty: boolean }]
  'open-providers': []
}>()

const session = useSessionStore()
const { busy, connected } = storeToRefs(session)

const saving = ref(false)
let disposed = false

const formAssignments = ref<ModelAssignments>({
  roughcut: null,
  finecut: null,
  asr: null,
  cover_image: null,
  publish_copy: null,
})

const formRuntime = ref<ModelRuntimeSettings>({
  chat_timeout_seconds: 300,
  image_timeout_seconds: 240,
  asr_timeout_seconds: 300,
  asr_concurrency: 2,
})

function syncFromHub(hub: ModelHubState | null) {
  if (!hub) return
  formAssignments.value = {
    roughcut: hub.assignments.roughcut ? { ...hub.assignments.roughcut } : null,
    finecut: hub.assignments.finecut ? { ...hub.assignments.finecut } : null,
    asr: hub.assignments.asr ? { ...hub.assignments.asr } : null,
    cover_image: hub.assignments.cover_image ? { ...hub.assignments.cover_image } : null,
    publish_copy: hub.assignments.publish_copy ? { ...hub.assignments.publish_copy } : null,
  }
  formRuntime.value = {
    chat_timeout_seconds: hub.runtime.chat_timeout_seconds ?? 300,
    image_timeout_seconds: hub.runtime.image_timeout_seconds ?? 240,
    asr_timeout_seconds: hub.runtime.asr_timeout_seconds ?? 300,
    asr_concurrency: hub.runtime.asr_concurrency ?? 2,
  }
}

watch(() => props.hub, (h) => syncFromHub(h), { immediate: true })

const dirty = computed(() => {
  if (!props.hub) return false
  return (
    JSON.stringify(formAssignments.value) !== JSON.stringify(props.hub.assignments)
    || JSON.stringify(formRuntime.value) !== JSON.stringify(props.hub.runtime)
  )
})

const status = computed<SectionStatus>(() => {
  const a = props.hub?.assignments
  if (!a) return 'empty'
  const coreDone = [Boolean(a.roughcut), Boolean(a.asr)].filter(Boolean).length
  if (coreDone === 2) return 'ready'
  if (coreDone > 0 || a.finecut || a.cover_image || a.publish_copy) return 'partial'
  return 'empty'
})

watch([status, dirty], ([s, d]) => {
  emit('meta-change', { status: s, dirty: d })
}, { immediate: true })

const roughcutDisplay = computed(() => resolveBindingDisplay(props.hub, formAssignments.value.roughcut))
const followRoughcutHint = computed(() =>
  roughcutDisplay.value
    ? `当前跟随：${roughcutDisplay.value.providerName} · ${roughcutDisplay.value.modelLabel}`
    : '跟随粗剪决策模型（尚未配置）',
)

const hasAnyProvider = computed(() => Boolean(props.hub?.providers.some((p) => p.enabled)))

async function saveAssignments() {
  if (saving.value || busy.value || !connected.value) return
  saving.value = true
  try {
    const updated = await modelsApi.saveAssignments(formAssignments.value, {
      chat_timeout_seconds: Math.max(30, Math.min(900, Math.round(Number(formRuntime.value.chat_timeout_seconds) || 300))),
      image_timeout_seconds: Math.max(30, Math.min(900, Math.round(Number(formRuntime.value.image_timeout_seconds) || 240))),
      asr_timeout_seconds: Math.max(30, Math.min(900, Math.round(Number(formRuntime.value.asr_timeout_seconds) || 300))),
      asr_concurrency: Math.max(1, Math.min(16, Math.round(Number(formRuntime.value.asr_concurrency) || 2))),
    })
    if (disposed) return
    emit('hub-updated', updated)
    session.message = '默认模型配置已保存；新任务与失败重试将立即使用最新分配'
  } catch (cause) {
    if (!disposed) session.report(cause)
  } finally {
    if (!disposed) saving.value = false
  }
}

onUnmounted(() => {
  disposed = true
})
</script>

<template>
  <section
    id="settings-panel-model-assignments"
    role="tabpanel"
    aria-labelledby="settings-tab-model-assignments"
    class="settings-card"
  >
    <div class="settings-card-header">
      <div class="settings-card-title-group">
        <div class="settings-service-icon" aria-hidden="true">
          <LiveIcon name="sparkles" />
        </div>
        <div class="min-w-0">
          <h2>默认模型</h2>
          <p>为粗剪、智能精剪、语音识别、封面生图与发布标题分别指定默认模型；工作台内也可临时切换。</p>
        </div>
      </div>
      <div class="flex shrink-0 items-center gap-1.5">
        <span v-if="dirty" class="badge badge-soft badge-primary badge-sm">未保存</span>
        <span
          class="badge badge-soft badge-sm"
          :class="status === 'ready' ? 'badge-success' : status === 'partial' ? 'badge-warning' : 'badge-ghost'"
        >
          {{ status === 'ready' ? '核心已就绪' : status === 'partial' ? '部分已配置' : '未配置' }}
        </span>
      </div>
    </div>

    <div class="settings-card-body">
      <div v-if="!hasAnyProvider" class="settings-callout mb-4">
        <LiveIcon name="info" />
        <div class="flex items-center justify-between gap-2 flex-1 flex-wrap">
          <span>尚未添加可用的模型服务商。请先在「模型服务商」中添加服务商并勾选模型。</span>
          <button type="button" class="btn btn-xs btn-primary" @click="emit('open-providers')">
            前往模型服务商
          </button>
        </div>
      </div>

      <form class="settings-form" autocomplete="off" novalidate @submit.prevent="saveAssignments">
        <!-- 1. Roughcut -->
        <div class="ma-role-card">
          <div class="ma-role-head">
            <div class="ma-role-title">
              <LiveIcon name="sparkles" />
              <strong>粗剪决策模型</strong>
              <span class="badge badge-xs badge-primary badge-soft">必选</span>
            </div>
            <p class="ma-role-desc">根据全量口播转写筛选高光片段与叙事顺序（纯文本即可，推荐快且高性价比模型）。</p>
          </div>
          <div class="ma-role-controls">
            <div class="flex-1 min-w-0">
              <ModelSelectMenu
                v-model="formAssignments.roughcut"
                :hub="hub"
                capability="text"
                placeholder="选择粗剪决策模型…"
                :disabled="busy || saving"
                @manage-providers="emit('open-providers')"
              />
            </div>
            <div class="ma-param-inline">
              <label for="ma-chat-timeout" class="ma-param-label">等待超时</label>
              <div class="settings-timeout-wrap">
                <input
                  id="ma-chat-timeout"
                  v-model.number="formRuntime.chat_timeout_seconds"
                  type="number"
                  min="30"
                  max="900"
                  required
                />
                <span class="settings-timeout-unit" aria-hidden="true">秒</span>
              </div>
            </div>
          </div>
        </div>

        <!-- 2. Finecut -->
        <div class="ma-role-card">
          <div class="ma-role-head">
            <div class="ma-role-title">
              <LiveIcon name="video" />
              <strong>智能精剪模型</strong>
              <span class="badge badge-xs badge-secondary badge-soft">推荐多模态视觉</span>
            </div>
            <p class="ma-role-desc">负责主动看片抽帧、镜头构图与工具调用；可独立指定更强的多模态视觉模型，或跟随粗剪模型。</p>
          </div>
          <div class="ma-role-controls">
            <div class="flex-1 min-w-0">
              <ModelSelectMenu
                v-model="formAssignments.finecut"
                :hub="hub"
                capability="vision"
                allow-null
                null-label="跟随粗剪决策模型"
                :null-sub-label="followRoughcutHint"
                :disabled="busy || saving"
                @manage-providers="emit('open-providers')"
              />
            </div>
          </div>
        </div>

        <!-- 3. ASR -->
        <div class="ma-role-card">
          <div class="ma-role-head">
            <div class="ma-role-title">
              <LiveIcon name="mic" />
              <strong>语音识别模型（ASR）</strong>
              <span class="badge badge-xs badge-info badge-soft">必选</span>
            </div>
            <p class="ma-role-desc">使用 Qwen 原生多模态音频协议提取带句级时间戳的全量口播（需配合私有 OSS）。</p>
          </div>
          <div class="ma-role-controls">
            <div class="flex-1 min-w-0">
              <ModelSelectMenu
                v-model="formAssignments.asr"
                :hub="hub"
                capability="asr"
                placeholder="选择语音识别模型…"
                :disabled="busy || saving"
                @manage-providers="emit('open-providers')"
              />
            </div>
            <div class="ma-param-inline">
              <label for="ma-asr-timeout" class="ma-param-label">超时</label>
              <div class="settings-timeout-wrap">
                <input
                  id="ma-asr-timeout"
                  v-model.number="formRuntime.asr_timeout_seconds"
                  type="number"
                  min="30"
                  max="900"
                  required
                />
                <span class="settings-timeout-unit" aria-hidden="true">秒</span>
              </div>
            </div>
            <div class="ma-param-inline">
              <label for="ma-asr-concurrency" class="ma-param-label">并发</label>
              <div class="settings-timeout-wrap">
                <input
                  id="ma-asr-concurrency"
                  v-model.number="formRuntime.asr_concurrency"
                  type="number"
                  min="1"
                  max="16"
                  step="1"
                  required
                />
                <span class="settings-timeout-unit" aria-hidden="true">路</span>
              </div>
            </div>
          </div>
        </div>

        <!-- 4. Cover Image -->
        <div class="ma-role-card">
          <div class="ma-role-head">
            <div class="ma-role-title">
              <LiveIcon name="image" />
              <strong>封面生图模型</strong>
              <span class="badge badge-xs badge-ghost">可选</span>
            </div>
            <p class="ma-role-desc">用于剪映草稿 3:4 商品封面生成，以及智能精剪的 AI 棚拍底图重绘（OpenAI /images/edits）。</p>
          </div>
          <div class="ma-role-controls">
            <div class="flex-1 min-w-0">
              <ModelSelectMenu
                v-model="formAssignments.cover_image"
                :hub="hub"
                capability="image_edit"
                allow-null
                null-label="暂不启用封面生图"
                null-sub-label="精剪将自动回退本地实拍帧封面"
                :disabled="busy || saving"
                @manage-providers="emit('open-providers')"
              />
            </div>
            <div class="ma-param-inline">
              <label for="ma-image-timeout" class="ma-param-label">超时</label>
              <div class="settings-timeout-wrap">
                <input
                  id="ma-image-timeout"
                  v-model.number="formRuntime.image_timeout_seconds"
                  type="number"
                  min="30"
                  max="900"
                  required
                />
                <span class="settings-timeout-unit" aria-hidden="true">秒</span>
              </div>
            </div>
          </div>
        </div>

        <!-- 5. Publish Copy -->
        <div class="ma-role-card">
          <div class="ma-role-head">
            <div class="ma-role-title">
              <LiveIcon name="document" />
              <strong>发布标题生成模型</strong>
              <span class="badge badge-xs badge-ghost">可选</span>
            </div>
            <p class="ma-role-desc">在「抖音发布」中基于口播自动提炼抖音标题与 #话题标签；留空默认跟随粗剪模型。</p>
          </div>
          <div class="ma-role-controls">
            <div class="flex-1 min-w-0">
              <ModelSelectMenu
                v-model="formAssignments.publish_copy"
                :hub="hub"
                capability="text"
                allow-null
                null-label="跟随粗剪决策模型"
                :null-sub-label="followRoughcutHint"
                :disabled="busy || saving"
                @manage-providers="emit('open-providers')"
              />
            </div>
          </div>
        </div>

        <div class="settings-card-footer">
          <p class="settings-footer-note">
            新任务与失败重试使用最新默认分配；进行中或已暂停任务仍沿用提交时的模型快照。
          </p>
          <div class="settings-actions">
            <button
              type="submit"
              class="btn btn-sm btn-primary"
              :disabled="busy || saving || !connected"
            >
              <span v-if="saving" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
              {{ saving ? '保存中…' : '保存默认模型' }}
            </button>
          </div>
        </div>
      </form>
    </div>
  </section>
</template>

<style scoped>
.ma-role-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--surface-soft);
}

.ma-role-head {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.ma-role-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}

.ma-role-title .live-icon {
  width: 15px;
  height: 15px;
  color: var(--color-primary);
}

.ma-role-desc {
  margin: 0;
  font-size: 11.5px;
  color: var(--text-muted);
  line-height: 1.45;
}

.ma-role-controls {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.ma-param-inline {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: none;
}

.ma-param-label {
  font-size: 11.5px;
  color: var(--text-muted);
  white-space: nowrap;
  margin: 0 !important;
}

.ma-param-inline .settings-timeout-wrap {
  width: 6.5rem;
}
</style>
