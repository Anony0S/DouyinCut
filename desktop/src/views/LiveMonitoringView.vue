<script setup lang="ts">
import { computed, nextTick, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from "vue";
import { storeToRefs } from "pinia";
import { openUrl } from "@tauri-apps/plugin-opener";
import { useSessionStore } from "../stores/session";
import { useWorkspace } from "../workspace";
import { validateForm } from "../utils/formValidation";
import {
  liveMonitoringApi,
  openLiveProductSearch,
  type LiveMonitor,
  type LiveMonitorSettings,
  type LiveSession,
  type LiveSessionSummary,
  type LiveMergeResult,
  type LiveSplitResult,
} from "../services/liveMonitoring";
import LiveIcon from "../components/live/LiveIcon.vue";
import AppButton from "../components/ui/AppButton.vue";
import AppModal from "../components/ui/AppModal.vue";
import LiveRoomList from "../components/live/LiveRoomList.vue";
import LiveRoomPlatform from "../components/live/LiveRoomPlatform.vue";
import LiveSessionAvailability from "../components/live/LiveSessionAvailability.vue";
import RoomPlatformFields from "../components/product/RoomPlatformFields.vue";
import { needsPlatformIp, openXingdongliProducts, type RoomPlatformBinding } from "../services/productPlatform";
import { readRoomOrder, sortRooms } from "../components/live/roomOrder";
import LiveSessionPanel from "../components/live/LiveSessionPanel.vue";
import LiveRecordingTimeline from "../components/live/LiveRecordingTimeline.vue";
import LiveProductTimeline from "../components/live/LiveProductTimeline.vue";
import { formatOffset, isRecording, liveness, monitorNeedsAttention } from "../components/live/presentation";
import { matchesMainWindowSize } from "../window-preferences";
import "../styles/live-monitoring.css";

const session = useSessionStore(),
  workspace = useWorkspace();
const { busy, connected } = storeToRefs(session);
const monitors = ref<LiveMonitor[]>([]);
const roomList = ref<InstanceType<typeof LiveRoomList>>();
const newProductPlatform = ref<RoomPlatformBinding | null>(null);
const openingProducts = ref(false);
const openingCrossSearch = ref(false);
const url = ref(""),
  name = ref(""),
  loading = ref(false),
  showCreate = ref(false);
const selectedId = ref(""),
  updatedAt = ref<number | null>(null);
const selectedSession = ref<LiveSession>();
const selectedPeriodId = ref("");
const mergePeriodIds = ref<string[]>([]);
const refreshError = ref("");
let refreshVersion = 0;
let chooseRoomDefault = false;
let pendingRecordingMonitorId = "";
// A clicked timeline session is applied by the next refresh, which reads its detail.
let requestedSessionId = "";
const urlInput = ref<HTMLInputElement>();
let timer: ReturnType<typeof setInterval> | undefined;
const currentTime = ref(Date.now() / 1000);
const selectedDate = ref("");
const recordingDatesVersion = ref(0);
const recordingWindow = ref(dateWindow("", currentTime.value));
const ROOM_COMPACT_BREAKPOINT = 1480;
function currentViewportWidth() {
  return typeof window !== "undefined" && typeof window.innerWidth === "number" ? window.innerWidth : 0;
}
function currentViewportHeight() {
  return typeof window !== "undefined" && typeof window.innerHeight === "number" ? window.innerHeight : 0;
}
function isRoomViewportUnavailable() {
  return (typeof document !== "undefined" && document.hidden) || !currentViewportWidth() || !currentViewportHeight();
}
const initialRoomWidth = currentViewportWidth();
const narrowRoomViewport = ref(initialRoomWidth > 0 && initialRoomWidth <= ROOM_COMPACT_BREAKPOINT);
const roomListManualCollapsed = ref<boolean | null>(null);
const roomDrawerOpen = ref(false);
const roomAnimating = ref(false);
const roomSlotRef = ref<HTMLElement | null>(null);
let restoringRoomViewport = isRoomViewportUnavailable();
let roomViewportSuspended = false;
let roomStableWidth = initialRoomWidth;
let roomRestoreWidth: number | undefined;
let roomLastNarrow = narrowRoomViewport.value;
let roomViewportTimer: ReturnType<typeof setTimeout> | undefined;
let roomAnimateTimer: ReturnType<typeof setTimeout> | undefined;
let roomViewportRevision = 0;

function triggerRoomAnimation() {
  if (roomAnimateTimer !== undefined) clearTimeout(roomAnimateTimer);
  roomAnimating.value = true;
  roomAnimateTimer = setTimeout(() => {
    roomAnimateTimer = undefined;
    roomAnimating.value = false;
  }, 280);
}
function stopRoomAnimation() {
  if (roomAnimateTimer !== undefined) clearTimeout(roomAnimateTimer);
  roomAnimateTimer = undefined;
  roomAnimating.value = false;
}

const roomListCollapsed = computed(() =>
  monitors.value.length > 0 && (narrowRoomViewport.value || roomListManualCollapsed.value === true),
);
const roomOverlayExpanded = computed(() => narrowRoomViewport.value && roomDrawerOpen.value);
const roomPanelVisible = computed(() => !roomListCollapsed.value || roomOverlayExpanded.value);
const roomRailVisible = computed(() => monitors.value.length > 0 && !roomPanelVisible.value);
const orderedMonitors = computed(() => sortRooms(monitors.value, readRoomOrder()));

function cancelRoomViewportCheck() {
  roomViewportRevision++;
  if (roomViewportTimer !== undefined) clearTimeout(roomViewportTimer);
  roomViewportTimer = undefined;
}
function freezeRoomViewport() {
  if (!restoringRoomViewport && roomStableWidth > 0) roomRestoreWidth = roomStableWidth;
  restoringRoomViewport = true;
  stopRoomAnimation();
}
function suspendRoomViewport() {
  cancelRoomViewportCheck();
  roomViewportSuspended = true;
  freezeRoomViewport();
}
function resumeRoomViewport() {
  roomViewportSuspended = false;
  checkRoomViewport();
}
function checkRoomViewport() {
  cancelRoomViewportCheck();
  if (roomViewportSuspended) return;
  if (isRoomViewportUnavailable()) {
    freezeRoomViewport();
    return;
  }
  const width = currentViewportWidth();
  const nextNarrow = width <= ROOM_COMPACT_BREAKPOINT;
  if (!restoringRoomViewport && nextNarrow === roomLastNarrow) {
    roomStableWidth = width;
    return;
  }
  const revision = roomViewportRevision;
  roomViewportTimer = setTimeout(async () => {
    roomViewportTimer = undefined;
    if (isRoomViewportUnavailable()) return;
    const matchesWindow = await matchesMainWindowSize();
    if (revision !== roomViewportRevision || isRoomViewportUnavailable()) return;
    if (!matchesWindow) {
      freezeRoomViewport();
      return;
    }
    const settledWidth = currentViewportWidth();
    const settledNarrow = settledWidth <= ROOM_COMPACT_BREAKPOINT;
    const resuming = roomRestoreWidth !== undefined && (restoringRoomViewport || settledWidth === roomRestoreWidth);
    if (!resuming && settledNarrow !== roomLastNarrow) {
      stopRoomAnimation();
      narrowRoomViewport.value = settledNarrow;
      roomDrawerOpen.value = false;
      roomListManualCollapsed.value = null;
    }
    roomLastNarrow = settledNarrow;
    roomStableWidth = settledWidth;
    if (!resuming || roomStableWidth === roomRestoreWidth) roomRestoreWidth = undefined;
    restoringRoomViewport = false;
  }, 100);
}
function onRoomWindowResize() {
  if (restoringRoomViewport || isRoomViewportUnavailable()) {
    checkRoomViewport();
    return;
  }
  const width = currentViewportWidth();
  const nextNarrow = width <= ROOM_COMPACT_BREAKPOINT;
  if (nextNarrow !== roomLastNarrow) checkRoomViewport();
  else roomStableWidth = width;
}
function openRoomList() {
  cancelRoomViewportCheck();
  restoringRoomViewport = false;
  roomRestoreWidth = undefined;
  triggerRoomAnimation();
  if (narrowRoomViewport.value) {
    roomDrawerOpen.value = !roomDrawerOpen.value;
  } else {
    roomListManualCollapsed.value = false;
  }
}
function collapseRoomList() {
  cancelRoomViewportCheck();
  restoringRoomViewport = false;
  roomRestoreWidth = undefined;
  triggerRoomAnimation();
  if (narrowRoomViewport.value) {
    roomDrawerOpen.value = false;
  } else {
    roomListManualCollapsed.value = true;
  }
}
function onRoomDrawerKeydown(event: KeyboardEvent) {
  if (event.key === "Escape" && roomDrawerOpen.value) {
    event.preventDefault();
    triggerRoomAnimation();
    roomDrawerOpen.value = false;
  }
}
function onRoomOutsidePointerdown(event: PointerEvent) {
  if (!roomDrawerOpen.value) return;
  const target = event.target as HTMLElement | null;
  if (!target) return;
  if (roomSlotRef.value?.contains(target)) return;
  if (target.closest?.(".live-compact-room-chip, .live-room-settings-panel, .ui-modal-root, [role='dialog']")) return;
  triggerRoomAnimation();
  roomDrawerOpen.value = false;
}
function roomRailTooltip(monitor: LiveMonitor) {
  const name = monitor.name || "抖音直播间";
  const parts = [name, liveness(monitor).label];
  if (isRecording(monitor)) parts.push("录制中");
  else if (monitorNeedsAttention(monitor)) parts.push("需要关注");
  return parts.join(" · ");
}
function roomRailStatusClass(monitor: LiveMonitor) {
  if (isRecording(monitor)) return "is-recording";
  if (monitorNeedsAttention(monitor)) return "is-warning";
  if (monitor.is_live) return "is-live";
  return "is-offline";
}
const dateLoading = computed(() => loading.value
  && (updatedAt.value === null || selectedDate.value !== recordingWindow.value.date));
const latestSelectableDate = computed(() => localDate(new Date(currentTime.value * 1000)));
const windowLabel = computed(() => `${recordingWindow.value.date || `今天 · ${localDate(new Date(recordingWindow.value.start * 1000))}`} · 00:00–24:00`);

function localDate(value: Date) {
  return `${String(value.getFullYear()).padStart(4, "0")}-${String(value.getMonth() + 1).padStart(2, "0")}-${String(value.getDate()).padStart(2, "0")}`;
}
function dateWindow(date: string, now: number) {
  const day = date || localDate(new Date(now * 1000));
  const start = new Date(`${day}T00:00:00`);
  const end = new Date(start);
  end.setDate(end.getDate() + 1);
  end.setHours(0, 0, 0, 0);
  return { start: start.getTime() / 1000, end: end.getTime() / 1000, date, includeEndRecording: false };
}
async function changeDate(date: string) {
  if (date === latestSelectableDate.value) date = "";
  if (dateLoading.value || date === selectedDate.value) return;
  if (date && (!/^\d{4}-\d{2}-\d{2}$/.test(date) || date > latestSelectableDate.value
    || localDate(new Date(`${date}T00:00:00`)) !== date)) return;
  pendingRecordingMonitorId = "";
  selectedDate.value = date;
  await refresh();
}

const selectedMonitor = computed(
  () =>
    monitors.value.find((item) => item.id === selectedId.value) ??
    sortRooms(monitors.value, readRoomOrder())[0],
);
const sessions = computed(() =>
  [...(selectedMonitor.value?.sessions ?? [])].sort(recordingFirst),
);
function recordingFirst(a: LiveSessionSummary, b: LiveSessionSummary) {
  return Number(b.status === "recording") - Number(a.status === "recording") || b.started - a.started;
}
// The window lists sessions before the selected one's detail has been read.
const readingSession = computed(() => !selectedSession.value && sessions.value.length > 0);
const emptyMessage = computed(() => readingSession.value ? "正在读取场次…"
  : recordingWindow.value.date ? "当天无录制" : "今天无录制，可选择其他日期");
const cardEmptyMessage = computed(() => readingSession.value ? "正在读取场次…"
  : recordingWindow.value.date ? "当天无录制" : "今天无录制");
const selectionOutsideWindow = computed(() => selectedSession.value
  && !sessions.value.some(item => item.id === selectedSession.value?.id));
const selectedBindingKey = computed(() => JSON.stringify(selectedMonitor.value?.product_platform ?? null));
const PLATFORM_LABELS: Record<string, string> = {
  daduoduo: "达多多",
  xingdou: "星斗",
  xingdongli: "星动力",
};
const selectedPlatformLabel = computed(() => {
  const platform = selectedMonitor.value?.product_platform?.platform;
  return platform ? PLATFORM_LABELS[platform] ?? "" : "";
});
const sessionHasNamedProducts = computed(() =>
  Boolean(selectedSession.value?.product_periods.some(period => period.product_name.trim())),
);
const sessionHasCheckedProducts = computed(() =>
  Boolean(selectedSession.value?.product_periods.some(
    period => period.platform_product && !["unchecked", "not_synced"].includes(period.platform_product.state),
  )),
);
function defaultSession(items: LiveSessionSummary[]) {
  return [...items].sort(recordingFirst)[0];
}
function latestSession(items: LiveSessionSummary[]) {
  return [...items].sort((a, b) => b.started - a.started)[0];
}
function selectMonitor(id: string) {
  if (roomDrawerOpen.value) {
    triggerRoomAnimation();
    roomDrawerOpen.value = false;
  }
  if (id === selectedMonitor.value?.id) return;
  pendingRecordingMonitorId = "";
  requestedSessionId = "";
  selectedId.value = id;
  selectedSession.value = undefined;
  selectedPeriodId.value = "";
  chooseRoomDefault = true;
  void refresh();
}
function selectSession(id: string) {
  if (!sessions.value.some(item => item.id === id)) return;
  pendingRecordingMonitorId = "";
  chooseRoomDefault = false;
  requestedSessionId = id === selectedSession.value?.id ? "" : id;
  if (requestedSessionId || loading.value) void refresh();
}
function focusPeriod(id: string) {
  document.getElementById(`live-period-${id}`)?.scrollIntoView({ behavior: "smooth", block: "nearest" });
}
function viewSelectedDate() {
  if (selectedSession.value) void changeDate(localDate(new Date(selectedSession.value.started * 1000)));
}
watch(showCreate, async (opened) => {
  if (!opened) return;
  await nextTick();
  urlInput.value?.focus();
});

function closeCreate() {
  showCreate.value = false;
}

async function browseProducts(monitorId: string) {
  if (openingProducts.value) return;
  openingProducts.value = true;
  try {
    await openXingdongliProducts(monitorId);
  } catch (cause) {
    session.report(cause);
  } finally {
    openingProducts.value = false;
  }
}

async function browseCrossSearch(monitorId: string) {
  if (openingCrossSearch.value) return;
  openingCrossSearch.value = true;
  try {
    await openLiveProductSearch(monitorId);
  } catch (cause) {
    session.report(cause);
  } finally {
    openingCrossSearch.value = false;
  }
}

async function refresh() {
  if (timer === undefined) return;
  const version = ++refreshVersion;
  loading.value = true;
  const previousMonitor = selectedMonitor.value?.id;
  const dateChanged = selectedDate.value !== recordingWindow.value.date;
  try {
    await session.connect();
    if (version !== refreshVersion) return;
    const now = Date.now() / 1000;
    const range = dateWindow(selectedDate.value, now);
    const result = await liveMonitoringApi.list(range);
    if (version !== refreshVersion) return;
    const nextMonitor = result.find(item => item.id === selectedId.value)
      ?? sortRooms(result, readRoomOrder())[0];
    const items = nextMonitor?.sessions ?? [];
    const current = !chooseRoomDefault && previousMonitor === nextMonitor?.id ? selectedSession.value : undefined;
    // A start request is acknowledged before the recording worker creates its
    // session. Keep the one-time jump pending across refreshes until it appears.
    const startedSession = pendingRecordingMonitorId === nextMonitor?.id
      ? defaultSession(items.filter(item => item.status === "recording")) : undefined;
    const wantedId = requestedSessionId || current?.id;
    let target = startedSession ?? items.find(item => item.id === wantedId);
    let nextSession: LiveSession | null | undefined;
    if (!target && current && nextMonitor) {
      if (dateChanged) {
        target = latestSession(items);
      } else {
        // Absence from a time window does not establish that the session was deleted.
        nextSession = await liveMonitoringApi.session(nextMonitor.id, current.id);
        if (version !== refreshVersion) return;
        if (!nextSession) target = latestSession(items);
      }
    } else if (!target && !current) {
      target = !chooseRoomDefault && dateChanged && previousMonitor === nextMonitor?.id
        ? latestSession(items) : defaultSession(items);
    }
    if (!nextSession && target && nextMonitor) {
      nextSession = await liveMonitoringApi.session(nextMonitor.id, target.id);
      if (version !== refreshVersion) return;
    }
    currentTime.value = now;
    recordingWindow.value = range;
    monitors.value = result;
    selectedId.value = nextMonitor?.id ?? "";
    if (nextSession?.id !== selectedSession.value?.id) selectedPeriodId.value = "";
    selectedSession.value = nextSession ?? undefined;
    requestedSessionId = "";
    if (startedSession) pendingRecordingMonitorId = "";
    chooseRoomDefault = false;
    if (session.error === refreshError.value) session.error = "";
    refreshError.value = "";
    updatedAt.value = Date.now() / 1000;
  } catch (cause) {
    if (version !== refreshVersion) return;
    requestedSessionId = "";
    selectedDate.value = pendingRecordingMonitorId ? "" : recordingWindow.value.date;
    refreshError.value = cause instanceof Error ? cause.message : "操作失败";
    session.report(cause);
  } finally {
    if (version === refreshVersion) loading.value = false;
  }
}
function openExternalUrl(url: string) {
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    session.report(new Error("直播间链接无效"));
    return;
  }
  const host = parsed.hostname.toLowerCase();
  if (
    !["http:", "https:"].includes(parsed.protocol) ||
    !(host === "douyin.com" || host.endsWith(".douyin.com")) ||
    parsed.username ||
    parsed.password ||
    parsed.port
  ) {
    session.report(new Error("仅支持打开抖音直播间链接"));
    return;
  }
  void openUrl(parsed.href).catch((cause) => session.report(cause));
}
async function addMonitor() {
  if (needsPlatformIp(newProductPlatform.value)) return;
  await session.act(async () => {
    const created = await liveMonitoringApi.create(
      url.value.trim(),
      name.value.trim(),
      newProductPlatform.value,
    );
    selectedId.value = created.id;
    url.value = "";
    name.value = "";
    newProductPlatform.value = null;
    showCreate.value = false;
    session.message = "直播间已加入监控，开播后按设置自动录制或提醒";
    await refresh();
  });
}
async function updateSettings(
  monitor: LiveMonitor,
  changes: LiveMonitorSettings,
) {
  await session.act(async () => {
    await liveMonitoringApi.updateSettings(monitor.id, changes);
    if ("auto_record" in changes) {
      session.message = changes.auto_record
        ? "已开启开播自动录制"
        : "已关闭开播自动录制；开播后需手动开始录制";
    } else {
      session.message = changes.notify_live
        ? "已开启开播提醒"
        : "已关闭开播提醒";
    }
    await refresh();
  });
}
async function record(monitor: LiveMonitor, action: "start" | "stop") {
  await session.act(async () => {
    await liveMonitoringApi.setRecording(monitor.id, action);
    if (timer === undefined) return;
    if (action === "start") {
      selectedId.value = monitor.id;
      selectedDate.value = "";
      pendingRecordingMonitorId = monitor.id;
    } else if (pendingRecordingMonitorId === monitor.id) {
      pendingRecordingMonitorId = "";
    }
    session.message =
      action === "start"
        ? "已开始录制"
      : "已停止录制；正在完成场次收尾";
    await refresh();
  });
}
async function remove(monitor: LiveMonitor) {
  await session.act(async () => {
    await liveMonitoringApi.remove(monitor.id);
    session.message = "监控项已移除，录制文件保留";
    await refresh();
  });
}
async function importProductClip(clipId: string, autoRoughcut = false) {
  await session.act(async () => {
    try {
      const result = await liveMonitoringApi.importProductClip(
        clipId,
        autoRoughcut ? { autoRoughcut: true } : undefined,
      );
      session.message = autoRoughcut
        ? "商品视频片段已提交导入，完成后将按默认模板自动粗剪"
        : "asset_id" in result && result.promoted_to_project
          ? "已转入粗剪视频项目，正在打开项目"
          : "商品视频片段已提交导入；完成后会打开对应视频项目";
      await refresh();
      if (!autoRoughcut && "asset_id" in result) await workspace.openProject(result.asset_id);
    } catch (cause) {
      await refresh();
      throw cause;
    }
  });
}
async function sendClipToFinecut(clip: LiveSession["product_clips"][number]) {
  await session.act(async () => {
    await liveMonitoringApi.importProductClip(clip.id, { autoFinecut: true });
    const title = (clip.product_name || clip.promotion_id || "商品片段").trim();
    session.message = clip.status === "imported"
      ? `已提交「${title}」后台智能精剪，剪好或出现问题会及时通知你`
      : `已提交「${title}」后台导入并智能精剪，完成后会及时通知你`;
    session.activityRevision++;
    await refresh();
  });
}
async function openFinecutSession(sessionId: string) {
  await workspace.openFinecut(sessionId);
}
async function openClipFile(clipId: string, reveal: boolean) {
  await session.act(async () => {
    await liveMonitoringApi.openProductClip(clipId, reveal);
    if (reveal) session.message = "已在文件夹中显示商品片段";
  });
}
async function viewSource(segmentId: string, offset: number) {
  await session.act(async () => {
    await liveMonitoringApi.openSegment(segmentId);
    session.message = `已用系统播放器打开录制片段；鼠标位置对应文件内 ${formatOffset(offset, 0)}，可手动跳转查看`;
  });
}
async function splitPeriod(periodId: string, confirmedMissingSegmentIds: string[], range?: {start:number; end:number}): Promise<LiveSplitResult> {
  try {
    session.error = "";
    const result = await liveMonitoringApi.splitPeriod(periodId, confirmedMissingSegmentIds, range);
    if (result.state === "confirmation_required") return result;
    session.message = "message" in result ? result.message : "已提交该次讲解的切分任务；完成后在“商品视频片段”中查看";
    await refresh();
    return result;
  } catch (cause) {
    session.report(cause);
    throw cause;
  }
}
async function mergePeriods(sessionId: string, periodIds: string[], confirmedMissingSources: string[] = []): Promise<LiveMergeResult> {
  try {
    session.error = "";
    const result = await liveMonitoringApi.mergePeriods(sessionId, periodIds, confirmedMissingSources);
    if (result.state === "confirmation_required") return result;
    mergePeriodIds.value = [];
    session.message = "message" in result ? result.message : `已合并 ${periodIds.length} 次讲解；完成后在“商品视频片段”中查看`;
    await refresh();
    return result;
  } catch (cause) {
    session.report(cause);
    throw cause;
  }
}
async function deleteProductClip(clipId: string) {
  await session.act(async () => {
    const result = await liveMonitoringApi.deleteProductClip(clipId);
    session.message = result.project_file_retained
      ? "商品片段记录已删除；片段文件保留"
      : result.file_deleted ? "商品片段及本地文件已删除" : "商品片段记录已删除；本地文件原已不存在";
    await refresh();
  });
}
async function deleteSession(sessionId: string) {
  const monitorId = selectedMonitor.value?.id;
  if (!monitorId) return;
  await session.act(async () => {
    const result = await liveMonitoringApi.deleteSession(monitorId, sessionId);
    if (result.cleanup_pending?.length) {
      session.message = `场次记录已删除，${result.cleanup_pending.length} 个本地文件正被占用暂时无法清理；已导入项目及其素材保留`;
    } else {
      session.message = result.deleted_files
        ? `场次已删除，清理 ${result.deleted_files} 个未导入文件`
        : "场次已删除；已导入项目及其素材保留";
    }
    recordingDatesVersion.value++;
    await refresh();
  });
}
async function loadRecordingDates(window: { start: number; end: number }) {
  const monitorId = selectedMonitor.value?.id;
  if (!monitorId) return [];
  const result = await liveMonitoringApi.recordingDates(monitorId, window);
  return result.dates;
}
async function retryProductListener(monitorId: string, sessionId: string) {
  await session.act(async () => {
    await liveMonitoringApi.retryProductListener(monitorId, sessionId);
    session.message = "已提交商品连接重试；录制不会中断";
    await refresh();
  });
}
// Recording and detection run in the backend while this page is inactive.
function syncWhenVisible() {
  if (!document.hidden && !loading.value) void refresh();
}
function openRecordingTarget() {
  const target = session.recordingTarget;
  if (!target || timer === undefined) return false;
  session.recordingTarget = null;
  selectedDate.value = "";
  selectedId.value = target.id;
  selectedSession.value = undefined;
  selectedPeriodId.value = "";
  pendingRecordingMonitorId = "";
  chooseRoomDefault = !target.sessionId;
  requestedSessionId = target.sessionId || "";
  void refresh().then(async () => {
    await nextTick();
    if (timer !== undefined) await roomList.value?.revealSelection(target.id);
  });
  return true;
}
watch(() => session.recordingTarget, openRecordingTarget);
onMounted(() => {
  checkRoomViewport();
  if (typeof window !== "undefined") {
    window.addEventListener("resize", onRoomWindowResize);
    window.addEventListener("blur", suspendRoomViewport);
    window.addEventListener("focus", resumeRoomViewport);
    window.addEventListener("douyincut-window-hiding", suspendRoomViewport);
    window.addEventListener("douyincut-window-restored", resumeRoomViewport);
    window.addEventListener("keydown", onRoomDrawerKeydown);
    window.addEventListener("pointerdown", onRoomOutsidePointerdown, true);
  }
  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", checkRoomViewport);
  }
});
onUnmounted(() => {
  cancelRoomViewportCheck();
  stopRoomAnimation();
  if (typeof window !== "undefined") {
    window.removeEventListener("resize", onRoomWindowResize);
    window.removeEventListener("blur", suspendRoomViewport);
    window.removeEventListener("focus", resumeRoomViewport);
    window.removeEventListener("douyincut-window-hiding", suspendRoomViewport);
    window.removeEventListener("douyincut-window-restored", resumeRoomViewport);
    window.removeEventListener("keydown", onRoomDrawerKeydown);
    window.removeEventListener("pointerdown", onRoomOutsidePointerdown, true);
  }
  if (typeof document !== "undefined") {
    document.removeEventListener("visibilitychange", checkRoomViewport);
  }
});
onActivated(() => {
  checkRoomViewport();
  timer = setInterval(syncWhenVisible, 5000);
  document.addEventListener("visibilitychange", syncWhenVisible);
  if (!openRecordingTarget()) syncWhenVisible();
});
onDeactivated(() => {
  clearInterval(timer);
  timer = undefined;
  refreshVersion++;
  loading.value = false;
  document.removeEventListener("visibilitychange", syncWhenVisible);
  roomDrawerOpen.value = false;
  stopRoomAnimation();
  closeCreate();
});
</script>

<template>
  <section class="live-page" aria-label="直播监控工作台">
    <AppModal
      v-model:open="showCreate"
      size="sm"
      title="添加抖音直播间"
      description="支持直播间链接或分享短链，备注留空时自动获取主播名称。"
      box-class="live-add-dialog-box"
      @close="closeCreate">
      <template #icon><LiveIcon name="radio" /></template>
      <form id="live-create-form" autocomplete="off" novalidate @submit.prevent="validateForm($event) && addMonitor()">
        <div class="live-add-fields">
          <label>
            直播间链接
            <input
              ref="urlInput"
              v-model="url"
              class="ui-input ui-input-sm w-full"
              type="text"
              required
              maxlength="2000"
              placeholder="https://live.douyin.com/…" />
          </label>
          <label>
            备注名称
            <span>选填</span>
            <input
              v-model="name"
              class="ui-input ui-input-sm w-full"
              maxlength="200"
              placeholder="例如：独束官方旗舰店" />
          </label>
          <RoomPlatformFields v-model="newProductPlatform" />
        </div>
      </form>
      <template #footer>
        <AppButton variant="ghost" size="sm" @click="closeCreate">
          取消
        </AppButton>
        <AppButton
          variant="primary"
          size="sm"
          type="submit"
          form="live-create-form"
          :disabled="busy || !connected || !url.trim() || needsPlatformIp(newProductPlatform)">
          <LiveIcon name="plus" />
          开始监控
        </AppButton>
      </template>
    </AppModal>

    <div class="live-workbench" :class="{ 'is-rooms-collapsed': roomListCollapsed, 'is-rooms-animating': roomAnimating }">
      <div
        ref="roomSlotRef"
        class="live-room-slot"
        :class="{
          'is-collapsed': roomListCollapsed,
          'is-overlay-mode': narrowRoomViewport && roomListCollapsed,
        }">
        <div
          class="ui-panel live-room-shell"
          :class="{
            'is-rail-shown': roomRailVisible,
            'is-overlay-expanded': roomOverlayExpanded,
          }">
          <aside
            v-if="monitors.length > 0"
            class="live-room-rail"
            :class="{ 'is-visible': roomRailVisible }"
            :aria-hidden="!roomRailVisible"
            aria-label="直播间快捷栏">
            <div class="live-room-rail-head">
              <button
                type="button"
                class="live-room-rail-btn is-primary"
                :tabindex="roomRailVisible ? 0 : -1"
                title="添加直播间"
                aria-label="添加直播间"
                @click="showCreate = true">
                <LiveIcon name="plus" />
              </button>
            </div>
            <div class="live-room-rail-list" role="list" aria-label="快捷切换直播间">
              <button
                v-for="monitor in orderedMonitors"
                :key="monitor.id"
                type="button"
                class="live-room-rail-item"
                :class="{ selected: selectedMonitor?.id === monitor.id }"
                :tabindex="roomRailVisible ? 0 : -1"
                :title="roomRailTooltip(monitor)"
                :aria-label="roomRailTooltip(monitor)"
                :aria-pressed="selectedMonitor?.id === monitor.id"
                :disabled="busy"
                @click="selectMonitor(monitor.id)">
                <span>{{ (monitor.name || "抖音")[0] }}</span>
                <i class="live-room-rail-dot" :class="roomRailStatusClass(monitor)" aria-hidden="true"></i>
              </button>
            </div>
            <div class="live-room-rail-foot">
              <button
                type="button"
                class="live-room-rail-btn"
                :tabindex="roomRailVisible ? 0 : -1"
                :disabled="busy || loading"
                title="刷新直播间列表"
                aria-label="刷新直播间列表"
                @click="refresh">
                <LiveIcon name="refresh" :class="{ 'is-spinning': loading }" />
              </button>
              <button
                type="button"
                class="live-room-rail-btn"
                :tabindex="roomRailVisible ? 0 : -1"
                title="展开直播间列表"
                aria-label="展开直播间列表"
                :aria-expanded="roomPanelVisible"
                @click="openRoomList">
                <LiveIcon name="sidebar-expand" />
              </button>
            </div>
          </aside>

          <div
            class="live-room-panel-host"
            :class="{ 'is-hidden': !roomPanelVisible }"
            :aria-hidden="!roomPanelVisible">
            <LiveRoomList
              ref="roomList"
              :monitors="monitors"
              :selected-id="selectedMonitor?.id ?? ''"
              :loading="loading && updatedAt === null"
              :syncing="loading"
              :updated-at="updatedAt"
              :busy="busy"
              :collapsible="monitors.length > 0"
              :drawer-mode="roomOverlayExpanded"
              @select="selectMonitor"
              @open-url="openExternalUrl"
              @settings="updateSettings"
              @platform-saved="refresh"
              @record="record"
              @refresh="refresh"
              @create="showCreate = true"
              @collapse="collapseRoomList"
              :on-remove="remove" />
          </div>
        </div>
      </div>

      <div v-if="selectedMonitor" class="live-detail">
        <div v-if="refreshError" role="alert" class="ui-alert ui-alert-error mb-3 flex-none text-sm">
          刷新录制失败：{{ refreshError }}。已保留上次成功读取的内容。
        </div>
        <LiveRecordingTimeline
          :key="selectedMonitor.id"
          :sessions="sessions"
          :selected-id="selectedSession?.id ?? ''"
          :selected-session="selectedSession"
          :start="recordingWindow.start"
          :end="recordingWindow.end"
          :now="currentTime"
          :busy="busy"
          :date="selectedDate"
          :max-date="latestSelectableDate"
          :loading="dateLoading"
          :label="windowLabel"
          :empty-message="emptyMessage"
          :on-delete-session="deleteSession"
          :load-recording-dates="loadRecordingDates"
          :recording-dates-version="recordingDatesVersion"
          @date-change="changeDate"
          @select="selectSession">
          <template v-if="roomListCollapsed && selectedMonitor" #room>
            <button
              type="button"
              class="live-compact-room-chip"
              :title="`${selectedMonitor.name || '抖音直播间'} · 点击展开直播间列表与录制控制`"
              @click="openRoomList">
              <span class="live-compact-room-dot" :class="roomRailStatusClass(selectedMonitor)" aria-hidden="true"></span>
              <span class="live-compact-room-name">{{ selectedMonitor.name || "抖音直播间" }}</span>
              <span v-if="isRecording(selectedMonitor)" class="live-compact-room-state">录制中</span>
              <LiveIcon name="chevron-down" />
            </button>
          </template>
          <LiveProductTimeline
            v-if="selectedSession"
            :key="selectedSession.id"
            v-model:selected-period-id="selectedPeriodId"
            :session="selectedSession"
            :busy="busy"
            :merge-period-ids="mergePeriodIds"
            :on-split="splitPeriod"
            :on-merge="(ids, missing) => mergePeriods(selectedSession!.id, ids, missing)"
            @update:merge-period-ids="mergePeriodIds = $event"
            @view-source="viewSource"
            @select="focusPeriod" />
          <section v-else class="live-product-rail live-product-rail-empty" aria-label="商品讲解轨">
            <div class="live-product-rail-heading">
              <div class="live-product-rail-label"><LiveIcon name="clock" /><strong>商品讲解</strong><span>0 段</span></div>
              <span class="live-product-rail-hint">选择录制场次后显示讲解区间</span>
            </div>
          </section>
        </LiveRecordingTimeline>
        <div v-if="selectionOutsideWindow" role="status"
          class="ui-alert ui-alert-info mb-3 flex-none text-sm">
          <span>所选场次已不在当前时间范围内</span>
          <AppButton variant="secondary" size="sm" :disabled="dateLoading"
            aria-label="查看该日期" @click="viewSelectedDate">查看该日期</AppButton>
        </div>
        <LiveSessionPanel
          v-if="selectedSession"
          :key="selectedSession.id"
          :session="selectedSession"
          :selected-period-id="selectedPeriodId"
          :merge-period-ids="mergePeriodIds"
          :monitor-id="selectedMonitor.id"
          :platform-name="selectedPlatformLabel"
          :busy="busy"
          @import-product-clip="importProductClip"
          @send-to-finecut="sendClipToFinecut"
          @open-finecut="openFinecutSession"
          @open="workspace.openProject"
          :on-delete-product-clip="deleteProductClip"
          :on-merge-periods="mergePeriods"
          :on-retry-product-listener="retryProductListener"
          @select-period="selectedPeriodId = $event"
          @update:merge-period-ids="mergePeriodIds = $event"
          @product-searched="refresh"
          @open-file="openClipFile">
          <template #toolbar-left>
            <AppButton
              variant="secondary"
              size="xs"
              :disabled="openingCrossSearch"
              title="搜索当前直播间所有场次的商品讲解并跨场次合并"
              @click="browseCrossSearch(selectedMonitor.id)">
              <LiveIcon name="search" />
              跨场次搜品
            </AppButton>
          </template>
          <template #catalog>
            <LiveRoomPlatform
              v-if="selectedMonitor.product_platform?.platform === 'daduoduo'"
              :key="selectedMonitor.id"
              :monitor="selectedMonitor"
              :busy="busy"
              @synced="refresh" />
            <LiveSessionAvailability
              v-else-if="selectedMonitor.product_platform?.platform === 'xingdongli'"
              :monitor-id="selectedMonitor.id"
              :session-id="selectedSession.id"
              platform="xingdongli"
              :binding-key="selectedBindingKey"
              :has-products="sessionHasNamedProducts"
              :has-checked="sessionHasCheckedProducts"
              :busy="busy"
              @updated="refresh">
              <template #before>
                <AppButton
                  variant="secondary"
                  size="xs"
                  :disabled="openingProducts"
                  title="打开星动力商品列表"
                  aria-label="星动力商品列表"
                  @click="browseProducts(selectedMonitor.id)">
                  <LiveIcon name="store" />
                  商品列表
                </AppButton>
              </template>
            </LiveSessionAvailability>
            <LiveSessionAvailability
              v-else-if="selectedMonitor.product_platform?.platform === 'xingdou'"
              :monitor-id="selectedMonitor.id"
              :session-id="selectedSession.id"
              platform="xingdou"
              :binding-key="selectedBindingKey"
              :has-products="sessionHasNamedProducts"
              :has-checked="sessionHasCheckedProducts"
              :busy="busy"
              @updated="refresh" />
          </template>
        </LiveSessionPanel>
        <div v-else class="live-content-columns">
          <section v-for="title in ['商品讲解', '商品视频片段']" :key="title"
            class="ui-panel live-content-card"
            :class="title === '商品讲解' ? 'live-events-card' : 'live-product-clips-card'">
            <div class="live-content-card-heading">
              <div>
                <span class="live-section-icon">
                  <LiveIcon :name="title === '商品讲解' ? 'bag' : 'layers'" />
                </span>
                <h3>{{ title }}</h3>
                <span class="ui-badge live-count">0</span>
                <span
                  v-if="title === '商品讲解' && selectedPlatformLabel"
                  class="ui-badge ui-badge-platform"
                  :title="`当前直播间已绑定${selectedPlatformLabel}商品平台`">
                  {{ selectedPlatformLabel }}
                </span>
              </div>
            </div>
            <div v-if="title === '商品讲解'" class="live-events-toolbar" role="toolbar" aria-label="商品讲解操作栏">
              <div class="live-toolbar-group">
                <AppButton
                  variant="secondary"
                  size="xs"
                  :disabled="openingCrossSearch"
                  title="搜索当前直播间所有场次的商品讲解并跨场次合并"
                  @click="browseCrossSearch(selectedMonitor.id)">
                  <LiveIcon name="search" />
                  跨场次搜品
                </AppButton>
              </div>
              <LiveRoomPlatform
                v-if="selectedMonitor.product_platform?.platform === 'daduoduo'"
                :key="selectedMonitor.id"
                :monitor="selectedMonitor"
                :busy="busy" />
              <div v-else-if="selectedMonitor.product_platform?.platform === 'xingdongli'" class="live-toolbar-group is-right">
                <AppButton
                  variant="secondary"
                  size="xs"
                  :disabled="openingProducts"
                  title="打开星动力商品列表"
                  aria-label="星动力商品列表"
                  @click="browseProducts(selectedMonitor.id)">
                  <LiveIcon name="store" />
                  商品列表
                </AppButton>
              </div>
            </div>
            <div class="live-card-empty"><strong>{{ cardEmptyMessage }}</strong></div>
          </section>
        </div>
      </div>

      <div v-else class="live-detail live-welcome">
        <span class="workspace-empty-icon" aria-hidden="true">
          <LiveIcon name="radio" />
        </span>
        <h2>添加第一个直播间</h2>
        <p>粘贴抖音直播间链接或分享短链，开播后自动录制到本机。</p>
        <AppButton variant="primary" size="md" @click="showCreate = true">
          <LiveIcon name="plus" />
          添加直播间
        </AppButton>
        <div class="live-welcome-steps">
          <span>
            <LiveIcon name="radio" />
            监控开播
          </span>
          <LiveIcon name="arrow" />
          <span>
            <LiveIcon name="video" />
            本地录制
          </span>
          <LiveIcon name="arrow" />
          <span>
            <LiveIcon name="layers" />
            导入剪辑
          </span>
        </div>
      </div>
    </div>
  </section>
</template>
