<script setup lang="ts">
import { nextTick, onUnmounted, ref } from "vue";
import { api } from "../api";
import AppearanceSettings from "../components/AppearanceSettings.vue";
import JianyingDraftsSetting from "../components/JianyingDraftsSetting.vue";
import SoftwareUpdate from "../components/SoftwareUpdate.vue";
import StorageCleanupSection from "../components/StorageCleanupSection.vue";
import WindowSettings from "../components/WindowSettings.vue";

type TauriInternals = {
  invoke: (command: string, args?: Record<string, unknown>) => Promise<unknown>;
};

function tauri(): TauriInternals {
  const internals = (window as Window & { __TAURI_INTERNALS__?: TauriInternals }).__TAURI_INTERNALS__;
  if (!internals) throw new Error("此操作需要在桌面应用中使用");
  return internals;
}
type DialogState = { title: string; message: string; kind: "confirm" | "info" | "error"; action?: () => Promise<void | DialogState> };
const dialog = ref<DialogState | null>(null);
const dialogBusy = ref(false);

function openDialog(state: DialogState) {
  dialog.value = state;
  void nextTick(() => document.querySelector<HTMLButtonElement>(".local-settings-dialog [data-autofocus]")?.focus());
}

function closeDialog() {
  if (!dialogBusy.value) dialog.value = null;
}

async function runDialogAction() {
  if (!dialog.value?.action || dialogBusy.value) return;
  dialogBusy.value = true;
  try {
    dialog.value = await dialog.value.action() ?? null;
  } catch (error) {
    dialog.value = { title: "操作失败", message: String(error), kind: "error" };
  } finally {
    dialogBusy.value = false;
  }
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === "Escape") closeDialog();
}
window.addEventListener("keydown", onKeydown);
onUnmounted(() => {
  window.removeEventListener("keydown", onKeydown);
});

function changeWorkDirectory() {
  openDialog({
    title: "更换工作目录",
    message: "更换工作目录需要重启应用，未保存的更改将丢失。确认继续？",
    kind: "confirm",
    action: async () => {
      await tauri().invoke("delete_workspace_config");
      await tauri().invoke("relaunch");
    },
  });
}

async function openWorkDirectory() {
  try {
    await api<{ opened: boolean }>("/settings/work-directory/open", "POST");
  } catch (error) {
    openDialog({ title: "无法打开工作目录", message: String(error), kind: "error" });
  }
}
</script>

<template>
  <section class="local-settings-page mx-auto w-full min-w-0 max-w-[768px] pb-8">
    <div class="page-heading">
      <h1>本地设置</h1>
      <p class="page-subtitle">管理界面外观、窗口启动行为、本地目录与软件更新。</p>
    </div>

    <div class="space-y-6">
      <AppearanceSettings />

      <WindowSettings />

      <section class="local-settings-group" aria-labelledby="storage-group-title">
        <div class="local-group-header">
          <h2 id="storage-group-title" class="local-group-title">路径与存储</h2>
        </div>
        <ul class="list local-settings-list">
          <JianyingDraftsSetting />

          <li class="list-row">
            <div class="local-setting-copy">
              <h3>工作目录管理</h3>
              <p>打开当前工作数据目录，或重新选择存储位置（需要重启应用）。</p>
            </div>
            <div class="local-setting-actions">
              <button class="btn btn-sm btn-outline" type="button" @click="openWorkDirectory">打开目录</button>
              <button class="btn btn-sm btn-outline" type="button" @click="changeWorkDirectory">更换目录</button>
            </div>
          </li>

          <StorageCleanupSection />
        </ul>
      </section>

      <section class="local-settings-group" aria-labelledby="update-group-title">
        <div class="local-group-header">
          <h2 id="update-group-title" class="local-group-title">软件更新</h2>
        </div>
        <ul class="list local-settings-list">
          <SoftwareUpdate />
        </ul>
      </section>
    </div>

    <div v-if="dialog" class="modal modal-open local-settings-dialog" role="presentation">
      <section
        class="modal-box"
        role="dialog"
        aria-modal="true"
        aria-labelledby="local-settings-dialog-title"
        aria-describedby="local-settings-dialog-message">
        <h2 id="local-settings-dialog-title">{{ dialog.title }}</h2>
        <p id="local-settings-dialog-message">{{ dialog.message }}</p>
        <div class="modal-action">
          <button v-if="dialog.action" class="btn btn-ghost" type="button" :disabled="dialogBusy" @click="closeDialog">取消</button>
          <button
            v-if="dialog.action"
            class="btn btn-error"
            type="button"
            data-autofocus
            :disabled="dialogBusy"
            @click="runDialogAction">{{ dialogBusy ? "处理中…" : "确认" }}</button>
          <button v-else class="btn btn-primary" type="button" data-autofocus @click="closeDialog">知道了</button>
        </div>
      </section>
      <button class="modal-backdrop" type="button" aria-label="关闭提示" @click="closeDialog"></button>
    </div>
  </section>
</template>

<style scoped>
.page-heading {
  margin-bottom: 20px;
}

.page-heading h1 {
  margin: 0;
  font-size: 22px;
  font-weight: 650;
  line-height: 1.3;
}

.page-subtitle {
  margin: 5px 0 0;
  color: var(--text-muted);
  font-size: 13px;
  line-height: 1.5;
}

:deep(.local-group-header) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
  padding: 0 2px;
}

:deep(.local-group-title) {
  margin: 0;
  color: var(--text-muted);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.4;
}

:deep(.local-settings-list) {
  overflow: hidden;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--color-base-100);
}

:deep(.local-settings-list .list-row) {
  display: grid;
  grid-auto-flow: row;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 12px 20px;
  padding: 16px 20px;
}

:deep(.local-settings-list .list-row > *) {
  grid-row-start: auto;
}

:deep(.local-settings-list .local-setting-extra) {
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
  font-size: 13px;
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

.local-settings-dialog .modal-box {
  max-width: 480px;
}

.local-settings-dialog .modal-box h2 {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
}

.local-settings-dialog .modal-box p {
  margin: 12px 0 0;
  color: var(--text-secondary);
  font-size: 13px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

@media (max-width: 620px) {
  :deep(.local-settings-list .list-row) {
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
