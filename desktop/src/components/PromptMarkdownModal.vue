<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import LiveIcon from './live/LiveIcon.vue'
import { renderPromptMarkdown } from '../utils/markdown'

export type PromptModalMode = 'view' | 'edit' | 'new' | 'delete'
export type PromptModalDraft = { name: string; prompt: string; is_default?: boolean }

const props = withDefaults(defineProps<{
  idPrefix: string
  itemLabel?: string
  allowDefault?: boolean
  allowEditFromView?: boolean
  busy?: boolean
  error?: string
}>(), {
  itemLabel: '提示词',
  allowDefault: false,
  allowEditFromView: false,
  busy: false,
  error: '',
})

const emit = defineEmits<{
  save: [draft: PromptModalDraft]
  delete: []
  'switch-edit': []
}>()

const dialog = ref<HTMLDialogElement>()
const mode = ref<PromptModalMode>('view')
const draft = ref<PromptModalDraft>({ name: '', prompt: '', is_default: false })
const mobilePreview = ref(false)

const titles = computed<Record<PromptModalMode, string>>(() => ({
  view: `查看${props.itemLabel}`,
  edit: `编辑${props.itemLabel}`,
  new: `新增${props.itemLabel}`,
  delete: `删除${props.itemLabel}`,
}))
const rendered = computed(() => renderPromptMarkdown(draft.value.prompt))
const canSave = computed(() => !props.busy && Boolean(draft.value.name.trim()) && Boolean(draft.value.prompt.trim()))

async function open(action: PromptModalMode, initial?: PromptModalDraft) {
  mode.value = action
  draft.value = {
    name: initial?.name ?? '',
    prompt: initial?.prompt ?? '',
    is_default: Boolean(initial?.is_default),
  }
  mobilePreview.value = false
  await nextTick()
  if (dialog.value && !dialog.value.open) dialog.value.showModal()
}

function close() {
  dialog.value?.close()
}

function requestClose() {
  if (!props.busy) close()
}

function submit() {
  if (!canSave.value) return
  emit('save', {
    name: draft.value.name,
    prompt: draft.value.prompt,
    ...(props.allowDefault ? { is_default: Boolean(draft.value.is_default) } : {}),
  })
}

defineExpose({ open, close })
</script>

<template>
  <dialog ref="dialog" class="modal" :aria-labelledby="`${idPrefix}-editor-title`" @cancel.stop.prevent="requestClose">
    <div class="modal-box"
      :class="mode === 'edit' || mode === 'new' ? 'w-[min(920px,calc(100vw-2rem))] max-w-4xl' : mode === 'delete' ? 'max-w-md' : 'max-w-2xl'">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h3 :id="`${idPrefix}-editor-title`" class="dialog-title" :class="{ 'is-danger': mode === 'delete' }">
          <LiveIcon :name="mode === 'delete' ? 'trash' : 'document'" />{{ titles[mode] }}
        </h3>
        <span v-if="mode === 'view' && allowDefault && draft.is_default" class="badge badge-soft badge-primary badge-sm">默认</span>
      </div>

      <template v-if="mode === 'view'">
        <p class="mt-3 font-semibold break-words">{{ draft.name }}</p>
        <div class="prompt-markdown mt-2 max-h-[54dvh] overflow-auto rounded-box border border-base-300 bg-base-200/70 p-4 text-sm"
          v-html="rendered"></div>
        <div class="modal-action">
          <button v-if="allowEditFromView" type="button" class="btn btn-soft" :disabled="busy" @click="emit('switch-edit')">编辑</button>
          <button type="button" class="btn" @click="requestClose">关闭</button>
        </div>
      </template>

      <template v-else-if="mode === 'delete'">
        <p class="dialog-description">确定删除「{{ draft.name }}」？</p>
        <p v-if="error" class="mt-2 text-sm text-error" role="alert">{{ error }}</p>
        <div class="modal-action">
          <button type="button" class="btn" :disabled="busy" @click="requestClose">取消</button>
          <button type="button" class="btn btn-error" :disabled="busy" @click="emit('delete')">删除</button>
        </div>
      </template>

      <form v-else class="mt-4 grid gap-3" autocomplete="off" novalidate @submit.prevent="submit">
        <div class="flex flex-col gap-3 sm:flex-row sm:items-end">
          <label class="grid min-w-0 flex-1 gap-1 text-sm" :for="`${idPrefix}-name`">
            名称
            <input :id="`${idPrefix}-name`" v-model="draft.name" class="input w-full" maxlength="80" required :disabled="busy" />
          </label>
          <label v-if="allowDefault" class="flex shrink-0 cursor-pointer items-center gap-2 pb-2 text-sm">
            <input v-model="draft.is_default" type="checkbox" class="checkbox checkbox-sm" :disabled="busy" />
            <span>设为新项目默认</span>
          </label>
        </div>

        <div class="flex items-center justify-between gap-2">
          <span :id="`${idPrefix}-content-label`" class="text-sm font-medium">Markdown 正文</span>
          <button type="button" class="btn btn-sm md:hidden" :aria-pressed="mobilePreview"
            @click="mobilePreview = !mobilePreview">
            {{ mobilePreview ? '返回编辑' : '预览' }}
          </button>
          <span class="hidden text-xs text-base-content/60 md:inline">左侧编辑，右侧实时预览</span>
        </div>

        <div class="grid h-[min(360px,46dvh)] grid-cols-1 gap-3 md:grid-cols-2">
          <textarea :id="`${idPrefix}-content`" v-model="draft.prompt"
            :aria-labelledby="`${idPrefix}-content-label`"
            class="textarea h-full min-h-0 w-full resize-none font-mono text-sm"
            :class="{ 'hidden md:block': mobilePreview }"
            maxlength="4000" required :disabled="busy"
            placeholder="支持标题、列表、加粗等 Markdown 语法"></textarea>
          <div class="prompt-markdown h-full min-h-0 overflow-auto rounded-box border border-base-300 bg-base-200/70 p-3 text-sm"
            :class="{ 'hidden md:block': !mobilePreview }"
            aria-label="Markdown 预览">
            <div v-if="draft.prompt.trim()" v-html="rendered"></div>
            <p v-else class="text-base-content/50">在左侧输入 Markdown 正文，这里会实时预览效果。</p>
          </div>
        </div>

        <p v-if="error" class="text-sm text-error" role="alert">{{ error }}</p>
        <div class="modal-action">
          <button type="button" class="btn" :disabled="busy" @click="requestClose">取消</button>
          <button type="submit" class="btn btn-primary" :disabled="!canSave">保存</button>
        </div>
      </form>
    </div>
    <form method="dialog" class="modal-backdrop" @submit.prevent="requestClose"><button>关闭</button></form>
  </dialog>
</template>
