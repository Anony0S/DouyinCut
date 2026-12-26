<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import LiveIcon from './live/LiveIcon.vue'
import AppModal from './ui/AppModal.vue'
import AppButton from './ui/AppButton.vue'
import AppBadge from './ui/AppBadge.vue'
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

const opened = ref(false)
const mode = ref<PromptModalMode>('view')
const draft = ref<PromptModalDraft>({ name: '', prompt: '', is_default: false })
const mobilePreview = ref(false)

const titles = computed<Record<PromptModalMode, string>>(() => ({
  view: `查看${props.itemLabel}`,
  edit: `编辑${props.itemLabel}`,
  new: `新增${props.itemLabel}`,
  delete: `删除${props.itemLabel}`,
}))
const modalSize = computed(() =>
  mode.value === 'edit' || mode.value === 'new'
    ? 'xl'
    : mode.value === 'delete'
      ? 'sm'
      : 'lg',
)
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
  opened.value = true
  await nextTick()
}

function close() {
  opened.value = false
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
  <AppModal
    :open="opened"
    :title="titles[mode]"
    :size="modalSize"
    :danger="mode === 'delete'"
    :closable="!busy"
    :aria-labelledby="`${idPrefix}-editor-title`"
    @close="requestClose"
  >
    <template #icon>
      <LiveIcon :name="mode === 'delete' ? 'trash' : 'document'" />
    </template>

    <template #header-extra>
      <AppBadge v-if="mode === 'view' && allowDefault && draft.is_default" tone="accent" size="sm">默认</AppBadge>
    </template>

    <template v-if="mode === 'view'">
      <p class="font-semibold break-words">{{ draft.name }}</p>
      <div class="prompt-markdown mt-2 max-h-[54dvh] overflow-auto rounded-[10px] border border-[var(--app-border)] bg-[var(--surface-soft)] p-4 text-sm"
        v-html="rendered"></div>
    </template>

    <template v-else-if="mode === 'delete'">
      <p class="ui-modal-description !mt-0">确定删除「{{ draft.name }}」？</p>
      <p v-if="error" class="mt-2 text-sm text-[var(--ui-status-error-text)]" role="alert">{{ error }}</p>
    </template>

    <form v-else :id="`${idPrefix}-editor-form`" class="grid gap-3" autocomplete="off" novalidate @submit.prevent="submit">
      <div class="flex flex-col gap-3 sm:flex-row sm:items-end">
        <label class="grid min-w-0 flex-1 gap-1 text-sm" :for="`${idPrefix}-name`">
          名称
          <input :id="`${idPrefix}-name`" v-model="draft.name" class="ui-input w-full" maxlength="80" required :disabled="busy" />
        </label>
        <label v-if="allowDefault" class="flex shrink-0 cursor-pointer items-center gap-2 pb-2 text-sm">
          <input v-model="draft.is_default" type="checkbox" class="ui-checkbox ui-checkbox-sm" :disabled="busy" />
          <span>设为新项目默认</span>
        </label>
      </div>

      <div class="flex items-center justify-between gap-2">
        <span :id="`${idPrefix}-content-label`" class="text-sm font-medium">Markdown 正文</span>
        <AppButton variant="secondary" size="sm" class="md:hidden" :aria-pressed="mobilePreview"
          @click="mobilePreview = !mobilePreview">
          {{ mobilePreview ? '返回编辑' : '预览' }}
        </AppButton>
        <span class="hidden text-xs text-[var(--text-muted)] md:inline">左侧编辑，右侧实时预览</span>
      </div>

      <div class="grid h-[min(360px,46dvh)] grid-cols-1 gap-3 md:grid-cols-2">
        <textarea :id="`${idPrefix}-content`" v-model="draft.prompt"
          :aria-labelledby="`${idPrefix}-content-label`"
          class="ui-textarea h-full min-h-0 w-full resize-none font-mono text-sm"
          :class="{ 'hidden md:block': mobilePreview }"
          maxlength="4000" required :disabled="busy"
          placeholder="支持标题、列表、加粗等 Markdown 语法"></textarea>
        <div class="prompt-markdown h-full min-h-0 overflow-auto rounded-[10px] border border-[var(--app-border)] bg-[var(--surface-soft)] p-3 text-sm"
          :class="{ 'hidden md:block': !mobilePreview }"
          aria-label="Markdown 预览">
          <div v-if="draft.prompt.trim()" v-html="rendered"></div>
          <p v-else class="text-[var(--text-muted)]">在左侧输入 Markdown 正文，这里会实时预览效果。</p>
        </div>
      </div>

      <p v-if="error" class="text-sm text-[var(--ui-status-error-text)]" role="alert">{{ error }}</p>
    </form>

    <template #footer>
      <template v-if="mode === 'view'">
        <AppButton v-if="allowEditFromView" variant="soft" size="sm" :disabled="busy" @click="emit('switch-edit')">编辑</AppButton>
        <AppButton variant="secondary" size="sm" @click="requestClose">关闭</AppButton>
      </template>
      <template v-else-if="mode === 'delete'">
        <AppButton variant="secondary" size="sm" :disabled="busy" @click="requestClose">取消</AppButton>
        <AppButton variant="danger" size="sm" :disabled="busy" @click="emit('delete')">删除</AppButton>
      </template>
      <template v-else>
        <AppButton variant="secondary" size="sm" :disabled="busy" @click="requestClose">取消</AppButton>
        <AppButton variant="primary" size="sm" type="submit" :form="`${idPrefix}-editor-form`" :disabled="!canSave" @click="submit">保存</AppButton>
      </template>
    </template>
  </AppModal>
</template>
