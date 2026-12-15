<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { api } from "../api";

const emit = defineEmits<{
  unsavedChange: [dirty: boolean];
}>();

const TEXT_COLOR_SWATCHES = [
  { hex: "#ffffff", label: "纯白" },
  { hex: "#ffe066", label: "暖黄" },
  { hex: "#7dd3fc", label: "浅蓝" },
  { hex: "#111827", label: "深黑" },
] as const;

type JianyingDraftsStatus = {
  configured_dir: string | null;
  detected_dir: string | null;
  effective_dir: string | null;
  source: "custom" | "detected" | "missing";
  exists: boolean;
};

type JianyingSubtitleStyle = {
  font_size: number;
  transform_y: number;
  text_color: string;
  border_enabled: boolean;
  border_color: string;
  border_width: number;
  background_enabled: boolean;
  background_color: string;
  background_alpha: number;
  max_chars_per_line: number;
};

type JianyingSubtitleStyleResponse = JianyingSubtitleStyle & {
  is_default: boolean;
};

type TauriInternals = {
  invoke: (command: string, args?: Record<string, unknown>) => Promise<unknown>;
};

const DEFAULT_SUBTITLE_STYLE: JianyingSubtitleStyle = {
  font_size: 5,
  transform_y: -0.8,
  text_color: "#ffffff",
  border_enabled: true,
  border_color: "#000000",
  border_width: 35,
  background_enabled: false,
  background_color: "#000000",
  background_alpha: 0.6,
  max_chars_per_line: 0,
};

const SAMPLE_SUBTITLE_TEXT = "上身显瘦又透气，面料柔软亲肤，日常通勤穿都很舒服。";
const LEADING_PUNCTUATION = new Set("，。！？、；：,.!?;:）】》」』”’)]}>…—~·");
const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/;

function tauriInvoke() {
  return (window as Window & { __TAURI_INTERNALS__?: TauriInternals }).__TAURI_INTERNALS__?.invoke;
}

function wrapSubtitleText(text: string, maxCharsPerLine: number): string {
  if (maxCharsPerLine <= 0 || !text) return text;
  const wrappedParagraphs: string[] = [];
  for (const paragraph of text.split("\n")) {
    if (paragraph.length <= maxCharsPerLine) {
      wrappedParagraphs.push(paragraph);
      continue;
    }
    const lines: string[] = [];
    let index = 0;
    const length = paragraph.length;
    while (index < length) {
      let end = Math.min(index + maxCharsPerLine, length);
      while (end < length && LEADING_PUNCTUATION.has(paragraph[end])) {
        end += 1;
      }
      lines.push(paragraph.slice(index, end));
      index = end;
      while (index < length && paragraph[index] === " ") {
        index += 1;
      }
    }
    wrappedParagraphs.push(lines.join("\n"));
  }
  return wrappedParagraphs.join("\n");
}

function hexToRgba(hex: string, alpha: number): string {
  const safe = HEX_COLOR_RE.test(hex) ? hex : "#000000";
  const r = Number.parseInt(safe.slice(1, 3), 16);
  const g = Number.parseInt(safe.slice(3, 5), 16);
  const b = Number.parseInt(safe.slice(5, 7), 16);
  const clampedAlpha = Math.min(1, Math.max(0, alpha));
  return `rgba(${r}, ${g}, ${b}, ${clampedAlpha.toFixed(2)})`;
}

function buildStrokeShadow(color: string, strokePx: number): string {
  const d = strokePx.toFixed(2);
  const diag = (strokePx * 0.72).toFixed(2);
  return [
    `${d}px 0 0 ${color}`,
    `-${d}px 0 0 ${color}`,
    `0 ${d}px 0 ${color}`,
    `0 -${d}px 0 ${color}`,
    `${diag}px ${diag}px 0 ${color}`,
    `-${diag}px ${diag}px 0 ${color}`,
    `${diag}px -${diag}px 0 ${color}`,
    `-${diag}px -${diag}px 0 ${color}`,
  ].join(", ");
}

function copyStyleFields(source: JianyingSubtitleStyle): JianyingSubtitleStyle {
  return {
    font_size: Number(source.font_size),
    transform_y: Number(source.transform_y),
    text_color: source.text_color.toLowerCase(),
    border_enabled: Boolean(source.border_enabled),
    border_color: source.border_color.toLowerCase(),
    border_width: Number(source.border_width),
    background_enabled: Boolean(source.background_enabled),
    background_color: source.background_color.toLowerCase(),
    background_alpha: Number(source.background_alpha),
    max_chars_per_line: Math.round(Number(source.max_chars_per_line)),
  };
}

function stylesEqual(a: JianyingSubtitleStyle, b: JianyingSubtitleStyle): boolean {
  return (
    Math.abs(a.font_size - b.font_size) < 1e-6 &&
    Math.abs(a.transform_y - b.transform_y) < 1e-6 &&
    a.text_color.toLowerCase() === b.text_color.toLowerCase() &&
    a.border_enabled === b.border_enabled &&
    a.border_color.toLowerCase() === b.border_color.toLowerCase() &&
    Math.abs(a.border_width - b.border_width) < 1e-6 &&
    a.background_enabled === b.background_enabled &&
    a.background_color.toLowerCase() === b.background_color.toLowerCase() &&
    Math.abs(a.background_alpha - b.background_alpha) < 1e-6 &&
    a.max_chars_per_line === b.max_chars_per_line
  );
}

function formatTransformY(value: number): string {
  if (Math.abs(value) < 0.005) return "0.00";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}`;
}

const desktop = Boolean(tauriInvoke());
const status = ref<JianyingDraftsStatus | null>(null);
const loading = ref(true);
const busy = ref(false);
const editing = ref(false);
const draftInput = ref("");
const inputEl = ref<HTMLInputElement | null>(null);
const error = ref("");
const notice = ref("");
let noticeTimer: number | undefined;

const savedStyle = ref<JianyingSubtitleStyleResponse | null>(null);
const styleDraft = ref<JianyingSubtitleStyle>(copyStyleFields(DEFAULT_SUBTITLE_STYLE));
const styleLoading = ref(true);
const styleBusy = ref(false);
const styleError = ref("");
const styleNotice = ref("");
let styleNoticeTimer: number | undefined;

const styleHasUnsavedChanges = computed(() => {
  if (!savedStyle.value) return false;
  return !stylesEqual(styleDraft.value, savedStyle.value);
});

watch(styleHasUnsavedChanges, (dirty) => {
  emit("unsavedChange", dirty);
}, { immediate: true });

const canResetSubtitleStyle = computed(() => {
  if (styleLoading.value || styleBusy.value || !savedStyle.value) return false;
  return styleHasUnsavedChanges.value || !savedStyle.value.is_default;
});

const positionHint = computed(() => {
  const y = styleDraft.value.transform_y;
  if (y <= -0.35) return "靠底";
  if (y >= 0.35) return "靠顶";
  return "居中";
});

const maxCharsLabel = computed(() =>
  styleDraft.value.max_chars_per_line === 0 ? "自动换行" : `${styleDraft.value.max_chars_per_line} 字/行`,
);

const previewText = computed(() =>
  wrapSubtitleText(SAMPLE_SUBTITLE_TEXT, styleDraft.value.max_chars_per_line),
);

const previewCaptionStyle = computed(() => {
  const s = styleDraft.value;
  const topPercent = Math.min(90, Math.max(10, ((1 - s.transform_y) / 2) * 100));
  const fontPx = Math.round((9.5 + s.font_size * 1.15) * 10) / 10;
  const hasBorder = s.border_enabled && s.border_width > 0;
  const strokePx = Math.max(0.6, (s.border_width / 100) * 2.6);
  return {
    top: `${topPercent.toFixed(1)}%`,
    fontSize: `${fontPx}px`,
    color: s.text_color,
    textShadow: hasBorder ? buildStrokeShadow(s.border_color, strokePx) : "none",
    WebkitTextStroke: hasBorder ? `${(strokePx * 0.55).toFixed(2)}px ${s.border_color}` : "0px transparent",
    paintOrder: "stroke fill",
    backgroundColor: s.background_enabled ? hexToRgba(s.background_color, s.background_alpha) : "transparent",
    padding: s.background_enabled ? "3px 10px" : "0px",
    borderRadius: s.background_enabled ? "4px" : "0px",
  };
});

function showNotice(text: string) {
  notice.value = text;
  if (noticeTimer !== undefined) window.clearTimeout(noticeTimer);
  noticeTimer = window.setTimeout(() => {
    notice.value = "";
    noticeTimer = undefined;
  }, 3500);
}

function showStyleNotice(text: string) {
  styleNotice.value = text;
  if (styleNoticeTimer !== undefined) window.clearTimeout(styleNoticeTimer);
  styleNoticeTimer = window.setTimeout(() => {
    styleNotice.value = "";
    styleNoticeTimer = undefined;
  }, 3500);
}

async function loadStatus() {
  loading.value = true;
  error.value = "";
  try {
    status.value = await api<JianyingDraftsStatus>("/settings/jianying-drafts");
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "读取剪映草稿目录失败。";
  } finally {
    loading.value = false;
  }
}

async function loadSubtitleStyle() {
  styleLoading.value = true;
  styleError.value = "";
  try {
    const data = await api<JianyingSubtitleStyleResponse>("/settings/jianying-subtitle-style");
    savedStyle.value = data;
    styleDraft.value = copyStyleFields(data);
  } catch (cause) {
    styleError.value = cause instanceof Error ? cause.message : "读取剪映字幕样式失败。";
  } finally {
    styleLoading.value = false;
  }
}

onMounted(() => {
  void loadStatus();
  void loadSubtitleStyle();
});

onUnmounted(() => {
  if (noticeTimer !== undefined) window.clearTimeout(noticeTimer);
  if (styleNoticeTimer !== undefined) window.clearTimeout(styleNoticeTimer);
});

type NumericStyleField = "font_size" | "transform_y" | "border_width" | "background_alpha" | "max_chars_per_line";
type ColorStyleField = "text_color" | "border_color" | "background_color";
type BooleanStyleField = "border_enabled" | "background_enabled";

function updateNumericField(field: NumericStyleField, event: Event) {
  const raw = Number((event.currentTarget as HTMLInputElement).value);
  if (!Number.isFinite(raw)) return;
  styleError.value = "";
  styleDraft.value = {
    ...styleDraft.value,
    [field]: field === "max_chars_per_line" ? Math.round(raw) : raw,
  };
}

function updateColorField(field: ColorStyleField, event: Event) {
  const value = (event.currentTarget as HTMLInputElement).value.trim().toLowerCase();
  if (!HEX_COLOR_RE.test(value)) return;
  styleError.value = "";
  styleDraft.value = {
    ...styleDraft.value,
    [field]: value,
  };
}

function pickColorSwatch(field: ColorStyleField, hex: string) {
  if (styleBusy.value) return;
  styleError.value = "";
  styleDraft.value = {
    ...styleDraft.value,
    [field]: hex.toLowerCase(),
  };
}

function updateToggleField(field: BooleanStyleField, event: Event) {
  const checked = (event.currentTarget as HTMLInputElement).checked;
  styleError.value = "";
  styleDraft.value = {
    ...styleDraft.value,
    [field]: checked,
  };
}

async function saveSubtitleStyle() {
  if (styleBusy.value || styleLoading.value) return;
  styleBusy.value = true;
  styleError.value = "";
  try {
    const payload = copyStyleFields(styleDraft.value);
    const saved = await api<JianyingSubtitleStyleResponse>("/settings/jianying-subtitle-style", "PUT", payload);
    savedStyle.value = saved;
    styleDraft.value = copyStyleFields(saved);
    showStyleNotice("已保存剪映草稿字幕样式，新建草稿时生效。");
  } catch (cause) {
    styleError.value = cause instanceof Error ? cause.message : "保存剪映字幕样式失败。";
  } finally {
    styleBusy.value = false;
  }
}

async function resetSubtitleStyle() {
  if (styleBusy.value || styleLoading.value) return;
  styleBusy.value = true;
  styleError.value = "";
  try {
    const saved = await api<JianyingSubtitleStyleResponse>("/settings/jianying-subtitle-style", "PUT", { reset: true });
    savedStyle.value = saved;
    styleDraft.value = copyStyleFields(saved);
    showStyleNotice("已恢复默认剪映字幕样式。");
  } catch (cause) {
    styleError.value = cause instanceof Error ? cause.message : "恢复默认字幕样式失败。";
  } finally {
    styleBusy.value = false;
  }
}

async function saveDraftsDir(draftsDir: string | null, successText: string) {
  busy.value = true;
  error.value = "";
  try {
    status.value = await api<JianyingDraftsStatus>("/settings/jianying-drafts", "PUT", {
      drafts_dir: draftsDir,
    });
    editing.value = false;
    showNotice(successText);
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "保存剪映草稿目录失败。";
  } finally {
    busy.value = false;
  }
}

async function openDirectory() {
  if (!status.value?.exists || busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await api<{ opened: boolean }>("/settings/jianying-drafts/open", "POST");
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "无法打开剪映草稿目录。";
  } finally {
    busy.value = false;
  }
}

async function pickDirectory() {
  if (busy.value) return;
  const invoke = tauriInvoke();
  if (!invoke) {
    startManualEdit();
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const selected = await invoke("pick_jianying_drafts_dir");
    if (typeof selected === "string" && selected.trim()) {
      await saveDraftsDir(selected.trim(), "已更新剪映草稿目录。");
      return;
    }
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "无法打开目录选择器。";
  } finally {
    busy.value = false;
  }
}

function startManualEdit() {
  error.value = "";
  draftInput.value = status.value?.configured_dir ?? status.value?.effective_dir ?? "";
  editing.value = true;
  void nextTick(() => inputEl.value?.focus());
}

function cancelManualEdit() {
  editing.value = false;
  error.value = "";
}

async function submitManualEdit() {
  const value = draftInput.value.trim();
  if (!value) {
    error.value = "请输入剪映草稿目录路径，或点击“恢复自动”。";
    return;
  }
  await saveDraftsDir(value, "已更新剪映草稿目录。");
}

async function resetToAuto() {
  if (busy.value) return;
  await saveDraftsDir(null, "已恢复自动探测默认剪映草稿目录。");
}
</script>

<template>
  <li class="list-row">
    <div class="local-setting-copy">
      <div class="flex flex-wrap items-center gap-2">
        <h3>剪映草稿目录</h3>
        <span
          v-if="status?.source === 'custom' && status.exists"
          class="badge badge-soft badge-primary badge-sm">
          自定义
        </span>
        <span
          v-else-if="status?.source === 'detected' && status.exists"
          class="badge badge-ghost badge-sm">
          自动探测
        </span>
        <span
          v-else-if="status && !status.exists"
          class="badge badge-soft badge-warning badge-sm">
          未就绪
        </span>
      </div>
      <p>生成剪映工程及同步封面缩略图时写入的草稿根目录，支持自定义或自动探测默认位置。</p>
    </div>

    <div class="local-setting-actions">
      <button
        class="btn btn-sm btn-outline settings-btn-outline"
        type="button"
        :disabled="loading || busy || !status?.exists"
        @click="openDirectory">
        打开目录
      </button>
      <button
        class="btn btn-sm btn-outline settings-btn-outline"
        type="button"
        :disabled="loading || busy"
        @click="pickDirectory">
        选择目录
      </button>
      <button
        v-if="desktop && !editing"
        class="btn btn-sm btn-ghost"
        type="button"
        :disabled="loading || busy"
        @click="startManualEdit">
        手动输入
      </button>
      <button
        v-if="status?.source === 'custom'"
        class="btn btn-sm btn-ghost"
        type="button"
        :disabled="loading || busy"
        @click="resetToAuto">
        恢复自动
      </button>
    </div>

    <div
      class="local-setting-extra rounded-[9px] border border-[var(--app-border)] bg-[var(--surface-soft)] px-3.5 py-2.5"
      aria-live="polite">
      <p v-if="loading" class="m-0 text-xs text-base-content/60">正在读取剪映草稿目录…</p>
      <template v-else-if="status">
        <div class="flex items-start gap-2.5">
          <span
            class="mt-1.5 size-2 shrink-0 rounded-full"
            :class="status.exists ? 'bg-success' : 'bg-warning'"
            aria-hidden="true"></span>
          <div class="min-w-0 flex-1">
            <p v-if="status.effective_dir" class="m-0 break-all font-mono text-xs leading-relaxed text-base-content">
              {{ status.effective_dir }}
            </p>
            <p v-if="status.source === 'custom' && !status.exists" class="mt-1 mb-0 text-xs text-warning">
              当前设置的自定义目录不存在，请重新选择或恢复自动探测。
            </p>
            <p v-else-if="status.source === 'missing'" class="m-0 text-xs text-base-content/70">
              未在默认位置检测到剪映草稿目录，请点击“选择目录”或“手动输入”指定剪映专业版的草稿保存位置。
            </p>
          </div>
        </div>
      </template>

      <form v-if="editing" class="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center" autocomplete="off" @submit.prevent="submitManualEdit">
        <input
          ref="inputEl"
          v-model="draftInput"
          type="text"
          class="input input-sm min-w-0 flex-1 font-mono"
          placeholder="例如 D:\JianyingPro Drafts"
          aria-label="剪映草稿目录路径"
          :disabled="busy" />
        <div class="flex shrink-0 items-center gap-2">
          <button class="btn btn-primary btn-sm" type="submit" :disabled="busy">
            {{ busy ? "保存中…" : "保存" }}
          </button>
          <button class="btn btn-ghost btn-sm" type="button" :disabled="busy" @click="cancelManualEdit">
            取消
          </button>
        </div>
      </form>

      <p v-if="notice" class="mt-2 mb-0 text-xs text-success" role="status">{{ notice }}</p>
      <p v-if="error" class="mt-2 mb-0 text-xs text-error" role="alert">{{ error }}</p>
    </div>
  </li>

  <li class="list-row">
    <div class="local-setting-copy">
      <div class="flex flex-wrap items-center gap-2">
        <h3>剪映草稿字幕样式</h3>
        <span
          v-if="styleHasUnsavedChanges"
          class="badge badge-soft badge-warning badge-sm gap-1.5"
          data-testid="subtitle-unsaved-indicator">
          <span class="size-1.5 rounded-full bg-warning" aria-hidden="true"></span>
          未保存更改
        </span>
        <span
          v-else-if="savedStyle && !savedStyle.is_default"
          class="badge badge-soft badge-primary badge-sm">
          自定义
        </span>
        <span
          v-else-if="savedStyle"
          class="badge badge-ghost badge-sm">
          默认样式
        </span>
      </div>
      <p>自定义生成剪映草稿时写入文字轨的字号、垂直位置、颜色、描边、背景底色与单行字数。</p>
    </div>

    <div class="local-setting-actions">
      <button
        class="btn btn-sm btn-ghost"
        type="button"
        :disabled="!canResetSubtitleStyle"
        @click="resetSubtitleStyle">
        恢复默认
      </button>
      <button
        class="btn btn-sm btn-primary"
        type="button"
        :disabled="styleLoading || styleBusy || !styleHasUnsavedChanges"
        @click="saveSubtitleStyle">
        {{ styleBusy ? "保存中…" : "保存字幕样式" }}
      </button>
    </div>

    <div
      class="local-setting-extra rounded-[10px] border border-[var(--app-border)] bg-[var(--surface-soft)] p-3.5"
      aria-live="polite">
      <p v-if="styleLoading" class="m-0 text-xs text-base-content/60">正在读取剪映字幕样式…</p>
      <div v-else class="space-y-3.5">
        <div
          class="subtitle-preview-stage relative h-38 overflow-hidden rounded-[9px] border border-white/10 select-none sm:h-40"
          data-testid="subtitle-preview-stage">
          <div class="pointer-events-none absolute inset-x-0 top-1/2 border-t border-dashed border-white/10" aria-hidden="true"></div>
          <div class="pointer-events-none absolute inset-x-6 inset-y-3.5 rounded-md border border-dashed border-white/10" aria-hidden="true"></div>
          <div class="pointer-events-none absolute inset-x-2.5 top-2 flex items-center justify-between gap-2">
            <span class="rounded-full border border-white/10 bg-black/45 px-2.5 py-0.5 font-mono text-[11px] text-white/75">
              画面预览 · {{ positionHint }}（Y {{ formatTransformY(styleDraft.transform_y) }}）
            </span>
            <span class="hidden rounded-full border border-white/10 bg-black/45 px-2 py-0.5 font-mono text-[10.5px] text-white/55 sm:inline">
              安全区参考
            </span>
          </div>
          <div
            class="absolute inset-x-4 flex -translate-y-1/2 justify-center"
            :style="{ top: previewCaptionStyle.top }"
            data-testid="subtitle-preview-anchor">
            <span
              class="inline-block max-w-[92%] text-center font-bold leading-snug whitespace-pre-line break-words"
              :style="{
                fontSize: previewCaptionStyle.fontSize,
                color: previewCaptionStyle.color,
                textShadow: previewCaptionStyle.textShadow,
                WebkitTextStroke: previewCaptionStyle.WebkitTextStroke,
                paintOrder: previewCaptionStyle.paintOrder,
                backgroundColor: previewCaptionStyle.backgroundColor,
                padding: previewCaptionStyle.padding,
                borderRadius: previewCaptionStyle.borderRadius,
              }"
              data-testid="subtitle-preview-text">{{ previewText }}</span>
          </div>
        </div>

        <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
          <div class="subtitle-control-tile">
            <div class="flex items-center justify-between gap-2 text-xs">
              <label for="jy-subtitle-font-size" class="m-0 font-medium text-base-content">字号</label>
              <span class="subtitle-val-pill" data-testid="subtitle-font-size-value">
                {{ styleDraft.font_size.toFixed(1) }}
              </span>
            </div>
            <input
              id="jy-subtitle-font-size"
              type="range"
              min="3"
              max="20"
              step="0.5"
              class="range range-xs range-primary w-full"
              :value="styleDraft.font_size"
              :disabled="styleBusy"
              @input="updateNumericField('font_size', $event)" />
          </div>

          <div class="subtitle-control-tile">
            <div class="flex items-center justify-between gap-2 text-xs">
              <label for="jy-subtitle-transform-y" class="m-0 font-medium text-base-content">垂直位置（Y 偏移）</label>
              <span class="subtitle-val-pill" data-testid="subtitle-transform-y-value">
                {{ formatTransformY(styleDraft.transform_y) }} · {{ positionHint }}
              </span>
            </div>
            <input
              id="jy-subtitle-transform-y"
              type="range"
              min="-0.95"
              max="0.95"
              step="0.05"
              class="range range-xs range-primary w-full"
              :value="styleDraft.transform_y"
              :disabled="styleBusy"
              @input="updateNumericField('transform_y', $event)" />
          </div>

          <div class="subtitle-control-tile">
            <div class="flex items-center justify-between gap-2 text-xs">
              <label for="jy-subtitle-text-color" class="m-0 font-medium text-base-content">文字颜色</label>
              <span class="subtitle-val-pill uppercase" data-testid="subtitle-text-color-hex">
                {{ styleDraft.text_color }}
              </span>
            </div>
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-1.5">
                <button
                  v-for="swatch in TEXT_COLOR_SWATCHES"
                  :key="swatch.hex"
                  type="button"
                  class="subtitle-swatch"
                  :class="{ active: styleDraft.text_color.toLowerCase() === swatch.hex }"
                  :style="{ backgroundColor: swatch.hex }"
                  :title="swatch.label"
                  :aria-label="`使用${swatch.label}文字颜色`"
                  :disabled="styleBusy"
                  @click="pickColorSwatch('text_color', swatch.hex)"></button>
              </div>
              <input
                id="jy-subtitle-text-color"
                type="color"
                class="h-6 w-8 cursor-pointer rounded border border-[var(--app-border)] bg-transparent p-0.5"
                :value="styleDraft.text_color"
                :disabled="styleBusy"
                @input="updateColorField('text_color', $event)" />
            </div>
          </div>

          <div class="subtitle-control-tile">
            <div class="flex items-center justify-between gap-2 text-xs">
              <label for="jy-subtitle-max-chars" class="m-0 font-medium text-base-content">单行字数上限</label>
              <span class="subtitle-val-pill" data-testid="subtitle-max-chars-value">
                {{ maxCharsLabel }}
              </span>
            </div>
            <input
              id="jy-subtitle-max-chars"
              type="range"
              min="0"
              max="30"
              step="1"
              class="range range-xs range-primary w-full"
              :value="styleDraft.max_chars_per_line"
              :disabled="styleBusy"
              @input="updateNumericField('max_chars_per_line', $event)" />
          </div>
        </div>

        <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
          <div class="flex flex-col gap-2.5 rounded-[9px] border border-[var(--app-border)] bg-[var(--card-bg)] px-3.5 py-3">
            <div class="flex items-center justify-between gap-2">
              <label for="jy-subtitle-border-enabled" class="m-0 text-xs font-semibold text-base-content">文字描边</label>
              <input
                id="jy-subtitle-border-enabled"
                type="checkbox"
                class="toggle toggle-sm toggle-primary"
                :checked="styleDraft.border_enabled"
                :disabled="styleBusy"
                @change="updateToggleField('border_enabled', $event)" />
            </div>
            <div v-if="styleDraft.border_enabled" class="space-y-2.5 pt-0.5" data-testid="subtitle-border-controls">
              <div class="flex items-center justify-between gap-2">
                <label for="jy-subtitle-border-color" class="m-0 text-xs text-base-content/75">描边颜色</label>
                <div class="flex items-center gap-2">
                  <input
                    id="jy-subtitle-border-color"
                    type="color"
                    class="h-6 w-8 cursor-pointer rounded border border-[var(--app-border)] bg-transparent p-0.5"
                    :value="styleDraft.border_color"
                    :disabled="styleBusy"
                    @input="updateColorField('border_color', $event)" />
                  <span class="subtitle-val-pill uppercase">
                    {{ styleDraft.border_color }}
                  </span>
                </div>
              </div>
              <div class="space-y-1">
                <div class="flex items-center justify-between gap-2 text-xs">
                  <label for="jy-subtitle-border-width" class="m-0 text-base-content/75">描边宽度</label>
                  <span class="subtitle-val-pill">{{ Math.round(styleDraft.border_width) }}</span>
                </div>
                <input
                  id="jy-subtitle-border-width"
                  type="range"
                  min="0"
                  max="100"
                  step="1"
                  class="range range-xs range-primary w-full"
                  :value="styleDraft.border_width"
                  :disabled="styleBusy"
                  @input="updateNumericField('border_width', $event)" />
              </div>
            </div>
            <p v-else class="my-auto py-2 text-xs leading-relaxed text-[var(--text-muted)]">
              已关闭；开启后可为字幕文字添加外描边以增强对比度。
            </p>
          </div>

          <div class="flex flex-col gap-2.5 rounded-[9px] border border-[var(--app-border)] bg-[var(--card-bg)] px-3.5 py-3">
            <div class="flex items-center justify-between gap-2">
              <label for="jy-subtitle-bg-enabled" class="m-0 text-xs font-semibold text-base-content">背景底色</label>
              <input
                id="jy-subtitle-bg-enabled"
                type="checkbox"
                class="toggle toggle-sm toggle-primary"
                :checked="styleDraft.background_enabled"
                :disabled="styleBusy"
                @change="updateToggleField('background_enabled', $event)" />
            </div>
            <div v-if="styleDraft.background_enabled" class="space-y-2.5 pt-0.5" data-testid="subtitle-background-controls">
              <div class="flex items-center justify-between gap-2">
                <label for="jy-subtitle-bg-color" class="m-0 text-xs text-base-content/75">底色颜色</label>
                <div class="flex items-center gap-2">
                  <input
                    id="jy-subtitle-bg-color"
                    type="color"
                    class="h-6 w-8 cursor-pointer rounded border border-[var(--app-border)] bg-transparent p-0.5"
                    :value="styleDraft.background_color"
                    :disabled="styleBusy"
                    @input="updateColorField('background_color', $event)" />
                  <span class="subtitle-val-pill uppercase">
                    {{ styleDraft.background_color }}
                  </span>
                </div>
              </div>
              <div class="space-y-1">
                <div class="flex items-center justify-between gap-2 text-xs">
                  <label for="jy-subtitle-bg-alpha" class="m-0 text-base-content/75">底色不透明度</label>
                  <span class="subtitle-val-pill">{{ Math.round(styleDraft.background_alpha * 100) }}%</span>
                </div>
                <input
                  id="jy-subtitle-bg-alpha"
                  type="range"
                  min="0"
                  max="1"
                  step="0.05"
                  class="range range-xs range-primary w-full"
                  :value="styleDraft.background_alpha"
                  :disabled="styleBusy"
                  @input="updateNumericField('background_alpha', $event)" />
              </div>
            </div>
            <p v-else class="my-auto py-2 text-xs leading-relaxed text-[var(--text-muted)]">
              已关闭；开启后可为字幕添加半透明底色框，提升复杂背景下的可读性。
            </p>
          </div>
        </div>
      </div>

      <p v-if="styleNotice" class="mt-2.5 mb-0 text-xs text-success" role="status">{{ styleNotice }}</p>
      <p v-if="styleError" class="mt-2.5 mb-0 text-xs text-error" role="alert">{{ styleError }}</p>
    </div>
  </li>
</template>

<style scoped>
.subtitle-preview-stage {
  background: radial-gradient(circle at 50% 30%, #232b3c 0%, #131722 65%, #0d1017 100%);
}

.subtitle-control-tile {
  display: grid;
  align-content: center;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--app-border);
  border-radius: 9px;
  background: var(--card-bg);
  box-shadow: var(--card-shadow);
}

.subtitle-val-pill {
  padding: 1px 6px;
  border: 1px solid var(--app-border);
  border-radius: 5px;
  background: var(--surface-soft);
  color: var(--text-secondary);
  font-family: Consolas, "Cascadia Mono", ui-monospace, monospace;
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.subtitle-swatch {
  width: 18px;
  height: 18px;
  padding: 0;
  border: 1.5px solid var(--app-border);
  border-radius: 9999px;
  transition: box-shadow 120ms ease, transform 120ms ease;
}

.subtitle-swatch:hover:not(:disabled) {
  transform: scale(1.08);
}

.subtitle-swatch.active {
  box-shadow: 0 0 0 2px var(--color-primary);
}
</style>
