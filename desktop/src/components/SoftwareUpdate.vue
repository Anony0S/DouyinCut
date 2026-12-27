<script setup lang="ts">
import MarkdownIt from 'markdown-it'
import { computed, ref, watch } from 'vue'
import {
  desktopUpdatesAvailable,
  formatDownloadSpeed,
  formatMegabytes,
} from '../services/updates'
import { useUpdateStatus } from '../composables/useUpdateStatus'

const emit = defineEmits<{ updateAvailable: [available: boolean] }>()

const desktop = desktopUpdatesAvailable()
const development = import.meta.env.DEV

const { status, error, commandBusy, perform } = useUpdateStatus({ reportError: true })

const busy = computed(
  () => commandBusy.value || ['checking', 'downloading', 'installing'].includes(status.value?.phase || ''),
)
const percent = computed(() =>
  status.value?.totalBytes
    ? Math.min(100, Math.floor((status.value.downloadedBytes / status.value.totalBytes) * 100))
    : 0,
)
const canDownload = computed(() => Boolean(status.value?.hasUpdate && !busy.value && status.value.phase !== 'ready'))

watch(
  () => Boolean(status.value?.hasUpdate),
  (available) => {
    emit('updateAvailable', available)
  },
  { immediate: true },
)

const transferSummary = computed(() => {
  const current = status.value
  if (!current?.hasUpdate) return ''
  if (current.incremental) {
    if (current.planReady || current.changedFiles > 0) {
      if (current.totalBytes > 0) {
        const changes = current.changedFiles ? `（${current.changedFiles} 项变更）` : ''
        return `增量更新 · 需下载 ${formatMegabytes(current.totalBytes)} MB${changes}`
      }
      return '已完成比对，无需额外下载文件'
    }
    return '支持增量更新，将按需下载变动文件'
  }
  const bytes = current.fullBytes || current.totalBytes
  return bytes > 0 ? `完整安装包 · ${formatMegabytes(bytes)} MB` : '完整安装包'
})

const progressMeta = computed(() => {
  const current = status.value
  if (!current || current.phase !== 'downloading') return ''
  const speed = formatDownloadSpeed(current.downloadSpeedBps)
  if (current.totalBytes > 0) {
    const base = `${percent.value}% · ${formatMegabytes(current.downloadedBytes)} / ${formatMegabytes(current.totalBytes)} MB`
    return speed ? `${base} · ${speed}` : base
  }
  return speed
})

const fullPackageTooltip = computed(() => {
  const bytes = status.value?.fullBytes
  return bytes ? `改为下载完整安装包（约 ${formatMegabytes(bytes)} MB）` : '改为下载完整安装包'
})

const notesMarkdown = new MarkdownIt({ html: false, breaks: true })
// Keep release notes readable without navigating the workbench or loading remote media.
notesMarkdown.renderer.rules.link_open = () => ''
notesMarkdown.renderer.rules.link_close = () => ''
notesMarkdown.renderer.rules.image = (tokens, index, options, env, renderer) =>
  notesMarkdown.utils.escapeHtml(renderer.renderInlineAsText(tokens[index].children ?? [], options, env))

const notes = computed(() => (status.value?.hasUpdate ? status.value.notes : ''))
const notesHtml = computed(() => notesMarkdown.render(notes.value))
const notesOpen = ref(false)
let lastAutoExpandedVersion = ''

watch(
  [() => Boolean(status.value?.hasUpdate), () => status.value?.latestVersion || '', notes],
  ([hasUpdate, version, body]) => {
    if (!hasUpdate || !version) {
      notesOpen.value = false
      lastAutoExpandedVersion = ''
      return
    }
    if (body.trim() && version !== lastAutoExpandedVersion) {
      notesOpen.value = true
      lastAutoExpandedVersion = version
    }
  },
  { immediate: true },
)

function onNotesToggle(event: Event) {
  const target = event.target as HTMLDetailsElement | null
  if (target) notesOpen.value = Boolean(target.open)
}

function install() {
  window.dispatchEvent(new Event('douyincut-update-request'))
}
</script>

<template>
  <li class="ui-list-row update-overview">
    <div class="local-setting-copy">
      <div class="update-heading">
        <h3>软件更新</h3>
        <span v-if="status?.hasUpdate" class="ui-badge ui-badge-accent">可升级至 v{{ status.latestVersion }}</span>
      </div>
      <p v-if="!desktop">请在 Windows 桌面应用中检查和安装更新。</p>
      <p v-else-if="development">开发模式可检查和下载，安装请使用正式安装版。</p>
      <p v-else>优先按需下载变动文件，校验通过后等你确认安装。</p>
    </div>
    <div class="local-setting-actions">
      <button
        class="ui-btn ui-btn-secondary ui-btn-sm"
        type="button"
        :disabled="!desktop || busy || status?.phase === 'ready'"
        @click="perform('check_for_update')"
      >
        {{ status?.phase === 'checking' ? '检查中…' : '检查更新' }}
      </button>
    </div>
    <div
      v-if="status?.message || status?.hasUpdate || error || notes.trim()"
      class="local-setting-extra update-panel"
      :class="{
        'is-error': Boolean(error || status?.phase === 'error'),
        'is-ready': status?.phase === 'ready',
        'is-available': Boolean(status?.hasUpdate && !error && status?.phase !== 'error' && status?.phase !== 'ready'),
      }"
      aria-live="polite"
    >
      <div v-if="transferSummary" class="update-heading transfer">
        <strong>{{ transferSummary }}</strong>
      </div>
      <div class="update-status-row">
        <span
          class="update-dot"
          :class="{
            'bg-error': Boolean(error || status?.phase === 'error'),
            'bg-success': status?.phase === 'ready',
            'bg-primary': Boolean(status?.hasUpdate && !error && status?.phase !== 'error' && status?.phase !== 'ready'),
            'bg-base-content/35': !error && status?.phase !== 'error' && status?.phase !== 'ready' && !status?.hasUpdate,
          }"
          aria-hidden="true"
        ></span>
        <p class="update-status-text" :class="{ 'text-error': error || status?.phase === 'error' }" role="status">
          {{ error || status?.message }}
        </p>
        <span v-if="progressMeta" class="update-progress-meta">
          {{ progressMeta }}
        </span>
      </div>
      <progress
        v-if="status?.phase === 'downloading'"
        class="ui-progress mt-2.5 w-full"
        :value="status.totalBytes ? status.downloadedBytes : undefined"
        :max="status.totalBytes || 1"
        aria-label="安装包下载进度"
      ></progress>
      <div v-if="status?.hasUpdate" class="update-heading update-buttons">
        <button
          v-if="canDownload"
          class="ui-btn ui-btn-primary ui-btn-sm"
          type="button"
          @click="perform('download_update')"
        >
          下载 v{{ status.latestVersion }}
        </button>
        <button
          v-if="status.phase === 'downloading'"
          class="ui-btn ui-btn-secondary ui-btn-sm"
          type="button"
          :disabled="commandBusy"
          @click="perform('cancel_update_download')"
        >
          取消下载
        </button>
        <button
          v-if="status.phase === 'ready'"
          class="ui-btn ui-btn-primary ui-btn-sm"
          type="button"
          :disabled="development || busy"
          @click="install"
        >
          退出并安装
        </button>
        <button
          v-if="status.incremental && canDownload"
          class="ui-btn ui-btn-ghost ui-btn-sm"
          type="button"
          :title="fullPackageTooltip"
          @click="perform('download_full_update')"
        >
          下载完整安装包
        </button>
      </div>
      <details
        v-if="notes.trim()"
        class="update-notes-card"
        :open="notesOpen"
        @toggle="onNotesToggle"
      >
        <summary class="update-notes-summary">
          <span class="update-notes-title">v{{ status?.latestVersion }} 更新说明</span>
          <span class="update-notes-hint">展开查看完整变更</span>
          <span class="update-notes-chevron" aria-hidden="true">▾</span>
        </summary>
        <div class="update-notes-body">
          <div class="update-notes" v-html="notesHtml"></div>
        </div>
      </details>
    </div>
  </li>
  <li class="ui-list-row">
    <div class="local-setting-copy">
      <h3 id="automatic-update-label">自动检查与下载</h3>
      <p>启动时与后台运行期间定期静默检查更新，并自动下载变动文件。</p>
    </div>
    <div class="local-setting-actions">
      <button
        type="button"
        role="switch"
        class="ui-toggle ui-toggle-sm"
        aria-labelledby="automatic-update-label"
        :aria-checked="status?.automatic ?? true"
        :disabled="!desktop || !status || commandBusy"
        @click="perform('set_automatic_updates', { enabled: !status?.automatic })"
      ></button>
    </div>
  </li>
</template>

<style scoped>
.update-overview {
  background: linear-gradient(112deg, color-mix(in oklab, var(--color-primary) 7%, transparent), transparent 85%);
}
.update-heading.transfer {
  font-size: 13px;
  line-height: 1.65;
  color: var(--text-secondary);
}
.transfer { margin-bottom: 8px; }
.transfer strong { color: var(--color-base-content); }
.update-buttons { margin-top: 12px; }
.update-status-text { min-width: 0; overflow-wrap: anywhere; }

.update-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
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
  background: var(--card-bg);
  box-shadow: var(--card-shadow);
}

.update-notes-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 0;
  padding: 9px 12px;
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
  margin-left: auto;
  font-size: 12px;
  font-weight: 400;
  color: var(--text-secondary);
}

.update-notes-chevron {
  font-size: 12px;
  color: var(--text-muted);
  transition: transform 160ms ease;
}

.update-notes-card[open] .update-notes-chevron {
  transform: rotate(180deg);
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
  color: var(--text);
}

.update-notes :deep(h3),
.update-notes :deep(h4) {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}

.update-notes :deep(h1 + *),
.update-notes :deep(h2 + *),
.update-notes :deep(h3 + *),
.update-notes :deep(h4 + *) {
  margin-top: 6px;
}

.update-notes :deep(* + h1),
.update-notes :deep(* + h2),
.update-notes :deep(* + h3),
.update-notes :deep(* + h4) {
  margin-top: 12px;
}

.update-notes :deep(p),
.update-notes :deep(ul),
.update-notes :deep(ol),
.update-notes :deep(blockquote),
.update-notes :deep(pre) {
  margin: 0;
}

.update-notes :deep(* + p),
.update-notes :deep(* + ul),
.update-notes :deep(* + ol),
.update-notes :deep(* + blockquote),
.update-notes :deep(* + pre) {
  margin-top: 8px;
}

.update-notes :deep(ul),
.update-notes :deep(ol) {
  padding-left: 1.25rem;
}

.update-notes :deep(ul) {
  list-style: disc;
}

.update-notes :deep(ol) {
  list-style: decimal;
}

.update-notes :deep(li + li) {
  margin-top: 4px;
}

.update-notes :deep(code) {
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--surface-soft);
  font-family: Consolas, "Cascadia Mono", monospace;
  font-size: 12px;
}

.update-notes :deep(pre) {
  overflow-x: auto;
  padding: 8px 10px;
  border-radius: 7px;
  background: var(--surface-soft);
}

.update-notes :deep(pre code) {
  padding: 0;
  background: transparent;
}

.update-notes :deep(blockquote) {
  padding-left: 10px;
  border-left: 2px solid var(--app-border);
  color: var(--text-secondary);
}
</style>
