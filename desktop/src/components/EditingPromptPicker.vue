<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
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

const pickerOpen = ref(false)
const anchorRef = ref<HTMLElement | null>(null)
const popoverRef = ref<HTMLElement | null>(null)
const popoverPlacement = ref<'right' | 'bottom'>('right')
const popoverStyle = ref<Record<string, string>>({})

const matchedPrompt = computed(() =>
  promptId.value ? prompts.value.find(item => item.id === promptId.value) ?? null : null,
)
const hasDetachedSnapshot = computed(() =>
  !loading.value && !loadError.value && !matchedPrompt.value && Boolean(instructions.value.trim()),
)
const activeDisplayName = computed(() =>
  matchedPrompt.value?.name
  || promptName.value.trim()
  || (loading.value ? '正在读取模板…' : '未选择模板'),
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

function updatePopoverPosition() {
  if (!pickerOpen.value || !anchorRef.value) return
  if (typeof window === 'undefined' || typeof anchorRef.value.getBoundingClientRect !== 'function') return
  const rect = anchorRef.value.getBoundingClientRect()
  const viewportWidth = window.innerWidth || 1280
  const viewportHeight = window.innerHeight || 800
  const margin = 12
  const desiredWidth = Math.min(340, Math.max(260, viewportWidth - margin * 2))
  const estimatedHeight = Math.min(360, viewportHeight - margin * 2)

  if (rect.right + 10 + desiredWidth <= viewportWidth - margin) {
    popoverPlacement.value = 'right'
    const top = Math.max(margin, Math.min(rect.top, viewportHeight - estimatedHeight - margin))
    popoverStyle.value = {
      top: `${Math.round(top)}px`,
      left: `${Math.round(rect.right + 10)}px`,
      width: `${Math.round(desiredWidth)}px`,
      maxHeight: `${Math.round(viewportHeight - top - margin)}px`,
    }
    return
  }

  popoverPlacement.value = 'bottom'
  const width = Math.min(Math.max(rect.width, 280), viewportWidth - margin * 2)
  const left = Math.max(margin, Math.min(rect.left, viewportWidth - width - margin))
  const spaceBelow = viewportHeight - rect.bottom - margin - 8
  const top = spaceBelow >= 180
    ? rect.bottom + 8
    : Math.max(margin, rect.top - Math.min(estimatedHeight, rect.top - margin) - 8)
  const maxHeight = spaceBelow >= 180
    ? spaceBelow
    : Math.max(160, rect.top - margin - 8)
  popoverStyle.value = {
    top: `${Math.round(top)}px`,
    left: `${Math.round(left)}px`,
    width: `${Math.round(width)}px`,
    maxHeight: `${Math.round(maxHeight)}px`,
  }
}

async function togglePicker() {
  if (props.disabled && !pickerOpen.value) return
  pickerOpen.value = !pickerOpen.value
  if (pickerOpen.value) {
    await nextTick()
    updatePopoverPosition()
  }
}

function closePicker() {
  pickerOpen.value = false
}

function onGlobalPointerDown(event: PointerEvent) {
  if (!pickerOpen.value) return
  const target = event.target as Node | null
  if (target && (anchorRef.value?.contains(target) || popoverRef.value?.contains(target))) return
  closePicker()
}

function onGlobalKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape' && pickerOpen.value) {
    event.preventDefault()
    closePicker()
  }
}

function onViewportChange() {
  if (pickerOpen.value) updatePopoverPosition()
}

onMounted(() => {
  void load()
  if (typeof window !== 'undefined') {
    window.addEventListener('pointerdown', onGlobalPointerDown, true)
    window.addEventListener('keydown', onGlobalKeyDown)
    window.addEventListener('resize', onViewportChange)
    window.addEventListener('scroll', onViewportChange, true)
  }
})

onUnmounted(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('pointerdown', onGlobalPointerDown, true)
    window.removeEventListener('keydown', onGlobalKeyDown)
    window.removeEventListener('resize', onViewportChange)
    window.removeEventListener('scroll', onViewportChange, true)
  }
})

watch(() => props.assetId, () => {
  closePicker()
  supplementOpen.value = Boolean(supplement.value.trim())
  if (!loading.value && !loadError.value) syncWithProject()
})

watch(supplement, value => {
  if (value.trim()) supplementOpen.value = true
})

function selectItem(item: EditingPrompt) {
  if (props.disabled) return
  applyPrompt(item)
  closePicker()
}

function open(action: PromptModalMode, item?: EditingPrompt) {
  closePicker()
  mode.value = action
  editingId.value = item?.id ?? ''
  viewingSnapshot.value = false
  actionError.value = ''
  void modal.value?.open(action, item
    ? { name: item.name, prompt: item.prompt, is_default: item.is_default }
    : { name: '', prompt: '', is_default: prompts.value.length === 0 })
}

function openSnapshotView() {
  closePicker()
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
  closePicker()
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
  <section ref="anchorRef" class="my-2.5 flex flex-col gap-2" aria-labelledby="editing-prompt-heading">
    <div class="flex items-center justify-between gap-2">
      <div class="flex items-center gap-1.5 min-w-0">
        <h4 id="editing-prompt-heading" class="field-section-title m-0">剪辑要求</h4>
        <span v-if="prompts.length > 1" class="text-[11px] text-base-content/50">共 {{ prompts.length }} 套</span>
      </div>
      <div class="flex shrink-0 items-center gap-1.5">
        <button
          type="button"
          class="btn btn-soft btn-primary btn-xs h-6 min-h-0 px-2 text-xs! font-medium!"
          :aria-expanded="pickerOpen"
          aria-controls="editing-prompt-popover"
          :disabled="loading || Boolean(loadError)"
          @click="togglePicker"
        >
          <span>切换</span>
          <span class="inline-block text-[10px] transition-transform duration-200" :class="{ 'rotate-180': pickerOpen }" aria-hidden="true">▾</span>
        </button>
        <button
          type="button"
          class="btn btn-outline btn-primary btn-xs h-6 min-h-0 px-2 text-xs! font-medium!"
          :disabled="disabled || !connected || loading || Boolean(loadError)"
          @click="open('new')"
        >
          新增模板
        </button>
      </div>
    </div>

    <div class="editing-prompt-toolbar-wrap">
      <div class="editing-prompt-toolbar">
        <div class="editing-prompt-main">
        <p v-if="loading" class="m-0 flex w-full items-center text-xs text-base-content/60" role="status">正在读取剪辑要求模板…</p>
        <div v-else-if="loadError" class="flex w-full flex-wrap items-center gap-2 text-xs text-error" role="alert">
          <span>{{ loadError }}</span>
          <button type="button" class="btn btn-xs text-xs! font-normal!" @click="load">重试</button>
        </div>
        <div v-else-if="hasDetachedSnapshot"
          class="flex w-full items-center rounded-box border border-warning/40 bg-warning/8 px-2.5 py-2 text-xs">
          <div class="flex w-full flex-wrap items-center justify-between gap-1.5">
            <span class="font-medium text-base-content">
              当前使用独立快照{{ promptName.trim() ? `（原模板：${promptName.trim()}）` : '' }}
            </span>
            <div class="flex flex-wrap gap-1">
              <button type="button" class="btn btn-ghost btn-xs h-6 min-h-0 px-1.5 text-xs! font-normal!" @click="openSnapshotView">查看</button>
              <button type="button" class="btn btn-ghost btn-xs h-6 min-h-0 px-1.5 text-xs! font-normal!" :disabled="disabled || !connected"
                @click="openSaveSnapshotAsTemplate">另存为模板</button>
            </div>
          </div>
        </div>
        <div v-else-if="!prompts.length"
          class="flex w-full items-center rounded-box border border-dashed border-base-300 bg-base-100/70 px-2.5 py-2 text-xs text-base-content/60">
          暂无剪辑要求模板。点击右上角“新增模板”后即可使用。
        </div>
        <div v-else
          class="flex w-full items-center gap-1.5 rounded-box border border-primary/35 bg-base-100 px-2 py-1.5 shadow-xs shadow-base-content/5 transition-colors hover:border-primary/60">
          <button
            type="button"
            class="btn btn-ghost btn-xs h-auto min-h-6 min-w-0 flex-1 justify-start gap-1.5 border-transparent! bg-transparent! px-1 py-0.5 text-left text-sm! font-semibold! shadow-none!"
            :aria-expanded="pickerOpen"
            aria-controls="editing-prompt-popover"
            title="点击切换其他剪辑要求模板"
            @click="togglePicker"
          >
            <span class="truncate">{{ activeDisplayName }}</span>
            <span v-if="matchedPrompt?.is_default" class="badge badge-soft badge-primary badge-xs shrink-0 font-normal">默认</span>
          </button>
          <div v-if="matchedPrompt" class="flex shrink-0 items-center gap-0.5">
            <button
              type="button"
              class="btn btn-ghost btn-xs h-6 min-h-0 px-1.5 text-xs! font-normal!"
              @click="open('view', matchedPrompt)"
            >查看</button>
            <button
              type="button"
              class="btn btn-ghost btn-xs h-6 min-h-0 px-1.5 text-xs! font-normal!"
              :disabled="disabled || !connected"
              @click="open('edit', matchedPrompt)"
            >编辑</button>
          </div>
        </div>
      </div>
      <slot name="params" />
      </div>
    </div>

    <div class="rounded-box border border-base-300/80 bg-base-100/80 px-2.5 py-1.5">
      <button type="button"
        class="flex w-full items-center justify-between gap-2 text-left text-xs! font-medium! text-base-content/80"
        :aria-expanded="supplementOpen" aria-controls="roughcut-supplement-panel"
        @click="supplementOpen = !supplementOpen">
        <span>{{ supplementOpen ? '▾' : '▸' }} 本视频补充要求（可选）</span>
        <span v-if="supplement.trim()" class="badge badge-soft badge-primary badge-xs">已填写</span>
      </button>
      <div class="workspace-collapse" :class="{ 'is-open': supplementOpen }">
        <div id="roughcut-supplement-panel" class="workspace-collapse-inner">
          <div class="pt-2">
            <textarea id="roughcut-supplement" v-model="supplement" autocomplete="off"
              class="textarea textarea-sm w-full text-xs! leading-relaxed"
              maxlength="1000" rows="3" :disabled="disabled"
              placeholder="仅对本条视频生效，例如：跳过主播说错尺码的部分，重点保留显瘦对比"></textarea>
            <p class="mt-1 mb-0 text-[11px] text-base-content/60">分析时自动追加在所选模板之后，不修改公共模板。</p>
          </div>
        </div>
      </div>
    </div>

    <div
      id="editing-prompt-popover"
      ref="popoverRef"
      role="dialog"
      aria-label="选择剪辑要求模板"
      class="workspace-popover editing-prompt-popover"
      :class="[`is-${popoverPlacement}`, { 'is-open': pickerOpen }]"
      :style="popoverStyle"
      :aria-hidden="!pickerOpen"
    >
      <div class="flex items-center justify-between gap-2 border-b border-base-300 px-3 py-2">
        <span class="text-xs font-semibold text-base-content">选择剪辑要求模板</span>
        <button type="button" class="btn btn-ghost btn-xs h-6 min-h-0 px-1.5 text-xs! font-normal!" aria-label="关闭模板列表" @click="closePicker">✕</button>
      </div>
      <div class="overflow-y-auto p-2.5">
        <p v-if="!prompts.length" class="m-0 py-3 text-center text-xs text-base-content/60">暂无可选模板</p>
        <ul v-else class="grid gap-1.5">
          <li v-for="item in prompts" :key="item.id"
            class="rounded-box border shadow-xs shadow-base-content/5 transition-colors"
            :class="promptId === item.id ? 'border-primary/45 bg-primary/10' : 'border-base-300 bg-base-100 hover:bg-base-200/70'">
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
