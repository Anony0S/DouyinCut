<script setup lang="ts">
import { computed, nextTick, onDeactivated, onUnmounted, ref, useId, watch } from "vue";
import { duration } from "../../api";
import type { LiveSession, LiveProductPeriod } from "../../services/liveMonitoring";
import LiveIcon from "./LiveIcon.vue";
import AppButton from "../ui/AppButton.vue";
import ConfirmPopover from "../ConfirmPopover.vue";
import SelectionSlider from "../SelectionSlider.vue";
import ProductSearchDialog from "../product/ProductSearchDialog.vue";
import {
  formatBytes,
  formatOffset,
  listenerBadgeClasses,
  listenerNames,
  periodPlatformBadge,
  productClipBadge,
  buildSessionProductColors,
  productPeriodColor,
} from "./presentation";

const props = defineProps<{
  session: LiveSession;
  monitorId: string;
  busy: boolean;
  selectedPeriodId: string;
  mergePeriodIds: string[];
  resetSelectionKey?: string | number;
  onDeleteProductClip: (id: string) => Promise<void>;
  onRetryProductListener: (monitorId: string, sessionId: string) => Promise<void>;
}>();
const visiblePathKey = ref<string | null>(null);
const queryProductName = ref("");
const selectedClipIds = ref<string[]>([]);
const activePanel = ref<"periods" | "clips">("periods");
const unseenClipCount = ref(0);
function selectActivePanel(panel: "periods" | "clips") {
  activePanel.value = panel;
  if (panel === "clips") unseenClipCount.value = 0;
}
watch(() => props.session.id, () => {
  unseenClipCount.value = 0;
});
watch(
  () => props.session.product_clips.length,
  (nextCount, prevCount) => {
    if (typeof prevCount === "number" && nextCount > prevCount && activePanel.value !== "clips") {
      unseenClipCount.value += nextCount - prevCount;
    }
  },
);
type ClipSortMode = "created" | "timeline";
const CLIP_SORT_STORAGE_KEY = "douyincut.live.productClipSortMode";
function readInitialClipSortMode(): ClipSortMode {
  try {
    const saved = globalThis.localStorage?.getItem(CLIP_SORT_STORAGE_KEY);
    if (saved === "timeline" || saved === "created") return saved;
  } catch {
    // Ignore storage access errors in restricted webview/test contexts.
  }
  return "created";
}
const clipSortMode = ref<ClipSortMode>(readInitialClipSortMode());
function setClipSortMode(mode: ClipSortMode) {
  clipSortMode.value = mode;
  try {
    globalThis.localStorage?.setItem(CLIP_SORT_STORAGE_KEY, mode);
  } catch {
    // Ignore storage write errors.
  }
}
const emit = defineEmits<{
  "import-product-clip": [id: string, autoRoughcut?: boolean];
  "batch-import-product-clips": [clipIds: string[], autoRoughcut: boolean];
  "send-to-finecut": [clip: LiveSession["product_clips"][number]];
  "open-finecut": [sessionId: string];
  open: [assetId: string];
  "open-file": [id: string, reveal: boolean];
  "product-searched": [];
  "select-period": [id: string];
  "update:merge-period-ids": [ids: string[]];
}>();

const openSplitClipId = ref<string | null>(null);
const splitMenuStyle = ref<Record<string, string>>({});
let splitAnchorEl: HTMLElement | null = null;
const openSplitClip = computed(() =>
  openSplitClipId.value
    ? sortedClips.value.find(clip => clip.id === openSplitClipId.value) ?? null
    : null,
);

function positionSplitMenu() {
  if (!splitAnchorEl || typeof window === "undefined") return;
  const rect = splitAnchorEl.getBoundingClientRect();
  const menuWidth = 220;
  const left = Math.min(
    Math.max(12, rect.right - menuWidth),
    Math.max(12, window.innerWidth - menuWidth - 12),
  );
  const spaceBelow = window.innerHeight - rect.bottom - 14;
  const openBelow = spaceBelow >= 132 || spaceBelow >= rect.top - 14;
  splitMenuStyle.value = {
    width: `${menuWidth}px`,
    left: `${Math.round(left)}px`,
    ...(openBelow
      ? { top: `${Math.round(rect.bottom + 6)}px` }
      : { bottom: `${Math.round(window.innerHeight - rect.top + 6)}px` }),
  };
}

function onSplitOutside(event: Event) {
  const target = event.target as HTMLElement | null;
  if (target?.closest?.(".live-clip-split-menu") || target?.closest?.(".live-clip-split-caret")) return;
  closeSplitMenu();
}

function onSplitKeydown(event: KeyboardEvent) {
  if (event.key === "Escape" && openSplitClipId.value) {
    event.preventDefault();
    closeSplitMenu();
  }
}

function closeSplitMenu() {
  if (!openSplitClipId.value) return;
  openSplitClipId.value = null;
  splitAnchorEl = null;
  if (typeof window !== "undefined") {
    window.removeEventListener("pointerdown", onSplitOutside, true);
    window.removeEventListener("keydown", onSplitKeydown, true);
    window.removeEventListener("resize", positionSplitMenu);
    window.removeEventListener("scroll", closeSplitMenu, true);
  }
}

function toggleSplitMenu(clipId: string, event?: Event) {
  if (openSplitClipId.value === clipId) {
    closeSplitMenu();
    return;
  }
  closeSplitMenu();
  const trigger = (event?.currentTarget as HTMLElement | null) ?? null;
  splitAnchorEl = trigger?.closest?.(".live-clip-split") as HTMLElement | null ?? trigger;
  openSplitClipId.value = clipId;
  positionSplitMenu();
  if (typeof window !== "undefined") {
    window.addEventListener("pointerdown", onSplitOutside, true);
    window.addEventListener("keydown", onSplitKeydown, true);
    window.addEventListener("resize", positionSplitMenu);
    window.addEventListener("scroll", closeSplitMenu, true);
  }
}

function runSplitImport(clipId: string) {
  closeSplitMenu();
  emit("import-product-clip", clipId);
}

function runSplitFinecut(clip: LiveSession["product_clips"][number]) {
  closeSplitMenu();
  if (isFinecutActive(clip) && clip.finecut_status?.session_id) {
    emit("open-finecut", clip.finecut_status.session_id);
    return;
  }
  emit("send-to-finecut", clip);
}

function isFinecutActive(clip: LiveSession["product_clips"][number]) {
  const state = clip.finecut_status?.state;
  return Boolean(state && ["queued", "running", "pause_requested", "paused", "cancel_requested"].includes(state));
}

function finecutChip(clip: LiveSession["product_clips"][number]) {
  const fc = clip.finecut_status;
  if (!fc || !fc.session_id) return null;
  if (["queued", "running", "pause_requested", "paused", "cancel_requested"].includes(fc.state)) {
    return {
      label: fc.state === "queued" ? "精剪排队中" : "精剪中",
      cls: "is-running",
      title: "后台正在智能精剪，点击查看实时进度",
    };
  }
  if (fc.state === "succeeded") {
    return fc.has_question
      ? {
          label: "精剪待确认",
          cls: "is-confirm",
          title: fc.version_count > 0
            ? "智能精剪成片已生成，有待确认项，点击进入处理"
            : "素材核对未自动通过，点击进入确认并继续剪辑",
        }
      : {
          label: "精剪已完成",
          cls: "is-ready",
          title: "智能精剪成片已就绪，点击进入预览或发布",
        };
  }
  if (fc.state === "failed") {
    return {
      label: "精剪失败",
      cls: "is-error",
      title: fc.error ? `智能精剪失败：${fc.error}（点击查看详情）` : "智能精剪失败，点击查看详情或重试",
    };
  }
  return {
    label: "精剪已取消",
    cls: "is-muted",
    title: "智能精剪已取消，点击查看会话",
  };
}
watch(() => props.session.id, closeSplitMenu);
onDeactivated(closeSplitMenu);
onUnmounted(closeSplitMenu);
function pathKey(kind: "segment" | "clip", id: string) {
  return `${kind}:${id}`;
}
function pathTooltipId(kind: "segment" | "clip", id: string) {
  return `live-${kind}-path-${id}`;
}
function togglePath(kind: "segment" | "clip", id: string) {
  const key = pathKey(kind, id);
  visiblePathKey.value = visiblePathKey.value === key ? null : key;
}
function deleteProductClip(clip: LiveSession["product_clips"][number]) {
  return props.onDeleteProductClip(clip.id);
}
function productClipMessage(clip: LiveSession["product_clips"][number]) {
  const name = clip.product_name || clip.promotion_id;
  if (clip.project_status === "project_missing") {
    return `只删除直播监控中的“${name}”商品片段记录，保留片段文件。`;
  }
  return clip.status === "imported"
    ? `只删除直播监控中的“${name}”商品片段记录，已导入项目和文件会保留。`
    : `将删除“${name}”商品片段及其本地文件。`;
}
const periods = computed(() =>
  [...props.session.product_periods].sort(
    (a, b) => Number(b.ended === null) - Number(a.ended === null) || b.started - a.started || b.id.localeCompare(a.id),
  ),
);
const chronologicalPeriods = computed(() =>
  [...props.session.product_periods].sort((a, b) => a.started - b.started || a.id.localeCompare(b.id)),
);
const latestPeriodId = computed(() => periods.value[0]?.id ?? "");
const onlySelectedProduct = ref(false);
const periodsWithBadges = computed(() =>
  periods.value.map(period => ({ period, platformBadge: periodPlatformBadge(period.platform_product) })),
);
const selectedPeriod = computed(() => props.session.product_periods.find(period => period.id === props.selectedPeriodId));
const visiblePeriodsWithBadges = computed(() => {
  if (!onlySelectedProduct.value || !selectedPeriod.value) return periodsWithBadges.value;
  const key = periodMergeKey(selectedPeriod.value);
  return periodsWithBadges.value.filter(({ period }) => periodMergeKey(period) === key);
});
const sortedClips = computed(() => {
  const clips = [...props.session.product_clips];
  if (clipSortMode.value === "timeline") {
    return clips.sort((a, b) => a.start - b.start || a.end - b.end || a.id.localeCompare(b.id));
  }
  return clips.sort((a, b) => (b.created ?? 0) - (a.created ?? 0) || b.start - a.start || b.id.localeCompare(a.id));
});
const clipsWithBadges = computed(() => sortedClips.value.map(clip => ({ clip, badge: productClipBadge(clip) })));
const importableClips = computed(() => sortedClips.value.filter(clip => clip.status === "completed"));
const importableClipIds = computed(() => importableClips.value.map(clip => clip.id));
const importableClipIdSet = computed(() => new Set(importableClipIds.value));
const allImportableSelected = computed(
  () => importableClips.value.length > 0 && selectedClipIds.value.length === importableClips.value.length,
);
const someImportableSelected = computed(
  () => selectedClipIds.value.length > 0 && selectedClipIds.value.length < importableClips.value.length,
);
const selectedImportableClips = computed(() =>
  importableClips.value.filter(clip => selectedClipIds.value.includes(clip.id)),
);
const hasSelectedNamedClip = computed(() =>
  selectedImportableClips.value.some(clip => Boolean(clip.product_name.trim())),
);
function hasClipProductName(clip: LiveSession["product_clips"][number]) {
  return Boolean(clip.product_name.trim());
}
watch([() => props.monitorId, () => props.session.id, () => props.resetSelectionKey], () => {
  selectedClipIds.value = [];
});
watch(importableClipIds, () => {
  const allowed = importableClipIdSet.value;
  const next = selectedClipIds.value.filter(id => allowed.has(id));
  if (next.length !== selectedClipIds.value.length) {
    selectedClipIds.value = next;
  }
});
function toggleSelectAllImportable(checked: boolean) {
  selectedClipIds.value = checked ? [...importableClipIds.value] : [];
}
function toggleClipSelection(clipId: string, checked: boolean) {
  if (!importableClipIdSet.value.has(clipId)) return;
  selectedClipIds.value = checked
    ? [...new Set([...selectedClipIds.value, clipId])]
    : selectedClipIds.value.filter(id => id !== clipId);
}
function clearClipSelection() {
  selectedClipIds.value = [];
}
function triggerBatchImport(autoRoughcut: boolean) {
  const ids = selectedClipIds.value.filter(id => importableClipIdSet.value.has(id));
  if (!ids.length) return;
  emit("batch-import-product-clips", ids, autoRoughcut);
}
function periodMergeKey(period: LiveProductPeriod) {
  return period.promotion_id.trim() || period.product_name.trim();
}
const mergeCandidates = computed(() => selectedPeriod.value
  ? periods.value.filter(period => periodMergeKey(period) === periodMergeKey(selectedPeriod.value!))
  : []);
const mergeCandidateIds = computed(() => new Set(mergeCandidates.value.map(period => period.id)));
watch(() => props.session.id, () => {
  onlySelectedProduct.value = false;
});
watch(() => props.selectedPeriodId, periodId => {
  const promotionId = props.session.product_periods.find(period => period.id === periodId)?.promotion_id;
  if (props.mergePeriodIds.some(id => props.session.product_periods.find(period => period.id === id)?.promotion_id !== promotionId)) {
    emit("update:merge-period-ids", []);
  }
  if (!periodId || mergeCandidates.value.length <= 1) {
    onlySelectedProduct.value = false;
  }
});
function toggleMergePeriod(periodId: string, checked: boolean) {
  const ids = checked
    ? [...new Set([...props.mergePeriodIds, periodId])]
    : props.mergePeriodIds.filter(id => id !== periodId);
  emit("update:merge-period-ids", ids);
}
function onPeriodRowClick(period: LiveProductPeriod, event: MouseEvent) {
  if (event.ctrlKey || event.metaKey) {
    if (selectedPeriod.value && periodMergeKey(period) === periodMergeKey(selectedPeriod.value)) {
      if (mergeCandidates.value.length < 2) return;
      const current = new Set(props.mergePeriodIds.filter(id => mergeCandidateIds.value.has(id)));
      if (!current.size && period.id !== selectedPeriod.value.id) {
        current.add(selectedPeriod.value.id);
      }
      if (current.has(period.id)) {
        current.delete(period.id);
      } else {
        current.add(period.id);
      }
      const orderedIds = chronologicalPeriods.value.filter(item => current.has(item.id)).map(item => item.id);
      emit("update:merge-period-ids", orderedIds);
      if (period.id === selectedPeriod.value.id && !current.has(period.id) && orderedIds.length) {
        emit("select-period", orderedIds[0]);
      }
      return;
    }
    emit("update:merge-period-ids", []);
    emit("select-period", period.id);
    return;
  }
  emit("select-period", period.id);
}
function splitSummary(period: LiveProductPeriod) {
  const generated = period.sources.filter(source => ["completed", "importing", "imported"].includes(source.clip_status || "")).length;
  const ready = period.sources.filter(source => source.state === "ready" && source.end - source.start >= 1 && !["completed", "importing", "imported"].includes(source.clip_status || "")).length;
  const pending = period.sources.some(source => source.state === "recording");
  const pendingLabel = !pending ? "" : period.sources.every(source => source.state === "recording") ? "待封存" : "部分待封存";
  const short = period.sources.filter(source => source.state !== "recording" && source.end - source.start < 1).length;
  return [generated ? `已生成 ${generated} 个片段` : "", ready ? `${ready} 个可切分` : "", pendingLabel, short ? `${short} 处不足 1 秒，跳过` : ""].filter(Boolean).join(" · ");
}
function clipPeriodTime(periodId: string) {
  const period = props.session.product_periods.find(item => item.id === periodId);
  return period ? `${formatOffset(period.started, props.session.started)} – ${period.ended === null ? "至今" : formatOffset(period.ended, props.session.started)}` : "";
}
async function selectClipPeriod(periodId: string) {
  activePanel.value = "periods";
  emit("select-period", periodId);
  await nextTick();
  document.getElementById(`live-period-${periodId}`)?.scrollIntoView({ block: "nearest" });
}
const productColors = computed(() => buildSessionProductColors(props.session.product_periods));
function productColorStyle(promotionId: string) {
  return { "--period-color": productColors.value.get(promotionId) ?? productPeriodColor(promotionId) };
}
const listenerStatus = computed(
  () => props.session.product_listener?.status || "",
);
const listenerHasError = computed(
  () => listenerStatus.value === "error" || Boolean(props.session.product_catalog_error),
);
const listenerNeedsAttention = computed(
  () => listenerHasError.value || Boolean(props.session.product_listener?.silent),
);
const listenerBadgeClass = computed(() => {
  if (listenerHasError.value) return "ui-badge-error";
  if (listenerNeedsAttention.value) return "ui-badge-warning";
  return listenerBadgeClasses[listenerStatus.value] || "ui-badge-neutral";
});
const listenerTooltipId = useId();
const canRetryProductListener = computed(
  () => props.session.status === "recording"
    && !props.busy
    && listenerStatus.value !== "retrying"
    && listenerHasError.value,
);
const listenerNote = computed(() => {
  const listener = props.session.product_listener;
  if (listener?.silent && listener.silent_detail) return listener.silent_detail;
  if (listener?.detail && (listenerStatus.value === "error" || listener.detail !== "商品消息连接已建立")) {
    return listener.detail;
  }
  return props.session.product_catalog_error ? "商品列表获取失败" : "";
});
</script>

<template>
  <div class="live-session-content">
    <div class="live-panel-switcher" role="group" aria-label="切换讲解与视频片段面板">
      <SelectionSlider :selection="activePanel" />
      <button
        type="button"
        class="live-panel-switch-btn"
        :aria-pressed="activePanel === 'periods'"
        @click="selectActivePanel('periods')">
        <LiveIcon name="bag" />
        <span>商品讲解</span>
        <span class="live-panel-switch-count">{{ periods.length }}</span>
      </button>
      <button
        type="button"
        class="live-panel-switch-btn"
        :aria-pressed="activePanel === 'clips'"
        @click="selectActivePanel('clips')">
        <LiveIcon name="layers" />
        <span>商品视频片段</span>
        <span class="live-panel-switch-count" :class="{ 'is-accent': unseenClipCount > 0 }">
          {{ session.product_clips.length }}
        </span>
      </button>
    </div>
    <div class="live-content-columns">
      <section
        class="ui-panel w-full live-content-card live-events-card"
        :class="{ 'is-panel-hidden': activePanel !== 'periods' }">
        <div class="live-content-card-heading relative">
          <div>
            <span class="live-section-icon"><LiveIcon name="bag" /></span>
            <h3>商品讲解</h3>
            <span class="ui-badge live-count">
              {{ periods.length }}
            </span>
          </div>
          <span class="ml-auto" :class="{ 'live-listener-tooltip': listenerNote }">
            <span v-if="listenerNote" :id="listenerTooltipId" class="live-listener-tooltip-content" role="tooltip">
              {{ listenerNote }}
            </span>
            <span
              class="ui-badge"
              :class="[listenerBadgeClass, { 'live-listener-attention': listenerNeedsAttention }]"
              :tabindex="listenerNote ? 0 : undefined"
              :aria-describedby="listenerNote ? listenerTooltipId : undefined">
              {{ listenerNames[listenerStatus] || "商品监听未启动" }}
            </span>
          </span>
        </div>
        <details v-if="session.product_catalog_error" class="live-catalog-error">
          <summary>
            <LiveIcon name="alert" />
            <span>商品列表获取失败</span>
            <span>展开请求详情</span>
          </summary>
          <pre>{{
            JSON.stringify(session.product_catalog_error.detail, null, 2)
          }}</pre>
        </details>
        <AppButton
          v-if="canRetryProductListener"
          variant="secondary"
          size="sm"
          class="mx-4 mt-3"
          :disabled="busy"
          @click="onRetryProductListener(monitorId, session.id)">
          <LiveIcon name="refresh" />
          重试商品连接
        </AppButton>
        <div class="live-subheading">
          <div class="flex items-center gap-2">
            <span class="font-semibold text-base-content">讲解列表</span>
            <AppButton
              v-if="selectedPeriod && mergeCandidates.length > 1"
              :variant="onlySelectedProduct ? 'primary' : 'secondary'"
              size="xs"
              :aria-pressed="onlySelectedProduct"
              title="仅展示当前选中商品在本场的全部讲解"
              @click="onlySelectedProduct = !onlySelectedProduct">
              只看同商品 ({{ mergeCandidates.length }})
            </AppButton>
          </div>
          <slot name="catalog" />
        </div>
        <div v-if="visiblePeriodsWithBadges.length" class="live-product-event-list">
          <article
            v-for="({ period, platformBadge }) in visiblePeriodsWithBadges"
            :id="`live-period-${period.id}`"
            :key="period.id"
            class="live-product-event"
            :class="{
              'is-latest': period.id === latestPeriodId,
              'is-selected': period.id === selectedPeriodId,
              'is-same-product': Boolean(selectedPeriod && period.id !== selectedPeriodId && period.promotion_id === selectedPeriod.promotion_id),
              'is-merge-selected': props.mergePeriodIds.includes(period.id),
            }"
            :style="productColorStyle(period.promotion_id)"
            @click="onPeriodRowClick(period, $event)">
            <div class="live-event-marker">
              <i></i>
              <span></span>
            </div>
            <div class="live-event-content">
              <div class="live-event-time">
                <time>
                  {{ formatOffset(period.started, session.started) }} –
                  {{ period.ended === null ? "至今" : formatOffset(period.ended, session.started) }}
                </time>
                <span v-if="period.ended === null" class="ui-badge ui-badge-info ui-badge-xs">正在讲解</span>
                <span v-else-if="period.id === latestPeriodId">最近讲解</span>
                <span v-if="period.ended !== null">{{ duration(Math.max(0, period.ended - period.started) * 1000000) }}</span>
              </div>
              <div class="live-event-info min-w-0">
                <strong>
                  {{ period.product_name || `商品 ${period.promotion_id}` }}
                </strong>
                <div class="live-event-meta mb-1 items-center">
                  <span>商品 ID {{ period.promotion_id }}</span>
                  <span
                    v-if="platformBadge"
                    class="ui-badge ui-badge-xs shrink-0"
                    :class="platformBadge.color"
                    :title="platformBadge.title">
                    {{ platformBadge.label }}
                  </span>
                </div>
                <p v-if="splitSummary(period)" class="live-event-split-summary text-base-content/60 text-xs">{{ splitSummary(period) }}</p>
                <p v-if="period.mapping_error" class="live-product-clip-error">{{ period.mapping_error }}</p>
                <p v-if="period.clip_job?.state === 'failed' && period.clip_job.error" class="live-product-clip-error">
                  切分失败：{{ period.clip_job.error }}
                </p>
              </div>
              <div class="live-event-actions">
                <label v-if="mergeCandidateIds.has(period.id) && mergeCandidates.length > 1" class="live-event-merge-label"
                  @click.stop>
                  <input type="checkbox" class="ui-checkbox ui-checkbox-sm m-0"
                    :checked="props.mergePeriodIds.includes(period.id)"
                    :aria-label="`合并讲解 ${formatOffset(period.started, session.started)}`"
                    @change="toggleMergePeriod(period.id, ($event.target as HTMLInputElement).checked)" />
                  <span class="text-xs">合并</span>
                </label>
                <AppButton variant="soft" size="sm" class="live-event-query-btn"
                  :disabled="busy || !period.product_name.trim()"
                  :title="period.product_name.trim() ? '查询商品信息' : '暂无商品名称，无法查询'"
                  @click.stop="queryProductName = period.product_name.trim()"><LiveIcon name="search" />查询商品</AppButton>
              </div>
            </div>
          </article>
        </div>
        <div v-else class="live-card-empty">
          <LiveIcon name="clock" />
          <strong>还没有商品讲解记录</strong>
        </div>
      </section>

      <section
        class="ui-panel w-full live-content-card live-product-clips-card"
        :class="{ 'is-panel-hidden': activePanel !== 'clips' }">
        <div class="live-content-card-heading">
          <div>
            <span class="live-section-icon"><LiveIcon name="layers" /></span>
            <h3>商品视频片段</h3>
            <span class="ui-badge live-count">
              {{ session.product_clips.length }}
            </span>
          </div>
          <div class="flex items-center gap-2">
            <div class="live-clip-sort" role="group" aria-label="商品视频片段排序方式">
              <SelectionSlider :selection="clipSortMode" />
              <button
                type="button"
                class="live-clip-sort-btn"
                :aria-pressed="clipSortMode === 'created'"
                title="默认按切分先后排序（最新切分在前）"
                @click="setClipSortMode('created')">
                切分先后
              </button>
              <button
                type="button"
                class="live-clip-sort-btn"
                :aria-pressed="clipSortMode === 'timeline'"
                title="按场次录制时间线正序排序"
                @click="setClipSortMode('timeline')">
                时间线
              </button>
            </div>
          </div>
        </div>
        <div
          v-if="importableClips.length"
          class="flex flex-wrap items-center justify-between gap-2 border-b border-base-300 bg-base-200/40 px-4 py-2 text-xs">
          <label class="inline-flex cursor-pointer items-center gap-2 select-none">
            <input
              type="checkbox"
              class="ui-checkbox ui-checkbox-xs"
              :checked="allImportableSelected"
              :indeterminate="someImportableSelected"
              :disabled="busy"
              :aria-label="`全选待导入（${importableClips.length}）`"
              @change="toggleSelectAllImportable(($event.target as HTMLInputElement).checked)" />
            <span class="font-medium text-base-content/80">
              全选待导入（{{ importableClips.length }}）
            </span>
          </label>
          <div v-if="selectedClipIds.length" class="flex flex-wrap items-center gap-1.5">
            <AppButton
              variant="primary"
              size="xs"
              :disabled="busy"
              @click="triggerBatchImport(false)">
              <LiveIcon name="arrow" />
              批量导入 ({{ selectedClipIds.length }})
            </AppButton>
            <AppButton
              variant="soft"
              size="xs"
              :disabled="busy || !hasSelectedNamedClip"
              :title="hasSelectedNamedClip ? '批量导入后按默认剪辑模板自动开始粗剪' : '所选片段均暂无商品名称，无法自动粗剪'"
              @click="triggerBatchImport(true)">
              <LiveIcon name="bolt" />
              批量导入并粗剪 ({{ selectedClipIds.length }})
            </AppButton>
            <AppButton
              variant="ghost"
              size="xs"
              :disabled="busy"
              @click="clearClipSelection">
              清空
            </AppButton>
          </div>
        </div>
        <div v-if="session.product_clips.length" class="live-segment-list">
          <article
            v-for="{ clip, badge } in clipsWithBadges"
            :key="clip.id"
            class="live-segment-row live-product-clip-row">
            <div class="live-segment-info">
              <div class="live-segment-title">
                <input
                  v-if="clip.status === 'completed'"
                  type="checkbox"
                  class="ui-checkbox ui-checkbox-xs shrink-0"
                  :checked="selectedClipIds.includes(clip.id)"
                  :disabled="busy"
                  :aria-label="`选择商品片段 ${clip.product_name || clip.promotion_id}`"
                  @change="toggleClipSelection(clip.id, ($event.target as HTMLInputElement).checked)" />
                <strong :title="clip.product_name || clip.promotion_id">
                  {{ clip.product_name || `商品 ${clip.promotion_id}` }}
                </strong>
                <span class="ui-badge ui-badge-xs shrink-0" :class="badge.color">
                  {{ badge.label }}
                </span>
                <button
                  v-if="finecutChip(clip)"
                  type="button"
                  class="live-clip-finecut-chip"
                  :class="finecutChip(clip)!.cls"
                  :title="finecutChip(clip)!.title"
                  @click="$emit('open-finecut', clip.finecut_status!.session_id)">
                  <span v-if="finecutChip(clip)!.cls === 'is-running'" class="live-clip-finecut-dot" aria-hidden="true"></span>
                  <LiveIcon v-else name="sparkles" class="size-3" />
                  <span>{{ finecutChip(clip)!.label }}</span>
                </button>
              </div>
              <div class="live-segment-meta items-center">
                <div v-if="clip.source_periods.length > 1" class="live-clip-period-time" :style="productColorStyle(clip.promotion_id)">
                  <details class="live-clip-sources">
                    <summary>所属讲解 {{ clip.source_periods.length }} 次</summary>
                    <div class="live-clip-source-list">
                      <button v-for="source in clip.source_periods" :key="source.id" type="button"
                        class="live-clip-period-link"
                        :aria-pressed="source.id === selectedPeriodId"
                        :aria-controls="`live-period-${source.id}`"
                        @click="selectClipPeriod(source.id)">
                        {{ clipPeriodTime(source.id) }}
                      </button>
                    </div>
                  </details>
                </div>
                <span v-else-if="clipPeriodTime(clip.period_id)" class="live-clip-period-time" :style="productColorStyle(clip.promotion_id)">
                  <button type="button"
                    class="live-clip-period-link"
                    :aria-pressed="clip.period_id === selectedPeriodId"
                    :aria-controls="`live-period-${clip.period_id}`"
                    title="选中对应讲解并定位到讲解列表"
                    @click="selectClipPeriod(clip.period_id)">所属讲解 {{ clipPeriodTime(clip.period_id) }}</button>
                </span>
                <span>
                  {{ formatOffset(clip.start, session.started) }} –
                  {{ formatOffset(clip.end, session.started) }}
                </span>
                <span v-if="clip.duration_us">{{ duration(clip.duration_us) }}</span>
                <span v-if="clip.size_bytes">{{ formatBytes(clip.size_bytes) }}</span>
                <span
                  v-if="clip.path"
                  class="live-segment-path-tooltip"
                  :class="{ 'is-open': visiblePathKey === pathKey('clip', clip.id) }">
                  <button
                    type="button"
                    class="ui-btn ui-btn-ghost ui-btn-xs ui-btn-icon live-segment-path-trigger"
                    :aria-label="`查看商品片段 ${clip.product_name || clip.promotion_id} 的文件位置`"
                    :aria-expanded="visiblePathKey === pathKey('clip', clip.id)"
                    :aria-describedby="pathTooltipId('clip', clip.id)"
                    title="查看文件位置"
                    @click="togglePath('clip', clip.id)"
                    @keydown.esc="visiblePathKey = null">
                    <LiveIcon name="folder" />
                  </button>
                  <span
                    :id="pathTooltipId('clip', clip.id)"
                    class="live-segment-path-content"
                    role="tooltip">
                    <code>{{ clip.path }}</code>
                  </span>
                </span>
              </div>
              <p v-if="clip.error" class="live-product-clip-error">
                {{ clip.error }}
              </p>
            </div>
            <div class="live-segment-actions live-recording-actions">
              <div class="live-clip-tool-group" role="group" aria-label="文件操作">
                <span v-if="clip.status !== 'failed'" class="live-clip-tip-wrap">
                  <button
                    type="button"
                    class="live-clip-icon-btn live-segment-action-open-file"
                    :disabled="busy"
                    aria-label="打开文件"
                    @click="$emit('open-file', clip.id, false)">
                    <LiveIcon name="play" />
                  </button>
                  <span class="live-clip-tip" aria-hidden="true">打开文件</span>
                </span>
                <span v-if="clip.status !== 'failed'" class="live-clip-tool-sep" aria-hidden="true"></span>
                <span class="live-clip-tip-wrap">
                  <button
                    type="button"
                    class="live-clip-icon-btn live-segment-action-open-folder"
                    :disabled="busy"
                    aria-label="打开文件夹"
                    @click="$emit('open-file', clip.id, true)">
                    <LiveIcon name="folder" />
                  </button>
                  <span class="live-clip-tip" aria-hidden="true">打开文件夹</span>
                </span>
              </div>

              <div v-if="clip.status === 'completed'" class="live-clip-split" role="group" aria-label="导入与剪辑">
                <button
                  type="button"
                  class="live-clip-split-main"
                  :disabled="busy || !hasClipProductName(clip)"
                  :title="hasClipProductName(clip) ? '导入后按默认剪辑模板自动开始粗剪' : '暂无商品名称，无法自动粗剪'"
                  aria-label="导入并粗剪"
                  @click="$emit('import-product-clip', clip.id, true)">
                  <LiveIcon name="bolt" />
                  <span>导入并粗剪</span>
                </button>
                <span class="live-clip-split-divider" aria-hidden="true"></span>
                <button
                  type="button"
                  class="live-clip-split-caret"
                  :class="{ 'is-open': openSplitClipId === clip.id }"
                  :disabled="busy"
                  aria-label="更多剪辑方式"
                  title="仅导入剪辑 / 直接去智能精剪"
                  :aria-expanded="openSplitClipId === clip.id"
                  aria-haspopup="menu"
                  @click="toggleSplitMenu(clip.id, $event)">
                  <LiveIcon name="chevron-down" />
                </button>
              </div>

              <button
                v-else-if="clip.status === 'importing'"
                type="button"
                class="live-clip-status-pill live-segment-action-importing"
                aria-label="导入中"
                title="导入中"
                disabled>
                <LiveIcon name="refresh" class="is-spinning" />
                <span>导入中…</span>
              </button>

              <div
                v-else-if="clip.status === 'imported' && clip.asset_id && clip.project_status !== 'project_missing'"
                class="live-clip-split is-outline"
                role="group"
                aria-label="项目与精剪">
                <button
                  type="button"
                  class="live-clip-split-main live-segment-action-project"
                  :disabled="busy"
                  aria-label="打开项目"
                  @click="$emit('open', clip.asset_id)">
                  <LiveIcon name="external" />
                  <span>打开项目</span>
                </button>
                <span class="live-clip-split-divider" aria-hidden="true"></span>
                <button
                  type="button"
                  class="live-clip-split-caret"
                  :class="{ 'is-open': openSplitClipId === clip.id }"
                  :disabled="busy"
                  aria-label="更多剪辑方式"
                  title="去智能精剪"
                  :aria-expanded="openSplitClipId === clip.id"
                  aria-haspopup="menu"
                  @click="toggleSplitMenu(clip.id, $event)">
                  <LiveIcon name="chevron-down" />
                </button>
              </div>

              <ConfirmPopover
                v-if="!['processing', 'importing'].includes(clip.status)"
                :title="`删除“${clip.product_name || clip.promotion_id}”商品片段？`"
                :message="productClipMessage(clip)"
                :confirm-action="() => deleteProductClip(clip)"
                :disabled="busy"
                v-slot="{ open, expanded, popoverId }">
                <span class="live-clip-tip-wrap is-end">
                  <button
                    type="button"
                    class="live-clip-icon-btn is-danger live-segment-action-delete"
                    :disabled="busy"
                    :aria-label="`删除商品片段 ${clip.product_name || clip.promotion_id}`"
                    :aria-expanded="expanded"
                    :aria-controls="popoverId"
                    aria-haspopup="dialog"
                    @click="open">
                    <LiveIcon name="trash" />
                  </button>
                  <span v-if="!expanded" class="live-clip-tip" aria-hidden="true">删除片段</span>
                </span>
              </ConfirmPopover>
            </div>
          </article>
        </div>
        <div v-else class="live-card-empty">
          <LiveIcon name="layers" />
          <strong>还没有商品视频片段</strong>
        </div>
      </section>
    </div>
    <Teleport to="body">
      <div
        v-if="openSplitClip && (openSplitClip.status === 'completed' || (openSplitClip.status === 'imported' && openSplitClip.asset_id && openSplitClip.project_status !== 'project_missing'))"
        class="live-clip-split-menu clip-context-menu"
        role="menu"
        :style="splitMenuStyle">
        <template v-if="openSplitClip.status === 'completed'">
          <button
            type="button"
            role="menuitem"
            class="live-clip-menu-item live-segment-action-finecut"
            :disabled="busy || !hasClipProductName(openSplitClip)"
            :title="hasClipProductName(openSplitClip) ? '留在当前页，后台自动导入并按默认参数开始智能精剪' : '暂无商品名称，无法自动精剪'"
            aria-label="直接去智能精剪"
            @click="runSplitFinecut(openSplitClip)">
            <LiveIcon name="sparkles" />
            <span class="live-clip-menu-copy">
              <strong>直接去智能精剪</strong>
              <small>后台自动导入并开剪，完成后通知你</small>
            </span>
          </button>
          <button
            type="button"
            role="menuitem"
            class="live-clip-menu-item live-segment-action-import"
            aria-label="导入剪辑"
            @click="runSplitImport(openSplitClip.id)">
            <LiveIcon name="arrow" />
            <span class="live-clip-menu-copy">
              <strong>仅导入剪辑</strong>
              <small>导入为项目并打开智能粗剪</small>
            </span>
          </button>
        </template>
        <template v-else>
          <button
            type="button"
            role="menuitem"
            class="live-clip-menu-item live-segment-action-finecut"
            :disabled="busy || (!isFinecutActive(openSplitClip) && !hasClipProductName(openSplitClip))"
            :title="isFinecutActive(openSplitClip) ? '查看当前后台精剪进度' : (hasClipProductName(openSplitClip) ? '留在当前页，按默认参数后台直接开始智能精剪' : '暂无商品名称，无法自动精剪')"
            :aria-label="isFinecutActive(openSplitClip) ? '查看精剪进度' : '直接去智能精剪'"
            @click="runSplitFinecut(openSplitClip)">
            <LiveIcon name="sparkles" />
            <span class="live-clip-menu-copy">
              <strong>{{ isFinecutActive(openSplitClip) ? '查看精剪进度' : '直接去智能精剪' }}</strong>
              <small>{{ isFinecutActive(openSplitClip) ? '后台正在精剪，点击查看进度' : '留在当前页，按默认参数后台开剪' }}</small>
            </span>
          </button>
        </template>
      </div>
      <Transition name="app-modal">
        <ProductSearchDialog v-if="queryProductName" :keyword="queryProductName" :monitor-id="monitorId"
          @searched="$emit('product-searched')"
          @close="queryProductName = ''" />
      </Transition>
    </Teleport>
  </div>
</template>
