<script setup lang="ts">
import LiveIcon from "./live/LiveIcon.vue";
import { computed, onMounted, onUnmounted, ref } from "vue";
import { api, ApiError } from "../api";
import { useProjectStore } from "../stores/project";
import { useSessionStore } from "../stores/session";

type StorageCategoryId =
  | "live_recordings"
  | "live_unimported_clips"
  | "projects_unedited"
  | "projects_edited"
  | "temp_cache"
  | "cover_images"
  | "live_history_records"
  | "system_database";

type CleanableCategoryId = Exclude<StorageCategoryId, "system_database"> | "external_originals";

type StorageCategory = {
  id: StorageCategoryId;
  label: string;
  description: string;
  risk: "safe" | "low" | "medium" | "high" | "none";
  default_selected: boolean;
  cleanable: boolean;
  color: string;
  total_bytes: number;
  total_files: number;
  eligible_bytes: number;
  eligible_files: number;
  eligible_records: number;
  eligible_items: number;
};

type ExternalOriginal = {
  path: string;
  size_bytes: number;
  project_name: string;
  project_category: "projects_unedited" | "projects_edited";
  asset_id: string;
};

type StorageOverview = {
  work_dir: string;
  retention_days: number;
  disk_total_bytes: number;
  disk_free_bytes: number;
  managed_total_bytes: number;
  categories: StorageCategory[];
  external_originals: ExternalOriginal[];
  external_originals_bytes: number;
  snapshot_id: string;
};

type StorageCleanupResult = {
  deleted_files: number;
  deleted_directories: number;
  retained_files: number;
  deleted_records: number;
  bytes_reclaimed: number;
  cutoff_timestamp: number | null;
};

const ALL_MANAGED_CLEANABLE: CleanableCategoryId[] = [
  "temp_cache",
  "live_recordings",
  "live_unimported_clips",
  "cover_images",
  "projects_unedited",
  "projects_edited",
  "live_history_records",
];

const DAY_PRESETS = [
  { label: "全部", value: 0 },
  { label: "超过 3 天", value: 3 },
  { label: "超过 7 天", value: 7 },
  { label: "超过 14 天", value: 14 },
  { label: "超过 30 天", value: 30 },
] as const;

const emit = defineEmits<{
  workDirChange: [path: string];
}>();

const projectStore = useProjectStore();
const sessionStore = useSessionStore();

const overview = ref<StorageOverview | null>(null);
const loading = ref(false);
const errorMessage = ref("");
const modalOpen = ref(false);
const busy = ref(false);
const retentionDays = ref(7);
const chartMode = ref<"total" | "eligible">("total");
const hoveredCategory = ref<string | null>(null);
const selectedCategories = ref<Set<CleanableCategoryId>>(new Set(["temp_cache"]));
const resultSummary = ref<{ title: string; message: string; partial: boolean } | null>(null);

let reqSeq = 0;

const validRetentionDays = computed(() => Number.isSafeInteger(retentionDays.value) && retentionDays.value >= 0);

function formatBytes(bytes: number) {
  if (!bytes || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
}

function riskBadge(risk: StorageCategory["risk"]) {
  switch (risk) {
    case "safe":
      return { label: "安全", cls: "badge-success" };
    case "low":
      return { label: "低风险", cls: "badge-info" };
    case "medium":
      return { label: "中风险", cls: "badge-warning" };
    case "high":
      return { label: "高风险", cls: "badge-error" };
    default:
      return { label: "不可清理", cls: "badge-neutral" };
  }
}

function categoryItemLabel(cat: StorageCategory) {
  if (cat.id === "projects_unedited" || cat.id === "projects_edited") {
    return `${cat.eligible_items} 个项目`;
  }
  if (cat.id === "live_history_records") {
    return `${cat.eligible_items} 个场次 · ${cat.eligible_records} 条记录`;
  }
  return `${cat.eligible_files} 个文件`;
}

async function fetchOverview(days = retentionDays.value, notice = "") {
  const seq = ++reqSeq;
  errorMessage.value = notice;
  if (!Number.isSafeInteger(days) || days < 0) return;
  loading.value = true;
  try {
    const data = await api<StorageOverview>(`/settings/storage-overview?retention_days=${days}`);
    if (seq !== reqSeq) return;
    overview.value = data;
    if (data.work_dir) emit("workDirChange", data.work_dir);
  } catch (cause) {
    if (seq !== reqSeq) return;
    errorMessage.value = cause instanceof Error ? cause.message : "统计存储空间失败，请重试";
  } finally {
    if (seq === reqSeq) loading.value = false;
  }
}

function openCleanupModal() {
  resultSummary.value = null;
  errorMessage.value = "";
  retentionDays.value = 7;
  selectedCategories.value = new Set(["temp_cache"]);
  chartMode.value = "total";
  modalOpen.value = true;
  void fetchOverview(7);
}

function closeCleanupModal() {
  if (busy.value) return;
  modalOpen.value = false;
  resultSummary.value = null;
  hoveredCategory.value = null;
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === "Escape" && modalOpen.value) closeCleanupModal();
}

function setRetentionDays(days: number) {
  if (busy.value) return;
  retentionDays.value = days;
  if (Number.isSafeInteger(days) && days >= 0) {
    void fetchOverview(days);
  }
}

function onCustomDaysInput(raw: string) {
  const value = raw.trim() === "" ? Number.NaN : Number(raw);
  retentionDays.value = value;
  if (Number.isSafeInteger(value) && value >= 0) {
    void fetchOverview(value);
  }
}

function toggleCategory(id: CleanableCategoryId, checked: boolean) {
  const next = new Set(selectedCategories.value);
  if (checked) {
    next.add(id);
    // Selecting external originals requires selecting the corresponding project categories.
    if (id === "external_originals" && overview.value) {
      for (const ext of overview.value.external_originals) {
        next.add(ext.project_category);
      }
    }
  } else {
    next.delete(id);
    // If neither project category remains selected, uncheck external originals too.
    if (
      (id === "projects_unedited" || id === "projects_edited")
      && !next.has("projects_unedited")
      && !next.has("projects_edited")
    ) {
      next.delete("external_originals");
    }
  }
  selectedCategories.value = next;
}

function applyPreset(preset: "safe" | "live" | "all") {
  if (busy.value) return;
  if (preset === "safe") {
    selectedCategories.value = new Set(["temp_cache"]);
  } else if (preset === "live") {
    selectedCategories.value = new Set(["temp_cache", "live_recordings", "live_unimported_clips"]);
  } else {
    selectedCategories.value = new Set(ALL_MANAGED_CLEANABLE);
  }
}

const isAllManagedSelected = computed(() =>
  ALL_MANAGED_CLEANABLE.every(id => selectedCategories.value.has(id)),
);

const barSegments = computed(() => {
  const data = overview.value;
  if (!data || data.managed_total_bytes <= 0) return [];
  return data.categories
    .filter(cat => cat.total_bytes > 0)
    .map(cat => ({
      ...cat,
      percent: (cat.total_bytes / data.managed_total_bytes) * 100,
    }));
});

const defaultEligibleBytes = computed(() => {
  const data = overview.value;
  if (!data) return 0;
  return data.categories.reduce((sum, cat) => sum + (cat.cleanable ? cat.eligible_bytes : 0), 0);
});

const activeExternalOriginals = computed(() => {
  const data = overview.value;
  if (!data || !selectedCategories.value.has("external_originals")) return [];
  return data.external_originals.filter(ext => selectedCategories.value.has(ext.project_category));
});

const selectedSummary = computed(() => {
  const data = overview.value;
  if (!data) return { bytes: 0, files: 0, records: 0 };
  let bytes = 0;
  let files = 0;
  let records = 0;
  for (const cat of data.categories) {
    if (!cat.cleanable || !selectedCategories.value.has(cat.id as CleanableCategoryId)) continue;
    bytes += cat.eligible_bytes;
    files += cat.eligible_files;
    records += cat.eligible_records;
  }
  for (const ext of activeExternalOriginals.value) {
    bytes += ext.size_bytes;
    files += 1;
  }
  return { bytes, files, records };
});

const hasHighRiskSelection = computed(() =>
  selectedCategories.value.has("projects_unedited")
  || selectedCategories.value.has("projects_edited")
  || selectedCategories.value.has("live_history_records")
  || selectedCategories.value.has("external_originals"),
);

const canConfirmCleanup = computed(() =>
  Boolean(
    overview.value
    && validRetentionDays.value
    && !loading.value
    && !busy.value
    && selectedCategories.value.size > 0
    && (selectedSummary.value.files > 0 || selectedSummary.value.records > 0),
  ),
);

// SVG Donut Chart geometry
const DONUT_RADIUS = 74;
const DONUT_CIRCUMFERENCE = 2 * Math.PI * DONUT_RADIUS;

const donutSlices = computed(() => {
  const data = overview.value;
  if (!data) return [];
  const items = data.categories
    .map(cat => {
      const value = chartMode.value === "total"
        ? cat.total_bytes
        : (cat.cleanable ? cat.eligible_bytes : 0);
      return {
        id: cat.id,
        label: cat.label,
        color: cat.color,
        value,
        selected: cat.cleanable && selectedCategories.value.has(cat.id as CleanableCategoryId),
      };
    })
    .filter(item => item.value > 0);
  const sum = items.reduce((acc, item) => acc + item.value, 0);
  if (sum <= 0) return [];

  let offset = 0;
  return items.map(item => {
    const ratio = item.value / sum;
    const rawLen = ratio * DONUT_CIRCUMFERENCE;
    const gap = items.length > 1 ? Math.min(2.5, rawLen * 0.25) : 0;
    const length = Math.max(2, rawLen - gap);
    const slice = {
      ...item,
      percent: ratio * 100,
      dasharray: `${length} ${DONUT_CIRCUMFERENCE - length}`,
      dashoffset: -offset,
    };
    offset += rawLen;
    return slice;
  });
});

const hoveredSlice = computed(() => {
  if (!hoveredCategory.value) return null;
  const fromDonut = donutSlices.value.find(item => item.id === hoveredCategory.value);
  if (fromDonut) return fromDonut;
  const cat = overview.value?.categories.find(item => item.id === hoveredCategory.value);
  if (!cat) return null;
  const total = overview.value?.managed_total_bytes || 0;
  const value = chartMode.value === "total" ? cat.total_bytes : cat.eligible_bytes;
  return {
    id: cat.id,
    label: cat.label,
    color: cat.color,
    value,
    percent: total > 0 ? (value / total) * 100 : 0,
  };
});

async function runCleanup() {
  const data = overview.value;
  if (!data || !canConfirmCleanup.value) return;
  busy.value = true;
  errorMessage.value = "";
  const categories = Array.from(selectedCategories.value);
  try {
    const res = await api<StorageCleanupResult>("/settings/storage-cleanup", "POST", {
      retention_days: retentionDays.value,
      categories,
      snapshot_id: data.snapshot_id,
    });
    if (res.deleted_records > 0) {
      void projectStore.refreshAfterCleanup().catch(sessionStore.report);
    }
    const partial = res.retained_files > 0;
    const recText = res.deleted_records > 0 ? `、${res.deleted_records} 条业务记录` : "";
    const dirText = res.deleted_directories > 0 ? `、${res.deleted_directories} 个空目录` : "";
    const retainedText = partial ? ` 另有 ${res.retained_files} 个文件因占用或状态变化已保留。` : "";
    resultSummary.value = {
      title: partial ? "部分清理完成" : "清理完成",
      message: `已清理 ${res.deleted_files} 个文件${dirText}${recText}，释放 ${formatBytes(res.bytes_reclaimed)}。${retainedText}`,
      partial,
    };
    await fetchOverview(retentionDays.value);
  } catch (cause) {
    if (cause instanceof ApiError && cause.status === 409) {
      await fetchOverview(retentionDays.value, "可清理的文件或记录已变化，已重新扫描，请再次确认。");
    } else if (cause instanceof ApiError && cause.status === 423) {
      errorMessage.value = cause.message;
    } else {
      errorMessage.value = cause instanceof Error ? cause.message : "清理失败，请重试";
    }
  } finally {
    busy.value = false;
  }
}

onMounted(() => {
  window.addEventListener("keydown", onKeydown);
  void fetchOverview(7);
});

onUnmounted(() => {
  reqSeq++;
  window.removeEventListener("keydown", onKeydown);
});
</script>

<template>
  <li class="list-row">
    <div class="local-setting-copy">
      <h3>存储空间与清理</h3>
      <p>查看工作目录占用分布，按时间范围和文件类型自主清理，或一键清理过期业务数据。</p>
    </div>
    <div class="local-setting-actions">
      <button
        class="btn btn-sm btn-ghost"
        type="button"
        :disabled="loading"
        title="重新统计存储占用"
        @click="fetchOverview(7)">
        {{ loading ? "扫描中…" : "刷新" }}
      </button>
      <button class="btn btn-sm btn-outline settings-btn-outline" type="button" @click="openCleanupModal">
        存储分析与清理
      </button>
    </div>

    <!-- 内嵌存储占用占比条 -->
    <div class="local-setting-extra pt-1">
      <div v-if="loading && !overview" class="space-y-2">
        <div class="skeleton h-3 w-48"></div>
        <div class="skeleton h-2.5 w-full rounded-full"></div>
      </div>
      <div v-else-if="overview" class="rounded-[10px] border border-[var(--app-border)] bg-[var(--surface-soft)] px-3.5 py-3">
        <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
          <div class="flex flex-wrap items-baseline gap-1.5">
            <span class="font-semibold text-base-content tabular-nums">
              工作目录已用 {{ formatBytes(overview.managed_total_bytes) }}
            </span>
            <span v-if="defaultEligibleBytes > 0" class="text-[var(--text-muted)] tabular-nums">
              · {{ overview.retention_days === 0 ? "全部" : `${overview.retention_days} 天前` }}可清理 {{ formatBytes(defaultEligibleBytes) }}
            </span>
          </div>
          <span
            v-if="overview.disk_total_bytes > 0"
            class="badge badge-ghost badge-sm font-mono tabular-nums">
            磁盘剩余 {{ formatBytes(overview.disk_free_bytes) }}
          </span>
        </div>

        <div
          class="mt-2.5 flex h-2.5 w-full gap-[1.5px] overflow-hidden rounded-full bg-base-300/80"
          role="img"
          :aria-label="`工作目录总占用 ${formatBytes(overview.managed_total_bytes)}`">
          <div
            v-for="seg in barSegments"
            :key="seg.id"
            class="h-full transition-all"
            :style="{
              width: `${Math.max(seg.percent, 0.8)}%`,
              backgroundColor: seg.color,
            }"
            :title="`${seg.label}：${formatBytes(seg.total_bytes)}（${seg.percent.toFixed(1)}%）`" />
        </div>

        <div v-if="barSegments.length" class="mt-2.5 grid grid-cols-1 gap-x-4 gap-y-1.5 text-[11.5px] text-[var(--text-secondary)] sm:grid-cols-2 md:grid-cols-3">
          <div v-for="seg in barSegments" :key="seg.id" class="flex min-w-0 items-center gap-1.5 tabular-nums">
            <span class="size-2 shrink-0 rounded-full" :style="{ backgroundColor: seg.color }" />
            <span class="min-w-0 truncate">{{ seg.label }}</span>
            <strong class="ml-auto shrink-0 font-medium text-base-content">{{ formatBytes(seg.total_bytes) }}</strong>
          </div>
        </div>
        <p v-else class="mt-2 text-xs text-base-content/55">当前工作目录暂无占用文件</p>
      </div>
      <p v-else-if="errorMessage" class="text-xs text-error">{{ errorMessage }}</p>
    </div>
  </li>

  <!-- 宽版存储分析与清理弹窗 -->
  <Transition name="app-modal">
    <div v-if="modalOpen" class="modal modal-open" role="presentation">
      <section
        class="modal-box flex max-h-[88dvh] w-full max-w-3xl flex-col gap-4 p-5"
        role="dialog"
        aria-modal="true"
        aria-labelledby="storage-cleanup-title">
        <div class="flex items-start justify-between gap-3">
          <div>
            <h2 id="storage-cleanup-title" class="dialog-title"><LiveIcon name="database" />存储分析与清理</h2>
            <p class="dialog-description">
              按时间范围与业务类型自主勾选清理，所有删除操作不可撤销。
            </p>
          </div>
          <button
            type="button"
            class="btn btn-ghost btn-sm btn-square dialog-close"
            aria-label="关闭窗口"
            :disabled="busy"
            @click="closeCleanupModal">
            <LiveIcon name="close" />
          </button>
        </div>

        <!-- 清理结果反馈 -->
        <template v-if="resultSummary">
          <div class="alert alert-soft text-sm" :class="resultSummary.partial ? 'alert-warning' : 'alert-success'">
            <div>
              <p class="font-semibold">{{ resultSummary.title }}</p>
              <p class="mt-1">{{ resultSummary.message }}</p>
            </div>
          </div>
          <div class="modal-action">
            <button type="button" class="btn btn-sm btn-ghost" @click="resultSummary = null">继续清理其他分类</button>
            <button type="button" class="btn btn-sm btn-primary" @click="closeCleanupModal">完成</button>
          </div>
        </template>

        <template v-else>
          <!-- 时间范围与快捷预设 -->
          <div class="flex flex-col gap-2.5 rounded-xl border border-base-300 bg-base-200/50 p-3">
            <div class="flex flex-wrap items-center gap-1.5">
              <span class="mr-1 text-xs font-medium text-base-content/75">清理范围</span>
              <button
                v-for="preset in DAY_PRESETS"
                :key="preset.value"
                type="button"
                class="btn btn-xs rounded-full"
                :class="retentionDays === preset.value ? 'btn-primary' : 'btn-ghost bg-base-100 border-base-300'"
                :disabled="busy"
                @click="setRetentionDays(preset.value)">
                {{ preset.label }}
              </button>
              <label class="ml-auto inline-flex items-center gap-1.5 text-xs text-base-content/75">
                <span>自定义</span>
                <input
                  type="number"
                  autocomplete="off"
                  min="0"
                  step="1"
                  class="input input-xs w-16 border-base-300 bg-base-100 text-center tabular-nums"
                  :aria-invalid="!validRetentionDays"
                  :value="Number.isNaN(retentionDays) ? '' : retentionDays"
                  :disabled="busy"
                  @input="onCustomDaysInput(($event.target as HTMLInputElement).value)" />
                <span>天前（0 = 全部）</span>
              </label>
            </div>

            <div class="flex flex-wrap items-center gap-1.5 border-t border-base-300/70 pt-2">
              <span class="mr-1 text-xs font-medium text-base-content/75">快捷勾选</span>
              <button type="button" class="btn btn-xs btn-ghost border-base-300 bg-base-100" :disabled="busy" @click="applyPreset('safe')">
                仅清安全缓存
              </button>
              <button type="button" class="btn btn-xs btn-ghost border-base-300 bg-base-100" :disabled="busy" @click="applyPreset('live')">
                清直播旧录像（保留项目）
              </button>
              <button
                type="button"
                class="btn btn-xs"
                :class="isAllManagedSelected ? 'btn-error btn-soft' : 'btn-ghost border-base-300 bg-base-100 text-error'"
                :disabled="busy"
                @click="applyPreset('all')">
                一键全选（清理{{ retentionDays === 0 ? "全部" : `${retentionDays}天前` }}所有业务数据与记录）
              </button>
            </div>
          </div>

          <p v-if="!validRetentionDays" class="text-xs text-error">请输入大于或等于 0 的整数天数（0 表示全部）。</p>
          <div v-if="errorMessage" role="alert" class="alert alert-soft alert-error py-2 text-xs">
            <span>{{ errorMessage }}</span>
            <button type="button" class="btn btn-xs" :disabled="loading" @click="fetchOverview(retentionDays)">重试</button>
          </div>

          <!-- 主体：左环形图 + 右分类勾选列表 -->
          <div class="grid min-h-0 flex-1 grid-cols-1 gap-4 overflow-hidden md:grid-cols-[232px_minmax(0,1fr)]">
            <!-- 左侧环形图 -->
            <div class="flex flex-col items-center justify-between gap-3 rounded-xl border border-base-300 bg-base-100 p-3.5">
              <div class="join w-full">
                <button
                  type="button"
                  class="btn btn-xs join-item flex-1"
                  :class="chartMode === 'total' ? 'btn-primary' : 'btn-ghost bg-base-200/70'"
                  @click="chartMode = 'total'">
                  总占用分布
                </button>
                <button
                  type="button"
                  class="btn btn-xs join-item flex-1"
                  :class="chartMode === 'eligible' ? 'btn-primary' : 'btn-ghost bg-base-200/70'"
                  @click="chartMode = 'eligible'">
                  可清理分布
                </button>
              </div>

              <div class="relative grid size-48 place-items-center">
                <div v-if="loading" class="loading loading-spinner loading-md text-primary" />
                <svg v-else viewBox="0 0 180 180" class="size-48 -rotate-90" role="img" aria-label="存储占用环形图">
                  <circle
                    cx="90"
                    cy="90"
                    :r="DONUT_RADIUS"
                    fill="none"
                    class="stroke-base-300/70"
                    stroke-width="20" />
                  <circle
                    v-for="slice in donutSlices"
                    :key="slice.id"
                    cx="90"
                    cy="90"
                    :r="DONUT_RADIUS"
                    fill="none"
                    :stroke="slice.color"
                    :stroke-width="hoveredCategory === slice.id ? 24 : 20"
                    :stroke-dasharray="slice.dasharray"
                    :stroke-dashoffset="slice.dashoffset"
                    class="cursor-pointer transition-all duration-150"
                    :style="{
                      opacity: hoveredCategory && hoveredCategory !== slice.id ? 0.35 : 1,
                    }"
                    @mouseenter="hoveredCategory = slice.id"
                    @mouseleave="hoveredCategory = null" />
                </svg>

                <div v-if="!loading && overview" class="pointer-events-none absolute inset-0 flex flex-col items-center justify-center px-5 text-center">
                  <template v-if="hoveredSlice">
                    <span class="max-w-full truncate text-[11px] font-medium text-base-content/70">{{ hoveredSlice.label }}</span>
                    <strong class="mt-0.5 text-base font-bold tabular-nums">{{ formatBytes(hoveredSlice.value) }}</strong>
                    <span class="text-[11px] text-base-content/55 tabular-nums">{{ hoveredSlice.percent.toFixed(1) }}%</span>
                  </template>
                  <template v-else>
                    <span class="text-[11px] text-base-content/60">
                      {{ chartMode === "total" ? "工作目录总占用" : `${retentionDays === 0 ? "全部" : `${retentionDays}天前`}可清理` }}
                    </span>
                    <strong class="mt-0.5 text-base font-bold tabular-nums">
                      {{ formatBytes(chartMode === "total" ? overview.managed_total_bytes : defaultEligibleBytes) }}
                    </strong>
                    <span class="mt-1 rounded-full bg-success/15 px-2 py-0.5 text-[11px] font-medium text-success tabular-nums">
                      预计释放 {{ formatBytes(selectedSummary.bytes) }}
                    </span>
                  </template>
                </div>
              </div>

              <div v-if="overview && overview.disk_total_bytes > 0" class="w-full rounded-lg bg-base-200/60 px-2.5 py-2 text-[11px] text-base-content/75 tabular-nums">
                <div class="flex items-center justify-between">
                  <span>所在磁盘剩余</span>
                  <strong>{{ formatBytes(overview.disk_free_bytes) }}</strong>
                </div>
                <div v-if="selectedSummary.bytes > 0" class="mt-1 flex items-center justify-between text-success">
                  <span>清理后预计剩余</span>
                  <strong>{{ formatBytes(overview.disk_free_bytes + selectedSummary.bytes) }}</strong>
                </div>
              </div>
            </div>

            <!-- 右侧分类自主勾选列表 -->
            <div class="flex min-h-0 flex-col gap-2 overflow-y-auto overscroll-contain pr-1 [scrollbar-gutter:stable]">
              <div v-if="loading && !overview" class="py-12 text-center text-sm text-base-content/60">
                正在扫描工作目录文件分布…
              </div>
              <template v-else-if="overview">
                <label
                  v-for="cat in overview.categories"
                  :key="cat.id"
                  class="flex items-start gap-2.5 rounded-xl border p-2.5 transition-colors"
                  :class="[
                    cat.cleanable ? 'cursor-pointer' : 'cursor-default opacity-80',
                    hoveredCategory === cat.id
                      ? 'border-primary/60 bg-primary/5'
                      : cat.cleanable && selectedCategories.has(cat.id as CleanableCategoryId)
                        ? 'border-base-300 bg-base-200/45'
                        : 'border-base-300/80 bg-base-100 hover:bg-base-200/30',
                  ]"
                  @mouseenter="hoveredCategory = cat.id"
                  @mouseleave="hoveredCategory = null">
                  <input
                    v-if="cat.cleanable"
                    type="checkbox"
                    class="checkbox checkbox-sm mt-0.5 shrink-0"
                    :checked="selectedCategories.has(cat.id as CleanableCategoryId)"
                    :disabled="busy"
                    @change="toggleCategory(cat.id as CleanableCategoryId, ($event.target as HTMLInputElement).checked)" />
                  <span v-else class="mt-1 size-4 shrink-0 text-center text-xs text-base-content/40">—</span>

                  <span
                    class="mt-1.5 size-2.5 shrink-0 rounded-full"
                    :style="{ backgroundColor: cat.color }"
                    aria-hidden="true" />

                  <div class="min-w-0 flex-1">
                    <div class="flex flex-wrap items-center gap-1.5">
                      <span class="text-sm font-semibold">{{ cat.label }}</span>
                      <span class="badge badge-xs badge-soft" :class="riskBadge(cat.risk).cls">
                        {{ riskBadge(cat.risk).label }}
                      </span>
                    </div>
                    <p class="mt-0.5 text-xs leading-relaxed text-base-content/65">
                      {{ cat.description }}
                    </p>
                  </div>

                  <div class="shrink-0 text-right tabular-nums">
                    <template v-if="cat.cleanable">
                      <div class="text-sm font-semibold" :class="(cat.eligible_bytes > 0 || cat.eligible_records > 0) ? 'text-base-content' : 'text-base-content/40'">
                        <template v-if="cat.id === 'live_history_records'">
                          {{ cat.eligible_items > 0 ? `${cat.eligible_items} 场` : "无到期" }}
                        </template>
                        <template v-else>
                          {{ cat.eligible_bytes > 0 ? formatBytes(cat.eligible_bytes) : "无可清理" }}
                        </template>
                      </div>
                      <div class="text-[11px] text-base-content/60">
                        {{ categoryItemLabel(cat) }}
                      </div>
                      <div v-if="cat.total_bytes > 0 && cat.total_bytes !== cat.eligible_bytes" class="text-[11px] text-base-content/45">
                        总计 {{ formatBytes(cat.total_bytes) }}
                      </div>
                    </template>
                    <template v-else>
                      <div class="text-sm font-semibold text-base-content/75">
                        {{ formatBytes(cat.total_bytes) }}
                      </div>
                      <div class="text-[11px] text-base-content/50">
                        {{ cat.total_files }} 个文件
                      </div>
                    </template>
                  </div>
                </label>

                <!-- 外部原始视频独立核对区 -->
                <div
                  v-if="overview.external_originals.length > 0"
                  class="rounded-xl border border-error/35 bg-error/5 p-3 text-xs">
                  <label class="flex cursor-pointer items-start gap-2.5">
                    <input
                      type="checkbox"
                      class="checkbox checkbox-sm checkbox-error mt-0.5 shrink-0"
                      :checked="selectedCategories.has('external_originals')"
                      :disabled="busy"
                      @change="toggleCategory('external_originals', ($event.target as HTMLInputElement).checked)" />
                    <div class="min-w-0 flex-1">
                      <div class="flex flex-wrap items-center justify-between gap-2">
                        <span class="font-semibold text-error">
                          同时删除外部登记的原始视频（工作目录之外）
                        </span>
                        <span class="font-semibold text-error tabular-nums">
                          {{ overview.external_originals.length }} 个 · {{ formatBytes(overview.external_originals_bytes) }}
                        </span>
                      </div>
                      <p class="mt-0.5 text-base-content/70">
                        本地导入时登记的原件路径，勾选后将随对应到期项目一并从原位置删除，请逐条核对。
                      </p>
                    </div>
                  </label>

                  <ul
                    v-if="selectedCategories.has('external_originals')"
                    class="mt-2 max-h-28 space-y-1 overflow-y-auto rounded-lg bg-base-100/90 p-2 font-mono text-[11px] text-error break-all">
                    <li v-for="ext in activeExternalOriginals" :key="ext.path" class="flex justify-between gap-2">
                      <span>{{ ext.path }}</span>
                      <span class="shrink-0 text-base-content/60">{{ formatBytes(ext.size_bytes) }}</span>
                    </li>
                  </ul>
                </div>
              </template>
            </div>
          </div>

          <!-- 保留边界说明 -->
          <p v-if="hasHighRiskSelection" class="rounded-lg bg-warning/10 px-3 py-2 text-xs text-base-content/80">
            安全保护：云端与本地设置、系统凭据（API Key / 登录态）、直播间监控配置与平台绑定、独立剪映草稿目录，以及正在进行的录制与后台任务均会保留。
          </p>

          <!-- 底部汇总与操作 -->
          <div class="flex flex-wrap items-center justify-between gap-3 border-t border-base-300 pt-3">
            <div class="text-xs text-base-content/75 tabular-nums">
              <template v-if="overview">
                预计清理 <strong>{{ selectedSummary.files }}</strong> 个文件
                <template v-if="selectedSummary.records > 0">、<strong>{{ selectedSummary.records }}</strong> 条记录</template>，
                释放 <strong class="text-sm text-base-content">{{ formatBytes(selectedSummary.bytes) }}</strong>
              </template>
            </div>
            <div class="flex items-center gap-2">
              <button type="button" class="btn btn-sm btn-ghost" :disabled="loading || busy" @click="fetchOverview(retentionDays)">
                重新扫描
              </button>
              <button type="button" class="btn btn-sm btn-ghost" :disabled="busy" @click="closeCleanupModal">
                取消
              </button>
              <button
                type="button"
                class="btn btn-sm btn-error"
                :disabled="!canConfirmCleanup"
                @click="runCleanup">
                <span v-if="busy" class="loading loading-spinner loading-xs" aria-hidden="true" />
                {{ busy ? "清理中…" : hasHighRiskSelection ? "确认彻底清理" : "确认清理" }}
              </button>
            </div>
          </div>
        </template>
      </section>
      <button class="modal-backdrop" type="button" aria-label="关闭存储清理弹窗" @click="closeCleanupModal" />
    </div>
  </Transition>
</template>
