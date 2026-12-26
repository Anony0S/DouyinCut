<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { projectsApi, type CoverPrompt } from '../services/projects'
import PromptMarkdownModal, { type PromptModalDraft, type PromptModalMode } from './PromptMarkdownModal.vue'

defineProps<{ disabled: boolean }>()
const selectedPrompt = defineModel<string>({ required: true })
const prompts = ref<CoverPrompt[]>([])
const selectedId = ref('')
const loading = ref(false)
const loadError = ref('')
const modal = ref<InstanceType<typeof PromptMarkdownModal>>()
const mode = ref<PromptModalMode>('view')
const editingId = ref('')
const busy = ref(false)
const actionError = ref('')
const selected = computed(() => prompts.value.find(item => item.id === selectedId.value))
watch(selected, item => { selectedPrompt.value = item?.prompt ?? '' })

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    prompts.value = await projectsApi.coverPrompts()
    selectedId.value = prompts.value[0]?.id ?? ''
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '提示词加载失败'
  } finally {
    loading.value = false
  }
}
onMounted(load)

function open(action: PromptModalMode, item?: CoverPrompt) {
  mode.value = action
  editingId.value = item?.id ?? ''
  actionError.value = ''
  void modal.value?.open(action, item ? { name: item.name, prompt: item.prompt } : undefined)
}

function switchToEdit() {
  const item = prompts.value.find(entry => entry.id === editingId.value)
  if (item) open('edit', item)
}

async function save(draft: PromptModalDraft) {
  if (busy.value) return
  const creating = mode.value === 'new'
  busy.value = true
  actionError.value = ''
  try {
    const payload = { name: draft.name, prompt: draft.prompt }
    const saved = creating
      ? await projectsApi.createCoverPrompt(payload)
      : await projectsApi.updateCoverPrompt(editingId.value, payload)
    prompts.value = creating
      ? [...prompts.value, saved]
      : prompts.value.map(item => item.id === saved.id ? saved : item)
    if (creating) selectedId.value = saved.id
    modal.value?.close()
  } catch (error) {
    actionError.value = error instanceof Error ? error.message : '提示词保存失败'
  } finally {
    busy.value = false
  }
}

async function remove() {
  if (busy.value) return
  busy.value = true
  actionError.value = ''
  try {
    await projectsApi.deleteCoverPrompt(editingId.value)
    prompts.value = prompts.value.filter(item => item.id !== editingId.value)
    if (selectedId.value === editingId.value) selectedId.value = prompts.value[0]?.id ?? ''
    modal.value?.close()
  } catch (error) {
    actionError.value = error instanceof Error ? error.message : '提示词删除失败'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="cover-prompt-picker" aria-labelledby="cover-prompt-heading">
    <div class="flex items-center justify-between gap-2">
      <h4 id="cover-prompt-heading" class="m-0 text-sm font-semibold">生成要求</h4>
      <button type="button" class="ui-btn ui-btn-secondary ui-btn-sm" :disabled="disabled || loading || !!loadError" @click="open('new')">
        新增提示词
      </button>
    </div>
    <div class="cover-prompt-options">
      <p v-if="loading" class="text-sm text-[var(--text-muted)]" role="status">正在读取提示词…</p>
      <div v-else-if="loadError" class="flex flex-wrap items-center gap-2 text-sm text-[var(--ui-status-error-text)]" role="alert">
        <span>{{ loadError }}</span>
        <button type="button" class="ui-btn ui-btn-secondary ui-btn-sm" @click="load">重试</button>
      </div>
      <p v-else-if="!prompts.length" class="rounded-[10px] border border-dashed border-[var(--app-border)] p-4 text-sm text-[var(--text-muted)]">
        暂无提示词。新增一套后即可生成封面。
      </p>
      <ul v-else class="m-0 grid list-none gap-2 px-1 pb-2">
        <li v-for="item in prompts" :key="item.id"
          class="rounded-[10px] border shadow-xs transition-colors"
          :class="selectedId === item.id ? 'border-[var(--accent-border)] bg-[var(--accent-tint)]' : 'border-[var(--app-border)] bg-[var(--color-base-100)] hover:bg-[var(--surface-soft)]'">
          <div class="flex flex-wrap items-center gap-1 p-2">
            <button type="button"
              class="ui-btn ui-btn-ghost ui-btn-sm min-w-0 flex-1 justify-start text-left font-semibold text-[var(--text)]"
              :aria-pressed="selectedId === item.id" :disabled="disabled" @click="selectedId = item.id">
              <span class="truncate">{{ item.name }}</span>
              <span v-if="selectedId === item.id" class="ui-badge ui-badge-accent ui-badge-xs shrink-0">已选</span>
            </button>
            <div class="flex flex-wrap gap-0.5">
              <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" :aria-label="'查看 ' + item.name" @click="open('view', item)">查看</button>
              <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" :disabled="disabled"
                :aria-label="'编辑 ' + item.name" @click="open('edit', item)">编辑</button>
              <button type="button" class="ui-btn ui-btn-ghost-danger ui-btn-xs" :disabled="disabled"
                :aria-label="'删除 ' + item.name" @click="open('delete', item)">删除</button>
            </div>
          </div>
        </li>
      </ul>
    </div>

    <PromptMarkdownModal
      ref="modal"
      id-prefix="cover-prompt"
      item-label="提示词"
      :allow-edit-from-view="!disabled"
      :busy="busy"
      :error="actionError"
      @save="save"
      @delete="remove"
      @switch-edit="switchToEdit"
    />
  </section>
</template>
