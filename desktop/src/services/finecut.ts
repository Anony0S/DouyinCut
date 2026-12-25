import { api, apiJson, type Job } from '../api'

export type Source = { confirmed?: boolean; id: string; start: number; end: number }

export type Brief = {
  provider_id?: string
  model_id: string
  product: string
  facts: string
  instructions: string
  sources: Source[]
  music: string
  track: string
  music_dir: string
  count: number
  target_duration: number
  duration_tolerance: number
  base: string
  target: string
  position: number
  session: string
  skills?: string[]
  skip_product_check?: boolean
  allow_duration_overflow?: boolean
}

export type SkillCategory = 'editing' | 'cover' | 'copy'

export type FinecutSkill = {
  id: string
  name: string
  category: SkillCategory
  category_label?: string
  description: string
  body: string
  default: boolean
  ai_cover_prompt?: string
  is_builtin: boolean
  is_override: boolean
  tags?: string[]
}

export type FinecutSkillUpsert = {
  name: string
  category: SkillCategory
  description: string
  body: string
  default?: boolean
  ai_cover_prompt?: string
  tags?: string[]
}

export type FinecutSkillsResponse = {
  skills: FinecutSkill[]
  active_default_ids: string[]
  categories: Array<{ id: SkillCategory; label: string }>
}

export type FinecutToolInfo = {
  name: string
  label: string
  kind: 'inspect' | 'action'
  description: string
}

export type DefaultFinecutMusic = 'auto' | 'pulse' | 'breeze' | 'none'

export type FinecutSettings = {
  music_dir: string
  export_dir?: string
  default_target_duration?: number
  default_duration_tolerance?: number
  default_count?: number
  default_music?: DefaultFinecutMusic
  default_instructions?: string
  ai_cover_enabled?: boolean
  ai_cover_prompt?: string
  default_skills?: string[]
  image_model_ready?: boolean
  image_model_name?: string
}

export type FinecutSettingsUpdate = {
  music_dir?: string
  export_dir?: string
  default_target_duration?: number
  default_duration_tolerance?: number
  default_count?: number
  default_music?: DefaultFinecutMusic
  default_instructions?: string
  ai_cover_enabled?: boolean
  ai_cover_prompt?: string
  default_skills?: string[]
}

export type ExportVersionResult = {
  version: string
  directory: string
  video: string
  cover: string
  opened: boolean
}

export type LibraryTrack = {
  id: string
  name: string
  filename?: string
  path?: string
  duration_ms?: number
  duration?: number
  loudness_lufs?: number | null
  lufs?: number | null
  rms_db?: number | null
  mood?: string
  bpm?: number | null
  size_bytes?: number
}

export type MusicLibraryScanResult = {
  directory: string
  tracks: LibraryTrack[]
}

export type Session = {
  id: string
  product: string
  created: number
  updated?: number
  state: string
  asset_id?: string
  source_name?: string
  source_count?: number
  work_count?: number
  version_count?: number
  approved_count?: number
  duration_ms?: number | null
  cover_version_id?: string
  has_question?: boolean
}

export type Usage = {
  stage: string
  cached: boolean
  seconds?: number
  ms: number
  input?: number
  output?: number
  request_bytes?: number
  images?: number
  videos?: number
}

export type ToolTrace = {
  tool: 'search_speech' | 'browse_contact_sheet' | 'inspect_action_strip' | 'preview_scene_frame' | string
  summary: string
  args?: Record<string, unknown>
  ms: number
  cached?: boolean
  ok?: boolean
}

export type Run = Job & {
  request: Brief
  history: {
    events?: { label: string; time: number }[]
    tool_traces?: ToolTrace[]
    question?: string
    reply_summary?: string
    confirm_action?: 'skip_product_check' | 'allow_duration_overflow' | string
    overflow_duration_s?: number
    max_duration_s?: number
    issues?: string[]
    usage?: Usage[]
  }
}

export type Finding = {
  level: string
  where: string
  observation: string
  remedy: string
}

export type Review = {
  summary: string
  verdict: string
  findings: Finding[]
  can_inspect_video?: boolean
  can_inspect_audio?: boolean
  heard_opening?: string
  heard_ending?: string
}

export type CleanBox = {
  x: number
  y: number
  w: number
  h: number
  mode?: 'delogo' | 'blur'
}

export type Shot = {
  source: number
  start: number
  focus?: number
  focus_x?: number
  focus_y?: number
  zoom?: number
  push_in?: number
  tag?: string | null
  clean_boxes?: CleanBox[]
}

export type SubShot = {
  offset_ms: number
  shot: Shot
}

export type TimedCaption = {
  start_ms: number
  end_ms?: number | null
  text: string
}

export type SceneLayout = 'single' | 'split_2' | 'split_3' | 'editorial_card' | 'pip'

export type Scene = {
  duration: number
  layout?: SceneLayout
  panels: Shot[]
  sub_shots?: SubShot[]
  voice: Shot | null
  caption: string | null
  captions?: TimedCaption[]
  badge?: string | null
  editorial_title?: string | null
  line?: 'upper' | 'middle' | 'lower'
  evidence: string
  locked?: boolean
}

export type Cover = {
  title: string
  headline?: string | null
  brand_kicker?: string | null
  subheadline?: string | null
  caption_note?: string | null
  line?: 'upper' | 'lower'
  shot?: Shot
}

export type Cut = {
  angle: string
  title: string
  publish_title?: string
  publish_body?: string
  hashtags?: string[]
  music: string
  changes: string
  alternatives: string[]
  cover: Cover
  scenes: Scene[]
}

export type EvidenceStatus = 'approved' | 'manual_confirmed' | 'needs_confirmation' | 'invalid'

export type Version = {
  id: string
  work: string
  job: string
  revision: number
  base: string
  position: number
  moved: boolean
  warnings?: string[]
  duration: number
  approved: boolean
  manual_confirmed?: boolean
  manual_confirmed_at?: number
  evidence_status?: EvidenceStatus
  repair_stop_reason?: string
  evidence_gap?: string
  product: string
  reviews: Review[]
  video: string
  cover: string
  cut: Cut
}

export type SourceInfo = {
  name: string
  duration_us: number
  available: boolean
  has_audio?: boolean
  has_transcript?: boolean
}

export type Detail = {
  jobs: Run[]
  versions: Version[]
  source_info?: Record<string, SourceInfo>
  handed_off?: string[]
}

export type TimelineScene = {
  index: number
  scene: Scene
  start: number
  end: number
}

const TOOL_LABELS: Record<string, string> = {
  search_speech: '检索原话',
  browse_contact_sheet: '4×4看片',
  inspect_action_strip: '连续动作条',
  preview_scene_frame: '构图自检',
  load_skill: '加载技能',
  update_cover: '更新封面',
  redraw_cover_backdrop: '重绘底图',
  update_publish_copy: '修改发布文案',
  edit_scene_subtitles: '修改分镜字幕',
  edit_scene_visuals: '替换分镜画面',
  change_music: '切换配乐',
  recompose_full_cut: '重剪整片',
}

export function toolTraceLabel(tool: string): string {
  return TOOL_LABELS[tool] || tool
}

export function sceneLayoutLabel(layout: string | undefined, panelCount = 1): string {
  if (layout === 'split_2') return '双分屏'
  if (layout === 'split_3') return '三分屏'
  if (layout === 'editorial_card') return '留白对照卡'
  if (layout === 'pip') return '画中画'
  if (panelCount > 1) return `${panelCount} 分屏`
  return '单画面'
}

export function sceneCaptionTexts(scene: Scene): string[] {
  if (scene.captions?.length) {
    return scene.captions.map((c) => c.text).filter(Boolean)
  }
  return scene.caption ? [scene.caption] : []
}

export function publishTitleOf(cut: Cut | undefined | null): string {
  if (!cut) return ''
  return (cut.publish_title || cut.title || '').trim()
}

export function formatPublishBodyAndTags(cut: Cut | undefined | null): string {
  if (!cut) return ''
  const body = (cut.publish_body || '').trim()
  const tags = (cut.hashtags || []).map((t) => t.trim()).filter(Boolean)
  const tagLine = tags.join(' ')
  if (body && tagLine) return `${body}\n${tagLine}`
  return body || tagLine
}

export function formatPublishFullCopy(cut: Cut | undefined | null): string {
  if (!cut) return ''
  const title = publishTitleOf(cut)
  const rest = formatPublishBodyAndTags(cut)
  if (title && rest) return `${title}\n${rest}`
  return title || rest
}

export function libraryTrackDurationMs(track: LibraryTrack): number | null {
  if (typeof track.duration_ms === 'number' && Number.isFinite(track.duration_ms)) {
    return track.duration_ms
  }
  if (typeof track.duration === 'number' && Number.isFinite(track.duration)) {
    return track.duration > 600 ? Math.round(track.duration) : Math.round(track.duration * 1000)
  }
  return null
}

export function libraryTrackLoudness(track: LibraryTrack): number | null {
  const val = track.loudness_lufs ?? track.lufs ?? track.rms_db
  return typeof val === 'number' && Number.isFinite(val) ? val : null
}

export function rangeValue(source: Source, field: 'start' | 'end', seconds: number, durationUs: number) {
  const value = Math.round(seconds * 1000)
  const start = field === 'start' ? value : source.start
  const end = field === 'end' ? value : source.end
  return Number.isSafeInteger(value) && start >= 0 && end - start >= 300 && end <= Math.floor(durationUs / 1000)
    ? value
    : null
}

const COVER_ONLY_RE = /(封面|头图|眉标|主标|副标|角注|底图|cover)/i
const NON_COVER_SCOPE_RE = /(视频|分镜|剪辑|节奏|转场|字幕|口播|原声|旁白|配乐|背景音|音乐|bgm|时长|片头|片尾|开头|结尾|分屏|画中画|对照卡|补镜|推近|拉远|发布标题|发布文案|正文|话题|#|成片|多加|删掉.*段|去掉.*段)/i
const COVER_REDRAW_RE = /(重绘|重新生图|底图|封面背景|重画背景)/i
const COVER_CONTENT_CHANGE_RE = /(标题|文案|主标|副标|眉标|角注|改字|文字|换帧|换一帧|换镜头|换个画面|换画面|换动作|换姿势|毫秒|改成|换成)/i

export function inferRevisionScope(
  message: string,
  hasMusicChange: boolean,
  canRedrawCover = false,
): 'agent' | 'all' | 'music' | 'cover' | 'cover_redraw' {
  const msg = message.trim()
  if (hasMusicChange) return msg ? 'agent' : 'music'
  if (!msg) return 'agent'
  if (!COVER_ONLY_RE.test(msg) || NON_COVER_SCOPE_RE.test(msg)) return 'agent'
  if (canRedrawCover && COVER_REDRAW_RE.test(msg) && !COVER_CONTENT_CHANGE_RE.test(msg)) {
    return 'cover_redraw'
  }
  return 'cover'
}

export function revisionBrief(
  parent: Brief,
  version: string,
  position: number,
  scope: string,
  music: string,
  message: string,
  track = '',
): Brief {
  // Default free-form revisions keep existing music unless the user explicitly picked a new track.
  const song =
    scope === 'music'
      ? music
      : scope === 'all' || scope === 'agent'
        ? (music && music !== 'keep' ? music : 'keep')
        : 'keep'
  const nextTrack =
    song === 'library'
      ? track
      : song === 'keep'
        ? (parent.track || '')
        : ''
  return {
    ...parent,
    music_dir: parent.music_dir || '',
    target_duration: parent.target_duration || 60,
    duration_tolerance: parent.duration_tolerance ?? 15,
    provider_id: parent.provider_id || '',
    count: 1,
    base: version,
    position,
    target: scope,
    music: song,
    track: nextTrack,
    instructions: message.trim(),
  }
}

export function blank(): Brief {
  return {
    provider_id: '',
    model_id: '',
    product: '',
    facts: '',
    instructions: '',
    sources: [],
    music: 'auto',
    track: '',
    music_dir: '',
    count: 1,
    target_duration: 60,
    duration_tolerance: 15,
    base: '',
    target: 'all',
    position: 0,
    session: '',
    skills: [],
  }
}

/** 30fps frame-aligned scene timeline matching backend protocol.py:timeline(). */
export function sceneTimeline(scenes: Scene[] | undefined): TimelineScene[] {
  if (!scenes?.length) return []
  let cursor = 0
  return scenes.map((scene, index) => {
    const start = Math.round((cursor * 1000) / 30)
    cursor += Math.round((scene.duration * 30) / 1000)
    const end = Math.round((cursor * 1000) / 30)
    return { index, scene, start, end }
  })
}

export function activeSceneAt(scenes: Scene[] | undefined, positionMs: number): TimelineScene | null {
  const items = sceneTimeline(scenes)
  if (!items.length) return null
  const clamped = Math.max(0, Math.round(positionMs))
  return items.find((item) => clamped >= item.start && clamped < item.end) || items[items.length - 1]
}

export function compareBaseVersion(versions: Version[], current: Version | null): Version | null {
  if (!current || !versions.length) return null
  if (current.base) {
    const exact = versions.find((item) => item.id === current.base)
    if (exact && exact.id !== current.id) return exact
  }
  const index = versions.findIndex((item) => item.id === current.id)
  return index > 0 ? versions[index - 1] : null
}

export function formatMillis(ms: number): string {
  const sec = Math.max(0, Math.floor((Number.isFinite(ms) ? ms : 0) / 1000))
  const min = Math.floor(sec / 60)
  return `${String(min).padStart(2, '0')}:${String(sec % 60).padStart(2, '0')}`
}

const MEDIA_GAP_PATTERN = /未收到可播放|没有可播放的混音成片|没有可检查的动态画面|无法检查.*(?:成片|音轨|视频)|未读取到视频|补交.*混音成片/

export function versionEvidenceStatus(version: Version | null | undefined): EvidenceStatus {
  if (!version) return 'invalid'
  if (
    version.evidence_status === 'approved' ||
    version.evidence_status === 'manual_confirmed' ||
    version.evidence_status === 'needs_confirmation' ||
    version.evidence_status === 'invalid'
  ) {
    return version.evidence_status
  }
  if (version.manual_confirmed) return 'manual_confirmed'
  if (version.approved && !version.evidence_gap) return 'approved'
  return 'needs_confirmation'
}

export function reviewDiagnosis(version: Version | null) {
  if (!version) {
    return { kind: 'blocked' as const, title: '', detail: '', repairCount: 0 }
  }
  const rounds = version.reviews?.length || 0
  const repairCount = Math.max(0, rounds - 1)
  const last = rounds ? version.reviews[rounds - 1] : null
  const status = versionEvidenceStatus(version)
  if (status === 'invalid') {
    return {
      kind: 'blocked' as const,
      title: '历史版本核验记录已失效，需生成新版本',
      detail: '该历史版本缺少当前本机核验记录，无法人工确认或交给发布助手；仍可预览、基于本版修改生成新版，或在文件完整时导出。',
      repairCount,
    }
  }
  if (status === 'manual_confirmed') {
    return {
      kind: 'approved' as const,
      title: '已人工核实确认 · 可交给发布助手',
      detail: '你已人工核实本版 9:16 成片与 3:4 封面内容并确认放行，历史审片与核验记录已保留供追溯。',
      repairCount,
    }
  }
  if (version.evidence_gap) {
    return {
      kind: 'needs_confirmation' as const,
      title: '本机核验待确认，已停止自动返修和交接',
      detail: version.evidence_gap + ' 若你已人工观看成片和封面确认无误，可直接点击「我已核实，确认放行」解锁交接，或在修改框说明调整。',
      repairCount,
    }
  }
  if (status === 'approved') {
    return {
      kind: 'approved' as const,
      title: rounds
        ? `历史审片已通过（共 ${rounds} 轮，自动返修 ${repairCount} 次）· 可交给发布助手`
        : '本机核验已通过 · 可交给发布助手',
      detail: rounds
        ? '历史版本保留原有审片与核验记录；当前流程采用本机事实、口播与音画校验直出。'
        : '已完成本机事实、口播与音量核验，成片与封面完整，可直接交给发布助手或导出。',
      repairCount,
    }
  }
  const textBlob = last
    ? [last.summary, ...last.findings.map((f) => `${f.observation} ${f.remedy}`)].join(' ')
    : ''
  if (version.repair_stop_reason === 'review_error') {
    return {
      kind: 'needs_confirmation' as const,
      title: '独立审片未完成，当前版本待确认',
      detail: '请核对审片错误和服务商记录。可以只复审本版视频与封面，新请求可能产生费用。',
      repairCount,
    }
  }
  const mediaUnreadable =
    version.repair_stop_reason === 'media_unreadable' ||
    last?.can_inspect_video === false ||
    last?.can_inspect_audio === false ||
    (last?.verdict === '待确认' && MEDIA_GAP_PATTERN.test(textBlob))
  if (mediaUnreadable) {
    return {
      kind: 'media_unreadable' as const,
      title: '审片模型未读取到成片视频/音轨，已停止自动返修并拦截交接',
      detail:
        '系统已发送混音成片（video_url），但当前模型或中转接口返回 HTTP 200 时可能静默忽略了内联视频，审片无法核查动态画面与声音而判为「待确认」。为避免重复无效计费未执行自动返修；建议点下方「仅复审当前版本」并在「独立审片模型」中改填支持音视频输入的模型。',
      repairCount,
    }
  }
  if (version.repair_stop_reason === 'needs_confirmation' || last?.verdict === '待确认') {
    return {
      kind: 'needs_confirmation' as const,
      title: '独立审片判为「待确认」（需人工核实），已停止自动返修并拦截交接',
      detail:
        '审片认为存在必须由人工核实或补充商品事实的缺口，系统未盲目自动返修；请查看下方意见后补充说明或定向发起修复。',
      repairCount,
    }
  }
  if (version.repair_stop_reason === 'max_repairs' || rounds >= 3) {
    return {
      kind: 'max_repairs' as const,
      title: `已完成 ${repairCount} 轮自动返修，仍有必须修复项未通过，已转人工处理并拦截交接`,
      detail: '自动返修达到 2 轮上限后停止，请按下方审片意见调整要求后发起定向修改。',
      repairCount,
    }
  }
  if (version.repair_stop_reason === 'remix_only') {
    return {
      kind: 'remix_only' as const,
      title: '纯换曲版本未通过独立审片，已拦截交接',
      detail: '纯换曲跳过自动重剪，请按下方审片意见发起定向修改。',
      repairCount,
    }
  }
  return {
    kind: 'blocked' as const,
    title: '独立审片未通过 · 存在必须修复项，已拦截交接',
    detail: '请按下方审片意见发起修改生成新版本，待独立审片通过后再交给发布助手。',
    repairCount,
  }
}

export function reviewRepairDraft(version: Version | null): { scope: 'cover' | 'all' | 'review'; text: string } {
  const last = version?.reviews?.[version.reviews.length - 1]
  if (versionEvidenceStatus(version) === 'invalid' || version?.evidence_gap || !last) return { scope: 'all', text: '' }
  if (last.verdict === '待确认' || !last.can_inspect_audio || !last.can_inspect_video) {
    return { scope: 'review', text: '请重新独立审听本版混音并核对实拍及封面，不要依据未经核实的审片建议更改商品事实。' }
  }
  const blockers = last.findings.filter((f) => f.level === '必须修复')
  const actionable = blockers.filter((f) => !MEDIA_GAP_PATTERN.test(`${f.observation} ${f.remedy}`))
  const chosen = actionable.length ? actionable : blockers.length ? blockers : last.findings
  if (!chosen.length) {
    return { scope: 'all', text: `请结合审片结论重新核对并优化：${last.summary}`.slice(0, 1800) }
  }
  const coverOnly = chosen.every((f) => /封面|cover/i.test(f.where))
  const lines = chosen.map((f, i) => `${i + 1}. [${f.where}] ${f.remedy}`)
  const header = coverOnly ? '请按独立审片意见修改 3:4 封面：' : '请按独立审片意见逐项修复并重新核对：'
  return {
    scope: coverOnly ? 'cover' : 'all',
    text: `${header}\n${lines.join('\n')}`.slice(0, 1800),
  }
}

export interface DeleteSessionResult {
  deleted_session_id: string
  deleted_jobs: number
  deleted_versions: number
  cleanup_pending: string[]
}

export const finecut = {
  getSettings: () => api<FinecutSettings>('/finecut/settings'),
  saveSettings: (payload: FinecutSettingsUpdate) => api<FinecutSettings>('/finecut/settings', 'PUT', payload),
  listSkills: () => api<FinecutSkillsResponse>('/finecut/skills'),
  saveSkill: (skillId: string, payload: FinecutSkillUpsert) =>
    api<FinecutSkill>('/finecut/skills/' + encodeURIComponent(skillId), 'PUT', payload),
  deleteSkill: (skillId: string) =>
    api<{ id: string; deleted: boolean; reset_to_builtin: boolean }>(
      '/finecut/skills/' + encodeURIComponent(skillId),
      'DELETE',
    ),
  listTools: () => api<{ tools: FinecutToolInfo[] }>('/finecut/tools'),
  scanMusicLibrary: (directory: string) =>
    api<MusicLibraryScanResult>('/finecut/music-library/scan', 'POST', { directory }),
  scope: (source: Source) => api<{ boundary: number | null; has_speech: boolean }>('/finecut/scope', 'POST', source),
  sessions: () => api<Session[]>('/finecut'),
  get: (id: string) => api<Detail>('/finecut/' + id),
  remove: (id: string) => api<DeleteSessionResult>('/finecut/' + encodeURIComponent(id), 'DELETE'),
  start: (req: Brief) => api<{ id: string; payload: { request: Brief } }>('/finecut', 'POST', { ...req, authorized: true }),
  upload: (file: File) => apiJson<{ id: string }>('/finecut/music?licensed=yes', { method: 'POST', body: file }),
  control: (job: string, action: string) =>
    api(action === 'acknowledge' ? '/finecut/' + job + '/acknowledge?checked=yes' : '/jobs/' + job + '/' + action, 'POST'),
  confirm: (id: string) =>
    api<{
      version: string
      manual_confirmed: boolean
      manual_confirmed_at?: number
      can_handoff: boolean
      evidence_status?: EvidenceStatus
    }>(
      '/finecut/' + id + '/confirm',
      'POST',
    ),
  handoff: (id: string) =>
    api<{ version?: string; created: boolean; publish_title?: string; publish_body?: string; hashtags?: string[] }>(
      '/finecut/' + id + '/handoff',
      'POST',
    ),
  exportVersion: (id: string, payload?: { directory?: string; title?: string; open_folder?: boolean }) =>
    api<ExportVersionResult>('/finecut/' + id + '/export', 'POST', payload || { open_folder: true }),
  url: (id: string, kind: string) => '/api/v1/finecut/' + id + '/' + kind,
}
