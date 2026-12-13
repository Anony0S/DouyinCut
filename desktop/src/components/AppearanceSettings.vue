<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { DEFAULT_ACCENT, normalizeAccent } from "../accent";
import { accent, appearance, setAccent, setAppearance, type Appearance } from "../appearance";
import { useWindowPreferences } from "../composables/useWindowPreferences";
import { UI_ZOOM_LEVELS, type UiZoomLevel } from "../window-preferences";

const themes: { value: Appearance; label: string }[] = [
  { value: "system", label: "跟随系统" },
  { value: "light", label: "浅色" },
  { value: "dark", label: "深色" },
];

const presets = [
  { label: "钴蓝（默认）", color: DEFAULT_ACCENT },
  { label: "鸢尾紫", color: "#6545e7" },
  { label: "松石绿", color: "#0d9488" },
  { label: "琥珀橙", color: "#ea580c" },
  { label: "玫瑰红", color: "#db2777" },
  { label: "石墨灰", color: "#475569" },
];
const draft = ref(accent.value.toUpperCase());
const invalid = ref(false);

function resetDraft() {
  draft.value = accent.value.toUpperCase();
  invalid.value = false;
}

watch(accent, resetDraft);

function chooseAccent(color: string) {
  setAccent(color);
  resetDraft();
}

function confirmDraft() {
  const hex = draft.value.trim();
  const color = normalizeAccent(hex.startsWith("#") ? hex : "#" + hex);
  if (color) chooseAccent(color);
  else invalid.value = true;
}

function pickColor(event: Event) {
  chooseAccent((event.target as HTMLInputElement).value);
}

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
        <h3 id="accent-label">主题色</h3>
        <p>用于主要按钮、导航和选中状态。点击色值旁的方块可自定义。</p>
      </div>
      <div class="local-setting-actions">
        <div class="accent-options" role="group" aria-labelledby="accent-label">
          <button
            v-for="item in presets"
            :key="item.color"
            class="accent-swatch"
            type="button"
            :style="{ backgroundColor: item.color }"
            :aria-label="item.label"
            :title="item.label"
            :aria-pressed="accent === item.color"
            @click="chooseAccent(item.color)">
            <svg v-if="accent === item.color" width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
              <path d="M3.5 8 6.5 11 12.5 5" fill="none" stroke="white" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
          <div class="accent-custom" :class="{ invalid }">
            <span class="accent-picker" :style="{ backgroundColor: accent }" title="自定义主题色">
              <input type="color" aria-label="自定义主题色" :value="accent" @change="pickColor" />
            </span>
            <input
              v-model="draft"
              class="accent-hex"
              aria-label="主题色十六进制值"
              :aria-invalid="invalid"
              spellcheck="false"
              @focus="($event.target as HTMLInputElement).select()"
              @input="invalid = false"
              @blur="confirmDraft"
              @keydown.enter.prevent="confirmDraft"
              @keydown.esc.prevent="resetDraft" />
          </div>
          <button
            class="accent-reset"
            type="button"
            aria-label="恢复默认主题色"
            title="恢复默认主题色"
            :disabled="accent === DEFAULT_ACCENT && !invalid"
            @click="chooseAccent(DEFAULT_ACCENT)">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M3 5v6h6M3 11a9 9 0 1 1 2 7" />
            </svg>
          </button>
          <span v-if="invalid" class="accent-error" role="alert">请输入六位十六进制色值，如 #2563EB</span>
        </div>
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

.accent-options {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  width: 342px;
  max-width: 100%;
  gap: 10px 8px;
}

.accent-swatch,
.accent-reset {
  display: grid;
  place-items: center;
  width: 25px;
  height: 25px;
  border-radius: 50%;
  color: var(--text-muted);
}

.accent-swatch:hover {
  transform: scale(1.08);
}

.accent-swatch[aria-pressed="true"] {
  box-shadow: 0 0 0 2px var(--color-base-100), 0 0 0 4px var(--accent-ink);
}

.accent-reset:enabled:hover {
  color: var(--accent-ink);
  background: var(--accent-soft);
}

.accent-custom {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 6px 8px;
  border: 1px solid var(--app-border);
  border-radius: 8px;
  background: var(--surface-soft);
}

.accent-custom:focus-within {
  border-color: var(--color-primary);
}

.accent-picker {
  position: relative;
  width: 18px;
  height: 18px;
  border-radius: 5px;
  box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--text) 15%, transparent);
}

.accent-picker:hover,
.accent-picker:focus-within {
  outline: 1px solid var(--accent-ink);
  outline-offset: 2px;
}

.accent-picker input {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  padding: 0;
  opacity: 0;
  cursor: pointer;
}

.accent-hex {
  width: 8ch;
  padding: 0;
  border: 0;
  background: transparent;
  font: 13px/18px Consolas, monospace;
}

.accent-custom.invalid { border-color: var(--color-error); }
.accent-error { width: 100%; text-align: right; font-size: 12px; color: var(--color-error); }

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
  background: #fdfdff;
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
  background: var(--chosen-fill);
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
  background: #10151f;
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
  background: var(--chosen-light);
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
