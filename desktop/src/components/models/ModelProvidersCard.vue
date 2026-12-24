<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useSessionStore } from '../../stores/session'
import LiveIcon from '../live/LiveIcon.vue'
import SecretInput from '../SecretInput.vue'
import ConfirmPopover from '../ConfirmPopover.vue'
import {
  ALL_CAPABILITIES,
  CAPABILITY_BADGE_CLASS,
  CAPABILITY_HINTS,
  CAPABILITY_LABELS,
  inferClientModelCapabilities,
  isLoopbackUrl,
  modelsApi,
  type FetchedModelItem,
  type ModelCapability,
  type ModelHubState,
  type ModelHubTestResult,
  type ModelProvider,
  type ProviderModel,
  type ProviderPreset,
  type ProviderProtocol,
} from '../../services/models'

type SectionStatus = 'ready' | 'partial' | 'empty'

const props = defineProps<{
  hub: ModelHubState | null
  loading?: boolean
}>()

const emit = defineEmits<{
  'hub-updated': [hub: ModelHubState]
  'meta-change': [meta: { status: SectionStatus; dirty: boolean }]
  'open-assignments': []
}>()

const session = useSessionStore()
const { busy, connected } = storeToRefs(session)

const selectedId = ref<string>('')
const creatingNew = ref(false)
const showPresetPicker = ref(false)
const saving = ref(false)
const deleting = ref(false)
const fetchingModels = ref(false)
const fetchError = ref('')
const fetchedModels = ref<FetchedModelItem[]>([])
const fetchedOpen = ref(false)
const fetchedQuery = ref('')
const selectedFetchIds = ref<string[]>([])
const modelFilter = ref('')

const manualModelId = ref('')
const manualModelName = ref('')
const manualModelCaps = ref<ModelCapability[]>(['text'])
const manualCapsTouched = ref(false)
const showManualAdd = ref(false)

const testingModelId = ref('')
const testResults = ref<Record<string, ModelHubTestResult>>({})

type ProviderDraft = {
  id: string
  name: string
  preset: string
  protocol: ProviderProtocol
  enabled: boolean
  base_url: string
  asr_base_url: string
  image_base_url: string
  models: ProviderModel[]
  api_key: string
  clear_api_key: boolean
}

function emptyDraft(): ProviderDraft {
  return {
    id: '',
    name: '',
    preset: 'custom',
    protocol: 'openai_compatible',
    enabled: true,
    base_url: '',
    asr_base_url: '',
    image_base_url: '',
    models: [],
    api_key: '',
    clear_api_key: false,
  }
}

const draft = ref<ProviderDraft>(emptyDraft())
let disposed = false

const providers = computed(() => props.hub?.providers || [])
const presets = computed(() => props.hub?.presets || [])

const activeProvider = computed<ModelProvider | null>(() => {
  if (creatingNew.value) return null
  return providers.value.find((p) => p.id === selectedId.value) || null
})

function draftFromProvider(p: ModelProvider): ProviderDraft {
  return {
    id: p.id,
    name: p.name,
    preset: p.preset || 'custom',
    protocol: p.protocol,
    enabled: p.enabled,
    base_url: p.base_url,
    asr_base_url: p.asr_base_url,
    image_base_url: p.image_base_url,
    models: p.models.map((m) => ({
      id: m.id,
      display_name: m.display_name || '',
      enabled: m.enabled,
      capabilities: [...m.capabilities],
    })),
    api_key: '',
    clear_api_key: false,
  }
}

function normalizeForCompare(d: ProviderDraft) {
  return JSON.stringify({
    name: d.name.trim(),
    preset: d.preset,
    protocol: d.protocol,
    enabled: d.enabled,
    base_url: d.base_url.trim().replace(/\/+$/, ''),
    asr_base_url: d.asr_base_url.trim().replace(/\/+$/, ''),
    image_base_url: d.image_base_url.trim().replace(/\/+$/, ''),
    models: d.models.map((m) => ({
      id: m.id.trim(),
      display_name: m.display_name.trim(),
      enabled: m.enabled,
      capabilities: [...m.capabilities],
    })),
  })
}

const dirty = computed(() => {
  if (creatingNew.value) {
    return Boolean(
      draft.value.name.trim()
      || draft.value.base_url.trim()
      || draft.value.asr_base_url.trim()
      || draft.value.image_base_url.trim()
      || draft.value.api_key.trim()
      || draft.value.models.length,
    )
  }
  const current = activeProvider.value
  if (!current) return false
  if (draft.value.api_key.trim() || draft.value.clear_api_key) return true
  return normalizeForCompare(draft.value) !== normalizeForCompare(draftFromProvider(current))
})

const status = computed<SectionStatus>(() => {
  const list = providers.value
  if (!list.length) return 'empty'
  const readyCount = list.filter((p) => {
    const anyUrl = p.base_url || p.asr_base_url || p.image_base_url
    const keyOk = p.has_api_key || isLoopbackUrl(anyUrl)
    const hasEnabledModel = p.models.some((m) => m.enabled)
    return p.enabled && keyOk && hasEnabledModel
  }).length
  return readyCount > 0 ? 'ready' : 'partial'
})

watch([status, dirty], ([s, d]) => {
  emit('meta-change', { status: s, dirty: d })
}, { immediate: true })

watch(
  () => props.hub?.providers,
  (list) => {
    if (!list) return
    if (creatingNew.value) return
    if (!list.length) {
      selectedId.value = ''
      draft.value = emptyDraft()
      return
    }
    const found = list.find((p) => p.id === selectedId.value) || list[0]
    selectedId.value = found.id
    draft.value = draftFromProvider(found)
  },
  { immediate: true },
)

function resetTransientPanels() {
  fetchError.value = ''
  fetchedOpen.value = false
  fetchedModels.value = []
  fetchedQuery.value = ''
  selectedFetchIds.value = []
  modelFilter.value = ''
  showManualAdd.value = false
  manualModelId.value = ''
  manualModelName.value = ''
  manualModelCaps.value = ['text']
  manualCapsTouched.value = false
  testResults.value = {}
}

function selectProvider(p: ModelProvider) {
  creatingNew.value = false
  showPresetPicker.value = false
  selectedId.value = p.id
  draft.value = draftFromProvider(p)
  resetTransientPanels()
}

function startAddFromPreset(preset: ProviderPreset) {
  creatingNew.value = true
  showPresetPicker.value = false
  selectedId.value = ''
  draft.value = {
    id: '',
    name: preset.id === 'custom' ? '' : preset.name,
    preset: preset.id,
    protocol: preset.protocol,
    enabled: true,
    base_url: preset.base_url,
    asr_base_url: preset.asr_base_url,
    image_base_url: preset.image_base_url,
    models: [],
    api_key: '',
    clear_api_key: false,
  }
  resetTransientPanels()
}

function cancelCreate() {
  creatingNew.value = false
  showPresetPicker.value = false
  resetTransientPanels()
  if (providers.value.length) {
    const first = providers.value[0]
    selectedId.value = first.id
    draft.value = draftFromProvider(first)
  } else {
    draft.value = emptyDraft()
  }
}

watch(manualModelId, (val) => {
  if (!manualCapsTouched.value && val.trim()) {
    manualModelCaps.value = inferClientModelCapabilities(val)
  }
})

function toggleManualCap(cap: ModelCapability) {
  manualCapsTouched.value = true
  const set = new Set(manualModelCaps.value)
  if (set.has(cap)) {
    if (set.size > 1) set.delete(cap)
  } else {
    set.add(cap)
  }
  manualModelCaps.value = ALL_CAPABILITIES.filter((c) => set.has(c))
}

function addManualModel() {
  const id = manualModelId.value.trim()
  if (!id) return session.report('请输入模型 ID')
  if (/\s/.test(id)) return session.report('模型 ID 不能包含空格')
  if (draft.value.models.some((m) => m.id === id)) {
    return session.report(`模型 ${id} 已在列表中`)
  }
  draft.value.models.unshift({
    id,
    display_name: manualModelName.value.trim(),
    enabled: true,
    capabilities: [...manualModelCaps.value],
  })
  manualModelId.value = ''
  manualModelName.value = ''
  manualModelCaps.value = ['text']
  manualCapsTouched.value = false
  showManualAdd.value = false
}

function toggleModelCapability(model: ProviderModel, cap: ModelCapability) {
  const set = new Set(model.capabilities)
  if (set.has(cap)) {
    if (set.size <= 1) return
    set.delete(cap)
  } else {
    set.add(cap)
  }
  model.capabilities = ALL_CAPABILITIES.filter((c) => set.has(c))
}

function removeModel(modelId: string) {
  draft.value.models = draft.value.models.filter((m) => m.id !== modelId)
  const nextResults = { ...testResults.value }
  delete nextResults[modelId]
  testResults.value = nextResults
}

const filteredModels = computed(() => {
  const q = modelFilter.value.trim().toLowerCase()
  if (!q) return draft.value.models
  return draft.value.models.filter((m) => `${m.id} ${m.display_name}`.toLowerCase().includes(q))
})

const filteredFetchedModels = computed(() => {
  const q = fetchedQuery.value.trim().toLowerCase()
  if (!q) return fetchedModels.value
  return fetchedModels.value.filter((m) => `${m.id} ${m.display_name} ${m.owned_by}`.toLowerCase().includes(q))
})

const existingModelIdSet = computed(() => new Set(draft.value.models.map((m) => m.id)))

async function handleFetchModels() {
  const url = draft.value.base_url.trim()
  if (!url) {
    fetchError.value = '请先填写对话 Base URL 再拉取模型列表'
    return
  }
  fetchingModels.value = true
  fetchError.value = ''
  try {
    const res = await modelsApi.fetchModels({
      provider_id: creatingNew.value ? null : activeProvider.value?.id || null,
      base_url: url,
      api_key: draft.value.api_key.trim(),
    })
    if (disposed) return
    fetchedModels.value = res.models || []
    fetchedOpen.value = true
    fetchedQuery.value = ''
    selectedFetchIds.value = []
    if (!fetchedModels.value.length) {
      fetchError.value = '服务商返回了空的模型列表，可改用「手动添加」填写模型 ID'
    }
  } catch (cause) {
    if (!disposed) {
      fetchError.value = cause instanceof Error ? cause.message : '拉取模型列表失败'
    }
  } finally {
    if (!disposed) fetchingModels.value = false
  }
}

function toggleFetchedPick(id: string) {
  const set = new Set(selectedFetchIds.value)
  if (set.has(id)) set.delete(id)
  else set.add(id)
  selectedFetchIds.value = Array.from(set)
}

function selectAllFilteredFetched() {
  const existing = existingModelIdSet.value
  const set = new Set(selectedFetchIds.value)
  for (const item of filteredFetchedModels.value) {
    if (!existing.has(item.id)) set.add(item.id)
  }
  selectedFetchIds.value = Array.from(set)
}

function addSelectedFetchedModels() {
  const picked = new Set(selectedFetchIds.value)
  const existing = existingModelIdSet.value
  let added = 0
  for (const item of fetchedModels.value) {
    if (!picked.has(item.id) || existing.has(item.id)) continue
    draft.value.models.push({
      id: item.id,
      display_name: item.display_name || '',
      enabled: true,
      capabilities: item.capabilities.length ? [...item.capabilities] : ['text'],
    })
    added++
  }
  selectedFetchIds.value = []
  fetchedOpen.value = false
  if (added > 0) {
    session.message = `已添加 ${added} 个模型到列表，点击「保存服务商」生效`
  }
}

async function testSingleModel(model: ProviderModel) {
  if (testingModelId.value || !connected.value) return
  testingModelId.value = model.id
  const primaryCap: ModelCapability = model.capabilities.includes('text')
    ? 'text'
    : model.capabilities.includes('vision')
      ? 'vision'
      : model.capabilities[0] || 'text'
  try {
    const res = await modelsApi.testModel({
      provider_id: creatingNew.value ? null : activeProvider.value?.id || null,
      base_url: draft.value.base_url.trim(),
      asr_base_url: draft.value.asr_base_url.trim(),
      image_base_url: draft.value.image_base_url.trim(),
      protocol: draft.value.protocol,
      model_id: model.id,
      capability: primaryCap,
      api_key: draft.value.api_key.trim(),
    })
    if (!disposed) {
      testResults.value = { ...testResults.value, [model.id]: res }
    }
  } catch (cause) {
    if (!disposed) {
      testResults.value = {
        ...testResults.value,
        [model.id]: {
          ok: false,
          model: model.id,
          capability: primaryCap,
          elapsed_ms: 0,
          message: cause instanceof Error ? cause.message : '测试失败',
        },
      }
    }
  } finally {
    if (!disposed) testingModelId.value = ''
  }
}

async function saveProvider() {
  if (saving.value || busy.value || !connected.value) return
  if (!draft.value.name.trim()) {
    return session.report('请填写服务商名称')
  }
  if (!draft.value.base_url.trim() && !draft.value.asr_base_url.trim() && !draft.value.image_base_url.trim()) {
    return session.report('请至少填写一个有效的 Base URL')
  }
  saving.value = true
  try {
    const payload = {
      name: draft.value.name.trim(),
      preset: draft.value.preset || 'custom',
      protocol: draft.value.protocol,
      enabled: draft.value.enabled,
      base_url: draft.value.base_url.trim(),
      asr_base_url: draft.value.asr_base_url.trim(),
      image_base_url: draft.value.image_base_url.trim(),
      models: draft.value.models,
      api_key: draft.value.api_key.trim() ? draft.value.api_key.trim() : null,
      clear_api_key: draft.value.clear_api_key,
    }
    const previousIds = new Set(providers.value.map((p) => p.id))
    const updated = creatingNew.value
      ? await modelsApi.createProvider(payload)
      : await modelsApi.updateProvider(activeProvider.value!.id, payload)
    if (disposed) return
    const wasNew = creatingNew.value
    creatingNew.value = false
    emit('hub-updated', updated)
    const target = wasNew
      ? updated.providers.find((p) => !previousIds.has(p.id)) || updated.providers[updated.providers.length - 1]
      : updated.providers.find((p) => p.id === activeProvider.value?.id)
    if (target) {
      selectedId.value = target.id
      draft.value = draftFromProvider(target)
    }
    session.message = wasNew ? `已添加服务商「${payload.name}」` : `服务商「${payload.name}」已保存`
  } catch (cause) {
    if (!disposed) session.report(cause)
  } finally {
    if (!disposed) saving.value = false
  }
}

async function confirmDeleteProvider() {
  const current = activeProvider.value
  if (!current || deleting.value) return
  deleting.value = true
  try {
    const updated = await modelsApi.deleteProvider(current.id)
    if (disposed) return
    emit('hub-updated', updated)
    resetTransientPanels()
    if (updated.providers.length) {
      selectedId.value = updated.providers[0].id
      draft.value = draftFromProvider(updated.providers[0])
    } else {
      selectedId.value = ''
      draft.value = emptyDraft()
    }
    session.message = `已删除服务商「${current.name}」`
  } catch (cause) {
    if (!disposed) session.report(cause)
  } finally {
    if (!disposed) deleting.value = false
  }
}

onUnmounted(() => {
  disposed = true
  draft.value.api_key = ''
})
</script>

<template>
  <section
    id="settings-panel-model-providers"
    role="tabpanel"
    aria-labelledby="settings-tab-model-providers"
    class="settings-card"
  >
    <div class="settings-card-header">
      <div class="settings-card-title-group">
        <div class="settings-service-icon" aria-hidden="true">
          <LiveIcon name="server" />
        </div>
        <div class="min-w-0">
          <h2>模型服务商</h2>
          <p>统一管理官方 API、第三方聚合与本机反代，启用后的模型会自动出现在「默认模型」与工作台菜单中。</p>
        </div>
      </div>
    </div>

    <div class="settings-card-body">
      <!-- Preset Picker Drawer -->
      <div v-if="showPresetPicker || (!providers.length && !creatingNew)" class="mp-preset-box">
        <div class="mp-preset-head">
          <div>
            <strong>{{ providers.length ? '选择预设模板快速添加服务商' : '添加你的第一个模型服务商' }}</strong>
            <p class="m-0 text-xs text-base-content/65">
              选择常用服务商自动填入标准地址与协议，或自定义任意 OpenAI 兼容 / 本机反代地址。
            </p>
          </div>
          <button
            v-if="providers.length"
            type="button"
            class="btn btn-xs btn-ghost btn-square"
            aria-label="收起预设"
            @click="showPresetPicker = false"
          >
            <LiveIcon name="close" />
          </button>
        </div>
        <div class="mp-preset-grid">
          <button
            v-for="preset in presets"
            :key="preset.id"
            type="button"
            class="mp-preset-item"
            @click="startAddFromPreset(preset)"
          >
            <div class="flex items-center justify-between gap-2">
              <strong class="text-xs font-semibold truncate">{{ preset.name }}</strong>
              <span v-if="preset.protocol === 'dashscope'" class="badge badge-xs badge-info badge-soft shrink-0">
                含原生 ASR
              </span>
              <span v-else-if="preset.id === 'local_proxy'" class="badge badge-xs badge-ghost shrink-0">
                本机 HTTP
              </span>
            </div>
            <span class="mp-preset-desc">{{ preset.description }}</span>
          </button>
        </div>
      </div>

      <!-- Main Master-Detail Layout -->
      <div v-if="providers.length || creatingNew" class="mp-layout">
        <!-- Left Provider List -->
        <aside class="mp-sidebar" aria-label="已配置的模型服务商">
          <button
            v-for="item in providers"
            :key="item.id"
            type="button"
            class="mp-provider-row"
            :class="{ active: !creatingNew && selectedId === item.id, 'is-disabled': !item.enabled }"
            @click="selectProvider(item)"
          >
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-1.5 min-w-0">
                <span
                  class="mp-status-dot"
                  :class="
                    !item.enabled
                      ? 'bg-base-content/25'
                      : item.has_api_key || isLoopbackUrl(item.base_url || item.asr_base_url || item.image_base_url)
                        ? 'bg-success'
                        : 'bg-warning'
                  "
                ></span>
                <span class="mp-provider-name truncate">{{ item.name }}</span>
              </div>
              <div class="mp-provider-meta">
                <span>{{ item.models.filter((m) => m.enabled).length }} / {{ item.models.length }} 模型</span>
                <span v-if="!item.enabled">· 已停用</span>
              </div>
            </div>
          </button>

          <button
            v-if="creatingNew"
            type="button"
            class="mp-provider-row active"
          >
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-1.5">
                <span class="mp-status-dot bg-primary"></span>
                <span class="mp-provider-name truncate">{{ draft.name.trim() || '新建服务商' }}</span>
              </div>
              <div class="mp-provider-meta">未保存草稿</div>
            </div>
          </button>

          <button
            type="button"
            class="mp-add-provider-btn"
            :class="{ 'is-active': showPresetPicker }"
            :disabled="busy || !connected"
            @click="showPresetPicker = !showPresetPicker"
          >
            <LiveIcon name="plus" />
            <span>{{ showPresetPicker ? '收起服务商模板' : '添加服务商' }}</span>
          </button>
        </aside>

        <!-- Right Provider Editor -->
        <form
          id="mp-provider-form"
          class="mp-editor settings-form"
          autocomplete="off"
          novalidate
          @submit.prevent="saveProvider"
        >
          <div class="mp-editor-top">
            <div class="flex items-center gap-2 min-w-0 flex-1">
              <input
                v-model="draft.name"
                type="text"
                maxlength="80"
                class="input input-sm input-bordered font-semibold flex-1 min-w-0"
                placeholder="服务商名称（如：阿里云百炼、我的中转站）"
                aria-label="服务商名称"
              />
            </div>
            <div class="flex items-center gap-2 shrink-0">
              <label class="flex items-center gap-1.5 text-xs cursor-pointer select-none m-0!">
                <input v-model="draft.enabled" type="checkbox" class="toggle toggle-xs toggle-primary" />
                <span>启用</span>
              </label>
              <ConfirmPopover
                v-if="!creatingNew && activeProvider"
                title="删除模型服务商"
                :message="`确定删除「${activeProvider.name}」吗？它的本机 API Key 会一并清除，绑定了该服务商的默认模型将恢复未指定。`"
                confirm-label="确定删除"
                :disabled="deleting || saving"
                :confirm-action="confirmDeleteProvider"
              >
                <template #default="{ open }">
                  <button
                    type="button"
                    class="btn btn-xs btn-ghost text-error"
                    :disabled="deleting || saving"
                    @click="open($event)"
                  >
                    <LiveIcon name="trash" />
                    <span>删除</span>
                  </button>
                </template>
              </ConfirmPopover>
              <button
                v-else-if="creatingNew"
                type="button"
                class="btn btn-xs btn-ghost"
                @click="cancelCreate"
              >
                取消
              </button>
            </div>
          </div>

          <div class="mp-conn-grid">
            <div class="settings-field">
              <label for="mp-protocol">
                <span>接口协议</span>
                <span class="settings-field-meta">决定请求路径规则</span>
              </label>
              <select id="mp-protocol" v-model="draft.protocol" class="select select-sm select-bordered w-full">
                <option value="openai_compatible">OpenAI 兼容接口（对话 / 视觉 / /images/edits）</option>
                <option value="dashscope">阿里云百炼 DashScope（兼容对话 + 原生语音 ASR）</option>
              </select>
            </div>

            <div class="settings-field">
              <label for="mp-base-url">
                <span>Base URL</span>
                <span class="settings-field-meta">HTTPS 或本机回环 HTTP</span>
              </label>
              <input
                id="mp-base-url"
                v-model="draft.base_url"
                class="settings-input-mono"
                type="url"
                maxlength="500"
                placeholder="https://api.openai.com/v1 或 http://127.0.0.1:8045/v1"
              />
              <p class="hint">不含 <code>/chat/completions</code>、<code>/images/edits</code> 或 <code>/models</code>。</p>
            </div>
          </div>

          <div v-if="draft.protocol === 'dashscope'" class="settings-field">
            <label for="mp-asr-url">
              <span>语音识别（ASR）原生 Base URL</span>
              <span class="settings-field-meta">百炼音频识别域名</span>
            </label>
            <input
              id="mp-asr-url"
              v-model="draft.asr_base_url"
              class="settings-input-mono"
              type="url"
              maxlength="500"
              placeholder="https://dashscope.aliyuncs.com"
            />
            <p class="hint">与上方对话接口共用同一份 API Key，无需重复填写。</p>
          </div>

          <details v-else class="mp-advanced-urls">
            <summary>高级端点覆盖（可选：当封面生图或语音 ASR 使用不同路径前缀时展开）</summary>
            <div class="mp-conn-grid mt-2.5">
              <div class="settings-field">
                <label for="mp-image-url">
                  <span>封面生图 Base URL</span>
                  <span class="settings-field-meta">留空则复用主 Base URL</span>
                </label>
                <input
                  id="mp-image-url"
                  v-model="draft.image_base_url"
                  class="settings-input-mono"
                  type="url"
                  maxlength="500"
                  placeholder="留空默认复用主 Base URL"
                />
              </div>
              <div class="settings-field">
                <label for="mp-custom-asr-url">
                  <span>语音 ASR Base URL</span>
                  <span class="settings-field-meta">仅兼容 Qwen 音频协议的网关</span>
                </label>
                <input
                  id="mp-custom-asr-url"
                  v-model="draft.asr_base_url"
                  class="settings-input-mono"
                  type="url"
                  maxlength="500"
                  placeholder="可选，如 https://dashscope.aliyuncs.com"
                />
              </div>
            </div>
          </details>

          <div class="settings-field">
            <label for="mp-api-key">
              <span>API Key</span>
              <span
                class="secret-field-status"
                :class="{ 'is-configured': Boolean(!creatingNew && activeProvider?.has_api_key && !draft.clear_api_key) }"
              >
                {{
                  creatingNew
                    ? (draft.api_key.trim() ? '待保存' : '未填写')
                    : draft.clear_api_key
                      ? '保存时清空'
                      : activeProvider?.has_api_key
                        ? '已配置'
                        : '未配置'
                }}
              </span>
            </label>
            <SecretInput
              v-if="!creatingNew && activeProvider"
              id="mp-api-key"
              v-model="draft.api_key"
              :saved="activeProvider.has_api_key && !draft.clear_api_key"
              :secret-name="activeProvider.secret_name"
              :preview="draft.clear_api_key ? '' : activeProvider.api_key_preview"
              :disabled="busy || saving"
              placeholder="填写服务商 API Key（本机反代可留空）"
            />
            <input
              v-else
              id="mp-api-key"
              v-model="draft.api_key"
              type="password"
              autocomplete="new-password"
              class="settings-input-mono"
              placeholder="填写服务商 API Key（保存至 Windows 凭据管理器；本机反代可留空）"
            />
            <div class="flex items-center justify-between gap-2">
              <p class="hint m-0!">一个服务商只存一份密钥，旗下对话、视觉、生图与语音模型自动共用。</p>
              <button
                v-if="!creatingNew && activeProvider?.has_api_key && !draft.clear_api_key"
                type="button"
                class="btn btn-xs btn-ghost text-error shrink-0 h-5 min-h-0 px-1.5"
                @click="draft.clear_api_key = true; draft.api_key = ''"
              >
                清除密钥
              </button>
              <button
                v-else-if="draft.clear_api_key"
                type="button"
                class="btn btn-xs btn-ghost shrink-0 h-5 min-h-0 px-1.5"
                @click="draft.clear_api_key = false"
              >
                撤销清除
              </button>
            </div>
          </div>

          <!-- Models Management -->
          <div class="mp-models-section">
            <div class="mp-models-header">
              <div>
                <strong class="text-xs font-semibold">模型列表（{{ draft.models.length }}）</strong>
                <span class="text-[11px] text-base-content/60 ml-2">点击能力标签可随时切换适用场景</span>
              </div>
              <div class="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  class="btn btn-xs btn-outline settings-btn-outline"
                  :disabled="fetchingModels || !draft.base_url.trim() || !connected"
                  @click="handleFetchModels"
                >
                  <span v-if="fetchingModels" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
                  <LiveIcon v-else name="refresh" />
                  <span>{{ fetchingModels ? '拉取中…' : '获取模型列表' }}</span>
                </button>
                <button
                  type="button"
                  class="btn btn-xs btn-ghost"
                  @click="showManualAdd = !showManualAdd"
                >
                  <LiveIcon name="plus" />
                  <span>手动添加</span>
                </button>
              </div>
            </div>

            <p v-if="fetchError" class="text-xs text-error m-0">{{ fetchError }}</p>

            <!-- Remote Fetched Models Picker -->
            <div v-if="fetchedOpen" class="mp-fetch-drawer">
              <div class="flex items-center justify-between gap-2 mb-2">
                <span class="text-xs font-semibold">
                  远端发现 {{ fetchedModels.length }} 个模型（已勾选 {{ selectedFetchIds.length }} 个）
                </span>
                <div class="flex items-center gap-1">
                  <button type="button" class="btn btn-xs btn-ghost" @click="selectAllFilteredFetched">全选当前</button>
                  <button type="button" class="btn btn-xs btn-ghost" @click="selectedFetchIds = []">清空</button>
                  <button
                    type="button"
                    class="btn btn-xs btn-primary"
                    :disabled="!selectedFetchIds.length"
                    @click="addSelectedFetchedModels"
                  >
                    添加所选 ({{ selectedFetchIds.length }})
                  </button>
                  <button type="button" class="btn btn-xs btn-ghost btn-square" aria-label="关闭" @click="fetchedOpen = false">
                    <LiveIcon name="close" />
                  </button>
                </div>
              </div>
              <input
                v-model="fetchedQuery"
                type="text"
                class="input input-xs input-bordered w-full mb-2"
                autocomplete="off"
                placeholder="按模型 ID 关键字筛选（如 qwen、gpt、gemini、image、asr）…"
              />
              <div class="mp-fetch-list">
                <label
                  v-for="item in filteredFetchedModels"
                  :key="item.id"
                  class="mp-fetch-row"
                  :class="{ 'is-existing': existingModelIdSet.has(item.id) }"
                >
                  <input
                    type="checkbox"
                    class="checkbox checkbox-xs checkbox-primary"
                    :checked="existingModelIdSet.has(item.id) || selectedFetchIds.includes(item.id)"
                    :disabled="existingModelIdSet.has(item.id)"
                    @change="toggleFetchedPick(item.id)"
                  />
                  <span class="font-mono text-xs truncate flex-1">{{ item.id }}</span>
                  <div class="flex items-center gap-1 shrink-0">
                    <span
                      v-for="cap in item.capabilities"
                      :key="cap"
                      class="badge badge-xs badge-soft"
                      :class="CAPABILITY_BADGE_CLASS[cap]"
                    >
                      {{ CAPABILITY_LABELS[cap] }}
                    </span>
                    <span v-if="existingModelIdSet.has(item.id)" class="text-[11px] opacity-60">已添加</span>
                  </div>
                </label>
                <p v-if="!filteredFetchedModels.length" class="text-xs opacity-60 text-center py-3 m-0">
                  没有匹配「{{ fetchedQuery }}」的模型
                </p>
              </div>
            </div>

            <!-- Manual Add Model Form -->
            <div v-if="showManualAdd" class="mp-manual-box">
              <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
                <input
                  v-model="manualModelId"
                  type="text"
                  class="input input-xs input-bordered font-mono"
                  autocomplete="off"
                  placeholder="模型 API ID（如 qwen3.5-flash、gpt-image-1）"
                  @keydown.enter.prevent="addManualModel"
                />
                <input
                  v-model="manualModelName"
                  type="text"
                  class="input input-xs input-bordered"
                  autocomplete="off"
                  placeholder="显示名称（可选，留空直接显示 ID）"
                  @keydown.enter.prevent="addManualModel"
                />
              </div>
              <div class="flex flex-wrap items-center justify-between gap-2 mt-2">
                <div class="flex items-center gap-1.5 flex-wrap">
                  <span class="text-[11px] text-base-content/65">适用能力：</span>
                  <button
                    v-for="cap in ALL_CAPABILITIES"
                    :key="cap"
                    type="button"
                    class="mp-cap-pill"
                    :class="manualModelCaps.includes(cap) ? 'is-on' : ''"
                    :title="CAPABILITY_HINTS[cap]"
                    @click="toggleManualCap(cap)"
                  >
                    {{ CAPABILITY_LABELS[cap] }}
                  </button>
                </div>
                <div class="flex items-center gap-1.5">
                  <button type="button" class="btn btn-xs btn-ghost" @click="showManualAdd = false">取消</button>
                  <button type="button" class="btn btn-xs btn-primary" @click="addManualModel">加入列表</button>
                </div>
              </div>
            </div>

            <!-- Filter existing models if many -->
            <input
              v-if="draft.models.length > 6"
              v-model="modelFilter"
              type="text"
              class="input input-xs input-bordered w-full"
              autocomplete="off"
              placeholder="筛选已添加的模型…"
            />

            <!-- Added Models List -->
            <div v-if="filteredModels.length" class="mp-model-list">
              <div
                v-for="model in filteredModels"
                :key="model.id"
                class="mp-model-row"
                :class="{ 'is-disabled': !model.enabled }"
              >
                <div class="flex items-center gap-2 min-w-0 flex-1">
                  <input
                    v-model="model.enabled"
                    type="checkbox"
                    class="checkbox checkbox-xs checkbox-primary shrink-0"
                    :aria-label="`启用模型 ${model.id}`"
                  />
                  <div class="min-w-0 flex-1">
                    <div class="flex items-center gap-1.5 min-w-0">
                      <span class="text-xs font-semibold truncate">{{ model.display_name || model.id }}</span>
                      <span
                        v-if="model.display_name && model.display_name !== model.id"
                        class="text-[11px] font-mono opacity-60 truncate"
                      >
                        {{ model.id }}
                      </span>
                    </div>
                    <div
                      v-if="testResults[model.id]"
                      class="text-[11px] mt-0.5 leading-snug"
                      :class="testResults[model.id].ok ? 'text-success' : 'text-error'"
                    >
                      <span>{{ testResults[model.id].message }}</span>
                      <span
                        v-if="testResults[model.id].elapsed_ms"
                        class="opacity-75 tabular-nums whitespace-nowrap ml-1"
                      >
                        ({{ (testResults[model.id].elapsed_ms / 1000).toFixed(2) }}s)
                      </span>
                    </div>
                  </div>
                </div>

                <div class="flex items-center gap-1 shrink-0 flex-wrap justify-end">
                  <button
                    v-for="cap in ALL_CAPABILITIES"
                    :key="cap"
                    type="button"
                    class="mp-cap-pill"
                    :class="model.capabilities.includes(cap) ? 'is-on' : ''"
                    :title="`${CAPABILITY_HINTS[cap]}（点击切换）`"
                    @click="toggleModelCapability(model, cap)"
                  >
                    {{ CAPABILITY_LABELS[cap] }}
                  </button>
                  <button
                    type="button"
                    class="btn btn-xs btn-ghost h-6 min-h-0 px-1.5 ml-1"
                    :disabled="Boolean(testingModelId) || !connected"
                    title="测试该模型连通性"
                    @click="testSingleModel(model)"
                  >
                    <span v-if="testingModelId === model.id" class="loading loading-spinner loading-xs"></span>
                    <span v-else class="text-[11px]">测试</span>
                  </button>
                  <button
                    type="button"
                    class="btn btn-xs btn-ghost btn-square h-6 w-6 min-h-0 text-base-content/55 hover:text-error"
                    :aria-label="`移除模型 ${model.id}`"
                    title="移除模型"
                    @click="removeModel(model.id)"
                  >
                    <LiveIcon name="close" />
                  </button>
                </div>
              </div>
            </div>
            <div v-else class="mp-empty-models">
              <span>暂无模型。点击上方「获取模型列表」自动拉取，或「手动添加」常用模型 ID。</span>
            </div>
          </div>
        </form>
      </div>

      <div v-if="providers.length || creatingNew" class="settings-card-footer mp-card-footer">
        <p class="settings-footer-note">
          保存后前往
          <button type="button" class="link link-primary text-xs" @click="emit('open-assignments')">默认模型</button>
          为粗剪、精剪、语音与封面分配模型。
        </p>
        <div class="settings-actions">
          <span v-if="dirty" class="badge badge-soft badge-primary badge-sm">未保存</span>
          <button
            type="submit"
            form="mp-provider-form"
            class="btn btn-sm btn-primary"
            :disabled="busy || saving || !connected"
          >
            <span v-if="saving" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
            {{ saving ? '保存中…' : creatingNew ? '创建服务商' : '保存服务商' }}
          </button>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.mp-preset-box {
  padding: 14px;
  border: 1px solid var(--app-border);
  border-radius: 12px;
  background: var(--surface-soft);
  margin-bottom: 14px;
}

.mp-preset-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 10px;
}

.mp-preset-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.mp-preset-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 10px 12px;
  border: 1px solid var(--app-border);
  border-radius: 9px;
  background: var(--card-bg);
  text-align: left;
  cursor: pointer;
  transition: border-color 140ms ease, background 140ms ease;
}

.mp-preset-item:hover {
  border-color: var(--color-primary);
  background: var(--accent-soft);
}

.mp-preset-desc {
  font-size: 11px;
  color: var(--text-muted);
  line-height: 1.4;
}

.mp-layout {
  display: grid;
  grid-template-columns: 184px minmax(0, 1fr);
  gap: 14px;
  align-items: start;
}

.mp-sidebar {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 6px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--surface-soft);
}

.mp-provider-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 8px 10px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--color-base-content);
  text-align: left;
  cursor: pointer;
  transition: background 120ms ease, border-color 120ms ease;
}

.mp-provider-row:hover:not(.active) {
  background: var(--card-bg);
}

.mp-provider-row.active {
  background: var(--accent-soft);
  border-color: var(--accent-border);
}

.mp-provider-row.is-disabled {
  opacity: 0.65;
}

.mp-status-dot {
  width: 6px;
  height: 6px;
  border-radius: 9999px;
  flex: none;
}

.mp-provider-name {
  font-size: 12.5px;
  font-weight: 600;
}

.mp-provider-meta {
  font-size: 11px;
  color: var(--text-muted);
  margin-top: 2px;
  padding-left: 12px;
}

.mp-add-provider-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  width: 100%;
  margin-top: 4px;
  padding: 7px 10px;
  border: 1px dashed var(--app-border);
  border-radius: 8px;
  background: transparent;
  color: var(--color-primary);
  font-size: 12px;
  font-weight: 550;
  cursor: pointer;
  transition: border-color 140ms ease, background 140ms ease;
}

.mp-add-provider-btn:hover:not(:disabled),
.mp-add-provider-btn.is-active {
  border-color: var(--color-primary);
  background: var(--accent-soft);
}

.mp-add-provider-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.mp-add-provider-btn .live-icon {
  width: 13px;
  height: 13px;
}

.mp-editor {
  min-width: 0;
}

.mp-editor-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.mp-conn-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 10px;
}

.mp-advanced-urls {
  padding: 8px 10px;
  border: 1px solid var(--app-border);
  border-radius: 9px;
  background: var(--surface-soft);
  font-size: 12px;
}

.mp-advanced-urls summary {
  cursor: pointer;
  color: var(--text-muted);
  user-select: none;
}

.mp-models-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--app-border);
}

.mp-models-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.mp-fetch-drawer,
.mp-manual-box {
  padding: 10px 12px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--surface-soft);
}

.mp-fetch-list {
  max-height: 220px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.mp-fetch-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 8px;
  border-radius: 6px;
  cursor: pointer;
  margin: 0 !important;
}

.mp-fetch-row:hover:not(.is-existing) {
  background: var(--card-bg);
}

.mp-fetch-row.is-existing {
  opacity: 0.6;
  cursor: default;
}

.mp-model-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
  max-height: 300px;
  overflow-y: auto;
}

.mp-model-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 10px;
  border: 1px solid var(--app-border);
  border-radius: 9px;
  background: var(--surface-soft);
}

.mp-model-row.is-disabled {
  opacity: 0.55;
}

.mp-cap-pill {
  padding: 1px 6px;
  border: 1px solid var(--app-border);
  border-radius: 9999px;
  background: transparent;
  color: var(--text-muted);
  font-size: 10.5px;
  line-height: 1.5;
  cursor: pointer;
  transition: all 120ms ease;
}

.mp-cap-pill:hover {
  border-color: var(--accent-border);
  color: var(--color-base-content);
}

.mp-cap-pill.is-on {
  border-color: var(--accent-border);
  background: var(--accent-soft);
  color: var(--color-primary);
  font-weight: 600;
}

.mp-empty-models {
  padding: 16px 12px;
  border: 1px dashed var(--app-border);
  border-radius: 10px;
  text-align: center;
  font-size: 12px;
  color: var(--text-muted);
}

.mp-card-footer {
  margin-top: 18px;
}

@media (max-width: 640px) {
  .mp-preset-grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .mp-layout {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
