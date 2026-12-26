<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from "vue";
import { DEFAULT_ACCENT, normalizeAccent } from "../accent";
import {
  accent, appearance, appearanceReady, activityPreferences,
  defaultSurface, gradients, maxTransparency, previewTransparency, setSurface, surfacePreferences,
  setAccent, setAppearance, setActivityOption, setFloatingOpacity, type Appearance,
} from "../appearance";
import { useWindowPreferences } from "../composables/useWindowPreferences";
import { floatingIslandSnooze, hasDesktopFloatingBridge, resetFloatingIslandPosition } from "../floating-island";
import { UI_ZOOM_LEVELS, type UiZoomLevel } from "../window-preferences";

const themes: { value: Appearance; label: string }[] = [
  { value: "system", label: "跟随系统" },
  { value: "light", label: "浅色" },
  { value: "dark", label: "深色" },
];

const activityItems = [
  { key: "jobs", label: "后台任务" },
  { key: "recordings", label: "直播录制" },
  { key: "results", label: "任务结果" },
  { key: "resources", label: "系统与磁盘" },
  { key: "updates", label: "更新提醒" },
] as const;

const floatingItems = [
  { key: "floatingOnlyActive", label: "仅在有活动时显示", hint: "有后台任务、直播录制、结果或异常提醒时显示" },
  { key: "floatingSnap", label: "靠近屏幕边缘时吸附", hint: "拖到屏幕边缘附近松开，自动贴边" },
  { key: "floatingHideFullscreen", label: "全屏应用时隐藏", hint: "当前屏幕有全屏应用在前台时自动避让" },
  { key: "floatingFollow", label: "跟随前台窗口所在屏幕", hint: "多屏使用时，切换前台窗口可带动胶囊跨屏" },
] as const;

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
const desktopFloating = hasDesktopFloatingBridge();
const resettingFloating = ref(false);
const floatingResetDone = ref(false);
let floatingResetTimer: number | undefined;
const opacity = ref(activityPreferences.value.floatingOpacity);
const transparency = ref(surfacePreferences.value.transparency);
watch(() => surfacePreferences.value.transparency, value => { transparency.value = value; });

function previewCards(event: Event) {
  transparency.value = (event.target as HTMLInputElement).valueAsNumber;
  previewTransparency(transparency.value);
}
const hiddenUntil = ref(0);
let snoozeTimer: number | undefined;

watch(() => activityPreferences.value.floatingOpacity, value => { opacity.value = value; });
watch(() => activityPreferences.value.enabled && activityPreferences.value.floating, refreshSnooze);

async function readSnooze(minutes?: 0 | 15 | 60) {
  if (!desktopFloating) return;
  const until = await floatingIslandSnooze(minutes).catch(() => 0);
  window.clearTimeout(snoozeTimer);
  hiddenUntil.value = until;
  if (until) {
    snoozeTimer = window.setTimeout(() => { hiddenUntil.value = 0; }, Math.max(0, until - Date.now()));
  }
}

function refreshSnooze() {
  void readSnooze();
}

onMounted(() => {
  void ensureLoaded(true);
  refreshSnooze();
  window.addEventListener("focus", refreshSnooze);
});

onUnmounted(() => {
  previewTransparency(surfacePreferences.value.transparency);
  window.clearTimeout(floatingResetTimer);
  window.clearTimeout(snoozeTimer);
  window.removeEventListener("focus", refreshSnooze);
});

async function handleResetFloatingPosition() {
  if (!desktopFloating || resettingFloating.value) return;
  resettingFloating.value = true;
  floatingResetDone.value = false;
  try {
    await resetFloatingIslandPosition();
    floatingResetDone.value = true;
    window.clearTimeout(floatingResetTimer);
    floatingResetTimer = window.setTimeout(() => { floatingResetDone.value = false; }, 2200);
  } catch { /* ignore */ } finally {
    resettingFloating.value = false;
  }
}

function uiZoomChanged(uiZoom: UiZoomLevel) {
  if (uiZoom === state.value.uiZoom) return;
  void update({ uiZoom });
}
</script>

<template>
  <ul class="ui-list local-settings-list">
    <li class="ui-list-row">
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
                class="ui-radio ui-radio-xs"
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

    <li class="ui-list-row">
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
              autocomplete="off"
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

    <li class="ui-list-row">
      <div class="local-setting-copy">
        <h3 id="gradient-label">窗口背景</h3>
        <p>选择渐变或纯色背景，随深浅主题切换。</p>
      </div>
      <div class="local-setting-actions">
        <button class="ui-btn ui-btn-ghost ui-btn-sm surface-reset" type="button"
          :disabled="!appearanceReady || (surfacePreferences.gradient === defaultSurface.gradient && transparency === defaultSurface.transparency)"
          @click="setSurface(defaultSurface)">恢复背景和透明度</button>
      </div>
      <fieldset class="local-setting-extra gradient-options" aria-labelledby="gradient-label" :disabled="!appearanceReady">
        <label v-for="item in gradients" :key="item.value" class="gradient-choice">
          <input class="gradient-radio" type="radio" name="window-gradient" :value="item.value"
            :checked="surfacePreferences.gradient === item.value" @change="setSurface({ gradient: item.value })" />
          <span class="canvas-swatch" :data-gradient="item.value" aria-hidden="true">
            <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="m3.5 8 3 3 6-6" />
            </svg>
          </span>
          {{ item.label }}
        </label>
      </fieldset>
    </li>

    <li class="ui-list-row">
      <div class="local-setting-copy">
        <h3 id="card-transparency-label">卡片透明度</h3>
        <p>数值越高，背景越明显。文字和按钮保持清晰。</p>
      </div>
      <div class="local-setting-actions card-transparency">
        <input id="card-transparency" aria-labelledby="card-transparency-label" class="ui-range ui-range-xs" type="range"
          min="0" :max="maxTransparency" step="1" :value="transparency" :aria-valuetext="transparency + '%'"
          :disabled="!appearanceReady" @input="previewCards" @change="setSurface({ transparency })" />
        <output for="card-transparency">{{ transparency }}%</output>
      </div>
    </li>

    <li class="ui-list-row">
      <div class="local-setting-copy">
        <h3 id="activity-label">动态任务栏</h3>
        <p>在桌面主窗口顶部显示活动。悬停查看详情，点击固定面板。</p>
      </div>
      <div class="local-setting-actions">
        <input type="checkbox" class="ui-toggle ui-toggle-sm" role="switch"
          aria-labelledby="activity-label" :disabled="!appearanceReady"
          :checked="activityPreferences.enabled"
          @change="setActivityOption('enabled', ($event.target as HTMLInputElement).checked)" />
      </div>
      <div v-if="activityPreferences.enabled" class="local-setting-extra activity-extra">
        <div class="activity-options" role="group" aria-label="动态任务栏显示内容">
          <label v-for="item in activityItems" :key="item.key">
            <input type="checkbox" class="ui-checkbox ui-checkbox-xs"
              :checked="activityPreferences[item.key]" :disabled="!appearanceReady"
              @change="setActivityOption(item.key, ($event.target as HTMLInputElement).checked)" />
            {{ item.label }}
          </label>
        </div>
        <div class="activity-floating-box">
          <div class="activity-floating-head">
            <div class="activity-floating-copy">
              <strong id="activity-floating-label">桌面悬浮模式</strong>
              <span>主窗口切到后台、最小化或收起到托盘时，置顶显示胶囊。拖动调整位置，双击恢复主窗口。</span>
            </div>
            <input type="checkbox" class="ui-toggle ui-toggle-sm" role="switch"
              aria-labelledby="activity-floating-label" :disabled="!appearanceReady"
              :checked="activityPreferences.floating"
              @change="setActivityOption('floating', ($event.target as HTMLInputElement).checked)" />
          </div>
          <template v-if="activityPreferences.floating">
            <div class="floating-options" role="group" aria-label="桌面悬浮选项">
              <label v-for="item in floatingItems" :key="item.key" class="activity-floating-check" :title="item.hint">
                <input type="checkbox" class="ui-checkbox ui-checkbox-xs"
                  :checked="activityPreferences[item.key]" :disabled="!appearanceReady"
                  @change="setActivityOption(item.key, ($event.target as HTMLInputElement).checked)" />
                <span>{{ item.label }}</span>
              </label>
            </div>
            <div class="activity-floating-sub">
              <label class="floating-opacity" title="鼠标移入或展开时恢复完全不透明">
                <span>收起时不透明度</span>
                <input v-model.number="opacity" type="range" min="40" max="100" step="5"
                  :aria-valuetext="opacity + '%'" :disabled="!appearanceReady"
                  @change="setFloatingOpacity(opacity)" />
                <output>{{ opacity }}%</output>
              </label>
              <button v-if="desktopFloating" type="button" class="ui-btn ui-btn-ghost ui-btn-xs activity-floating-reset"
                :disabled="resettingFloating" @click="handleResetFloatingPosition">
                {{ floatingResetDone ? "已重置位置" : "重置悬浮位置" }}
              </button>
            </div>
            <div v-if="desktopFloating" class="floating-snooze">
              <template v-if="hiddenUntil">
                <span role="status">已隐藏至 {{ new Date(hiddenUntil).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) }}</span>
                <button type="button" class="ui-btn ui-btn-soft ui-btn-xs" @click="readSnooze(0)">立即恢复</button>
              </template>
              <template v-else>
                <span>临时隐藏</span>
                <button type="button" class="ui-btn ui-btn-soft ui-btn-xs" @click="readSnooze(15)">15 分钟</button>
                <button type="button" class="ui-btn ui-btn-soft ui-btn-xs" @click="readSnooze(60)">1 小时</button>
              </template>
            </div>
          </template>
        </div>
      </div>
    </li>

    <li class="ui-list-row">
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
.gradient-options {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 12px;
  padding: 0;
  border: 0;
}
.gradient-choice {
  position: relative;
  display: grid;
  gap: 6px;
  font-size: 12px;
  text-align: center;
  color: var(--text-secondary);
  cursor: pointer;
}
.gradient-radio {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  opacity: 0;
  cursor: pointer;
  z-index: 1;
}
.canvas-swatch {
  height: 56px;
  border-radius: 10px;
  background: var(--canvas);
  box-shadow: inset 0 0 0 1px var(--sidebar-border);
}
.gradient-choice:hover .canvas-swatch { box-shadow: inset 0 0 0 1px var(--accent-border); }
.gradient-choice:has(:checked) { color: var(--accent-ink); font-weight: 600; }
.gradient-choice :checked + .canvas-swatch { box-shadow: inset 0 0 0 2px var(--accent); }
.gradient-choice :focus-visible + .canvas-swatch { outline: 2px solid var(--accent); outline-offset: 3px; }
.canvas-swatch svg {
  display: none;
  position: absolute;
  top: 6px;
  right: 6px;
  width: 17px;
  height: 17px;
  padding: 2px;
  border-radius: 50%;
  color: var(--color-primary-content);
  background: var(--accent);
}
.gradient-choice :checked + .canvas-swatch svg { display: block; }
.surface-reset { color: var(--accent-ink); font-size: 12px; }
.card-transparency { width: clamp(190px, 27vw, 342px); }
.card-transparency .ui-range { flex: 1; min-width: 0; }
.card-transparency output {
  width: 44px;
  text-align: right;
  color: var(--accent-ink);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}
@media (max-width: 620px) {
  .gradient-options { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}

.activity-extra {
  display: grid;
  gap: 12px;
}
.activity-options {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 22px;
  color: var(--text-secondary);
  font-size: 12.5px;
}
.activity-options label { display: flex; align-items: center; gap: 7px; cursor: pointer; }
.activity-extra label { margin: 0; }
.activity-floating-box {
  display: grid;
  gap: 10px;
  padding-top: 12px;
  border-top: 1px solid color-mix(in oklab, var(--app-border) 75%, transparent);
}
.activity-floating-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}
.activity-floating-copy {
  display: grid;
  gap: 2px;
  min-width: 0;
}
.activity-floating-copy strong {
  color: var(--text);
  font-size: 13px;
  font-weight: 560;
}
.activity-floating-copy span {
  color: var(--text-muted);
  font-size: 12px;
  line-height: 1.5;
}
.activity-floating-sub {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
}
.floating-options {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 244px), 1fr));
  gap: 10px 16px;
  padding-block: 3px;
}
.floating-opacity, .floating-snooze {
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--text-secondary);
  font-size: 12.5px;
}
.floating-opacity input {
  width: clamp(90px, 13vw, 186px);
  accent-color: var(--accent);
  cursor: pointer;
}
.floating-opacity output {
  min-width: 4ch;
  font-variant-numeric: tabular-nums;
  color: var(--accent-ink);
}
.floating-snooze .ui-btn {
  background-color: var(--navigation-hover);
  border-color: transparent;
  color: var(--accent-ink);
}
.activity-floating-check {
  display: flex;
  align-items: center;
  gap: 7px;
  color: var(--text-secondary);
  font-size: 12.5px;
  cursor: pointer;
}
.activity-floating-reset {
  color: var(--accent-ink);
  font-weight: 500;
}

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

.theme-choice .ui-radio {
  flex: none;
}

@media (max-width: 620px) {
  .theme-options {
    width: 100%;
    grid-template-columns: repeat(3, minmax(0, 120px));
  }
}
</style>
