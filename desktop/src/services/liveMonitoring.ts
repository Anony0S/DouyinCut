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
export type LiveProductClip = { id:string; segment_id:string; segment_index:number; period_id:string; promotion_id:string; product_name:string; start:number; end:number; path:string; status:string; project_status:LiveClipProjectStatus|null; size_bytes:number; duration_us:number|null; asset_id:string|null; import_job_id:string|null; error:string; clip_kind:'single'|'merged'; source_periods:LiveProductClipSource[] }
export type LiveMergeResult = Job | {state:'confirmation_required';missing_sources:Array<LivePeriodSource & {period_id:string}>;available_count:number} | {state:'noop';message:string}
export type LiveCurrentProduct = { promotion_id:string; product_name:string; event_time:number; received_at:number }
export type LiveProductListener = { status:string; detail:string; updated:number; event_count?:number; silent?:boolean; silent_detail?:string }
export type LiveProductCatalogError = { detail:Record<string,unknown>; updated:number }
export type LiveSession = { id:string; status:string; started:number; ended:number|null; end_time_source:'observed'|'recovery_check'|null; segments:LiveSegment[]; product_clips:LiveProductClip[]; product_periods:LiveProductPeriod[]; current_product:LiveCurrentProduct|null; product_events:LiveProductEvent[]; product_listener:LiveProductListener|null; product_catalog_error:LiveProductCatalogError|null }
/** Window list entry: enough for the timeline and attention markers; details are read per selected session. */
export type LiveSessionSummary = { id:string; status:string; started:number; ended:number|null; end_time_source:'observed'|'recovery_check'|null; product_error:boolean }
export type LiveSessionDeleteResult = { deleted_session_id:string; deleted_segments:number; deleted_product_clips:number; deleted_files:number; bytes_reclaimed:number; retained_files:number; cleanup_pending?:string[] }
export type LiveMonitorSettings = { auto_record?:boolean; notify_live?:boolean; notify_offline?:boolean; notify_split_complete?:boolean }
export type LiveMonitor = { id:string; url:string; name:string; auto_record:boolean; notify_live:boolean; notify_offline:boolean; notify_split_complete:boolean; record_requested:boolean; record_held:boolean; retry_blocked:boolean; live_state:string; is_live:boolean|null; live_checked:number|null; last_checked:number|null; error:string|null; sessions:LiveSessionSummary[]; product_platform:RoomPlatformBinding|null }

export const liveMonitoringApi = {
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
  importProductClip: (id:string) => api<Job|{asset_id:string;state:'imported'}>(`/live/product-clips/${encodeURIComponent(id)}/import`,'POST'),
  openProductClip: (id:string,reveal=false) => api<{opened:boolean;revealed:boolean;path:string}>(`/live/product-clips/${encodeURIComponent(id)}/open`,'POST',{reveal}),
  deleteProductClip: (id:string) => api<{deleted_clip_id:string;file_deleted:boolean;project_file_retained:boolean}>(`/live/product-clips/${encodeURIComponent(id)}`,'DELETE'),
  splitPeriod: (id:string, confirmedMissingSegmentIds:string[] = [], range?: {start:number; end:number}) => api<LiveSplitResult>(`/live/product-periods/${encodeURIComponent(id)}/product-clips`,'POST',{confirmed_missing_segment_ids:confirmedMissingSegmentIds, ...(range || {})}),
  mergePeriods: (sessionId:string, periodIds:string[], confirmedMissingSources:string[] = []) => api<LiveMergeResult>(`/live/sessions/${encodeURIComponent(sessionId)}/product-clips/merge`,'POST',{period_ids:periodIds,confirmed_missing_sources:confirmedMissingSources}),
}
