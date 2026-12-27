<script setup lang="ts">
import LiveIcon from './live/LiveIcon.vue'
import SoftwareUpdate from './SoftwareUpdate.vue'

declare const __APP_VERSION__: string
const appVersion = __APP_VERSION__

const emit = defineEmits<{ updateAvailable: [available: boolean] }>()
</script>

<template>
  <section class="about-stack">
    <div class="settings-card about-card">
      <div class="about-brand">
        <span class="brand-icon" aria-hidden="true">
          <svg viewBox="0 0 32 32" fill="currentColor">
            <path fill-rule="evenodd" d="M6 5h8a11 11 0 0 1 0 22H6v-8l4-2v6h4a7 7 0 0 0 0-14h-4v5l-4 2z" />
            <path d="M13 12.5 19 16l-6 3.5z" />
          </svg>
        </span>
        <div class="min-w-0 flex-1">
          <div class="flex items-center gap-2 flex-wrap">
            <h4 class="about-name">DouyinCut</h4>
            <span class="ui-badge ui-badge-accent font-mono">v{{ appVersion }}</span>
          </div>
          <p class="about-desc">服装直播切片、ASR 粗剪、AI 精剪与剪映工程协作工作台</p>
        </div>
      </div>

      <ul class="ui-list local-settings-list about-list">
        <SoftwareUpdate @update-available="emit('updateAvailable', $event)" />

        <li class="ui-list-row about-info-row">
          <div class="local-setting-copy">
            <h3>凭据与数据边界</h3>
            <p>模型密钥、OSS 凭据与平台令牌保存在 Windows 凭据管理器，视频原件与项目库留在本机工作目录。</p>
          </div>
          <div class="local-setting-actions">
            <span class="about-security-chip">
              <LiveIcon name="shield" />
              <span>本机加密</span>
            </span>
          </div>
        </li>

        <li class="ui-list-row about-info-row">
          <div class="local-setting-copy">
            <h3>设置快捷键</h3>
            <p>任意页面随时打开设置，不中断当前预览、草稿或后台任务。</p>
          </div>
          <div class="local-setting-actions">
            <div class="flex items-center gap-2 text-xs text-base-content/70 whitespace-nowrap">
              <kbd class="ui-kbd ui-kbd-xs">Ctrl</kbd>+<kbd class="ui-kbd ui-kbd-xs">,</kbd>
              <span>打开 / 关闭</span>
              <span class="opacity-40">·</span>
              <kbd class="ui-kbd ui-kbd-xs">Ctrl</kbd>+<kbd class="ui-kbd ui-kbd-xs">F</kbd>
              <span>搜索</span>
            </div>
          </div>
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.about-stack {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.about-card {
  overflow: hidden;
}

.about-brand {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 18px 22px;
  border-bottom: 1px solid var(--app-border);
  background: linear-gradient(110deg, color-mix(in oklab, var(--accent-tint) 42%, transparent), transparent);
}

.about-name {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  color: var(--text);
}

.about-desc {
  margin: 3px 0 0;
  font-size: 12.5px;
  color: var(--text-muted);
}

.about-list {
  margin: 0;
  padding: 0;
  list-style: none;
  overflow: hidden;
  border: 0;
  border-radius: 0;
  background: transparent;
}

:deep(.about-list .ui-list-row) {
  display: grid;
  grid-auto-flow: row;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 12px 20px;
  padding: 16px 22px;
}

:deep(.about-list .ui-list-row > *) {
  grid-row-start: auto;
}

:deep(.about-list .local-setting-extra) {
  grid-column: 1 / -1;
  grid-row-start: 2;
  min-width: 0;
}

:deep(.local-setting-copy) {
  min-width: 0;
}

:deep(.local-setting-copy h3),
:deep(.local-setting-copy .local-setting-title) {
  display: block;
  margin: 0;
  color: var(--color-base-content);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.4;
}

:deep(.local-setting-copy p) {
  margin: 4px 0 0;
  color: var(--text-muted);
  font-size: 12.5px;
  line-height: 1.55;
}

:deep(.local-setting-actions) {
  display: flex;
  flex-wrap: wrap;
  flex: 0 0 auto;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  margin-left: auto;
}

.about-security-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 9px;
  border-radius: 999px;
  border: 1px solid var(--app-border);
  background: var(--color-base-100);
  color: var(--text-secondary);
  font-size: 11.5px;
  white-space: nowrap;
}

.about-security-chip .live-icon {
  width: 13px;
  height: 13px;
  color: var(--color-success);
}

@media (max-width: 620px) {
  :deep(.about-list .ui-list-row) {
    display: flex;
    flex-direction: column;
    align-items: stretch;
    gap: 12px;
    padding: 15px 16px;
  }

  :deep(.local-setting-actions) {
    width: 100%;
    margin-left: 0;
    justify-content: flex-start;
  }
}
</style>
