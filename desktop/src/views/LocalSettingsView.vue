<script setup lang="ts">
import SelectionSlider from "../components/SelectionSlider.vue";
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { useSessionStore } from "../stores/session";
import { api } from "../api";
import { registerExitGuard } from "../exit-guards";
import AboutSettings from "../components/AboutSettings.vue";
import AppearanceSettings from "../components/AppearanceSettings.vue";
import JianyingDraftsSetting from "../components/JianyingDraftsSetting.vue";
import LiveIcon from "../components/live/LiveIcon.vue";
import StorageCleanupSection from "../components/StorageCleanupSection.vue";
import WindowSettings from "../components/WindowSettings.vue";
import AppModal from "../components/ui/AppModal.vue";
import AppButton from "../components/ui/AppButton.vue";

declare const __APP_VERSION__: string;
const appVersion = __APP_VERSION__;

const localSections = [
  { id: "appearance", label: "外观与显示", icon: "sun" },
  { id: "window", label: "窗口与启动", icon: "window" },
  { id: "jianying", label: "剪映设置", icon: "sliders" },
  { id: "storage", label: "存储与目录", icon: "folder" },
  { id: "about", label: "关于", icon: "info" },
] as const;
type LocalSectionId = (typeof localSections)[number]["id"];
type LocalSectionInput = LocalSectionId | "update";

function normalizeLocalSection(section?: string | null): LocalSectionId | null {
  if (!section) return null;
  if (section === "update" || section === "about") return "about";
  if (section === "appearance" || section === "window" || section === "jianying" || section === "storage") {
    return section;
  }
  return null;
}

const props = defineProps<{
  embedded?: boolean;
  section?: LocalSectionInput;
}>();
const emit = defineEmits<{
  "subtitle-dirty": [value: boolean];
  "update-available": [value: boolean];
}>();
const route = useRoute();
const activeSection = ref<LocalSectionId>(normalizeLocalSection(props.section) || "appearance");
const session = useSessionStore();
watch(() => props.section, section => {
  const normalized = normalizeLocalSection(section);
  if (normalized) activeSection.value = normalized;
}, { immediate: true });
watch(
  () => [props.embedded, route.query.section] as const,
  ([embedded, querySection]) => {
    if (embedded) return;
    const raw = Array.isArray(querySection) ? querySection[0] : querySection;
    const normalized = normalizeLocalSection(raw);
    if (normalized) activeSection.value = normalized;
  },
  { immediate: true },
);
watch(() => session.settingsTarget, section => {
  if (!section) return;
  const normalized = normalizeLocalSection(section);
  if (normalized) activeSection.value = normalized;
  session.settingsTarget = null;
}, { immediate: true });
const subtitleDirty = ref(false);
const hasUpdateAvailable = ref(false);
const workDirPath = ref("");
watch(subtitleDirty, value => { if (props.embedded) emit("subtitle-dirty", value); }, { immediate: true });
watch(hasUpdateAvailable, value => { if (props.embedded) emit("update-available", value); }, { immediate: true });
const hasUnsavedChanges = computed(() => subtitleDirty.value);
let unregisterExitGuard: (() => void) | null = null;
onMounted(() => {
  unregisterExitGuard = registerExitGuard(() => hasUnsavedChanges.value);
});
onUnmounted(() => {
  unregisterExitGuard?.();
  unregisterExitGuard = null;
});
defineExpose({ hasUnsavedChanges });

function onLocalTabKeydown(event: KeyboardEvent, index: number) {
  const nextIndex =
    event.key === "ArrowRight"
      ? (index + 1) % localSections.length
      : event.key === "ArrowLeft"
        ? (index - 1 + localSections.length) % localSections.length
        : event.key === "Home"
          ? 0
          : event.key === "End"
            ? localSections.length - 1
            : -1;
  if (nextIndex < 0) return;
  event.preventDefault();
  activeSection.value = localSections[nextIndex].id;
  (event.currentTarget as HTMLElement).parentElement
    ?.querySelectorAll<HTMLButtonElement>("[role='tab']")
    [nextIndex]?.focus();
}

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
  <section class="local-settings-page w-full min-w-0" :class="embedded ? 'is-embedded' : 'mx-auto max-w-[768px] pb-8'">
    <div v-if="!embedded" class="local-page-heading">
      <div class="min-w-0">
        <h1 class="page-title"><LiveIcon name="server" />本地设置</h1>
        <p class="page-subtitle">管理界面外观、窗口启动行为、剪映草稿、工作目录与关于信息。</p>
      </div>
      <div class="local-version-pill">
        <LiveIcon name="server" />
        <span>DouyinCut v{{ appVersion }}</span>
      </div>
    </div>

    <div v-if="!embedded" class="settings-tabs local-settings-tabs" role="tablist" aria-label="本地设置">
      <SelectionSlider :selection="activeSection" />
      <button
        v-for="(section, index) in localSections"
        :id="`local-tab-${section.id}`"
        :key="section.id"
        type="button"
        role="tab"
        :aria-selected="activeSection === section.id"
        :aria-controls="`local-panel-${section.id}`"
        :tabindex="activeSection === section.id ? 0 : -1"
        :class="{ active: activeSection === section.id }"
        @click="activeSection = section.id"
        @keydown="onLocalTabKeydown($event, index)">
        <LiveIcon :name="section.icon" />
        <span>{{ section.label }}</span>
        <span
          v-if="section.id === 'jianying' && subtitleDirty"
          class="local-tab-dot bg-warning"
          title="字幕样式有未保存的更改"
          aria-hidden="true"></span>
        <span
          v-else-if="section.id === 'about' && hasUpdateAvailable"
          class="local-tab-dot bg-primary"
          title="发现新版本"
          aria-hidden="true"></span>
      </button>
    </div>

    <div class="local-settings-panels">
      <section
        id="local-panel-appearance"
        v-show="activeSection === 'appearance'"
        role="tabpanel"
        aria-labelledby="local-tab-appearance"
        class="settings-card">
        <div class="settings-card-header">
          <div class="settings-card-title-group">
            <div class="settings-service-icon" aria-hidden="true">
              <LiveIcon name="sun" />
            </div>
            <div class="min-w-0">
              <h2>外观与显示</h2>
              <p>更改主题、背景和卡片透明度后，主窗口与应用内独立窗口同步更新。</p>
            </div>
          </div>
        </div>
        <AppearanceSettings />
      </section>

      <section
        id="local-panel-window"
        v-show="activeSection === 'window'"
        role="tabpanel"
        aria-labelledby="local-tab-window"
        class="settings-card">
        <WindowSettings />
      </section>

      <section
        id="local-panel-jianying"
        v-show="activeSection === 'jianying'"
        role="tabpanel"
        aria-labelledby="local-tab-jianying"
        class="settings-card">
        <div class="settings-card-header">
          <div class="settings-card-title-group">
            <div class="settings-service-icon is-cover" aria-hidden="true">
              <LiveIcon name="sliders" />
            </div>
            <div class="min-w-0">
              <h2>剪映设置</h2>
              <p>配置剪映专业版草稿写入目录，并可视化调整新建草稿的默认文字轨样式。</p>
            </div>
          </div>
        </div>
        <ul class="ui-list local-settings-list">
          <JianyingDraftsSetting @unsaved-change="subtitleDirty = $event" />
        </ul>
      </section>

      <section
        id="local-panel-storage"
        v-show="activeSection === 'storage'"
        role="tabpanel"
        aria-labelledby="local-tab-storage"
        class="settings-card">
        <div class="settings-card-header">
          <div class="settings-card-title-group">
            <div class="settings-service-icon is-oss" aria-hidden="true">
              <LiveIcon name="folder" />
            </div>
            <div class="min-w-0">
              <h2>存储与目录</h2>
              <p>管理工作数据目录位置，查看各类业务文件占用并按时间安全清理。</p>
            </div>
          </div>
        </div>
        <ul class="ui-list local-settings-list">
          <li class="ui-list-row">
            <div class="local-setting-copy">
              <h3>工作目录管理</h3>
              <p>打开当前工作数据目录，或重新选择存储位置（需要重启应用）。</p>
            </div>
            <div class="local-setting-actions">
              <AppButton variant="secondary" size="sm" @click="openWorkDirectory">打开目录</AppButton>
              <AppButton variant="secondary" size="sm" @click="changeWorkDirectory">更换目录</AppButton>
            </div>
            <div
              v-if="workDirPath"
              class="local-setting-extra flex items-center gap-2.5 rounded-[9px] border border-[var(--app-border)] bg-[var(--surface-soft)] px-3.5 py-2.5">
              <span class="size-2 shrink-0 rounded-full bg-primary" aria-hidden="true"></span>
              <span class="min-w-0 break-all font-mono text-xs text-base-content">{{ workDirPath }}</span>
            </div>
          </li>

          <StorageCleanupSection @work-dir-change="workDirPath = $event" />
        </ul>
      </section>

      <section
        v-if="!embedded && activeSection === 'about'"
        id="local-panel-about"
        role="tabpanel"
        aria-labelledby="local-tab-about">
        <AboutSettings @update-available="hasUpdateAvailable = $event" />
      </section>
    </div>

    <AppModal
      :open="Boolean(dialog)"
      :title="dialog?.title"
      :description="dialog?.message"
      size="sm"
      :danger="dialog?.kind !== 'info'"
      :closable="!dialogBusy"
      :show-close="false"
      box-class="local-settings-dialog"
      aria-labelledby="local-settings-dialog-title"
      @close="closeDialog"
    >
      <template #icon>
        <LiveIcon :name="dialog?.kind === 'info' ? 'check' : 'alert'" />
      </template>
      <template #footer>
        <AppButton v-if="dialog?.action" variant="ghost" size="sm" :disabled="dialogBusy" @click="closeDialog">取消</AppButton>
        <AppButton
          v-if="dialog?.action"
          variant="danger"
          size="sm"
          data-autofocus
          :disabled="dialogBusy"
          @click="runDialogAction">{{ dialogBusy ? "处理中…" : "确认" }}</AppButton>
        <AppButton v-else variant="primary" size="sm" data-autofocus @click="closeDialog">知道了</AppButton>
      </template>
    </AppModal>
  </section>
</template>

<style scoped>
.local-page-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px 16px;
  margin-bottom: 18px;
}

.local-page-heading h1 {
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

.local-version-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: none;
  margin-top: 2px;
  padding: 5px 10px;
  border: 1px solid var(--app-border);
  border-radius: 9999px;
  background: var(--color-base-100);
  color: var(--text-secondary);
  font-family: Consolas, "Cascadia Mono", ui-monospace, monospace;
  font-size: 11.5px;
  font-weight: 500;
  white-space: nowrap;
}

.local-version-pill .live-icon {
  width: 13px;
  height: 13px;
  color: var(--color-primary);
}

.local-settings-tabs {
  grid-template-columns: repeat(5, minmax(0, 1fr));
}

.local-tab-dot {
  flex: none;
  width: 5.5px;
  height: 5.5px;
  border-radius: 9999px;
}

:deep(.local-settings-list) {
  overflow: hidden;
  border: 0;
  border-radius: 0;
  background: transparent;
}

:deep(.local-settings-list .ui-list-row) {
  display: grid;
  grid-auto-flow: row;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 12px 20px;
  padding: 16px 22px;
}

:deep(.local-settings-list .ui-list-row > *) {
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

.local-settings-dialog {
  max-width: 480px;
}

@media (max-width: 680px) {
  .local-settings-tabs {
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
  }

  .local-settings-tabs > button {
    min-width: 0;
    padding-inline: 2px;
    font-size: 12px;
    white-space: normal;
  }

  .local-settings-tabs > button :deep(svg) { display: none; }
}

@media (max-width: 620px) {
  :deep(.local-settings-list .ui-list-row) {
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
