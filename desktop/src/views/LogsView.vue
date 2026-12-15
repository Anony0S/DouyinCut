<script setup lang="ts">
import { computed, nextTick, onActivated, onDeactivated, ref, watch } from "vue";
import { useLogWindow } from "../composables/useLogWindow";
import { storeToRefs } from "pinia";
import { useSessionStore } from "../stores/session";
import { logsApi, type LogCategory, type LogFile } from "../services/logs";
import {
  appendChunk,
  availableRoles,
  categoryLabel,
  classifyLines,
  countErrorRecords,
  fileKey,
  fileLabel,
  groupLiveLogs,
  groupTaskLogs,
  liveStatusLabel,
  roleShortLabel,
  splitLogText,
  type LogLine,
} from "../logPresentation";
import { updatedTime } from "../presentation";
import { formatBytes } from "../components/live/presentation";
import { errorMessage } from "../error-message";
import { writeClipboard } from "../clipboard";
import SelectionSlider from "../components/SelectionSlider.vue";
import ConfirmPopover from "../components/ConfirmPopover.vue";
import LiveIcon from "../components/live/LiveIcon.vue";

type CategoryFilter = "all" | LogCategory;
type LevelFilter = "all" | "error" | "warning";

const session = useSessionStore();
const { busy } = storeToRefs(session);

const files = ref<LogFile[]>([]);
const runtimeAvailable = ref(false);
const listLoaded = ref(false);
const listError = ref("");
const loadingList = computed(() => !listLoaded.value && !listError.value);

const selectedKey = ref("");
const text = ref("");
const truncated = ref(false);
const nextOffset = ref(0);
const reading = ref(false);
const readError = ref("");

const categoryFilter = ref<CategoryFilter>("all");
const fileQuery = ref("");
const collapsedGroups = ref<Record<string, boolean>>({});
const mobileExplorerOpen = ref(false);

const search = ref("");
const levelFilter = ref<LevelFilter>("all");
const roleFilter = ref("all");
const follow = ref(true);
const wordWrap = ref(true);
const compact = ref(false);
const selectedLineIndex = ref<number | null>(null);
const activeMatch = ref(0);
const showScrollBottom = ref(false);

const viewer = ref<HTMLElement>();
const searchInput = ref<HTMLInputElement>();

let active = false;
let listVersion = 0;
let appending = false;
let readVersion = 0;
let timer: ReturnType<typeof setInterval> | undefined;

const runtimeTotalCount = computed(() => files.value.filter((file) => file.category === "runtime").length);
const liveTotalCount = computed(() => files.value.filter((file) => file.category === "live").length);
const taskTotalCount = computed(() => files.value.filter((file) => file.category === "task").length);

const filteredFiles = computed(() => {
  const query = fileQuery.value.trim().toLocaleLowerCase();
  return files.value.filter((file) => {
    if (categoryFilter.value !== "all" && file.category !== categoryFilter.value) return false;
    if (!query) return true;
    const haystack = [
      fileLabel(file),
      file.name,
      file.monitor_name || "",
      file.product_name || "",
      file.job_kind || "",
      file.group || "",
    ].join(" ").toLocaleLowerCase();
    return haystack.includes(query);
  });
});

const explorerLayout = computed(() => [filteredFiles.value, collapsedGroups.value, listError.value]);
const runtimeFiles = computed(() => filteredFiles.value.filter((file) => file.category === "runtime"));
const liveGroups = computed(() => groupLiveLogs(filteredFiles.value));
const liveFilteredCount = computed(() => filteredFiles.value.filter((file) => file.category === "live").length);
const taskGroups = computed(() => groupTaskLogs(filteredFiles.value));
const taskFilteredCount = computed(() => filteredFiles.value.filter((file) => file.category === "task").length);

const selected = computed(() => files.value.find((file) => fileKey(file) === selectedKey.value));
const isRuntime = computed(() => selected.value?.category === "runtime");
const selectedTitle = computed(() => {
  const file = selected.value;
  if (!file) return "";
  if (file.category === "live") {
    const room = file.monitor_name || "已移除直播间";
    return `${room} · ${fileLabel(file)}`;
  }
  return fileLabel(file);
});

const category = computed(() => selected.value?.category ?? "runtime");
const lines = computed(() => classifyLines(text.value, category.value));
const errorCount = computed(() => countErrorRecords(lines.value));
const warningCount = computed(() => lines.value.filter((line) => line.level === "warning").length);
const roles = computed(() => (isRuntime.value ? availableRoles(lines.value) : []));

const visibleLines = computed(() => {
  const query = search.value.trim().toLocaleLowerCase();
  const level = levelFilter.value;
  const role = isRuntime.value ? roleFilter.value : "all";
  return lines.value.filter((line) => {
    if (level === "error" && line.level !== "error") return false;
    if (level === "warning" && line.level !== "warning" && line.level !== "error") return false;
    if (role !== "all" && line.role !== role) return false;
    if (query && !line.text.toLocaleLowerCase().includes(query)) return false;
    return true;
  });
});

const rendered = computed(() => {
  const query = search.value.trim();
  const formatFfmpeg = !isRuntime.value;
  const counter = query ? { count: 0 } : undefined;
  const rows = visibleLines.value.map((line) => ({
    line,
    segments: splitLogText(line.structured ? line.message : line.text, query, {
      formatFfmpeg: formatFfmpeg && !line.structured,
      counter,
    }),
  }));
  return { rows, matchTotal: counter?.count ?? 0 };
});

const { batches, leading, trailing, onScroll, reset: resetWindow, locate, pinned, restore } = useLogWindow(
  viewer, computed(() => rendered.value.rows),
);

watch([search, levelFilter, roleFilter], () => {
  resetWindow(false);
  void nextTick(updateScrollBottomState);
});

const filtered = computed(() => visibleLines.value.length !== lines.value.length);

watch(search, () => {
  activeMatch.value = 0;
});

watch(
  () => rendered.value.matchTotal,
  (total) => {
    if (total === 0) activeMatch.value = 0;
    else if (activeMatch.value >= total) activeMatch.value = 0;
  },
);

function toggleGroup(key: string) {
  collapsedGroups.value = {
    ...collapsedGroups.value,
    [key]: !collapsedGroups.value[key],
  };
}

function isGroupCollapsed(key: string) {
  return Boolean(collapsedGroups.value[key]);
}

function roleClass(role: string) {
  if (role === "api") return "is-role-api";
  if (role === "worker") return "is-role-worker";
  if (role === "live_monitor") return "is-role-live";
  return "is-role-other";
}

function updateScrollBottomState() {
  const element = viewer.value;
  if (!element) {
    showScrollBottom.value = false;
    return;
  }
  showScrollBottom.value = element.scrollHeight - element.scrollTop - element.clientHeight > 48;
}

function onViewerScroll() {
  onScroll();
  updateScrollBottomState();
}

async function scrollToEnd() {
  pinned.value = true;
  await nextTick();
  if (viewer.value) {
    viewer.value.scrollTop = viewer.value.scrollHeight;
    onViewerScroll();
  }
}

async function jumpMatch(delta: 1 | -1) {
  const total = rendered.value.matchTotal;
  if (!total) return;
  activeMatch.value = (activeMatch.value + delta + total) % total;
  const row = rendered.value.rows.findIndex(item => item.segments.some(seg => seg.matchIndex === activeMatch.value));
  if (row >= 0) await locate(row);
  await nextTick();
  const el = viewer.value?.querySelector?.(`[data-match-index="${activeMatch.value}"]`);
  if (el && "scrollIntoView" in el && typeof el.scrollIntoView === "function") {
    el.scrollIntoView({ block: "center", behavior: "smooth" });
  }
}

async function loadFiles() {
  const version = ++listVersion;
  try {
    const result = await logsApi.list();
    if (!active || version !== listVersion) return false;
    files.value = result.files;
    runtimeAvailable.value = result.runtime_available;
    listError.value = "";
    listLoaded.value = true;
    if (selected.value) return true;
    await select(result.files[0]);
  } catch (cause) {
    if (active && version === listVersion) listError.value = errorMessage(cause);
  }
  return false;
}

async function select(file: LogFile | undefined) {
  const version = ++readVersion;
  selectedKey.value = file ? fileKey(file) : "";
  text.value = "";
  truncated.value = false;
  nextOffset.value = 0;
  readError.value = "";
  levelFilter.value = "all";
  roleFilter.value = "all";
  selectedLineIndex.value = null;
  resetWindow(true);
  activeMatch.value = 0;
  mobileExplorerOpen.value = false;
  appending = false;
  reading.value = Boolean(file);
  if (!file) return;
  try {
    const chunk = await logsApi.read(file);
    if (version !== readVersion) return;
    text.value = chunk.text;
    truncated.value = chunk.truncated;
    nextOffset.value = chunk.next;
    reading.value = false;
    await scrollToEnd();
  } catch (cause) {
    if (version === readVersion) readError.value = errorMessage(cause);
  } finally {
    if (version === readVersion) reading.value = false;
  }
}

async function readAppended() {
  const file = selected.value;
  if (!active || !file || reading.value || readError.value || appending) return;
  appending = true;
  const version = readVersion;
  try {
    const chunk = await logsApi.read(file, nextOffset.value);
    if (version !== readVersion) return;
    nextOffset.value = chunk.next;
    if (!chunk.text && !chunk.reset) return;
    const element = viewer.value;
    // Keep the reader's place unless they were already at the end.
    const atEnd = chunk.reset || !element || element.scrollHeight - element.scrollTop - element.clientHeight < 48;
    if (chunk.reset) resetWindow(true);
    if (!atEnd) {
      pinned.value = false;
      onScroll();
    }
    ({ text: text.value, truncated: truncated.value } = appendChunk(text.value, truncated.value, chunk));
    if (atEnd) await scrollToEnd();
    else {
      await nextTick();
      updateScrollBottomState();
    }
  } catch (cause) {
    if (version === readVersion) readError.value = errorMessage(cause);
  } finally {
    if (version === readVersion) appending = false;
  }
}

function tick() {
  if (follow.value && !document.hidden) void readAppended();
}

async function refresh() {
  if (!(await loadFiles())) return;
  if (readError.value) await select(selected.value);
  else await readAppended();
}

async function retryRead() {
  if (selected.value) await select(selected.value);
}

async function copyVisible() {
  try {
    await writeClipboard(visibleLines.value.map((line) => line.text).join("\n"));
    session.message = filtered.value ? `已复制筛选后的 ${visibleLines.value.length} 行` : `已复制 ${visibleLines.value.length} 行`;
  } catch (cause) {
    session.report(cause);
  }
}

async function copyLine(line: LogLine) {
  try {
    await writeClipboard(line.text);
    session.message = `已复制第 ${line.index + 1} 行`;
  } catch (cause) {
    session.report(cause);
  }
}

function toggleSelectLine(index: number) {
  selectedLineIndex.value = selectedLineIndex.value === index ? null : index;
}

async function reveal() {
  const file = selected.value;
  if (!file) return;
  try {
    await logsApi.open(file.category, file.name);
  } catch (cause) {
    session.report(cause);
  }
}

async function openRuntimeFolder() {
  try {
    await logsApi.open("runtime");
  } catch (cause) {
    session.report(cause);
  }
}

async function clearLogs() {
  await session.act(async () => {
    const result = await logsApi.clear();
    const parts = [
      result.runtime_cleared ? "已清空运行日志" : "",
      result.deleted_files ? `删除 ${result.deleted_files} 个日志文件` : "",
    ].filter(Boolean);
    session.message = `${parts.join("，") || "没有可清理的日志"}${result.retained_files ? `；保留 ${result.retained_files} 个进行中任务或被占用的日志` : ""}`;
    await select(undefined);
    if (active) await loadFiles();
  });
}

function onKeydown(event: KeyboardEvent) {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "f" && selected.value) {
    event.preventDefault();
    searchInput.value?.focus();
    searchInput.value?.select?.();
  } else if (event.key === "Escape" && mobileExplorerOpen.value) {
    mobileExplorerOpen.value = false;
  }
}

onActivated(() => {
  active = true;
  restore();
  // Reuse the current view while refreshing the file list and tail in place.
  // An initial read interrupted before it had a byte offset needs restarting.
  if (reading.value) void select(selected.value);
  void loadFiles().then(retained => {
    if (retained) tick();
  });
  timer = setInterval(tick, 3000);
  document.addEventListener("visibilitychange", tick);
  window.addEventListener("keydown", onKeydown);
});

onDeactivated(() => {
  active = false;
  mobileExplorerOpen.value = false;
  appending = false;
  listVersion++;
  readVersion++;
  if (timer) clearInterval(timer);
  document.removeEventListener("visibilitychange", tick);
  window.removeEventListener("keydown", onKeydown);
});
</script>

<template>
  <section class="card card-border bg-base-100 w-full logs-panel" aria-label="运行日志">
    <!-- Compact Page Header -->
    <div class="logs-heading">
      <div class="logs-heading-left">
        <h1 class="page-title is-mint"><LiveIcon name="document" />运行日志</h1>
        <span class="logs-privacy-pill" title="应用日志与直播录制日志均不包含密钥和签名拉流地址">
          <LiveIcon name="shield" />
          <span>密钥与签名地址自动脱敏</span>
        </span>
      </div>
      <div class="logs-heading-actions">
        <button class="btn btn-outline btn-sm logs-action-btn" type="button" @click="refresh">
          <LiveIcon name="refresh" />刷新
        </button>
        <ConfirmPopover
          title="清理日志？"
          message="将清空应用运行日志，并删除已结束直播录制与任务的日志文件（不删除视频文件）；进行中的录制和任务日志会保留。此操作无法撤销。"
          confirm-label="确定清理"
          :confirm-action="clearLogs"
          :disabled="busy || !files.length"
          v-slot="{ open, expanded, popoverId }">
          <button
            class="btn btn-soft btn-error btn-sm"
            type="button"
            :disabled="busy || !files.length"
            :aria-expanded="expanded"
            :aria-controls="popoverId"
            aria-haspopup="dialog"
            @click="open">
            <LiveIcon name="trash" />清理日志
          </button>
        </ConfirmPopover>
      </div>
    </div>

    <!-- Narrow Screen File Switcher -->
    <div class="logs-mobile-bar">
      <button
        class="logs-mobile-trigger"
        type="button"
        :aria-expanded="mobileExplorerOpen"
        aria-controls="logs-explorer-nav"
        @click="mobileExplorerOpen = !mobileExplorerOpen">
        <span class="logs-mobile-trigger-label">
          <span v-if="selected?.category === 'runtime' && !selected.name.includes('.previous.')" class="logs-pulse-dot is-ok" aria-hidden="true"></span>
          <span v-else-if="selected?.session_status === 'recording'" class="logs-pulse-dot is-live" aria-hidden="true"></span>
          <span class="logs-mobile-trigger-name">{{ selected ? selectedTitle : (files.length ? "选择日志文件" : "暂无日志") }}</span>
          <span v-if="selected" class="logs-mobile-trigger-size">{{ formatBytes(selected.size) }}</span>
        </span>
        <LiveIcon :name="mobileExplorerOpen ? 'chevron-up' : 'chevron-down'" />
      </button>
    </div>

    <div class="logs-body" :class="{ 'is-mobile-open': mobileExplorerOpen }">
      <!-- Left Log Explorer -->
      <nav id="logs-explorer-nav" class="logs-files" aria-label="日志文件">
        <div v-if="files.length" class="logs-explorer-top">
          <div class="logs-cat-segment" role="tablist" aria-label="日志分类">
            <SelectionSlider :selection="categoryFilter" />
            <button
              type="button"
              role="tab"
              class="logs-cat-tab"
              :class="{ active: categoryFilter === 'all' }"
              :aria-selected="categoryFilter === 'all'"
              @click="categoryFilter = 'all'">
              全部 <span class="logs-cat-count">{{ files.length }}</span>
            </button>
            <button
              type="button"
              role="tab"
              class="logs-cat-tab"
              :class="{ active: categoryFilter === 'runtime' }"
              :aria-selected="categoryFilter === 'runtime'"
              @click="categoryFilter = 'runtime'">
              应用 <span class="logs-cat-count">{{ runtimeTotalCount }}</span>
            </button>
            <button
              type="button"
              role="tab"
              class="logs-cat-tab"
              :class="{ active: categoryFilter === 'live' }"
              :aria-selected="categoryFilter === 'live'"
              @click="categoryFilter = 'live'">
              直播 <span class="logs-cat-count">{{ liveTotalCount }}</span>
            </button>
            <button
              type="button"
              role="tab"
              class="logs-cat-tab"
              :class="{ active: categoryFilter === 'task' }"
              :aria-selected="categoryFilter === 'task'"
              @click="categoryFilter = 'task'">
              任务 <span class="logs-cat-count">{{ taskTotalCount }}</span>
            </button>
          </div>
          <div class="logs-explorer-search-wrap">
            <LiveIcon name="search" class="logs-explorer-search-icon" />
            <input
              v-model="fileQuery"
              autocomplete="off"
              class="logs-explorer-search"
              type="text"
              aria-label="筛选日志文件"
              placeholder="筛选直播间、任务或文件名…" />
          </div>
        </div>

        <div class="logs-explorer-scroll">
          <SelectionSlider :selection="selectedKey" :layout="explorerLayout" vertical />
          <p v-if="listError" class="logs-note is-error" role="alert">读取日志列表失败：{{ listError }}</p>
          <div v-if="loadingList" class="logs-preview" role="status" aria-label="正在读取日志列表">
            <span v-for="n in 6" :key="n" class="logs-placeholder"></span>
          </div>
          <div v-else-if="!files.length && !listError" class="logs-empty-nav">
            <div class="logs-empty-icon" aria-hidden="true">
              <LiveIcon name="document" />
            </div>
            <p class="logs-empty-title">暂无日志</p>
            <p class="logs-empty-hint">产生运行记录、直播录制或任务输出后将自动列出。</p>
            <button
              v-if="runtimeAvailable"
              class="btn btn-outline btn-xs logs-action-btn"
              type="button"
              @click="openRuntimeFolder">
              <LiveIcon name="folder" />打开运行日志目录
            </button>
          </div>

          <p v-else-if="files.length && !filteredFiles.length" class="logs-note">没有匹配的日志文件</p>

          <section v-if="runtimeFiles.length" class="logs-section">
            <h2 class="logs-section-heading">
              <span>应用运行</span>
              <span class="logs-section-count">{{ runtimeFiles.length }}</span>
            </h2>
            <div class="logs-flat-list">
              <button
                v-for="file in runtimeFiles"
                :key="fileKey(file)"
                type="button"
                class="logs-file"
                :class="{ selected: fileKey(file) === selectedKey }"
                :aria-pressed="fileKey(file) === selectedKey"
                :title="file.name"
                @click="select(file)">
                <span class="logs-file-row">
                  <span v-if="!file.name.includes('.previous.')" class="logs-pulse-dot is-ok" aria-hidden="true"></span>
                  <span class="logs-file-name">{{ fileLabel(file) }}</span>
                </span>
                <span class="logs-file-meta">
                  <span>{{ formatBytes(file.size) }}</span>
                  <span>{{ updatedTime(file.modified) }}</span>
                </span>
              </button>
            </div>
          </section>

          <section v-if="liveGroups.length" class="logs-section">
            <h2 class="logs-section-heading">
              <span>直播录制</span>
              <span class="logs-section-count">{{ liveFilteredCount }}</span>
            </h2>
            <div
              v-for="group in liveGroups"
              :key="group.key"
              class="logs-group"
              :class="{ 'is-collapsed': isGroupCollapsed(`live:${group.key}`) }">
              <button
                type="button"
                class="logs-group-title"
                :title="group.title"
                :aria-expanded="!isGroupCollapsed(`live:${group.key}`)"
                @click="toggleGroup(`live:${group.key}`)">
                <LiveIcon name="chevron-down" class="logs-group-chevron" />
                <strong>{{ group.title }}</strong>
                <span>{{ group.subtitle }}</span>
              </button>
              <div v-if="!isGroupCollapsed(`live:${group.key}`)" class="logs-group-items">
                <button
                  v-for="file in group.files"
                  :key="fileKey(file)"
                  type="button"
                  class="logs-file"
                  :class="{ selected: fileKey(file) === selectedKey }"
                  :aria-pressed="fileKey(file) === selectedKey"
                  :title="file.name"
                  @click="select(file)">
                  <span class="logs-file-row">
                    <span v-if="file.session_status === 'recording'" class="logs-pulse-dot is-live" aria-hidden="true"></span>
                    <span class="logs-file-name">{{ fileLabel(file) }}</span>
                    <span
                      v-if="liveStatusLabel(file.session_status)"
                      class="badge badge-soft badge-xs logs-status-badge"
                      :class="file.session_status === 'recording' ? 'badge-info' : 'badge-error'">
                      {{ liveStatusLabel(file.session_status) }}
                    </span>
                  </span>
                  <span class="logs-file-meta">
                    <span>{{ formatBytes(file.size) }}</span>
                    <span>{{ updatedTime(file.modified) }}</span>
                  </span>
                </button>
              </div>
            </div>
          </section>

          <section v-if="taskGroups.length" class="logs-section">
            <h2 class="logs-section-heading">
              <span>任务日志</span>
              <span class="logs-section-count">{{ taskFilteredCount }}</span>
            </h2>
            <div
              v-for="group in taskGroups"
              :key="group.key"
              class="logs-group"
              :class="{ 'is-collapsed': isGroupCollapsed(`task:${group.key}`) }">
              <button
                type="button"
                class="logs-group-title"
                :title="group.title"
                :aria-expanded="!isGroupCollapsed(`task:${group.key}`)"
                @click="toggleGroup(`task:${group.key}`)">
                <LiveIcon name="chevron-down" class="logs-group-chevron" />
                <strong>{{ group.title }}</strong>
                <span>{{ group.subtitle }}</span>
              </button>
              <div v-if="!isGroupCollapsed(`task:${group.key}`)" class="logs-group-items">
                <button
                  v-for="file in group.files"
                  :key="fileKey(file)"
                  type="button"
                  class="logs-file"
                  :class="{ selected: fileKey(file) === selectedKey }"
                  :aria-pressed="fileKey(file) === selectedKey"
                  :title="file.name"
                  @click="select(file)">
                  <span class="logs-file-row">
                    <span class="logs-file-name">{{ fileLabel(file) }}</span>
                  </span>
                  <span class="logs-file-meta">
                    <span>{{ formatBytes(file.size) }}</span>
                    <span>{{ updatedTime(file.modified) }}</span>
                  </span>
                </button>
              </div>
            </div>
          </section>
        </div>
      </nav>

      <!-- Right Log Viewer -->
      <div class="logs-viewer">
        <!-- Tier 1: File Identity & Primary Actions -->
        <div v-if="selected" class="logs-filebar">
          <div class="logs-filebar-identity">
            <span class="badge badge-ghost badge-xs">{{ categoryLabel(selected.category) }}</span>
            <h2 class="logs-filebar-title" :title="selected.name">{{ selectedTitle }}</h2>
            <span
              v-if="liveStatusLabel(selected.session_status)"
              class="badge badge-soft badge-xs"
              :class="selected.session_status === 'recording' ? 'badge-info' : 'badge-error'">
              {{ liveStatusLabel(selected.session_status) }}
            </span>
            <span class="logs-filebar-meta">{{ formatBytes(selected.size) }} · 更新于 {{ updatedTime(selected.modified) }}</span>
            <span
              v-if="truncated"
              class="badge badge-soft badge-warning badge-xs logs-truncated-pill"
              title="文件较大，仅显示末尾最多 512 KB；完整内容请在文件夹中打开。">
              仅显示末尾 512 KB
            </span>
          </div>

          <div class="logs-filebar-actions">
            <button
              type="button"
              class="logs-follow-pill"
              :class="{ active: follow }"
              :aria-pressed="follow"
              title="窗口可见时每 3 秒增量读取新增内容"
              @click="follow = !follow">
              <span class="logs-follow-dot" aria-hidden="true"></span>
              <span>{{ follow ? "自动跟随" : "已暂停跟随" }}</span>
            </button>
            <button class="btn btn-outline btn-sm logs-action-btn" type="button" :disabled="!visibleLines.length" @click="copyVisible">
              <LiveIcon name="copy" />复制
            </button>
            <button class="btn btn-outline btn-sm logs-action-btn" type="button" :disabled="!selected" @click="reveal">
              <LiveIcon name="folder" />在文件夹中显示
            </button>
          </div>
        </div>

        <div v-else-if="loadingList" class="logs-filebar" aria-hidden="true">
          <span class="logs-placeholder" style="width: 38%"></span>
          <span class="logs-placeholder" style="width: 25%"></span>
        </div>

        <!-- Tier 2: Search & Diagnostics Filter -->
        <div class="logs-filterbar">
          <div class="logs-search-box">
            <LiveIcon name="search" class="logs-search-icon" />
            <input
              ref="searchInput"
              v-model="search"
              class="logs-search-input"
              autocomplete="off"
              type="search"
              aria-label="搜索日志内容"
              placeholder="搜索当前日志（不区分大小写）…"
              :disabled="!selected" />
            <div v-if="search.trim()" class="logs-search-nav">
              <span class="logs-match-count">
                {{ rendered.matchTotal ? `${activeMatch + 1}/${rendered.matchTotal}` : "0/0" }}
              </span>
              <button
                type="button"
                class="logs-match-btn"
                aria-label="上一处匹配"
                title="上一处匹配"
                :disabled="!rendered.matchTotal"
                @click="jumpMatch(-1)">
                <LiveIcon name="chevron-up" />
              </button>
              <button
                type="button"
                class="logs-match-btn"
                aria-label="下一处匹配"
                title="下一处匹配"
                :disabled="!rendered.matchTotal"
                @click="jumpMatch(1)">
                <LiveIcon name="chevron-down" />
              </button>
            </div>
          </div>

          <div v-if="selected" class="logs-chip-group" role="group" aria-label="级别筛选">
            <SelectionSlider :selection="levelFilter" :class="'is-' + levelFilter" />
            <button
              type="button"
              class="logs-filter-chip"
              :class="{ active: levelFilter === 'all' }"
              :aria-pressed="levelFilter === 'all'"
              @click="levelFilter = 'all'">
              全部
            </button>
            <button
              type="button"
              class="logs-filter-chip is-err"
              :class="{ active: levelFilter === 'error' }"
              :aria-pressed="levelFilter === 'error'"
              @click="levelFilter = levelFilter === 'error' ? 'all' : 'error'">
              <span class="logs-chip-dot is-err" aria-hidden="true"></span>
              <span>{{ errorCount }} 错误</span>
            </button>
            <button
              type="button"
              class="logs-filter-chip is-warn"
              :class="{ active: levelFilter === 'warning' }"
              :aria-pressed="levelFilter === 'warning'"
              @click="levelFilter = levelFilter === 'warning' ? 'all' : 'warning'">
              <span class="logs-chip-dot is-warn" aria-hidden="true"></span>
              <span>{{ warningCount }} 告警</span>
            </button>
          </div>

          <template v-if="isRuntime && roles.length">
            <span class="logs-filter-divider" aria-hidden="true"></span>
            <div class="logs-chip-group" role="group" aria-label="进程筛选">
              <SelectionSlider :selection="roleFilter" class="role-slider" />
              <button
                type="button"
                class="logs-role-chip"
                :class="{ active: roleFilter === 'all' }"
                :aria-pressed="roleFilter === 'all'"
                @click="roleFilter = 'all'">
                全进程
              </button>
              <button
                v-for="role in roles"
                :key="role"
                type="button"
                class="logs-role-chip"
                :class="{ active: roleFilter === role }"
                :aria-pressed="roleFilter === role"
                @click="roleFilter = roleFilter === role ? 'all' : role">
                {{ roleShortLabel(role) }}
              </button>
            </div>
          </template>

          <div v-if="selected" class="logs-view-options">
            <button
              type="button"
              class="logs-opt-btn"
              :class="{ active: wordWrap }"
              :aria-pressed="wordWrap"
              title="切换自动换行"
              @click="wordWrap = !wordWrap">
              <LiveIcon name="wrap" />换行
            </button>
            <button
              type="button"
              class="logs-opt-btn"
              :class="{ active: compact }"
              :aria-pressed="compact"
              title="切换紧凑行距"
              @click="compact = !compact">
              紧凑
            </button>
          </div>
        </div>

        <!-- Inline Non-destructive Read Error -->
        <div v-if="readError" class="logs-error-banner" role="alert">
          <div class="logs-error-copy">
            <strong>读取日志失败：{{ readError }}</strong>
            <span>左侧日志列表不受影响，可重新读取或切换其他文件。</span>
          </div>
          <button class="btn btn-outline btn-xs logs-action-btn" type="button" @click="retryRead">
            <LiveIcon name="refresh" />重试读取
          </button>
        </div>

        <!-- Structured Log Stream Viewport -->
        <div class="logs-stream-wrap">
          <div
            ref="viewer"
            class="logs-content"
            :class="{ 'is-compact': compact, 'is-nowrap': !wordWrap }"
            tabindex="0"
            aria-label="日志内容"
            :aria-busy="loadingList || reading"
            @scroll.passive="onViewerScroll">
            <div v-if="loadingList || reading" class="logs-preview" aria-hidden="true">
              <span v-for="n in 16" :key="n" class="logs-placeholder"></span>
            </div>
            <div v-else-if="!selected" class="logs-empty-stage">
              <p class="logs-empty">{{ files.length ? "选择左侧的日志文件" : listError ? "日志列表读取失败" : "暂无日志" }}</p>
            </div>
            <div v-else-if="!rendered.rows.length && !readError" class="logs-empty-stage">
              <p class="logs-empty">{{ lines.length ? "没有匹配的内容" : "日志为空" }}</p>
            </div>

            <template v-else-if="rendered.rows.length">
              <div class="logs-spacer" :style="{ height: leading + 'px' }" aria-hidden="true"></div>
              <div v-for="batch in batches" :key="batch.start" class="logs-batch" :data-start="batch.start">
                <div
                  v-for="item in batch.items"
                  :key="item.line.index"
                  class="logs-line"
                  :class="[
                    item.line.level && `is-${item.line.level}`,
                    {
                      'is-continuation': item.line.continuation,
                      'is-tb-final': item.line.tracebackFinal,
                      'is-selected': selectedLineIndex === item.line.index,
                    },
                  ]"
                  @click="toggleSelectLine(item.line.index)">
                  <span class="logs-ln" aria-hidden="true">{{ item.line.index + 1 }}</span>

                  <div v-if="item.line.structured" class="logs-cells">
                    <span class="logs-time" :title="`${item.line.date} ${item.line.time}`">{{ item.line.time }}</span>
                    <span class="logs-lvl" :class="`is-${item.line.level}`">{{ item.line.levelLabel }}</span>
                    <span class="logs-role" :class="roleClass(item.line.role)">{{ item.line.role }}</span>
                    <span class="logs-logger" :title="item.line.logger">{{ item.line.logger }}</span>
                    <span class="logs-msg">
                      <template v-for="(seg, idx) in item.segments" :key="idx">
                        <mark
                          v-if="seg.kind === 'match'"
                          class="logs-hl"
                          :class="{ 'is-current': seg.matchIndex === activeMatch }"
                          :data-match-index="seg.matchIndex">{{ seg.text }}</mark>
                        <template v-else>{{ seg.text }}</template>
                      </template>
                    </span>
                  </div>

                  <div v-else class="logs-cells">
                    <span :class="item.line.continuation ? 'logs-msg' : 'logs-raw'">
                      <template v-for="(seg, idx) in item.segments" :key="idx">
                        <mark
                          v-if="seg.kind === 'match'"
                          class="logs-hl"
                          :class="{ 'is-current': seg.matchIndex === activeMatch }"
                          :data-match-index="seg.matchIndex">{{ seg.text }}</mark>
                        <span v-else-if="seg.kind === 'redacted'" class="logs-redacted">{{ seg.text }}</span>
                        <span v-else-if="seg.kind === 'ff-tag'" class="logs-ff-tag">{{ seg.text }}</span>
                        <template v-else>{{ seg.text }}</template>
                      </template>
                    </span>
                  </div>

                  <button
                    type="button"
                    class="logs-row-copy"
                    aria-label="复制此行"
                    @click.stop="copyLine(item.line)">
                    复制行
                  </button>
                </div>
              </div>
              <div class="logs-spacer" :style="{ height: trailing + 'px' }" aria-hidden="true"></div>
            </template>
          </div>

          <!-- Floating Jump-to-Bottom Pill -->
          <button
            v-if="selected && visibleLines.length"
            type="button"
            class="logs-float-bottom"
            :class="{ 'is-hidden': !showScrollBottom }"
            @click="scrollToEnd">
            <LiveIcon name="arrow-down" />
            <span>回到底部</span>
          </button>
        </div>

        <!-- Bottom Thin Status Bar -->
        <div class="logs-statusbar">
          <div class="logs-statusbar-left" role="status">
            <span>
              {{ selected ? (filtered ? `显示 ${visibleLines.length} / ${lines.length} 行` : `共 ${lines.length} 行`) : "未选择日志文件" }}
            </span>
            <span v-if="selected" class="logs-statusbar-window">
              {{ truncated ? "尾部窗口 512 KB（已截断头部）" : "完整内容 · UTF-8" }}
            </span>
          </div>
          <div class="logs-statusbar-right">
            <span v-if="selected">点击行可选中复制</span>
            <span class="logs-kbd-hint"><kbd class="kbd kbd-xs">Ctrl</kbd>+<kbd class="kbd kbd-xs">F</kbd> 搜索</span>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.logs-panel {
  --logs-err-bg: color-mix(in oklab, var(--color-error) 8%, transparent);
  --logs-err-bg-strong: color-mix(in oklab, var(--color-error) 16%, transparent);
  --logs-err-border: color-mix(in oklab, var(--color-error) 45%, transparent);
  --logs-warn-fg: color-mix(in oklab, var(--color-warning) 78%, var(--color-base-content));
  --logs-warn-bg: color-mix(in oklab, var(--color-warning) 10%, transparent);
  --logs-warn-bg-strong: color-mix(in oklab, var(--color-warning) 18%, transparent);
  --logs-warn-border: color-mix(in oklab, var(--color-warning) 45%, transparent);
  --logs-info-fg: color-mix(in oklab, var(--color-primary) 88%, var(--color-base-content));
  --logs-info-bg: color-mix(in oklab, var(--color-primary) 11%, transparent);
  --logs-ok-fg: color-mix(in oklab, var(--color-success) 82%, var(--color-base-content));
  --logs-ok-bg: color-mix(in oklab, var(--color-success) 13%, transparent);
  --logs-stream-bg: color-mix(in srgb, var(--color-base-200) 16%, transparent);

  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

/* Compact Header */
.logs-heading {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 14px;
  padding: 11px 18px;
  border-bottom: 1px solid var(--app-border);
  background: linear-gradient(112deg, var(--accent-tint), transparent 72%);
}

.logs-heading-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  min-width: 0;
}

.logs-heading h1 {
  margin: 0;
  font-size: 16.5px;
  font-weight: 650;
  letter-spacing: -0.2px;
}

.logs-privacy-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  border: 1px solid var(--app-border);
  border-radius: 9999px;
  background: var(--surface-soft);
  color: var(--text-muted);
  font-size: 11.5px;
  line-height: 1.3;
  white-space: nowrap;
}

.logs-privacy-pill .live-icon {
  width: 13px;
  height: 13px;
  color: var(--logs-ok-fg);
}

.logs-heading-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.logs-action-btn {
  border-color: var(--app-border);
  background: var(--color-base-100);
  color: var(--text-secondary);
  font-weight: 500;
}

.logs-action-btn:hover:not(:disabled) {
  border-color: color-mix(in oklab, var(--color-base-content) 24%, var(--app-border));
  background: var(--surface-soft);
  color: var(--text);
}

.logs-heading-actions .live-icon,
.logs-filebar-actions .live-icon,
.logs-error-banner .live-icon,
.logs-empty-nav .live-icon {
  width: 14px;
  height: 14px;
}

/* Mobile File Switcher */
.logs-mobile-bar {
  display: none;
  flex: none;
  padding: 8px 12px;
  border-bottom: 1px solid var(--app-border);
  background: var(--surface-soft);
}

.logs-mobile-trigger {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 7px 10px;
  border: 1px solid var(--app-border);
  border-radius: 8px;
  background: var(--color-base-100);
  color: var(--text);
  font-size: 12.5px;
  font-weight: 600;
  text-align: left;
}

.logs-mobile-trigger .live-icon {
  width: 14px;
  height: 14px;
  color: var(--text-muted);
  flex: none;
}

.logs-mobile-trigger-label {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}

.logs-mobile-trigger-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.logs-mobile-trigger-size {
  flex: none;
  color: var(--text-muted);
  font-size: 11px;
  font-weight: 450;
  font-variant-numeric: tabular-nums;
}

/* Split Body */
.logs-body {
  display: grid;
  flex: 1;
  grid-template-columns: clamp(248px, 23vw, 316px) minmax(0, 1fr);
  min-height: 0;
  position: relative;
}

/* Left Log Explorer */
.logs-files {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--app-border);
  background: color-mix(in srgb, var(--color-base-200) 36%, transparent);
}

.logs-explorer-top {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: 8px;
  padding: 10px 10px 8px;
  border-bottom: 1px solid var(--app-border);
  background: transparent;
}

.logs-cat-segment,
.logs-explorer-scroll,
.logs-chip-group {
  position: relative;
  isolation: isolate;
}

.logs-cat-segment {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 2px;
  padding: 3px;
  border: 1px solid var(--app-border);
  border-radius: 8px;
  background: var(--surface-soft);
}

.logs-cat-tab {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 3px;
  height: 26px;
  padding: 0 4px;
  border-radius: 6px;
  color: var(--text-muted);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
  transition: background 120ms ease, color 120ms ease;
}

.logs-cat-tab:hover {
  color: var(--text);
}

.logs-cat-tab.active {
  color: var(--accent-ink);
  font-weight: 600;
}

.logs-cat-segment .selection-slider {
  border-radius: 6px;
  box-shadow: 0 1px 2px color-mix(in oklab, var(--color-base-content) 10%, transparent);
}

.logs-cat-count {
  font-size: 10.5px;
  opacity: 0.7;
  font-variant-numeric: tabular-nums;
}

.logs-cat-tab.active .logs-cat-count {
  color: var(--accent-ink);
  opacity: 1;
}

.logs-explorer-search-wrap {
  position: relative;
  display: flex;
  align-items: center;
}

.logs-explorer-search-icon {
  position: absolute;
  left: 9px;
  width: 13px;
  height: 13px;
  color: var(--text-muted);
  pointer-events: none;
}

.logs-explorer-search {
  width: 100%;
  height: 28px;
  padding: 0 10px 0 28px;
  border: 1px solid var(--app-border);
  border-radius: 7px;
  background: var(--surface-soft);
  color: var(--text);
  font-size: 12px;
}

.logs-explorer-search:focus {
  background: var(--color-base-100);
}

.logs-explorer-scroll {
  flex: 1;
  min-height: 0;
  padding: 8px 8px 14px;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.logs-section {
  margin-bottom: 12px;
}

.logs-section:last-child {
  margin-bottom: 0;
}

.logs-section-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin: 0 0 4px;
  padding: 4px 8px;
  color: var(--text-muted);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.3px;
}

.logs-section-count {
  font-size: 10.5px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  opacity: 0.8;
}

.logs-flat-list {
  display: grid;
  gap: 2px;
}

.logs-group {
  margin-bottom: 4px;
}

.logs-group-title {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  padding: 5px 6px;
  border-radius: 6px;
  background: transparent;
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 600;
  text-align: left;
}

.logs-group-title:hover {
  background: color-mix(in oklab, var(--color-base-content) 5%, transparent);
}

.logs-group-chevron {
  width: 13px;
  height: 13px;
  flex: none;
  color: var(--text-muted);
  transition: transform 150ms ease;
}

.logs-group.is-collapsed .logs-group-chevron {
  transform: rotate(-90deg);
}

.logs-group-title strong {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.logs-group-title span {
  flex: none;
  color: var(--text-muted);
  font: 10.5px/1.3 "Cascadia Mono", Consolas, monospace;
}

.logs-group-items {
  display: grid;
  gap: 2px;
  margin: 2px 0 0 11px;
  padding-left: 8px;
  border-left: 1px solid var(--app-border);
}

.logs-file {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  padding: 7px 9px;
  border: 1px solid transparent;
  border-radius: 7px;
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
  transition: background 110ms ease, border-color 110ms ease;
}

.logs-file:not(.selected):hover {
  background: color-mix(in oklab, var(--color-base-content) 5%, transparent);
}

.logs-explorer-scroll .selection-slider,
.logs-chip-group .selection-slider {
  border-radius: 7px;
  background: var(--accent-soft);
}

.logs-file:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.logs-file-row {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.logs-file-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-size: 12.5px;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.logs-file.selected .logs-file-name {
  color: var(--accent-ink);
  font-weight: 600;
}

.logs-status-badge {
  flex: none;
}

.logs-file-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  color: var(--text-muted);
  font-size: 11px;
  font-weight: 400;
  font-variant-numeric: tabular-nums;
}

.logs-pulse-dot {
  width: 7px;
  height: 7px;
  border-radius: 9999px;
  flex: none;
}

.logs-pulse-dot.is-ok {
  background: var(--color-success);
  box-shadow: 0 0 0 3px var(--logs-ok-bg);
}

.logs-pulse-dot.is-live {
  background: var(--color-info);
  box-shadow: 0 0 0 3px color-mix(in oklab, var(--color-info) 22%, transparent);
}

.logs-empty-nav {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 28px 12px;
  text-align: center;
}

.logs-empty-icon {
  display: grid;
  place-items: center;
  width: 38px;
  height: 38px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--color-base-100);
  color: var(--text-muted);
  margin-bottom: 2px;
}

.logs-empty-icon .live-icon {
  width: 18px;
  height: 18px;
}

.logs-empty-title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}

.logs-empty-hint {
  margin: 0 0 4px;
  font-size: 11.5px;
  color: var(--text-muted);
  line-height: 1.5;
}

/* Right Log Viewer */
.logs-viewer {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: transparent;
}

/* Tier 1: File Identity & Primary Actions */
.logs-filebar {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 9px 16px;
  border-bottom: 1px solid var(--app-border);
  background: transparent;
}

.logs-filebar-identity {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 8px;
  min-width: 0;
  flex: 1 1 240px;
}

.logs-filebar-title {
  margin: 0;
  overflow: hidden;
  font-size: 13.5px;
  font-weight: 650;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.logs-filebar-meta {
  color: var(--text-muted);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.logs-truncated-pill {
  white-space: nowrap;
}

.logs-filebar-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  flex: none;
}

.logs-follow-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 10px;
  border: 1px solid var(--app-border);
  border-radius: 9999px;
  background: var(--surface-soft);
  color: var(--text-muted);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
  transition: border-color 140ms ease, background 140ms ease, color 140ms ease;
}

.logs-follow-pill:hover {
  color: var(--text);
}

.logs-follow-pill.active {
  border-color: color-mix(in oklab, var(--color-success) 42%, transparent);
  background: var(--logs-ok-bg);
  color: var(--logs-ok-fg);
}

.logs-follow-dot {
  width: 6px;
  height: 6px;
  border-radius: 9999px;
  background: var(--text-muted);
}

.logs-follow-pill.active .logs-follow-dot {
  background: var(--color-success);
}

/* Tier 2: Search & Diagnostics Filter */
.logs-filterbar {
  display: flex;
  flex: none;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 10px;
  padding: 8px 16px;
  border-bottom: 1px solid var(--app-border);
  background: var(--surface-soft);
}

.logs-search-box {
  position: relative;
  display: flex;
  align-items: center;
  flex: 1 1 200px;
  max-width: 320px;
  min-width: 160px;
}

.logs-search-icon {
  position: absolute;
  left: 9px;
  width: 13.5px;
  height: 13.5px;
  color: var(--text-muted);
  pointer-events: none;
}

.logs-search-input {
  width: 100%;
  height: 29px;
  padding: 0 76px 0 30px;
  border: 1px solid var(--app-border);
  border-radius: 7px;
  background: var(--color-base-100);
  color: var(--text);
  font-size: 12.5px;
}

.logs-search-nav {
  position: absolute;
  right: 4px;
  display: inline-flex;
  align-items: center;
  gap: 2px;
}

.logs-match-count {
  padding: 0 4px;
  color: var(--text-muted);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.logs-match-btn {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  border-radius: 4px;
  color: var(--text-muted);
}

.logs-match-btn:hover:not(:disabled) {
  background: color-mix(in oklab, var(--color-base-content) 8%, transparent);
  color: var(--text);
}

.logs-match-btn .live-icon {
  width: 12px;
  height: 12px;
}

.logs-chip-group {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}

.logs-filter-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 27px;
  padding: 0 9px;
  border: 1px solid var(--app-border);
  border-radius: 7px;
  background: transparent;
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.logs-filter-chip:hover {
  color: var(--text);
}

.logs-filter-chip.active {
  border-color: transparent;
  color: var(--accent-ink);
  font-weight: 600;
}

.logs-chip-group .selection-slider.is-error {
  box-shadow: inset 0 0 0 1px var(--logs-err-border);
  background: var(--logs-err-bg-strong);
}

.logs-chip-group .selection-slider.is-warning {
  box-shadow: inset 0 0 0 1px var(--logs-warn-border);
  background: var(--logs-warn-bg-strong);
}

.logs-filter-chip.is-err.active { color: var(--color-error); }
.logs-filter-chip.is-warn.active { color: var(--logs-warn-fg); }

.logs-chip-dot {
  width: 6px;
  height: 6px;
  border-radius: 9999px;
}

.logs-chip-dot.is-err {
  background: var(--color-error);
}

.logs-chip-dot.is-warn {
  background: var(--color-warning);
}

.logs-filter-divider {
  width: 1px;
  height: 18px;
  background: var(--app-border);
  flex: none;
}

.logs-role-chip {
  height: 25px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--text-muted);
  font: 500 11.5px/1 "Cascadia Mono", Consolas, monospace;
}

.logs-role-chip:not(.active):hover {
  background: color-mix(in oklab, var(--color-base-content) 6%, transparent);
  color: var(--text);
}

.logs-chip-group .role-slider {
  border-radius: 6px;
  box-shadow: inset 0 0 0 1px var(--app-border);
  background: var(--color-base-100);
}

.logs-role-chip.active {
  color: var(--text);
  font-weight: 600;
}

.logs-view-options {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-left: auto;
}

.logs-opt-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: 6px;
  color: var(--text-muted);
  font-size: 11.5px;
  white-space: nowrap;
}

.logs-opt-btn .live-icon {
  width: 13px;
  height: 13px;
}

.logs-opt-btn:hover {
  background: color-mix(in oklab, var(--color-base-content) 6%, transparent);
  color: var(--text);
}

.logs-opt-btn.active {
  border-color: var(--app-border);
  background: var(--color-base-100);
  color: var(--accent-ink);
  font-weight: 600;
}

/* Inline Error Banner */
.logs-error-banner {
  display: flex;
  flex: none;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin: 10px 14px 0;
  padding: 10px 12px;
  border: 1px solid var(--logs-err-border);
  border-radius: 8px;
  background: var(--logs-err-bg);
}

.logs-error-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.logs-error-copy strong {
  color: var(--color-error);
  font-size: 12.5px;
  overflow-wrap: anywhere;
}

.logs-error-copy span {
  color: var(--text-secondary);
  font-size: 11.5px;
}

/* Stream Area */
.logs-stream-wrap {
  position: relative;
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  background: var(--logs-stream-bg);
}

.logs-content {
  flex: 1;
  min-height: 0;
  padding: 6px 0 40px;
  overflow: auto;
  overscroll-behavior: contain;
  font: 12px/1.62 Consolas, "Cascadia Mono", ui-monospace, monospace;
  font-variant-numeric: tabular-nums;
}

.logs-spacer { overflow-anchor: none; }

.logs-preview {
  display: grid;
  gap: 12px;
  padding: 12px 18px;
}

.logs-placeholder {
  display: block;
  height: 12px;
  width: 82%;
  border-radius: 4px;
  background: color-mix(in oklab, var(--color-base-content) 7%, transparent);
}

.logs-filebar .logs-placeholder { height: 32px; }
.logs-preview .logs-placeholder:nth-child(3n) { width: 64%; }
.logs-preview .logs-placeholder:nth-child(4n) { width: 45%; }

.logs-content.is-compact {
  line-height: 1.4;
}

.logs-content.is-nowrap .logs-msg,
.logs-content.is-nowrap .logs-raw {
  white-space: pre;
  overflow-wrap: normal;
}

.logs-line {
  position: relative;
  display: grid;
  grid-template-columns: 46px minmax(0, 1fr);
  align-items: baseline;
  padding: 1.5px 14px 1.5px 0;
  border-left: 3px solid transparent;
  transition: background 80ms ease;
}

.logs-line:hover {
  background: color-mix(in oklab, var(--color-base-content) 4%, transparent);
}

.logs-line.is-selected {
  background: var(--accent-soft);
}

.logs-line.is-error {
  border-left-color: var(--color-error);
  background: var(--logs-err-bg);
}

.logs-line.is-error:hover {
  background: var(--logs-err-bg-strong);
}

.logs-line.is-warning {
  border-left-color: var(--color-warning);
  background: var(--logs-warn-bg);
}

.logs-line.is-warning:hover {
  background: var(--logs-warn-bg-strong);
}

.logs-ln {
  padding-right: 11px;
  color: var(--text-muted);
  font-size: 11px;
  text-align: right;
  opacity: 0.65;
  user-select: none;
}

.logs-cells {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}

.logs-time {
  flex: none;
  color: var(--text-muted);
  font-size: 11.5px;
}

.logs-lvl {
  flex: none;
  display: inline-block;
  min-width: 38px;
  padding: 0 5px;
  border-radius: 4px;
  font-size: 10.5px;
  font-weight: 700;
  line-height: 1.55;
  text-align: center;
  letter-spacing: 0.25px;
}

.logs-lvl.is-info {
  background: var(--logs-info-bg);
  color: var(--logs-info-fg);
}

.logs-lvl.is-warning {
  background: var(--logs-warn-bg-strong);
  color: var(--logs-warn-fg);
}

.logs-lvl.is-error {
  background: var(--logs-err-bg-strong);
  color: var(--color-error);
}

.logs-role {
  flex: none;
  padding: 0 6px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 600;
  line-height: 1.55;
}

.logs-role.is-role-api {
  background: color-mix(in oklab, var(--color-primary) 13%, transparent);
  color: var(--logs-info-fg);
}

.logs-role.is-role-worker {
  background: color-mix(in oklab, var(--color-secondary) 14%, transparent);
  color: color-mix(in oklab, var(--color-secondary) 80%, var(--color-base-content));
}

.logs-role.is-role-live {
  background: color-mix(in oklab, var(--color-accent) 14%, transparent);
  color: color-mix(in oklab, var(--color-accent) 80%, var(--color-base-content));
}

.logs-role.is-role-other {
  background: color-mix(in oklab, var(--color-base-content) 8%, transparent);
  color: var(--text-secondary);
}

.logs-logger {
  flex: none;
  max-width: 185px;
  overflow: hidden;
  color: var(--text-muted);
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.logs-msg,
.logs-raw {
  flex: 1;
  min-width: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.logs-raw {
  color: var(--text-secondary);
}

.logs-line.is-error .logs-msg,
.logs-line.is-error .logs-raw {
  color: var(--color-error);
}

.logs-line.is-warning .logs-msg,
.logs-line.is-warning .logs-raw {
  color: var(--logs-warn-fg);
}

.logs-line.is-continuation .logs-cells {
  margin-left: 6px;
  padding-left: 14px;
  border-left: 2px solid var(--app-border);
}

.logs-line.is-continuation.is-error .logs-cells {
  border-left-color: var(--logs-err-border);
}

.logs-line.is-continuation.is-error .logs-msg {
  color: var(--text-secondary);
}

.logs-line.is-continuation.is-tb-final .logs-msg {
  color: var(--color-error);
  font-weight: 600;
}

.logs-ff-tag {
  color: var(--logs-info-fg);
  font-weight: 600;
}

.logs-redacted {
  display: inline-block;
  margin: 0 1px;
  padding: 0 5px;
  border-radius: 4px;
  background: var(--logs-info-bg);
  color: var(--logs-info-fg);
  font-size: 11px;
  font-weight: 600;
}

.logs-hl {
  padding: 0 2px;
  border-radius: 3px;
  background: color-mix(in oklab, var(--color-warning) 35%, transparent);
  color: inherit;
}

.logs-hl.is-current {
  background: var(--color-warning);
  color: var(--color-warning-content);
}

.logs-line:hover .logs-row-copy,
.logs-line.is-selected .logs-row-copy {
  visibility: visible;
}

.logs-row-copy {
  visibility: hidden;
  position: absolute;
  top: 50%;
  right: 12px;
  transform: translateY(-50%);
  height: 22px;
  padding: 0 7px;
  border: 1px solid var(--app-border);
  border-radius: 5px;
  background: var(--color-base-100);
  color: var(--text-secondary);
  font: 500 11px/1 Inter, "Segoe UI", "Microsoft YaHei", sans-serif;
  transition: border-color 100ms ease, color 100ms ease;
}

.logs-row-copy:hover {
  border-color: var(--accent-ink);
  color: var(--accent-ink);
}

/* Floating Jump-to-Bottom Pill */
.logs-float-bottom {
  position: absolute;
  right: 18px;
  bottom: 14px;
  z-index: 5;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 12px;
  border: 1px solid var(--app-border);
  border-radius: 9999px;
  background: var(--color-base-100);
  color: var(--text);
  font-size: 12px;
  font-weight: 600;
  box-shadow: 0 6px 20px color-mix(in oklab, var(--color-base-content) 14%, transparent);
  transition: opacity 140ms ease, transform 140ms ease, border-color 140ms ease, color 140ms ease;
}

.logs-float-bottom .live-icon {
  width: 13px;
  height: 13px;
}

.logs-float-bottom:hover {
  border-color: var(--accent-ink);
  color: var(--accent-ink);
}

.logs-float-bottom.is-hidden {
  opacity: 0;
  pointer-events: none;
  transform: translateY(6px);
}

/* Bottom Status Bar */
.logs-statusbar {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 28px;
  padding: 0 16px;
  border-top: 1px solid var(--app-border);
  background: var(--surface-soft);
  color: var(--text-muted);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.logs-statusbar-left,
.logs-statusbar-right {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.logs-statusbar-window {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.logs-kbd-hint {
  display: inline-flex;
  align-items: center;
  gap: 3px;
}

.logs-note {
  flex: none;
  margin: 0;
  padding: 8px 12px;
  color: var(--text-muted);
  font-size: 12px;
}

.logs-note.is-error {
  color: var(--color-error);
  overflow-wrap: anywhere;
}

.logs-empty-stage {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 44px 16px;
  color: var(--text-muted);
  font-family: Inter, "Segoe UI", "Microsoft YaHei", sans-serif;
}

.logs-empty {
  margin: 0;
  font-size: 13px;
}

@media (max-width: 850px) {
  .logs-privacy-pill {
    display: none;
  }

  .logs-mobile-bar {
    display: block;
  }

  .logs-body {
    grid-template-columns: minmax(0, 1fr);
  }

  .logs-files {
    background: var(--surface-soft);
    visibility: hidden;
    pointer-events: none;
    opacity: 0;
    transform: translateY(-8px);
    position: absolute;
    inset: 0 0 auto 0;
    z-index: 25;
    max-height: min(65vh, 420px);
    border-right: 0;
    border-bottom: 1px solid var(--app-border);
    box-shadow: 0 14px 32px color-mix(in oklab, var(--color-base-content) 18%, transparent);
  }

  .logs-body.is-mobile-open .logs-files {
    visibility: visible;
    pointer-events: auto;
    opacity: 1;
    transform: none;
  }
  @media (prefers-reduced-motion: no-preference) {
    .logs-files {
      transition: opacity var(--overlay-leave), transform var(--overlay-leave), visibility 0s var(--overlay-leave);
    }
    .logs-body.is-mobile-open .logs-files {
      transition: opacity var(--overlay-enter), transform var(--overlay-enter) var(--overlay-ease);
    }
  }

  .logs-logger,
  .logs-statusbar-right {
    display: none;
  }

  .logs-view-options {
    margin-left: 0;
  }
}
</style>
