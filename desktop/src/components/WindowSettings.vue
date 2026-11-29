<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";
import {
  UI_ZOOM_LEVELS,
  defaultWindowPreferencesState,
  isDesktopWindowPreferencesSupported,
  loadWindowPreferences,
  resetMainWindow,
  saveWindowPreferences,
  type CloseWindowBehavior,
  type StartupWindowMode,
  type UiZoomLevel,
  type WindowPreferences,
  type WindowPreferencesState,
} from "../window-preferences";

const desktop = isDesktopWindowPreferencesSupported();
const state = ref<WindowPreferencesState>({ ...defaultWindowPreferencesState });
const loading = ref(true);
const saving = ref(false);
const resetting = ref(false);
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

onMounted(async () => {
  try {
    state.value = await loadWindowPreferences();
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "读取窗口设置失败。";
  } finally {
    loading.value = false;
  }
});

onUnmounted(() => {
  if (noticeTimer !== undefined) window.clearTimeout(noticeTimer);
});

function toPayload(overrides: Partial<WindowPreferences> = {}): WindowPreferences {
  return {
    startupMode: overrides.startupMode ?? state.value.startupMode,
    closeBehavior: overrides.closeBehavior ?? state.value.closeBehavior,
    uiZoom: overrides.uiZoom ?? state.value.uiZoom,
    launchAtLogin: overrides.launchAtLogin ?? state.value.launchAtLogin,
    startMinimizedToTray: overrides.startMinimizedToTray ?? state.value.startMinimizedToTray,
  };
}

async function update(overrides: Partial<WindowPreferences>) {
  if (saving.value || loading.value) return;
  saving.value = true;
  error.value = "";
  try {
    state.value = await saveWindowPreferences(toPayload(overrides));
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "保存窗口设置失败。";
    try {
      state.value = await loadWindowPreferences();
    } catch {
      // Keep the error message visible.
    }
  } finally {
    saving.value = false;
  }
}

function startupModeChanged(event: Event) {
  const startupMode = (event.currentTarget as HTMLSelectElement).value as StartupWindowMode;
  void update({ startupMode });
}

function closeBehaviorChanged(event: Event) {
  const closeBehavior = (event.currentTarget as HTMLSelectElement).value as CloseWindowBehavior;
  void update({ closeBehavior });
}

function uiZoomChanged(uiZoom: UiZoomLevel) {
  if (uiZoom === state.value.uiZoom) return;
  void update({ uiZoom });
}

function launchAtLoginChanged(event: Event) {
  const launchAtLogin = (event.currentTarget as HTMLInputElement).checked;
  void update({ launchAtLogin });
}

function startMinimizedChanged(event: Event) {
  const startMinimizedToTray = (event.currentTarget as HTMLInputElement).checked;
  void update({ startMinimizedToTray });
}

async function handleResetWindow() {
  if (!desktop || resetting.value || loading.value || saving.value) return;
  resetting.value = true;
  error.value = "";
  try {
    await resetMainWindow();
    showNotice("已恢复默认窗口大小并居中，星动力商品窗口位置也已重置。");
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "重置窗口失败。";
  } finally {
    resetting.value = false;
  }
}
</script>

<template>
  <section class="card card-border mt-3 bg-base-100 p-6" aria-labelledby="window-settings-title">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <h3 id="window-settings-title" class="m-0 text-[17px] font-semibold">窗口与启动</h3>
      <button
        type="button"
        class="btn btn-sm btn-outline"
        :disabled="!desktop || loading || saving || resetting"
        :title="desktop ? '将主窗口恢复默认大小并居中，同时清空已记忆的窗口位置' : '仅在桌面应用中可用'"
        @click="handleResetWindow">
        {{ resetting ? "重置中…" : "重置窗口" }}
      </button>
    </div>

    <div class="mt-4 divide-y divide-base-300/70">
      <div class="flex flex-col gap-3 py-4 first:pt-2 sm:flex-row sm:items-center sm:justify-between">
        <div class="min-w-0">
          <label for="window-startup-mode" class="block text-sm font-semibold text-base-content">启动窗口方式</label>
          <p class="mt-1 text-xs leading-relaxed text-base-content/60">
            设置下次打开应用时的主窗口位置和大小。恢复模式会自动记住窗口尺寸与最大化状态。
          </p>
        </div>
        <select
          id="window-startup-mode"
          class="select select-sm w-full shrink-0 sm:w-44"
          :value="state.startupMode"
          :disabled="loading || saving"
          @change="startupModeChanged">
          <option value="restore">恢复上次窗口状态</option>
          <option value="maximized">总是最大化启动</option>
          <option value="default">默认大小居中</option>
        </select>
      </div>

      <div class="flex flex-col gap-3 py-4 sm:flex-row sm:items-center sm:justify-between">
        <div class="min-w-0">
          <label for="window-close-behavior" class="block text-sm font-semibold text-base-content">关闭主窗口时</label>
          <p class="mt-1 text-xs leading-relaxed text-base-content/60">
            点击窗口右上角关闭按钮时的动作，收起到托盘可保持直播监控与后台任务继续运行。
            <span v-if="!state.closeBehaviorSupported">（仅正式安装版生效）</span>
          </p>
        </div>
        <select
          id="window-close-behavior"
          class="select select-sm w-full shrink-0 sm:w-44"
          :value="state.closeBehavior"
          :disabled="loading || saving"
          @change="closeBehaviorChanged">
          <option value="tray">最小化到系统托盘</option>
          <option value="exit">直接退出应用</option>
        </select>
      </div>

      <div class="flex flex-col gap-3 py-4 sm:flex-row sm:items-center sm:justify-between">
        <div class="min-w-0">
          <span id="window-ui-zoom-label" class="block text-sm font-semibold text-base-content">界面缩放</span>
          <p class="mt-1 text-xs leading-relaxed text-base-content/60">
            调整主窗口与星动力商品窗口的显示比例，更改后立即生效。
          </p>
        </div>
        <div class="join shrink-0 self-start sm:self-auto" role="group" aria-labelledby="window-ui-zoom-label">
          <button
            v-for="zoom in UI_ZOOM_LEVELS"
            :key="zoom"
            type="button"
            class="btn btn-sm join-item tabular-nums"
            :class="state.uiZoom === zoom ? 'btn-primary' : 'btn-outline border-base-300'"
            :aria-pressed="state.uiZoom === zoom"
            :disabled="loading || saving"
            @click="uiZoomChanged(zoom)">
            {{ zoom }}%
          </button>
        </div>
      </div>

      <div class="py-4 last:pb-0">
        <div class="flex items-center justify-between gap-4">
          <div class="min-w-0">
            <label for="window-launch-at-login" class="block text-sm font-semibold text-base-content">开机自动启动</label>
            <p class="mt-1 text-xs leading-relaxed text-base-content/60">
              <template v-if="state.autostartSupported">
                登录 Windows 后自动启动 DouyinCut，方便持续进行直播监控。
              </template>
              <template v-else-if="desktop">
                仅在正式安装版中支持注册 Windows 开机启动项。
              </template>
              <template v-else>
                请在 Windows 正式桌面应用中配置开机自动启动。
              </template>
            </p>
          </div>
          <input
            id="window-launch-at-login"
            type="checkbox"
            class="toggle shrink-0"
            :checked="state.launchAtLogin"
            :disabled="!state.autostartSupported || loading || saving"
            @change="launchAtLoginChanged" />
        </div>

        <div
          class="mt-3 flex items-center justify-between gap-4 rounded-box bg-base-200/70 px-3.5 py-3"
          :class="{ 'opacity-60': !state.autostartSupported || !state.launchAtLogin }">
          <div class="min-w-0">
            <label for="window-start-minimized" class="block text-xs font-semibold text-base-content">
              开机自启时收起到系统托盘
            </label>
            <p class="mt-0.5 text-xs leading-relaxed text-base-content/60">
              仅由开机自启触发时隐藏主窗口并在后台运行，手动打开应用仍正常显示窗口。
            </p>
          </div>
          <input
            id="window-start-minimized"
            type="checkbox"
            class="toggle toggle-sm shrink-0"
            :checked="state.startMinimizedToTray"
            :disabled="!state.autostartSupported || !state.launchAtLogin || loading || saving"
            @change="startMinimizedChanged" />
        </div>
      </div>
    </div>

    <p v-if="notice" class="mt-3 text-xs text-success" role="status" aria-live="polite">
      {{ notice }}
    </p>
    <p v-if="error" class="mt-3 text-xs text-error" role="alert">
      {{ error }}
    </p>
  </section>
</template>
