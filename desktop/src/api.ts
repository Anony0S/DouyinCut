export type Asset = { id: string; name: string; path: string; duration_us: number; width: number; height: number; has_audio?: boolean; video_start_us?: number; audio_start_us?: number }
export type Product = { id: string; name: string; variant: string; confirmed: boolean }
export type Candidate = { id: string; source_asset_id: string; product_id: string; start_us: number; end_us: number; tags: string[]; reason: string; evidence: string; quality: number }
export type Clip = { source_asset_id: string; source_start_us: number; source_end_us: number; timeline_start_us: number; candidate_id: string; audio_gain_db: number }
export type Plan = { id: string; revision: number; product_id: string; target_duration_us: number; clips: Clip[]; subtitles: {start_us: number; end_us: number; text: string}[]; canvas: {width: number; height: number; fps: number}; status: string; prompt_name?: string; instructions: string; warnings: string[]; schema_version: '1.0' }
export type Job = { id: string; kind: string; state: string; progress: number; error: string | null; result: Record<string, unknown> | null; payload?: Record<string, unknown>; attempts?: number; has_error_detail?: boolean; created: number; updated: number }
export type EnrichedJob = Job & { asset_id: string | null; display_title: string }
export type ProjectPrimaryJob = { id: string; kind: string; state: string; progress: number; error: string | null; attempts: number; has_error_detail: boolean; created: number; updated: number }
export type PendingImportJob = ProjectPrimaryJob & { product_name: string; filename: string; source_monitor_id: string | null; source_monitor_name: string | null; auto_roughcut: boolean }
export type ProjectStatusCounts = { all: number; processing: number; attention: number; paused: number; failed: number; pending: number; completed: number; cancelled: number }
export type JobSummary = { active: number; total: number; updated_at: number; attention: number; live_clips_active: number; live_clips_attention: number }
export type JobErrorDetail = { summary?: string | null; error_source?: 'transport' | 'http_response' | 'response_validation'; exception_type?: string; stage?: string; endpoint?: string; model?: string | null; http_status?: number | null; request_id?: string | null; content_type?: string | null; request_method?: string | null; request_headers?: Record<string,string> | null; request_body?: string | null; reason?: string | null; response_body?: string | null }
export type Artifact = { id: string; plan_id: string; revision: number; format: string; path: string; video_path: string; duration_us: number }
export type CloudConfig = { region: 'cn'; base_url: string; planner_model: string; image_base_url: string; image_model: string; image_timeout_seconds: number; asr_base_url: string; asr_model: string; asr_timeout_seconds: number; asr_concurrency: number; oss_endpoint: string; oss_bucket: string; chat_timeout_seconds: number }

export type ProjectDraft = { product_name: string; prompt_id?: string | null; prompt_name?: string; instructions: string; supplement?: string; target_duration_us: number; duration_tolerance_us: number }
export type VideoProject = {
  id: string; name: string; product_name: string; duration_us: number; width: number; height: number; status: string; created_at: number; updated_at: number;
  plan_id: string | null; output_duration_us: number | null;
  source_monitor_id: string | null; source_monitor_name: string | null;
  latest_cover_id: string | null; plan_count: number; latest_plan_prompt_name: string;
  has_jianying_draft: boolean; task_count: number; primary_job: ProjectPrimaryJob | null;
}
export type ProjectPage = { items: VideoProject[]; total: number; page: number; page_size: number; pages: number; status_counts: ProjectStatusCounts; pending_imports: PendingImportJob[] }
export type ProjectDetail = { asset: Asset; draft: ProjectDraft; plans: Plan[]; candidates: Candidate[]; artifacts: Artifact[]; jobs: Job[]; latest_analysis: Job | null }

declare global {
  var __DOUYINCUT_SESSION_TOKEN__: string | undefined
}

const sessionToken = globalThis.__DOUYINCUT_SESSION_TOKEN__ || import.meta.env.VITE_SESSION_TOKEN || ''
delete globalThis.__DOUYINCUT_SESSION_TOKEN__

type DouyinLoginOutcome = { state: 'saved'; preview: string } | { state: 'cancelled' }

export function scanDouyinLogin(): Promise<DouyinLoginOutcome> {
  const internals = (window as Window & {
    __TAURI_INTERNALS__?: { invoke: (command: string, args: Record<string, unknown>) => Promise<DouyinLoginOutcome> }
  }).__TAURI_INTERNALS__
  if (!internals) return Promise.reject(new Error('请在 Windows 桌面应用中使用扫码登录'))
  return internals.invoke('scan_douyin_login', { sessionToken })
}

export function apiRequest(path: string, options: RequestInit = {}): Promise<Response> {
  const headers = new Headers(options.headers)
  if (sessionToken) headers.set('X-Session-Token', sessionToken)
  return fetch(`/api/v1${path}`, { ...options, headers, credentials: 'include' })
}

export class ApiError extends Error {
  status: number
  code: string | undefined
  constructor(message: string, status: number, code?: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
  }
}

export async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  return apiJson<T>(path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
}

async function readJsonSafely(response: Response): Promise<{ ok: true; data: unknown } | { ok: false; text: string }> {
  const text = await response.text()
  if (!text.trim()) return { ok: false, text: '' }
  try {
    return { ok: true, data: JSON.parse(text) }
  } catch {
    return { ok: false, text }
  }
}

export async function apiJson<T>(path: string, options: RequestInit): Promise<T> {
  const response = await apiRequest(path, options)
  const parsed = await readJsonSafely(response)
  if (!response.ok) {
    const detail = parsed.ok && typeof parsed.data === 'object' && parsed.data !== null
      ? (parsed.data as { detail?: unknown }).detail
      : undefined
    const detailObj = typeof detail === 'object' && detail !== null ? detail as { message?: unknown; code?: unknown } : null
    const message = typeof detail === 'string'
      ? detail
      : typeof detailObj?.message === 'string'
        ? detailObj.message
        : response.status >= 500
          ? `本地服务返回异常（HTTP ${response.status}），请查看运行日志或稍后重试`
          : '参数无效，请检查输入'
    throw new ApiError(message, response.status, typeof detailObj?.code === 'string' ? detailObj.code : undefined)
  }
  if (!parsed.ok) {
    throw new ApiError(`本地服务返回了无法解析的响应（HTTP ${response.status}）`, response.status)
  }
  return parsed.data as T
}

export async function uploadVideo(file: File, options?: { purpose?: 'project' | 'finecut' }): Promise<Job> {
  const query = new URLSearchParams({ filename: file.name })
  if (options?.purpose === 'finecut') query.set('purpose', 'finecut')
  const response = await apiRequest(`/assets/upload?${query.toString()}`, {
    method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file,
  })
  const parsed = await readJsonSafely(response)
  if (!response.ok) {
    const detail = parsed.ok && typeof parsed.data === 'object' && parsed.data !== null
      ? (parsed.data as { detail?: unknown }).detail
      : undefined
    throw new ApiError(
      typeof detail === 'string'
        ? detail
        : response.status >= 500
          ? `视频导入失败（HTTP ${response.status}），请查看运行日志或稍后重试`
          : '视频导入失败',
      response.status,
    )
  }
  if (!parsed.ok) {
    throw new ApiError(`视频导入返回了无法解析的响应（HTTP ${response.status}）`, response.status)
  }
  return parsed.data as Job
}

export const seconds = (us: number) => (us / 1_000_000).toFixed(1)
export const duration = (us: number) => `${Math.floor(us / 60_000_000)}:${String(Math.floor(us / 1_000_000) % 60).padStart(2, '0')}`
