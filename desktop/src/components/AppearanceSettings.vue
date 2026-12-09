<script setup lang="ts">
import { onMounted } from "vue";
import { appearance, setAppearance, type Appearance } from "../appearance";
import { useWindowPreferences } from "../composables/useWindowPreferences";
import { UI_ZOOM_LEVELS, type UiZoomLevel } from "../window-preferences";

const themes: { value: Appearance; label: string }[] = [
  { value: "system", label: "跟随系统" },
  { value: "light", label: "浅色" },
  { value: "dark", label: "深色" },
];

const { state, loading, saving, ensureLoaded, update } = useWindowPreferences();

onMounted(() => {
  void ensureLoaded(true);
});

function uiZoomChanged(uiZoom: UiZoomLevel) {
  if (uiZoom === state.value.uiZoom) return;
  void update({ uiZoom });
}
</script>

<template>
  <ul class="list local-settings-list">
    <li class="list-row">
      <div class="local-setting-copy">
        <h3>主题</h3>
        <p>切换浅色、深色或跟随系统配色。</p>
      </div>
      <div class="local-setting-actions">
        <fieldset class="theme-options">
          <legend class="sr-only">选择主题</legend>
          <label
            v-for="theme in themes"
            :key="theme.value"
            class="appearance-option"
            :class="{ selected: appearance === theme.value }">
            <div class="theme-preview" :class="`theme-preview-${theme.value}`" aria-hidden="true">
              <div class="preview-window">
                <div class="preview-sidebar">
                  <i></i><i></i><i></i>
                </div>
                <div class="preview-content">
                  <b></b><span></span><span></span>
                </div>
              </div>
            </div>
            <span class="theme-choice">
              <input
                type="radio"
                class="radio radio-primary radio-xs"
                name="app-theme"
                :value="theme.value"
                :checked="appearance === theme.value"
                @change="setAppearance(theme.value)" />
              <span>{{ theme.label }}</span>
            </span>
          </label>
        </fieldset>
      </div>
    </li>

    <li class="list-row">
      <div class="local-setting-copy">
        <h3 id="window-ui-zoom-label">界面缩放</h3>
        <p>调整主窗口与星动力商品窗口的显示比例，更改后立即生效。</p>
      </div>
      <div class="local-setting-actions">
        <div class="zoom-segmented" role="group" aria-labelledby="window-ui-zoom-label">
          <button
            v-for="zoom in UI_ZOOM_LEVELS"
            :key="zoom"
            type="button"
            class="zoom-segmented-btn tabular-nums"
            :class="{ active: state.uiZoom === zoom }"
            :aria-pressed="state.uiZoom === zoom"
            :disabled="loading || saving"
            @click="uiZoomChanged(zoom)">
            {{ zoom }}%
          </button>
        </div>
      </div>
    </li>
  </ul>
</template>

<style scoped>
.theme-options {
  display: grid;
  grid-template-columns: repeat(3, 108px);
  gap: 9px;
  margin: 0;
  padding: 0;
  border: 0;
}

.appearance-option {
  display: block;
  min-width: 0;
  margin: 0;
  padding: 6px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--surface-soft);
  color: var(--text);
  font-size: 12px;
  cursor: pointer;
  transition: border-color 140ms ease, background 140ms ease, box-shadow 140ms ease;
}

.appearance-option:hover:not(.selected) {
  border-color: var(--accent-border);
}

.appearance-option.selected {
  border-color: var(--color-primary);
  background: var(--accent-soft);
  box-shadow: 0 0 0 1px var(--accent-border);
}

.zoom-segmented {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border: 1px solid var(--app-border);
  border-radius: 9px;
  background: var(--surface-soft);
}

.zoom-segmented-btn {
  height: 28px;
  padding: 0 10px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--text-muted);
  font-size: 12px;
  font-weight: 550;
  line-height: 1;
  white-space: nowrap;
  transition: color 130ms ease, background 130ms ease, box-shadow 130ms ease;
}

.zoom-segmented-btn:hover:not(.active):not(:disabled) {
  color: var(--text);
  background: color-mix(in oklab, var(--color-base-100) 65%, transparent);
}

.zoom-segmented-btn.active {
  background: var(--color-primary);
  color: var(--color-primary-content);
  box-shadow: 0 1px 3px color-mix(in oklab, var(--color-base-content) 14%, transparent);
}

.theme-preview {
  aspect-ratio: 16 / 10;
  overflow: hidden;
  padding: 5px;
  border-radius: 5px;
  background: #dfe3ea;
}

.preview-window {
  display: flex;
  width: 100%;
  height: 100%;
  overflow: hidden;
  border: 1px solid rgb(0 0 0 / 8%);
  border-radius: 3px;
  background: #fff;
}

.preview-sidebar {
  display: flex;
  flex: 0 0 24%;
  flex-direction: column;
  gap: 4px;
  padding: 5px 4px;
  background: #fff;
}

.preview-sidebar i,
.preview-content b,
.preview-content span {
  display: block;
  height: 3px;
  border-radius: 2px;
  background: #d6dbe4;
}

.preview-sidebar i:first-child {
  background: #4164d9;
}

.preview-content {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 4px;
  padding: 5px 6px;
  background: #f7f9fc;
}

.preview-content b {
  width: 46%;
  height: 4px;
  background: #aeb7c8;
}

.preview-content span:nth-child(2) {
  width: 92%;
  height: 9px;
  background: #fff;
}

.preview-content span:nth-child(3) {
  width: 72%;
}

.theme-preview-dark {
  background: #25262a;
}

.theme-preview-dark .preview-window,
.theme-preview-dark .preview-sidebar {
  border-color: #34353a;
  background: #111214;
}

.theme-preview-dark .preview-content {
  background: #202127;
}

.theme-preview-dark .preview-sidebar i,
.theme-preview-dark .preview-content b,
.theme-preview-dark .preview-content span {
  background: #44464e;
}

.theme-preview-dark .preview-sidebar i:first-child {
  background: #7891f2;
}

.theme-preview-dark .preview-content span:nth-child(2) {
  background: #303239;
}

.theme-preview-system {
  background: linear-gradient(90deg, #e7e9ee 50%, #24252a 50%);
}

.theme-preview-system .preview-content {
  background: linear-gradient(90deg, #f7f9fc 50%, #202127 50%);
}

.theme-preview-system .preview-content span:nth-child(2) {
  background: linear-gradient(90deg, #fff 50%, #303239 50%);
}

.theme-choice {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 6px 2px 1px;
  font-size: 12px;
  font-weight: 500;
  line-height: 1.2;
  white-space: nowrap;
}

.theme-choice .radio {
  flex: none;
}

@media (max-width: 620px) {
  .theme-options {
    width: 100%;
    grid-template-columns: repeat(3, minmax(0, 120px));
  }
}
</style>
