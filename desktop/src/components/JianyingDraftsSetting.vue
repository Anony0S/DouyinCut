<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref } from "vue";
import { api } from "../api";

type JianyingDraftsStatus = {
  configured_dir: string | null;
  detected_dir: string | null;
  effective_dir: string | null;
  source: "custom" | "detected" | "missing";
  exists: boolean;
};

type TauriInternals = {
  invoke: (command: string, args?: Record<string, unknown>) => Promise<unknown>;
};

function tauriInvoke() {
  return (window as Window & { __TAURI_INTERNALS__?: TauriInternals }).__TAURI_INTERNALS__?.invoke;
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

function showNotice(text: string) {
  notice.value = text;
  if (noticeTimer !== undefined) window.clearTimeout(noticeTimer);
  noticeTimer = window.setTimeout(() => {
    notice.value = "";
    noticeTimer = undefined;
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

onMounted(() => {
  void loadStatus();
});

onUnmounted(() => {
  if (noticeTimer !== undefined) window.clearTimeout(noticeTimer);
});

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
        class="btn btn-sm btn-outline"
        type="button"
        :disabled="loading || busy || !status?.exists"
        @click="openDirectory">
        打开目录
      </button>
      <button
        class="btn btn-sm btn-outline"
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
      class="local-setting-extra rounded-lg border border-[var(--app-border)] bg-[var(--surface-soft)] px-3.5 py-2.5"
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

      <form v-if="editing" class="mt-3 flex flex-col gap-2 sm:flex-row sm:items-center" @submit.prevent="submitManualEdit">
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
</template>
