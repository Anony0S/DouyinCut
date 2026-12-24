import { api } from '../api'

export const ACCOUNT_COLOR_PALETTE = [
  { value: '#3b82f6', label: '晴空蓝' },
  { value: '#10b981', label: '翡翠绿' },
  { value: '#f59e0b', label: '琥珀橙' },
  { value: '#8b5cf6', label: '紫罗兰' },
  { value: '#ec4899', label: '玫红粉' },
  { value: '#06b6d4', label: '湖水青' },
  { value: '#ef4444', label: '珊瑚红' },
  { value: '#6366f1', label: '靛青蓝' },
] as const

export type PublishMonitorOption = {
  id: string
  name: string
  live_state: string
}

export type PublishAccount = {
  id: string
  name: string
  color: string
  monitor_ids: string[]
  monitor_names: string[]
  created: number
  updated: number
}

export type PublishFolder = {
  id: string
  name: string
  path: string
  exists: boolean
  default_account_id: string | null
  default_account_name: string | null
  default_monitor_id: string | null
  default_monitor_name: string | null
  video_count: number
  created: number
  updated: number
}

export type PublishAccountMatchSource = 'monitor' | 'folder_monitor' | 'folder' | 'none'

export type PublishProductCartPlatform = 'xingdongli' | 'xingdou' | 'daduoduo' | 'douyin_live'

export type PublishProductCart = {
  platform: PublishProductCartPlatform | null
  platform_label: string
  product_id: string
  promotion_url: string
  matched_title: string
}

export type PublishTitleSuggestion = {
  title: string
  body?: string
  hashtags: string[]
}

export type PublishTitleSuggestionsResponse = {
  file_key: string
  suggestions: PublishTitleSuggestion[]
  updated: number
  cached: boolean
}

export function formatTitleSuggestionFullText(suggestion: PublishTitleSuggestion): string {
  const title = (suggestion.title || '').trim()
  const body = (suggestion.body || '').trim()
  const tags = (suggestion.hashtags || [])
    .map(tag => String(tag || '').trim())
    .filter(Boolean)
    .map(tag => (tag.startsWith('#') ? tag : `#${tag}`))
  const tagLine = tags.join(' ')
  if (body) {
    return [title, body, tagLine].filter(Boolean).join('\n')
  }
  if (!tagLine) return title
  return title ? `${title} ${tagLine}` : tagLine
}

export function formatPublishDuration(us: number): string {
  const seconds = Math.max(0, Math.round(us / 1_000_000))
  return [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, '0')).join(':')
}

export type PublishVideoStatus = 'pending' | 'published' | 'discarded'

export type PublishVideo = {
  file_key: string
  path: string
  filename: string
  relative_path: string
  size_bytes: number
  modified_at: number
  folder_id: string
  folder_name: string
  finecut_session?: string | null
  finecut_version?: string | null
  finecut_angle?: string | null
  recommended_title?: string | null
  recommended_body?: string | null
  recommended_hashtags?: string[]
  matched_draft: boolean
  draft_name: string | null
  asset_id: string | null
  plan_id: string | null
  revision: number | null
  product_name: string | null
  product_cart: PublishProductCart | null
  title_suggestions: PublishTitleSuggestion[]
  title_suggestions_updated: number | null
  monitor_id: string | null
  monitor_name: string | null
  cover_id: string | null
  cover_url: string | null
  cover_path: string | null
  draft_duration_us: number | null
  matched_account_id: string | null
  matched_account_name: string | null
  matched_account_color: string | null
  candidate_account_ids: string[]
  account_match_source: PublishAccountMatchSource
  status: PublishVideoStatus
  reexported_after_publish: boolean
  published_account_id: string | null
  published_account_name: string | null
  published_account_color: string | null
  published_at: number | null
  discarded_at?: number | null
}

export type FinecutIssue = {session:string; version:string; product:string; revision:number; angle:string}

export type PublishOverview = {
  finecut_issues?: FinecutIssue[]
  accounts: PublishAccount[]
  folders: PublishFolder[]
  monitors: PublishMonitorOption[]
  videos: PublishVideo[]
  scanned_at: number
}

export type PublishAccountDraft = {
  name: string
  monitor_ids: string[]
  color?: string
}

export type PublishFolderDraft = {
  path: string
  name: string
  default_account_id: string | null
  default_monitor_id: string | null
}

type TauriInvoke = (command: string, args?: Record<string, unknown>) => Promise<unknown>

function tauriInvoke(): TauriInvoke | undefined {
  return (window as Window & { __TAURI_INTERNALS__?: { invoke?: TauriInvoke } })
    .__TAURI_INTERNALS__?.invoke
}

export function hasNativePublishBridge(): boolean {
  return typeof tauriInvoke() === 'function'
}

export type AssistantActionResult = {
  ok: boolean
  message?: string
  reason?: string
}

export async function openDouyinCreatorWindow(
  accountId: string,
  accountName: string,
  videoKey?: string | null,
): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) {
    throw new Error('多账号抖音创作者窗口仅在 Windows 桌面端可用')
  }
  await invoke('open_douyin_creator_window', {
    accountId,
    accountName,
    videoKey: videoKey || null,
  })
}

export async function resetDouyinCreatorProfile(accountId: string): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  await invoke('reset_douyin_creator_profile', { accountId })
}

export async function setCreatorAssistantCollapsed(collapsed: boolean): Promise<boolean> {
  const invoke = tauriInvoke()
  if (!invoke) return collapsed
  return Boolean(await invoke('creator_assistant_set_collapsed', { collapsed }))
}

export async function notifyPublishUpdated(): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  try {
    await invoke('creator_assistant_notify_updated')
  } catch { /* Ignore if main window is hidden/closing. */ }
}

export async function injectCreatorVideo(path: string): Promise<AssistantActionResult> {
  const invoke = tauriInvoke()
  if (!invoke) return { ok: false, reason: '请在 Windows 桌面端发布窗口中使用一键选入视频。' }
  return (await invoke('creator_assistant_inject_video', { path })) as AssistantActionResult
}

export async function pickPublishFolder(): Promise<string | null> {
  const invoke = tauriInvoke()
  if (!invoke) {
    throw new Error('目录选择器仅在 Windows 桌面端可用，请手动输入文件夹绝对路径')
  }
  const selected = await invoke('pick_publish_folder')
  return typeof selected === 'string' && selected.trim() ? selected : null
}

export const publishApi = {
  overview: () => api<PublishOverview>('/publish/overview'),
  createAccount: (draft: PublishAccountDraft) => api<PublishAccount>('/publish/accounts', 'POST', draft),
  updateAccount: (id: string, draft: PublishAccountDraft) =>
    api<PublishAccount>(`/publish/accounts/${encodeURIComponent(id)}`, 'PATCH', draft),
  deleteAccount: (id: string) =>
    api<{ deleted: boolean; id: string }>(`/publish/accounts/${encodeURIComponent(id)}`, 'DELETE'),
  createFolder: (draft: PublishFolderDraft) => api<PublishFolder>('/publish/folders', 'POST', draft),
  updateFolder: (id: string, draft: PublishFolderDraft) =>
    api<PublishFolder>(`/publish/folders/${encodeURIComponent(id)}`, 'PATCH', draft),
  deleteFolder: (id: string) =>
    api<{ deleted: boolean; id: string }>(`/publish/folders/${encodeURIComponent(id)}`, 'DELETE'),
  setVideoStatus: (path: string, status: PublishVideoStatus, accountId?: string | null) =>
    api<{ file_key: string; status: PublishVideoStatus }>('/publish/videos/status', 'PATCH', {
      path,
      status,
      account_id: accountId || null,
    }),
  openVideo: (path: string, reveal = true) =>
    api<{ opened: boolean; path: string }>('/publish/videos/open', 'POST', { path, reveal }),
  generateTitleSuggestions: (path: string, refresh = false) =>
    api<PublishTitleSuggestionsResponse>('/publish/videos/title-suggestions', 'POST', { path, refresh }),
  resolveProductLink: (path: string, refresh = false) =>
    api<{ file_key: string; product_cart: PublishProductCart | null; cached: boolean }>('/publish/videos/product-link', 'POST', {
      path,
      refresh,
    }),
}
