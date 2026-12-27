import type {
  LiveClipFinecutStatus,
  LiveClipProjectStatus,
  LiveMonitor,
  LivePeriodPlatformProduct,
  LiveProductClip,
} from '../../services/liveMonitoring'

const GOLDEN_ANGLE = 137.50776405003785

type OklchSpec = { l: number; c: number; h: number }

const SESSION_COLOR_TIERS: ReadonlyArray<{ l: number; c: number }> = [
  { l: 0.62, c: 0.18 },
  { l: 0.51, c: 0.165 },
  { l: 0.71, c: 0.15 },
]

function hashPromotionId(promotionId: string): number {
  let hash = 2166136261
  for (const char of promotionId) hash = Math.imul(hash ^ char.charCodeAt(0), 16777619) >>> 0
  // MurmurHash3 fmix32 avalanche so sequential numeric promotion IDs scatter evenly.
  hash ^= hash >>> 16
  hash = Math.imul(hash, 0x85ebca6b) >>> 0
  hash ^= hash >>> 13
  hash = Math.imul(hash, 0xc2b2ae35) >>> 0
  hash ^= hash >>> 16
  return hash >>> 0
}

function formatOklch({ l, c, h }: OklchSpec): string {
  const hue = ((h % 360) + 360) % 360
  return `oklch(${l.toFixed(3)} ${c.toFixed(3)} ${hue.toFixed(2)})`
}

function hueDistance(a: number, b: number): number {
  const diff = Math.abs((((a - b) % 360) + 360) % 360)
  return Math.min(diff, 360 - diff)
}

function colorDistance(a: OklchSpec, b: OklchSpec): number {
  const dh = hueDistance(a.h, b.h) / 180
  const dl = Math.abs(a.l - b.l) * 2.8
  return Math.hypot(dh, dl)
}

export function productPeriodColor(promotionId: string): string {
  const hue = (hashPromotionId(promotionId) / 0x100000000) * 360
  return formatOklch({ l: 0.62, c: 0.18, h: hue })
}

export function buildSessionProductColors(
  periods: ReadonlyArray<{ id: string; promotion_id: string; started: number }>,
): Map<string, string> {
  const ordered = [...periods].sort((a, b) => a.started - b.started || a.id.localeCompare(b.id))
  const uniqueIds: string[] = []
  const neighbors = new Map<string, Set<string>>()
  let prevId = ''
  for (const period of ordered) {
    const id = period.promotion_id
    if (!neighbors.has(id)) {
      neighbors.set(id, new Set())
      uniqueIds.push(id)
    }
    if (prevId && prevId !== id) {
      neighbors.get(id)!.add(prevId)
      neighbors.get(prevId)!.add(id)
    }
    prevId = id
  }

  const assigned = new Map<string, OklchSpec>()
  const result = new Map<string, string>()
  if (!uniqueIds.length) return result

  // Anchor index 0 at the first product's hash hue so single-product sessions stay consistent
  // with standalone productPeriodColor(), then spread subsequent products along the golden angle.
  const baseHue = (hashPromotionId(uniqueIds[0]) / 0x100000000) * 360
  let cursor = 0

  for (const id of uniqueIds) {
    const allSpecs = [...assigned.values()]
    if (!allSpecs.length) {
      const first: OklchSpec = { l: SESSION_COLOR_TIERS[0].l, c: SESSION_COLOR_TIERS[0].c, h: baseHue }
      assigned.set(id, first)
      result.set(id, formatOklch(first))
      cursor = 1
      continue
    }

    const adjSpecs = [...(neighbors.get(id) ?? [])]
      .map(neighborId => assigned.get(neighborId))
      .filter((spec): spec is OklchSpec => Boolean(spec))

    let bestSpec: OklchSpec | null = null
    let bestScore = -1
    let bestStep = cursor
    const searchWindow = adjSpecs.length ? 8 : 1

    for (let offset = 0; offset < searchWindow; offset++) {
      const step = cursor + offset
      const tier = SESSION_COLOR_TIERS[Math.floor(step / 12) % SESSION_COLOR_TIERS.length]
      const candidate: OklchSpec = {
        l: tier.l,
        c: tier.c,
        h: (baseHue + step * GOLDEN_ANGLE) % 360,
      }
      const minAdjHue = adjSpecs.length
        ? Math.min(...adjSpecs.map(spec => hueDistance(candidate.h, spec.h)))
        : 180
      const minAllDist = Math.min(...allSpecs.map(spec => colorDistance(candidate, spec)))
      const score = (minAdjHue >= 48 ? 10 : minAdjHue / 4.8) + minAllDist * 2 - offset * 0.08
      if (score > bestScore) {
        bestScore = score
        bestSpec = candidate
        bestStep = step
      }
      if (offset === 0 && minAdjHue >= 48) break
    }

    const chosen = bestSpec!
    assigned.set(id, chosen)
    result.set(id, formatOklch(chosen))
    cursor = bestStep + 1
  }

  return result
}

export const listenerNames: Record<string, string> = { preparing: '准备连接', connecting: '正在连接', listening: '商品消息连接已建立', retrying: '正在重试', error: '商品连接中断', stopped: '已停止' }
export const listenerBadgeClasses: Record<string, string> = { preparing: 'ui-badge-warning', connecting: 'ui-badge-info', listening: 'ui-badge-success', retrying: 'ui-badge-warning', error: 'ui-badge-error', stopped: 'ui-badge-neutral' }
type ClipBadge = { label: string; color: string }
const clipBadges: Record<string, ClipBadge> = {
  processing: { label: '生成中', color: 'ui-badge-neutral' },
  completed: { label: '待导入', color: 'ui-badge-info' },
  failed: { label: '生成失败', color: 'ui-badge-error' },
  importing: { label: '导入中', color: 'ui-badge-warning' },
}

const clipProjectBadges: Record<LiveClipProjectStatus, ClipBadge> = {
  roughcut_pending: { label: '已导入 · 待粗剪', color: 'ui-badge-neutral' },
  roughcut_queued: { label: '粗剪排队中', color: 'ui-badge-info' },
  roughcut_running: { label: '粗剪中', color: 'ui-badge-info' },
  roughcut_pause_requested: { label: '粗剪暂停中', color: 'ui-badge-warning' },
  roughcut_paused: { label: '粗剪暂停', color: 'ui-badge-warning' },
  roughcut_cancel_requested: { label: '粗剪取消中', color: 'ui-badge-warning' },
  roughcut_cancelled: { label: '粗剪已取消', color: 'ui-badge-neutral' },
  roughcut_failed: { label: '粗剪失败', color: 'ui-badge-error' },
  roughcut_completed: { label: '粗剪已完成', color: 'ui-badge-success' },
  draft_queued: { label: '剪映草稿排队中', color: 'ui-badge-info' },
  draft_running: { label: '剪映草稿生成中', color: 'ui-badge-info' },
  draft_pause_requested: { label: '剪映草稿暂停中', color: 'ui-badge-warning' },
  draft_paused: { label: '剪映草稿已暂停', color: 'ui-badge-warning' },
  draft_cancel_requested: { label: '剪映草稿取消中', color: 'ui-badge-warning' },
  draft_failed: { label: '剪映草稿生成失败', color: 'ui-badge-error' },
  draft_succeeded: { label: '已生成剪映草稿', color: 'ui-badge-success' },
  finecut_only: { label: '已导入 · 待精剪', color: 'ui-badge-neutral' },
  project_missing: { label: '项目已删除', color: 'ui-badge-neutral' },
}

export function productClipBadge(clip: Pick<LiveProductClip, 'status' | 'project_status'>): ClipBadge {
  if (clip.project_status) return clipProjectBadges[clip.project_status]
  return clipBadges[clip.status] || { label: clip.status, color: 'ui-badge-neutral' }
}

export type FinecutClipBadge = {
  label: string
  cls: 'is-running' | 'is-confirm' | 'is-ready' | 'is-error' | 'is-muted'
  badgeColor: string
  title: string
}

export function finecutClipBadge(fc?: LiveClipFinecutStatus | null, interactive = true): FinecutClipBadge | null {
  if (!fc || !fc.session_id) return null
  if (['queued', 'running', 'pause_requested', 'paused', 'cancel_requested'].includes(fc.state)) {
    return {
      label: fc.state === 'queued' ? '精剪排队中' : '精剪中',
      cls: 'is-running',
      badgeColor: 'ui-badge-info',
      title: interactive ? '后台正在智能精剪，点击查看实时进度' : '后台正在智能精剪',
    }
  }
  if (fc.state === 'succeeded') {
    return fc.has_question
      ? {
          label: '精剪待确认',
          cls: 'is-confirm',
          badgeColor: 'ui-badge-warning',
          title: fc.version_count > 0
            ? (interactive ? '智能精剪成片已生成，有待确认项，点击进入处理' : '智能精剪成片已生成，有待确认项')
            : (interactive ? '素材核对未自动通过，点击进入确认并继续剪辑' : '素材核对未自动通过，待确认后继续剪辑'),
        }
      : {
          label: '精剪已完成',
          cls: 'is-ready',
          badgeColor: 'ui-badge-success',
          title: interactive ? '智能精剪成片已就绪，点击进入预览或发布' : '智能精剪成片已就绪',
        }
  }
  if (fc.state === 'failed') {
    return {
      label: '精剪失败',
      cls: 'is-error',
      badgeColor: 'ui-badge-error',
      title: fc.error
        ? (interactive ? `智能精剪失败：${fc.error}（点击查看详情）` : `智能精剪失败：${fc.error}`)
        : (interactive ? '智能精剪失败，点击查看详情或重试' : '智能精剪失败'),
    }
  }
  if (fc.state === 'cancelled') {
    return {
      label: '精剪已取消',
      cls: 'is-muted',
      badgeColor: 'ui-badge-neutral',
      title: interactive ? '智能精剪已取消，点击查看会话' : '智能精剪已取消',
    }
  }
  return {
    label: '精剪状态未知',
    cls: 'is-muted',
    badgeColor: 'ui-badge-neutral',
    title: interactive ? '智能精剪状态未知，点击查看会话详情' : '智能精剪状态未知',
  }
}

const stockNumberFormat = new Intl.NumberFormat('zh-CN')
const platformLabels: Record<LivePeriodPlatformProduct['platform'], string> = {
  daduoduo: '达多多',
  xingdou: '星斗',
  xingdongli: '星动力',
}

function formatStockValue(stock: string | number | null): string {
  if (typeof stock === 'number') return stockNumberFormat.format(stock)
  if (typeof stock === 'string') {
    const text = stock.trim()
    if (/^\d{1,15}$/.test(text)) return stockNumberFormat.format(Number(text))
    return text
  }
  return ''
}

export type PeriodPlatformBadge = ClipBadge & { title: string }

export function periodPlatformBadge(info?: LivePeriodPlatformProduct | null): PeriodPlatformBadge | null {
  if (!info || info.state === 'unchecked' || info.state === 'not_synced') return null
  const platformName = platformLabels[info.platform] || info.platform
  const timeNote = info.checked_at ? ` · 更新于 ${formatLiveTime(info.checked_at)}` : ''
  const matchNote = info.matched_title
    ? `${info.match_kind === 'contains_title' ? '近似匹配' : '匹配商品'}：${info.matched_title}`
    : platformName
  if (info.state === 'available') {
    const formatted = formatStockValue(info.stock)
    return {
      label: formatted ? `库存 ${formatted}` : '平台有货',
      color: 'ui-badge-success',
      title: `${platformName} · ${matchNote}${timeNote}`,
    }
  }
  if (info.state === 'out_of_stock') {
    return {
      label: '无库存',
      color: 'ui-badge-warning',
      title: `${platformName} · ${matchNote}${timeNote}`,
    }
  }
  if (info.state === 'stock_unknown') {
    return {
      label: '平台有货',
      color: 'ui-badge-info',
      title: `${platformName} · ${matchNote}（平台未提供库存）${timeNote}`,
    }
  }
  if (info.state === 'not_found') {
    return {
      label: '平台无此商品',
      color: 'ui-badge-neutral',
      title: `${platformName}未找到匹配商品${timeNote}`,
    }
  }
  return {
    label: '检测失败',
    color: 'ui-badge-error',
    title: `${platformName}检测失败：${info.error || '请重试'}${timeNote}`,
  }
}

export function formatLiveTime(value: number | null, timeOnly = false) {
  if (!value) return '尚未检测'
  return new Date(value * 1000).toLocaleString('zh-CN', timeOnly
    ? { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }
    : { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
}
export function formatOffset(value: number, started: number) {
  const offset = Math.max(0, Math.floor(value - started))
  const hours = Math.floor(offset / 3600)
  return `${hours ? `${String(hours).padStart(2, '0')}:` : ''}${String(Math.floor(offset / 60) % 60).padStart(2, '0')}:${String(offset % 60).padStart(2, '0')}`
}
export function formatBytes(value: number) {
  if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toFixed(2)} GB`
  return value < 1024 ** 2 ? `${(value / 1024).toFixed(0)} KB` : `${(value / 1024 ** 2).toFixed(1)} MB`
}
export const activeClipJobStates = new Set(['queued', 'running', 'pause_requested', 'paused', 'cancel_requested'])
export function liveness(monitor: LiveMonitor) {
  if (monitor.is_live === null) {
    return monitor.live_checked
      ? { label: '检测异常', classes: 'ui-badge-warning', status: 'is-warning' }
      : { label: '等待检测', classes: 'ui-badge-neutral', status: 'is-neutral' }
  }
  return monitor.is_live
    ? { label: '已开播', classes: 'ui-badge-success', status: 'is-success' }
    : { label: '未开播', classes: 'ui-badge-neutral', status: 'is-neutral' }
}
export function isRecording(monitor: LiveMonitor) {
  return monitor.live_state === 'recording'
}
function sourceDurationUs(source: { start: number; end: number }): number {
  return Math.max(0, Math.round((source.end - source.start) * 1_000_000))
}
export function filterContiguousReadySources<
  T extends { state: string; segment_index: number; start: number; end: number },
>(sources: ReadonlyArray<T>, minRunSeconds = 1): T[] {
  const minRunUs = Math.round(minRunSeconds * 1_000_000)
  const ordered = sources
    .filter(source => source.state === 'ready' && sourceDurationUs(source) > 0)
    .sort((a, b) => a.segment_index - b.segment_index || a.start - b.start)
  if (!ordered.length) return []
  const runs: T[][] = [[ordered[0]]]
  for (let i = 1; i < ordered.length; i++) {
    const source = ordered[i]
    const prev = runs[runs.length - 1][runs[runs.length - 1].length - 1]
    const gapUs = Math.round(Math.abs(source.start - prev.end) * 1_000_000)
    if (source.segment_index === prev.segment_index + 1 && gapUs <= 50_000) {
      runs[runs.length - 1].push(source)
    } else {
      runs.push([source])
    }
  }
  const kept: T[] = []
  for (const run of runs) {
    if (run.reduce((sum, item) => sum + sourceDurationUs(item), 0) >= minRunUs) {
      kept.push(...run)
    }
  }
  return kept
}
export function countShortSealedRuns<
  T extends { state: string; segment_index: number; start: number; end: number },
>(sources: ReadonlyArray<T>, minRunSeconds = 1): number {
  const minRunUs = Math.round(minRunSeconds * 1_000_000)
  const ordered = sources
    .filter(source => source.state !== 'recording' && sourceDurationUs(source) > 0)
    .sort((a, b) => a.segment_index - b.segment_index || a.start - b.start)
  if (!ordered.length) return 0
  const runs: T[][] = [[ordered[0]]]
  for (let i = 1; i < ordered.length; i++) {
    const source = ordered[i]
    const prev = runs[runs.length - 1][runs[runs.length - 1].length - 1]
    const gapUs = Math.round(Math.abs(source.start - prev.end) * 1_000_000)
    if (
      source.state === prev.state
      && source.segment_index === prev.segment_index + 1
      && gapUs <= 50_000
    ) {
      runs[runs.length - 1].push(source)
    } else {
      runs.push([source])
    }
  }
  return runs.filter(run => run.reduce((sum, item) => sum + sourceDurationUs(item), 0) < minRunUs).length
}
export function monitorNeedsAttention(monitor: LiveMonitor) {
  const latest = [...monitor.sessions].sort((a, b) => b.started - a.started)[0]
  // Product errors can only be retried while recording, so an ended session must not keep the warning alive.
  const recording = latest?.status === 'recording' ? latest : undefined
  return Boolean(monitor.error || monitor.live_state === 'error' || recording?.product_error)
}
