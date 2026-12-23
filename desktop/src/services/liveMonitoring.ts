import { api, type Job } from '../api'
import type { RoomPlatformBinding } from './productPlatform'

export type LiveClipJob = { id:string; state:string; error:string|null }
export type LiveSegment = { id:string; path:string; segment_index:number; status:string; size_bytes:number; duration_us:number|null; asset_id:string|null; import_job_id:string|null; splitting:boolean }
export type LivePeriodSource = { segment_id:string; segment_index:number; state:'ready'|'recording'|'deleted'|'missing'|'failed'; start:number; end:number; clip_start:number; clip_end:number; clip_status:string|null; clip_id:string|null }
export type LivePeriodPlatformProduct = {
  platform: 'daduoduo' | 'xingdou' | 'xingdongli'
  state: 'available' | 'out_of_stock' | 'stock_unknown' | 'not_found' | 'unchecked' | 'not_synced' | 'error'
  match_kind: 'id' | 'exact_title' | 'contains_title' | null
  stock: string | number | null
  matched_title: string | null
  platform_product_id: string | null
  checked_at: number | null
  error: string
}
export type LiveProductPeriod = { id:string; session_id:string; promotion_id:string; product_name:string; started:number; ended:number|null; sources:LivePeriodSource[]; mapping_error:string; clip_job:LiveClipJob|null; platform_product?:LivePeriodPlatformProduct|null }
export type LiveSplitResult = Job | {state:'confirmation_required'; missing_segments:LivePeriodSource[]; available_count:number} | {state:'noop'; message:string}
export type LiveProductEvent = { id:string; promotion_id:string; product_name:string; explain_type:number|null; event_time:number; received_at:number; source:string }
export type LiveProductClipSource = {id:string;started:number;ended:number|null}
type ProjectTaskState = 'queued' | 'running' | 'pause_requested' | 'paused' | 'cancel_requested' | 'failed'
export type LiveClipProjectStatus =
  | `roughcut_${ProjectTaskState | 'pending' | 'completed' | 'cancelled'}`
  | `draft_${ProjectTaskState | 'succeeded'}`
  | 'project_missing'
export type LiveClipFinecutStatus = {
  session_id: string
  job_id: string
  state: string
  has_question: boolean
  approved_count: number
  version_count: number
  error: string
}
export type LiveProductClip = { id:string; segment_id:string; segment_index:number; period_id:string; promotion_id:string; product_name:string; start:number; end:number; path:string; status:string; project_status:LiveClipProjectStatus|null; finecut_status?:LiveClipFinecutStatus|null; size_bytes:number; duration_us:number|null; asset_id:string|null; import_job_id:string|null; error:string; clip_kind:'single'|'merged'; source_periods:LiveProductClipSource[]; created?:number }
export type LiveProductClipImportOptions = { autoRoughcut?: boolean; autoFinecut?: boolean }
export type LiveProductClipBatchImportQueuedItem = { clip_id: string; job_id: string; auto_roughcut: boolean }
export type LiveProductClipBatchImportSkippedItem = { clip_id: string; reason: string }
export type LiveProductClipBatchImportResult = {
  queued: LiveProductClipBatchImportQueuedItem[]
  skipped: LiveProductClipBatchImportSkippedItem[]
  queued_count: number
  skipped_count: number
  auto_roughcut: boolean
}
export type LiveMergeResult = Job | {state:'confirmation_required';missing_sources:Array<LivePeriodSource & {period_id:string}>;available_count:number} | {state:'noop';message:string}
export type LiveProductPeriodSearchItem = {
  id: string
  session_id: string
  session_started: number
  session_ended: number | null
  session_status: string
  promotion_id: string
  product_name: string
  started: number
  ended: number | null
  duration_seconds: number
  available_seconds: number
  can_merge: boolean
  has_missing_sources: boolean
  has_recording_sources: boolean
  mapping_error: string
  sources: LivePeriodSource[]
  first_ready_source: LivePeriodSource | null
  platform_product?: LivePeriodPlatformProduct | null
}
export type LiveProductPeriodSearchResult = {
  monitor_id: string
  monitor_name: string
  total: number
  items: LiveProductPeriodSearchItem[]
}
export type LiveCrossSessionMergeSource = {
  period_id: string
  session_id: string
  session_started: number
  promotion_id: string
  product_name: string
  started: number
  ended: number | null
  duration_seconds: number
}
export type LiveCrossSessionMergeClip = {
  id: string
  monitor_id: string
  product_name: string
  promotion_id: string
  source_periods: LiveCrossSessionMergeSource[]
  path: string
  status: string
  project_status: LiveClipProjectStatus | null
  size_bytes: number
  duration_us: number | null
  asset_id: string | null
  import_job_id: string | null
  error: string
  created: number
  job?: { id: string; state: string; progress: number } | null
}
export type LiveCrossSessionMergeListResult = {
  monitor_id: string
  monitor_name: string
  items: LiveCrossSessionMergeClip[]
}
export type LiveCrossSessionMergeMissingSource = LivePeriodSource & {
  period_id: string
  session_id: string
  session_started: number
  period_started: number
  product_name: string
}
export type LiveCrossSessionMergeResult =
  | Job
  | { state: 'confirmation_required'; missing_sources: LiveCrossSessionMergeMissingSource[]; available_count: number }
  | { state: 'noop'; message: string }
export type LivePeriodSearchParams = {
  keyword?: string
  days?: number | null
  min_duration_seconds?: number
  only_available?: boolean
  sort?: 'time_desc' | 'time_asc' | 'duration_desc'
  limit?: number
  offset?: number
}
export type LiveCurrentProduct = { promotion_id:string; product_name:string; event_time:number; received_at:number }
export type LiveProductListener = { status:string; detail:string; updated:number; event_count?:number; silent?:boolean; silent_detail?:string }
export type LiveProductCatalogError = { detail:Record<string,unknown>; updated:number }
export type LiveSession = { id:string; status:string; started:number; ended:number|null; end_time_source:'observed'|'recovery_check'|null; segments:LiveSegment[]; product_clips:LiveProductClip[]; product_periods:LiveProductPeriod[]; current_product:LiveCurrentProduct|null; product_events:LiveProductEvent[]; product_listener:LiveProductListener|null; product_catalog_error:LiveProductCatalogError|null }
/** Window list entry: enough for the timeline and attention markers; details are read per selected session. */
export type LiveSessionSummary = { id:string; status:string; started:number; ended:number|null; end_time_source:'observed'|'recovery_check'|null; product_error:boolean }
export type LiveSessionDeleteResult = { deleted_session_id:string; deleted_segments:number; deleted_product_clips:number; deleted_files:number; bytes_reclaimed:number; retained_files:number; cleanup_pending?:string[] }
export type LiveRecordingDatesResult = { monitor_id:string; dates:string[] }
export type LiveMonitorSettings = { auto_record?:boolean; notify_live?:boolean; notify_offline?:boolean; notify_split_complete?:boolean }
export type LiveMonitor = { id:string; url:string; name:string; auto_record:boolean; notify_live:boolean; notify_offline:boolean; notify_split_complete:boolean; record_requested:boolean; record_held:boolean; retry_blocked:boolean; live_state:string; is_live:boolean|null; live_checked:number|null; last_checked:number|null; error:string|null; sessions:LiveSessionSummary[]; product_platform:RoomPlatformBinding|null }

export const liveMonitoringApi = {
  recordingDates: (monitorId: string, window: { start: number; end: number }) =>
    api<LiveRecordingDatesResult>(`/live/monitors/${encodeURIComponent(monitorId)}/recording-dates?window_start=${window.start}&window_end=${window.end}`),
  session: (monitorId: string, sessionId: string) => api<LiveSession | null>(`/live/monitors/${encodeURIComponent(monitorId)}/sessions/${encodeURIComponent(sessionId)}`),
  retryProductListener: (monitorId: string, sessionId: string) => api<{session_id:string;state:'retrying'}>(`/live/monitors/${encodeURIComponent(monitorId)}/sessions/${encodeURIComponent(sessionId)}/product-listener/retry`,'POST'),
  deleteSession: (monitorId: string, sessionId: string) => api<LiveSessionDeleteResult>(`/live/monitors/${encodeURIComponent(monitorId)}/sessions/${encodeURIComponent(sessionId)}`,'DELETE'),
  list: (window: { start: number; end: number; includeEndRecording: boolean }) => api<LiveMonitor[]>(`/live/monitors?window_start=${window.start}&window_end=${window.end}&include_end_recording=${window.includeEndRecording}`),
  create: (url:string,name:string,productPlatform:RoomPlatformBinding|null) =>
    api<LiveMonitor>('/live/monitors','POST',{url,name,product_platform:productPlatform}),
  setProductPlatform: (id:string,binding:RoomPlatformBinding|null) =>
    api<LiveMonitor>(`/live/monitors/${encodeURIComponent(id)}/product-platform`,'PATCH',{binding}),
  updateSettings: (id:string,settings:LiveMonitorSettings) => api<LiveMonitor>(`/live/monitors/${encodeURIComponent(id)}`,'PATCH',settings),
  setRecording: (id:string,action:'start'|'stop') => api<LiveMonitor>(`/live/monitors/${encodeURIComponent(id)}/recording`,'POST',{action}),
  remove: (id:string) => api<{deleted_monitor_id:string;recordings_retained:boolean}>(`/live/monitors/${encodeURIComponent(id)}`,'DELETE'),
  openSegment: (id:string,reveal=false) => api<{opened:boolean;revealed:boolean;path:string}>(`/live/segments/${encodeURIComponent(id)}/open`,'POST',{reveal}),
  importProductClip: (id:string, options?: LiveProductClipImportOptions) =>
    api<Job|{asset_id:string;state:'imported'}>(
      `/live/product-clips/${encodeURIComponent(id)}/import`,
      'POST',
      options?.autoFinecut
        ? { auto_finecut: true }
        : options?.autoRoughcut
          ? { auto_roughcut: true }
          : undefined,
    ),
  batchImportProductClips: (clipIds: string[], options?: LiveProductClipImportOptions) =>
    api<LiveProductClipBatchImportResult>(
      '/live/product-clips/batch-import',
      'POST',
      { clip_ids: clipIds, auto_roughcut: Boolean(options?.autoRoughcut) },
    ),
  openProductClip: (id:string,reveal=false) => api<{opened:boolean;revealed:boolean;path:string}>(`/live/product-clips/${encodeURIComponent(id)}/open`,'POST',{reveal}),
  deleteProductClip: (id:string) => api<{deleted_clip_id:string;file_deleted:boolean;project_file_retained:boolean}>(`/live/product-clips/${encodeURIComponent(id)}`,'DELETE'),
  splitPeriod: (id:string, confirmedMissingSegmentIds:string[] = [], range?: {start:number; end:number}) => api<LiveSplitResult>(`/live/product-periods/${encodeURIComponent(id)}/product-clips`,'POST',{confirmed_missing_segment_ids:confirmedMissingSegmentIds, ...(range || {})}),
  mergePeriods: (sessionId:string, periodIds:string[], confirmedMissingSources:string[] = []) => api<LiveMergeResult>(`/live/sessions/${encodeURIComponent(sessionId)}/product-clips/merge`,'POST',{period_ids:periodIds,confirmed_missing_sources:confirmedMissingSources}),
  searchPeriods: (monitorId: string, params: LivePeriodSearchParams = {}) => {
    const query = new URLSearchParams()
    if (params.keyword?.trim()) query.set('keyword', params.keyword.trim())
    if (params.days != null) query.set('days', String(params.days))
    if (params.min_duration_seconds) query.set('min_duration_seconds', String(params.min_duration_seconds))
    if (params.only_available) query.set('only_available', 'true')
    if (params.sort) query.set('sort', params.sort)
    if (params.limit != null) query.set('limit', String(params.limit))
    if (params.offset) query.set('offset', String(params.offset))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return api<LiveProductPeriodSearchResult>(`/live/monitors/${encodeURIComponent(monitorId)}/product-periods/search${suffix}`)
  },
  listCrossSessionMerges: (monitorId: string) =>
    api<LiveCrossSessionMergeListResult>(`/live/monitors/${encodeURIComponent(monitorId)}/cross-session-merges`),
  createCrossSessionMerge: (
    monitorId: string,
    periodIds: string[],
    productName: string,
    confirmedMissingSources: string[] = [],
  ) =>
    api<LiveCrossSessionMergeResult>(
      `/live/monitors/${encodeURIComponent(monitorId)}/cross-session-merges`,
      'POST',
      { period_ids: periodIds, product_name: productName, confirmed_missing_sources: confirmedMissingSources },
    ),
}

export async function openLiveProductSearch(monitorId: string): Promise<void> {
  const internals = (window as Window & {
    __TAURI_INTERNALS__?: { invoke: (command: string, args: { monitorId: string }) => Promise<void> }
  }).__TAURI_INTERNALS__
  if (internals) return internals.invoke('open_live_product_search', { monitorId })

  const url = new URL('/live-product-search.html', window.location.href)
  url.searchParams.set('monitor_id', monitorId)
  const popup = window.open(url, 'live-product-search', 'popup,width=1160,height=740')
  if (!popup) throw new Error('浏览器拦截了跨场次商品搜索窗口，请允许弹出式窗口后重试。')
  popup.opener = null
  popup.focus()
}

export async function openProjectInWorkbench(assetId: string): Promise<void> {
  const internals = (window as Window & {
    __TAURI_INTERNALS__?: { invoke: (command: string, args: { assetId: string }) => Promise<void> }
  }).__TAURI_INTERNALS__
  if (internals) return internals.invoke('open_project_in_workbench', { assetId })

  const url = new URL(`/#/projects/${encodeURIComponent(assetId)}/edit`, window.location.href)
  window.open(url, '_blank', 'noopener')
}
