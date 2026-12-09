<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { projectsApi, type EditingPrompt } from '../services/projects'
import { useSessionStore } from '../stores/session'
import PromptMarkdownModal, { type PromptModalDraft, type PromptModalMode } from './PromptMarkdownModal.vue'

const props = defineProps<{
  disabled: boolean
  connected: boolean
  assetId: string
}>()

const promptId = defineModel<string | null>('promptId', { required: true })
const promptName = defineModel<string>('promptName', { required: true })
const instructions = defineModel<string>('instructions', { required: true })
const supplement = defineModel<string>('supplement', { required: true })

const session = useSessionStore()
const prompts = ref<EditingPrompt[]>([])
const loading = ref(false)
const loadError = ref('')
const modal = ref<InstanceType<typeof PromptMarkdownModal>>()
const mode = ref<PromptModalMode>('view')
const editingId = ref('')
const viewingSnapshot = ref(false)
const busy = ref(false)
const defaultBusyId = ref('')
const actionError = ref('')
const supplementOpen = ref(Boolean(supplement.value.trim()))

const matchedPrompt = computed(() =>
  promptId.value ? prompts.value.find(item => item.id === promptId.value) ?? null : null,
)
const hasDetachedSnapshot = computed(() =>
  !loading.value && !loadError.value && !matchedPrompt.value && Boolean(instructions.value.trim()),
)

function applyPrompt(item: EditingPrompt | null) {
  promptId.value = item?.id ?? null
  promptName.value = item?.name ?? ''
  instructions.value = item?.prompt ?? ''
}

function defaultPrompt() {
  return prompts.value.find(item => item.is_default) ?? prompts.value[0] ?? null
}

function syncWithProject() {
  if (matchedPrompt.value) {
    promptName.value = matchedPrompt.value.name
    instructions.value = matchedPrompt.value.prompt
    return
  }
  if (!instructions.value.trim()) {
    const fallback = defaultPrompt()
    if (fallback) applyPrompt(fallback)
  }
}

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    prompts.value = await projectsApi.editingPrompts()
    syncWithProject()
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '剪辑要求加载失败'
  } finally {
    loading.value = false
  }
}

onMounted(load)

watch(() => props.assetId, () => {
  supplementOpen.value = Boolean(supplement.value.trim())
  if (!loading.value && !loadError.value) syncWithProject()
})

watch(supplement, value => {
  if (value.trim()) supplementOpen.value = true
})

function selectItem(item: EditingPrompt) {
  if (props.disabled) return
  applyPrompt(item)
}

function open(action: PromptModalMode, item?: EditingPrompt) {
  mode.value = action
  editingId.value = item?.id ?? ''
  viewingSnapshot.value = false
  actionError.value = ''
  void modal.value?.open(action, item
    ? { name: item.name, prompt: item.prompt, is_default: item.is_default }
    : { name: '', prompt: '', is_default: prompts.value.length === 0 })
}

function openSnapshotView() {
  mode.value = 'view'
  editingId.value = ''
  viewingSnapshot.value = true
  actionError.value = ''
  void modal.value?.open('view', {
    name: promptName.value.trim() || '当前项目独立剪辑要求',
    prompt: instructions.value,
  })
}

function openSaveSnapshotAsTemplate() {
  mode.value = 'new'
  editingId.value = ''
  viewingSnapshot.value = false
  actionError.value = ''
  void modal.value?.open('new', {
    name: promptName.value.trim() || '自定义剪辑要求',
    prompt: instructions.value,
    is_default: prompts.value.length === 0,
  })
}

function switchToEdit() {
  const item = prompts.value.find(entry => entry.id === editingId.value)
  if (item) open('edit', item)
}

function applySavedListUpdate(saved: EditingPrompt, creating: boolean) {
  const next = creating
    ? [...prompts.value, saved]
    : prompts.value.map(item => item.id === saved.id ? saved : item)
  prompts.value = saved.is_default
    ? next.map(item => ({ ...item, is_default: item.id === saved.id }))
    : next
}

async function save(draft: PromptModalDraft) {
  if (busy.value) return
  const creating = mode.value === 'new'
  busy.value = true
  actionError.value = ''
  try {
    const payload = { name: draft.name, prompt: draft.prompt, is_default: Boolean(draft.is_default) }
    const saved = creating
      ? await projectsApi.createEditingPrompt(payload)
      : await projectsApi.updateEditingPrompt(editingId.value, payload)
    applySavedListUpdate(saved, creating)
    if (creating || promptId.value === saved.id) applyPrompt(saved)
    modal.value?.close()
    session.message = creating ? `已新增剪辑要求「${saved.name}」` : `已更新剪辑要求「${saved.name}」`
  } catch (error) {
    actionError.value = error instanceof Error ? error.message : '剪辑要求保存失败'
  } finally {
    busy.value = false
  }
}

async function setDefault(item: EditingPrompt) {
  if (props.disabled || !props.connected || defaultBusyId.value || item.is_default) return
  defaultBusyId.value = item.id
  try {
    prompts.value = await projectsApi.setDefaultEditingPrompt(item.id)
    session.message = `已将「${item.name}」设为新项目默认剪辑要求`
  } catch (error) {
    session.error = error instanceof Error ? error.message : '设置默认剪辑要求失败'
  } finally {
    defaultBusyId.value = ''
  }
}

async function remove() {
  if (busy.value) return
  busy.value = true
  actionError.value = ''
  try {
    const removed = prompts.value.find(item => item.id === editingId.value)
    await projectsApi.deleteEditingPrompt(editingId.value)
    const remaining = prompts.value.filter(item => item.id !== editingId.value)
    if (removed?.is_default && remaining.length) {
      prompts.value = remaining.map((item, index) => ({ ...item, is_default: index === 0 }))
    } else {
      prompts.value = remaining
    }
    if (promptId.value === editingId.value) applyPrompt(defaultPrompt())
    modal.value?.close()
    if (removed) session.message = `已删除剪辑要求「${removed.name}」`
  } catch (error) {
    actionError.value = error instanceof Error ? error.message : '剪辑要求删除失败'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="card card-border bg-base-200/55 my-3" aria-labelledby="editing-prompt-heading">
    <div class="card-body gap-2 p-3">
      <div class="flex items-center justify-between gap-2">
        <h4 id="editing-prompt-heading" class="m-0 text-sm font-semibold">剪辑要求</h4>
        <button type="button" class="btn btn-xs text-xs! font-normal!"
          :disabled="disabled || !connected || loading || Boolean(loadError)"
          @click="open('new')">
          新增模板
        </button>
      </div>

      <div v-if="hasDetachedSnapshot"
        class="rounded-box border border-warning/40 bg-warning/8 p-2.5 text-xs">
      <div class="flex flex-wrap items-center justify-between gap-1.5">
        <span class="font-medium text-base-content">
          当前使用独立快照{{ promptName.trim() ? `（原模板：${promptName.trim()}）` : '' }}
        </span>
        <div class="flex flex-wrap gap-1">
          <button type="button" class="btn btn-ghost btn-xs text-xs! font-normal!" @click="openSnapshotView">查看</button>
          <button type="button" class="btn btn-ghost btn-xs text-xs! font-normal!" :disabled="disabled || !connected"
            @click="openSaveSnapshotAsTemplate">另存为模板</button>
        </div>
      </div>
    </div>

      <div class="max-h-56 overflow-y-auto pr-0.5">
      <p v-if="loading" class="text-xs text-base-content/60" role="status">正在读取剪辑要求模板…</p>
      <div v-else-if="loadError" class="flex flex-wrap items-center gap-2 text-xs text-error" role="alert">
        <span>{{ loadError }}</span>
        <button type="button" class="btn btn-xs text-xs! font-normal!" @click="load">重试</button>
      </div>
      <p v-else-if="!prompts.length"
        class="rounded-box border border-dashed border-base-300 p-3 text-xs text-base-content/60">
        暂无剪辑要求模板。点击右上角“新增模板”后即可使用。
      </p>
      <ul v-else class="grid gap-1.5">
        <li v-for="item in prompts" :key="item.id"
          class="rounded-box border shadow-xs shadow-base-content/8 transition-colors"
          :class="promptId === item.id ? 'border-primary/40 bg-primary/8' : 'border-base-300 bg-base-100 hover:bg-base-200/65'">
          <div class="flex flex-wrap items-center gap-1 px-2 py-1.5">
            <button type="button"
              class="btn btn-ghost btn-sm h-auto min-h-7 min-w-0 flex-1 justify-start gap-1.5 border-transparent! bg-transparent! px-1.5 py-0.5 text-left text-sm! font-semibold! shadow-none!"
              :aria-pressed="promptId === item.id" :disabled="disabled" @click="selectItem(item)">
              <span class="truncate">{{ item.name }}</span>
              <span v-if="item.is_default" class="badge badge-soft badge-xs shrink-0 font-normal">默认</span>
            </button>
            <div class="flex shrink-0 flex-wrap items-center gap-0.5">
              <button type="button" class="btn btn-ghost btn-xs h-6 min-h-0 px-1.5 text-xs! font-normal!"
                :aria-label="'查看剪辑要求 ' + item.name" @click="open('view', item)">查看</button>
              <button type="button" class="btn btn-ghost btn-xs h-6 min-h-0 px-1.5 text-xs! font-normal!"
                :disabled="disabled || !connected" :aria-label="'编辑剪辑要求 ' + item.name"
                @click="open('edit', item)">编辑</button>
              <button v-if="!item.is_default" type="button" class="btn btn-ghost btn-xs h-6 min-h-0 px-1.5 text-xs! font-normal!"
                :disabled="disabled || !connected || Boolean(defaultBusyId)"
                :aria-label="'设为默认 ' + item.name" @click="setDefault(item)">
                {{ defaultBusyId === item.id ? '设置中…' : '设为默认' }}
              </button>
              <button type="button" class="btn btn-ghost btn-xs h-6 min-h-0 px-1.5 text-xs! font-normal! text-error"
                :disabled="disabled || !connected" :aria-label="'删除剪辑要求 ' + item.name"
                @click="open('delete', item)">删除</button>
            </div>
          </div>
        </li>
      </ul>
    </div>

      <div class="rounded-box border border-base-300/80 bg-base-100/80 px-2.5 py-1.5">
      <button type="button"
        class="flex w-full items-center justify-between gap-2 text-left text-xs! font-medium! text-base-content/80"
        :aria-expanded="supplementOpen" aria-controls="roughcut-supplement-panel"
        @click="supplementOpen = !supplementOpen">
        <span>{{ supplementOpen ? '▾' : '▸' }} 本视频补充要求（可选）</span>
        <span v-if="supplement.trim()" class="badge badge-soft badge-primary badge-xs">已填写</span>
      </button>
      <div v-if="supplementOpen" id="roughcut-supplement-panel" class="mt-2">
        <textarea id="roughcut-supplement" v-model="supplement"
          class="textarea textarea-sm w-full text-xs! leading-relaxed"
          maxlength="1000" rows="3" :disabled="disabled"
          placeholder="仅对本条视频生效，例如：跳过主播说错尺码的部分，重点保留显瘦对比"></textarea>
        <p class="mt-1 text-[11px] text-base-content/60">分析时自动追加在所选模板之后，不修改公共模板。</p>
      </div>
    </div>
    </div>

    <PromptMarkdownModal
      ref="modal"
      id-prefix="editing-prompt"
      item-label="剪辑要求"
      :allow-default="!viewingSnapshot"
      :allow-edit-from-view="!viewingSnapshot && !disabled && connected"
      :busy="busy"
      :error="actionError"
      @save="save"
      @delete="remove"
      @switch-edit="switchToEdit"
    />
  </section>
</template>
