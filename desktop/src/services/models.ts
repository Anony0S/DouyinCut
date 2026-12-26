import { api } from '../api'

export type ModelCapability = 'text' | 'vision' | 'image_edit' | 'asr'
export type ModelRole = 'roughcut' | 'finecut' | 'asr' | 'cover_image' | 'publish_copy'
export type ProviderProtocol = 'openai_compatible' | 'dashscope'

export type ProviderModel = {
  id: string
  display_name: string
  enabled: boolean
  capabilities: ModelCapability[]
}

export type ModelProvider = {
  id: string
  name: string
  preset: string
  protocol: ProviderProtocol
  enabled: boolean
  base_url: string
  asr_base_url: string
  image_base_url: string
  models: ProviderModel[]
  secret_name: string
  has_api_key: boolean
  api_key_preview: string
}

export type ModelBinding = {
  provider_id: string
  model_id: string
}

export type ModelAssignments = {
  roughcut: ModelBinding | null
  finecut: ModelBinding | null
  asr: ModelBinding | null
  cover_image: ModelBinding | null
  publish_copy: ModelBinding | null
}

export type ModelRuntimeSettings = {
  chat_timeout_seconds: number
  image_timeout_seconds: number
  asr_timeout_seconds: number
  asr_concurrency: number
}

export type SuggestedModel = {
  id: string
  display_name: string
  capabilities: ModelCapability[]
}

export type ProviderPreset = {
  id: string
  name: string
  protocol: ProviderProtocol
  base_url: string
  asr_base_url: string
  image_base_url: string
  description: string
  suggested_models: SuggestedModel[]
}

export type ModelHubState = {
  version: number
  providers: ModelProvider[]
  assignments: ModelAssignments
  runtime: ModelRuntimeSettings
  presets: ProviderPreset[]
}

export type ProviderUpsertPayload = {
  id?: string
  name: string
  preset: string
  protocol: ProviderProtocol
  enabled: boolean
  base_url: string
  asr_base_url: string
  image_base_url: string
  models: ProviderModel[]
  api_key?: string | null
  clear_api_key?: boolean
}

export type FetchedModelItem = {
  id: string
  display_name: string
  owned_by: string
  capabilities: ModelCapability[]
}

export type FetchModelsResponse = {
  models: FetchedModelItem[]
  count: number
  elapsed_ms: number
}

export type ModelHubTestResult = {
  ok: boolean
  model: string
  capability: ModelCapability
  elapsed_ms: number
  message: string
}

export const ALL_CAPABILITIES: readonly ModelCapability[] = ['text', 'vision', 'image_edit', 'asr']

export const CAPABILITY_LABELS: Record<ModelCapability, string> = {
  text: '文本',
  vision: '视觉',
  image_edit: '生图',
  asr: '语音',
}

export const CAPABILITY_HINTS: Record<ModelCapability, string> = {
  text: '文本对话与选片决策',
  vision: '多模态看图与精剪工具调用',
  image_edit: 'OpenAI /images/edits 封面生图',
  asr: 'Qwen 原生多模态音频句级转写',
}

export const CAPABILITY_BADGE_CLASS: Record<ModelCapability, string> = {
  text: 'ui-badge-accent',
  vision: 'ui-badge-info',
  image_edit: 'ui-badge-warning',
  asr: 'ui-badge-success',
}

export function inferClientModelCapabilities(modelId: string): ModelCapability[] {
  const lowered = (modelId || '').trim().toLowerCase()
  if (!lowered) return ['text']
  if (/(asr|qwen-audio|qwen2-audio|qwen3-asr|whisper|paraformer|sensevoice|fun-asr|transcribe)/.test(lowered)) {
    return ['asr']
  }
  if (/(gpt-image|dall-e|imagen|flux|sdxl|stable-diffusion|seedream|wanx|qwen-image|image-edit|kolors|nano-banana|ideogram|recraft)/.test(lowered) || (lowered.includes('gemini') && lowered.includes('image'))) {
    return ['image_edit']
  }
  if (/(-vl|_vl|vl-|vision|omni|gpt-4o|gpt-4\.1|gpt-5|gemini-2|gemini-3|gemini-1\.5|claude-3|claude-4|claude-sonnet|claude-opus|qwen3\.5|qwen2\.5-vl|qwen3-vl|glm-4v|internvl)/.test(lowered)) {
    return ['text', 'vision']
  }
  return ['text']
}

export function isLoopbackUrl(url: string): boolean {
  try {
    const host = new URL(url).hostname.toLowerCase()
    return host === 'localhost' || host === '127.0.0.1' || host === '::1' || host === '[::1]'
  } catch {
    return false
  }
}

export function providerHasUsableEndpoint(provider: ModelProvider, capability?: ModelCapability): boolean {
  if (!provider.enabled) return false
  if (capability === 'asr') {
    return Boolean(provider.asr_base_url || (provider.protocol === 'dashscope' && provider.base_url))
  }
  if (capability === 'image_edit') {
    return Boolean(provider.image_base_url || provider.base_url)
  }
  return Boolean(provider.base_url)
}

export type GroupedModelOption = {
  provider: ModelProvider
  models: ProviderModel[]
}

export function buildGroupedModelOptions(
  hub: ModelHubState | null,
  capability?: ModelCapability,
  showAll = false,
): GroupedModelOption[] {
  if (!hub) return []
  const groups: GroupedModelOption[] = []
  for (const provider of hub.providers) {
    if (!providerHasUsableEndpoint(provider, capability)) continue
    const models = provider.models.filter((m) => {
      if (!m.enabled) return false
      if (showAll || !capability) return true
      return m.capabilities.includes(capability)
    })
    if (models.length) groups.push({ provider, models })
  }
  return groups
}

export function effectiveRoleBinding(hub: ModelHubState | null, role: ModelRole): ModelBinding | null {
  if (!hub) return null
  const direct = hub.assignments[role]
  if (direct) return direct
  if (role === 'finecut' || role === 'publish_copy') {
    return hub.assignments.roughcut
  }
  return null
}

export function resolveBindingDisplay(
  hub: ModelHubState | null,
  binding: ModelBinding | null | undefined,
): { providerName: string; modelLabel: string; modelId: string; missing: boolean } | null {
  if (!binding) return null
  const provider = hub?.providers.find((p) => p.id === binding.provider_id)
  if (!provider) {
    return { providerName: binding.provider_id, modelLabel: binding.model_id, modelId: binding.model_id, missing: true }
  }
  const model = provider.models.find((m) => m.id === binding.model_id)
  return {
    providerName: provider.name,
    modelLabel: model?.display_name || binding.model_id,
    modelId: binding.model_id,
    missing: !provider.enabled,
  }
}

export const modelsApi = {
  load: () => api<ModelHubState>('/settings/models'),
  createProvider: (payload: ProviderUpsertPayload) =>
    api<ModelHubState>('/settings/models/providers', 'POST', payload),
  updateProvider: (id: string, payload: ProviderUpsertPayload) =>
    api<ModelHubState>(`/settings/models/providers/${encodeURIComponent(id)}`, 'PATCH', payload),
  deleteProvider: (id: string) =>
    api<ModelHubState>(`/settings/models/providers/${encodeURIComponent(id)}`, 'DELETE'),
  fetchModels: (payload: { provider_id?: string | null; base_url: string; api_key?: string }) =>
    api<FetchModelsResponse>('/settings/models/fetch-models', 'POST', payload),
  testModel: (payload: {
    provider_id?: string | null
    base_url?: string
    asr_base_url?: string
    image_base_url?: string
    protocol?: ProviderProtocol
    model_id: string
    capability: ModelCapability
    api_key?: string
    timeout_seconds?: number
  }) => api<ModelHubTestResult>('/settings/models/test', 'POST', payload),
  saveAssignments: (assignments: ModelAssignments, runtime?: ModelRuntimeSettings) =>
    api<ModelHubState>('/settings/models/assignments', 'PUT', { assignments, ...(runtime ? { runtime } : {}) }),
}
