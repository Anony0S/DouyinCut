<script setup lang="ts">
import { onMounted } from "vue";
import { useWindowPreferences } from "../composables/useWindowPreferences";
import type { CloseWindowBehavior, StartupWindowMode } from "../window-preferences";

const {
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
} = useWindowPreferences();

onMounted(() => {
  void ensureLoaded();
});

function startupModeChanged(event: Event) {
  const startupMode = (event.currentTarget as HTMLSelectElement).value as StartupWindowMode;
  void update({ startupMode });
}

function closeBehaviorChanged(event: Event) {
  const closeBehavior = (event.currentTarget as HTMLSelectElement).value as CloseWindowBehavior;
  void update({ closeBehavior });
}

function launchAtLoginChanged(event: Event) {
  const launchAtLogin = (event.currentTarget as HTMLInputElement).checked;
  void update({ launchAtLogin });
}

function startMinimizedChanged(event: Event) {
  const startMinimizedToTray = (event.currentTarget as HTMLInputElement).checked;
  void update({ startMinimizedToTray });
}
</script>

<template>
  <section class="local-settings-group" aria-labelledby="window-settings-title">
    <div class="local-group-header">
      <h2 id="window-settings-title" class="local-group-title">窗口与启动</h2>
      <button
        type="button"
        class="btn btn-xs btn-ghost text-base-content/70 hover:text-base-content"
        :disabled="!desktop || loading || saving || resetting"
        :title="desktop ? '将主窗口恢复默认大小并居中，同时清空已记忆的窗口位置' : '仅在桌面应用中可用'"
        @click="resetWindow">
        {{ resetting ? "重置中…" : "重置窗口" }}
      </button>
    </div>

    <ul class="list local-settings-list">
      <li class="list-row">
        <div class="local-setting-copy">
          <label for="window-startup-mode" class="local-setting-title">启动窗口方式</label>
          <p>设置下次打开应用时的主窗口位置和大小，恢复模式自动记住尺寸与最大化状态。</p>
        </div>
        <div class="local-setting-actions">
          <select
            id="window-startup-mode"
            class="select select-sm w-full sm:w-44"
            :value="state.startupMode"
            :disabled="loading || saving"
            @change="startupModeChanged">
            <option value="restore">恢复上次窗口状态</option>
            <option value="maximized">总是最大化启动</option>
            <option value="default">默认大小居中</option>
          </select>
        </div>
      </li>

      <li class="list-row">
        <div class="local-setting-copy">
          <label for="window-close-behavior" class="local-setting-title">关闭主窗口时</label>
          <p>
            点击右上角关闭按钮时的动作，收起到托盘可保持直播监控与后台任务继续运行。
            <span v-if="!state.closeBehaviorSupported">（仅正式安装版生效）</span>
          </p>
        </div>
        <div class="local-setting-actions">
          <select
            id="window-close-behavior"
            class="select select-sm w-full sm:w-44"
            :value="state.closeBehavior"
            :disabled="loading || saving"
            @change="closeBehaviorChanged">
            <option value="tray">最小化到系统托盘</option>
            <option value="exit">直接退出应用</option>
          </select>
        </div>
      </li>

      <li class="list-row">
        <div class="local-setting-copy">
          <label for="window-launch-at-login" class="local-setting-title">开机自动启动</label>
          <p>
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
        <div class="local-setting-actions">
          <input
            id="window-launch-at-login"
            type="checkbox"
            class="toggle toggle-sm"
            :checked="state.launchAtLogin"
            :disabled="!state.autostartSupported || loading || saving"
            @change="launchAtLoginChanged" />
        </div>

        <div
          class="local-setting-extra flex items-center justify-between gap-4 rounded-lg border border-[var(--app-border)] bg-[var(--surface-soft)] px-3.5 py-2.5"
          :class="{ 'opacity-60': !state.autostartSupported || !state.launchAtLogin }">
          <div class="min-w-0">
            <label for="window-start-minimized" class="m-0 block text-[13px] font-medium text-base-content">
              开机自启时收起到系统托盘
            </label>
            <p class="mt-0.5 mb-0 text-xs leading-relaxed text-[var(--text-muted)]">
              仅由开机自启触发时隐藏主窗口并在后台运行，手动打开应用仍正常显示。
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
      </li>
    </ul>

    <p v-if="notice" class="mt-2 px-1 text-xs text-success" role="status" aria-live="polite">
      {{ notice }}
    </p>
    <p v-if="error" class="mt-2 px-1 text-xs text-error" role="alert">
      {{ error }}
    </p>
  </section>
</template>
