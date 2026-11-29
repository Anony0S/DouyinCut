import { ref } from "vue";
import {
  defaultWindowPreferencesState,
  isDesktopWindowPreferencesSupported,
  loadWindowPreferences,
  resetMainWindow,
  saveWindowPreferences,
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
let loadPromise: Promise<void> | null = null;

function showNotice(text: string) {
  notice.value = text;
  if (noticeTimer !== undefined) window.clearTimeout(noticeTimer);
  noticeTimer = window.setTimeout(() => {
    notice.value = "";
    noticeTimer = undefined;
  }, 3500);
}

async function ensureLoaded(force = false) {
  if (loadPromise && !force) return loadPromise;
  loading.value = true;
  error.value = "";
  const task = (async () => {
    try {
      state.value = await loadWindowPreferences();
    } catch (cause) {
      error.value = cause instanceof Error ? cause.message : "读取窗口设置失败。";
    } finally {
      loading.value = false;
    }
  })();
  loadPromise = task;
  await task;
}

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

async function resetWindow() {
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

export function useWindowPreferences() {
  return {
    desktop,
    state,
    loading,
    saving,
    resetting,
    error,
    notice,
    ensureLoaded,
    update,
    resetWindow,
  };
}
