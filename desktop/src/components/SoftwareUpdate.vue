<script setup lang="ts">
import MarkdownIt from 'markdown-it'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { desktopUpdatesAvailable, updateCommand, type UpdateStatus } from '../services/updates'

const emit = defineEmits<{ updateAvailable: [available: boolean] }>()

declare const __APP_VERSION__: string
const appVersion = __APP_VERSION__
const desktop = desktopUpdatesAvailable()
const development = import.meta.env.DEV
const status = ref<UpdateStatus | null>(null), error = ref(''), commandBusy = ref(false)
const busy = computed(() => commandBusy.value || ['checking', 'downloading', 'installing'].includes(status.value?.phase || ''))
const percent = computed(() => status.value?.totalBytes ? Math.min(100, Math.floor(status.value.downloadedBytes / status.value.totalBytes * 100)) : 0)
const canDownload = computed(() => status.value?.hasUpdate && !busy.value && status.value.phase !== 'ready')
watch(() => Boolean(status.value?.hasUpdate), (available) => { emit('updateAvailable', available) }, { immediate: true })
const notesMarkdown = new MarkdownIt({ html: false, breaks: true })
// Keep release notes readable without navigating the workbench or loading remote media.
notesMarkdown.renderer.rules.link_open = () => ''
notesMarkdown.renderer.rules.link_close = () => ''
notesMarkdown.renderer.rules.image = (tokens, index, options, env, renderer) =>
  notesMarkdown.utils.escapeHtml(renderer.renderInlineAsText(tokens[index].children ?? [], options, env))
const notes = computed(() => status.value?.hasUpdate ? status.value.notes : '')
const notesHtml = computed(() => notesMarkdown.render(notes.value))
let stopped = false, timer: ReturnType<typeof setTimeout> | undefined

async function refresh() {
  try {
    const result = await updateCommand<UpdateStatus>('get_update_status')
    if (!stopped) status.value = result
  } catch (cause) {
    if (!stopped) error.value = String(cause)
  } finally {
    if (!stopped) timer = setTimeout(refresh, 750)
  }
}

async function perform(command: string) {
  if (commandBusy.value) return
  commandBusy.value = true
  error.value = ''
  try { await updateCommand(command) }
  catch (cause) { if (!stopped) error.value = String(cause) }
  finally { commandBusy.value = false }
}

function install() {
  window.dispatchEvent(new Event('douyincut-update-request'))
}
const megabytes = (bytes: number) => (bytes / 1024 / 1024).toFixed(1)
onMounted(() => { if (desktop) void refresh() })
onUnmounted(() => { stopped = true; if (timer !== undefined) clearTimeout(timer) })
</script>

<template>
  <li class="list-row">
    <div class="local-setting-copy">
      <div class="update-heading">
        <h3>版本更新</h3>
        <span class="badge badge-ghost badge-sm update-version-badge">v{{ appVersion }}</span>
        <span v-if="status?.hasUpdate && status?.latestVersion" class="badge badge-soft badge-primary badge-sm update-version-badge">
          新版本 v{{ status.latestVersion }}
        </span>
      </div>
      <p>从 GitHub Releases 获取正式版本。</p>
      <p v-if="!desktop">请在 Windows 桌面应用中检查和安装更新。</p>
      <p v-else-if="development">开发模式可以检查和下载更新，安装请使用正式安装版。</p>
    </div>
    <div class="local-setting-actions">
      <button class="btn btn-sm btn-outline settings-btn-outline" type="button" :disabled="!desktop || busy" @click="perform('check_for_update')">
        {{ status?.phase === 'checking' ? '检查中…' : '检查更新' }}
      </button>
      <button v-if="canDownload" class="btn btn-sm btn-primary" type="button" @click="perform('download_update')">下载 v{{ status?.latestVersion }}</button>
      <button v-if="status?.phase === 'downloading'" class="btn btn-sm btn-outline settings-btn-outline" type="button" :disabled="commandBusy" @click="perform('cancel_update_download')">取消下载</button>
      <button v-if="status?.phase === 'ready'" class="btn btn-sm btn-primary" type="button" :disabled="development || busy" @click="install">退出并安装</button>
    </div>
    <div
      v-if="status?.message || error || notes.trim()"
      class="local-setting-extra update-panel"
      :class="{
        'is-error': Boolean(error || status?.phase === 'error'),
        'is-ready': status?.phase === 'ready',
        'is-available': Boolean(status?.hasUpdate && !error && status?.phase !== 'error' && status?.phase !== 'ready'),
      }"
      aria-live="polite">
      <div class="update-status-row">
        <span
          class="update-dot"
          :class="{
            'bg-error': Boolean(error || status?.phase === 'error'),
            'bg-success': status?.phase === 'ready',
            'bg-primary': Boolean(status?.hasUpdate && !error && status?.phase !== 'error' && status?.phase !== 'ready'),
            'bg-base-content/35': !error && status?.phase !== 'error' && status?.phase !== 'ready' && !status?.hasUpdate,
          }"
          aria-hidden="true"></span>
        <p class="update-status-text" :class="{ 'text-error': error || status?.phase === 'error' }" role="status">
          {{ error || status?.message }}
        </p>
        <span v-if="status?.phase === 'downloading'" class="update-progress-meta">
          {{ percent }}% · {{ megabytes(status.downloadedBytes) }} / {{ megabytes(status.totalBytes) }} MB
        </span>
      </div>
      <progress
        v-if="status?.phase === 'downloading'"
        class="progress progress-primary mt-2.5 w-full"
        :value="status.downloadedBytes"
        :max="status.totalBytes || 1"
        aria-label="安装包下载进度"></progress>
      <details v-if="notes.trim()" class="collapse collapse-arrow update-notes-card">
        <summary class="collapse-title update-notes-summary">
          <span class="update-notes-title">v{{ status?.latestVersion }} 更新说明</span>
          <span class="update-notes-hint">展开查看完整变更</span>
        </summary>
        <div class="collapse-content update-notes-body">
          <div class="update-notes" v-html="notesHtml"></div>
        </div>
      </details>
    </div>
  </li>
</template>

<style scoped>
.update-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.update-version-badge {
  font-family: Consolas, "Cascadia Mono", monospace;
  font-weight: 500;
}

.update-panel {
  padding: 10px 14px;
  border: 1px solid var(--app-border);
  border-radius: 8px;
  background: var(--surface-soft);
}

.update-panel.is-available {
  border-color: color-mix(in oklab, var(--color-primary) 26%, var(--app-border));
  background: color-mix(in oklab, var(--color-primary) 4%, var(--color-base-100));
}

.update-panel.is-ready {
  border-color: color-mix(in oklab, var(--color-success) 32%, var(--app-border));
  background: color-mix(in oklab, var(--color-success) 5%, var(--color-base-100));
}

.update-panel.is-error {
  border-color: color-mix(in oklab, var(--color-error) 32%, var(--app-border));
  background: color-mix(in oklab, var(--color-error) 5%, var(--color-base-100));
}

.update-status-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
}

.update-dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 9999px;
}

.update-status-text {
  margin: 0;
  font-size: 13px;
  font-weight: 500;
  line-height: 1.5;
  color: var(--color-base-content);
}

.update-progress-meta {
  margin-left: auto;
  font-size: 12px;
  color: var(--text-secondary);
  font-variant-numeric: tabular-nums;
}

.update-notes-card {
  margin-top: 10px;
  border: 1px solid var(--app-border);
  border-radius: 8px;
  background: var(--color-base-100);
}

.update-notes-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 0;
  padding: 9px 36px 9px 12px;
  font-size: 13px;
  font-weight: 500;
  list-style: none;
  cursor: pointer;
}

.update-notes-summary::-webkit-details-marker {
  display: none;
}

.update-notes-title {
  color: var(--color-base-content);
}

.update-notes-hint {
  font-size: 12px;
  font-weight: 400;
  color: var(--text-secondary);
}

.update-notes-card[open] .update-notes-hint {
  display: none;
}

.update-notes-card[open] .update-notes-summary {
  border-bottom: 1px solid var(--app-border);
}

.update-notes-body {
  padding: 0 !important;
}

.update-notes {
  max-height: 17rem;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 12px 14px;
  font-size: 13px;
  line-height: 1.65;
  color: var(--color-base-content);
  overflow-wrap: anywhere;
}

.update-notes :deep(h1),
.update-notes :deep(h2) {
  margin: 0;
  font-size: 13.5px;
  font-weight: 650;
  color: var(--color-base-content);
}

.update-notes :deep(h3),
.update-notes :deep(h4),
.update-notes :deep(h5),
.update-notes :deep(h6) {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--color-base-content);
}

.update-notes > :deep(* + *) {
  margin-block-start: 0.65rem;
}

.update-notes :deep(ul) {
  margin: 0;
  list-style: disc;
  padding-inline-start: 1.25rem;
}

.update-notes :deep(ol) {
  margin: 0;
  list-style: decimal;
  padding-inline-start: 1.25rem;
}

.update-notes :deep(li) {
  color: var(--text-secondary);
}

.update-notes :deep(li + li) {
  margin-block-start: 0.3rem;
}

.update-notes :deep(strong) {
  color: var(--color-base-content);
  font-weight: 600;
}

.update-notes :deep(blockquote) {
  border-inline-start: 2px solid var(--color-base-300);
  padding-inline-start: 0.75rem;
  color: var(--text-secondary);
}

.update-notes :deep(pre) {
  overflow-x: auto;
  padding: 0.5rem 0.65rem;
  background: var(--surface-soft);
  border-radius: 6px;
}

.update-notes :deep(:not(pre) > code) {
  padding: 0.1em 0.38em;
  background: var(--surface-soft);
  border: 1px solid var(--app-border);
  border-radius: 4px;
  font-size: 0.9em;
  color: var(--color-base-content);
}

.update-notes :deep(:is(th, td)) {
  padding: 0.25rem 0.5rem;
  border: 1px solid var(--color-base-300);
}
</style>
