import { kindLabels, updatedTime } from './presentation'
import type { LogCategory, LogChunk, LogFile } from './services/logs'

export type LogLevel = 'error' | 'warning' | 'info' | ''
export type LogLine = {
  index: number
  text: string
  level: LogLevel
  structured: boolean
  date: string
  time: string
  levelLabel: string
  role: string
  logger: string
  message: string
  continuation: boolean
  tracebackFinal: boolean
}
export type LogGroup = { key: string; title: string; subtitle: string; files: LogFile[] }
export type TextSegment = {
  text: string
  kind: 'plain' | 'match' | 'redacted' | 'ff-tag'
  matchIndex?: number
}

/** Text kept in the viewer while following a growing file. */
export const VIEW_LIMIT = 1_000_000

const STRUCTURED_RECORD = /^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})\s+([A-Z]+)\s+\[([^\]]+)\]\s+([^:]+):\s*(.*)$/
const RECORD = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ([A-Z]+)/
// Lines written before the shared format existed carry no time or level.
const UNFORMATTED_ERROR = /^(ERROR|CRITICAL)\b|^Traceback \(most recent call last\)/
const TRACEBACK_FINAL = /^[A-Za-z0-9_.]*(?:Error|Exception):/
const FFMPEG_ERROR = /Failed to |Invalid data|HTTP error|Packet corrupt|Error reading|No such file|Permission denied|\b(?:error|fatal)\b:/i
const FFMPEG_WARNING = /skipping \d+ segments|timestamp discontinuity|Missing reference|co located POCs|mmco:|mime type is not|Stream ends prematurely|\bwarning\b:/i
const FFMPEG_PREFIX = /^(\[[a-z0-9_#/:.-]+(?:\s+@\s+[0-9a-fx]+)?\])/i
const REDACTED_STREAM = '<stream-url>'

export const fileKey = (file: Pick<LogFile, 'category' | 'name'>) => `${file.category}/${file.name}`

export function categoryLabel(category: LogCategory) {
  return category === 'runtime' ? '应用运行' : category === 'live' ? '直播录制' : '任务日志'
}

export function liveStatusLabel(status?: string | null) {
  return status === 'recording' ? '录制中' : status === 'failed' ? '异常结束' : ''
}

export function roleShortLabel(role: string) {
  return role === 'live_monitor' ? 'live' : role
}

export function fileLabel(file: LogFile) {
  if (file.category === 'runtime') return file.name.includes('.previous.') ? '上一份运行日志' : '当前运行日志'
  if (file.category === 'live') {
    if (file.session_started) return updatedTime(file.session_started)
    return `场次 ${file.name.replace(/\.log$/, '').slice(-8)}`
  }
  const part = (file.group ? file.name.slice(file.name.indexOf(file.group) + file.group.length + 1) : file.name).replace(/\.log$/, '')
  if (/^\d+$/.test(part)) return `片段 ${Number(part) + 1}`
  if (part === 'concat') return '拼接'
  const jianying = /^jianying-(\d+)$/.exec(part)
  return jianying ? `剪映片段 ${Number(jianying[1]) + 1}` : part
}

/** Live recording FFmpeg logs grouped by monitor, newest first. */
export function groupLiveLogs(files: LogFile[]): LogGroup[] {
  const groups = new Map<string, LogGroup>()
  for (const file of files) {
    if (file.category !== 'live') continue
    const key = file.group ?? ''
    let group = groups.get(key)
    if (!group) {
      group = { key, title: file.monitor_name || '已移除直播间', subtitle: '', files: [] }
      groups.set(key, group)
    }
    group.files.push(file)
  }
  for (const group of groups.values()) {
    group.files.sort((a, b) => b.modified - a.modified || a.name.localeCompare(b.name, 'en'))
    group.subtitle = `${group.files.length} 场`
  }
  return [...groups.values()]
}

/** Task logs grouped by the job or product clip that produced them, in the order the files arrive (newest first). */
export function groupTaskLogs(files: LogFile[]): LogGroup[] {
  const groups = new Map<string, LogGroup>()
  for (const file of files) {
    if (file.category !== 'task') continue
    const key = file.group ?? ''
    let group = groups.get(key)
    if (!group) {
      const title = file.group_type === 'job' ? (file.job_kind ? kindLabels[file.job_kind] || file.job_kind : '已删除的任务')
        : file.group_type === 'product_clip' ? `商品片段编码${file.product_name ? ` · ${file.product_name}` : ''}` : '其他日志'
      group = { key, title, subtitle: file.group ? `${file.group_type === 'job' ? '任务' : '片段'} ${file.group.slice(-10)}` : '', files: [] }
      groups.set(key, group)
    }
    group.files.push(file)
  }
  for (const group of groups.values()) group.files.sort((a, b) => a.name.localeCompare(b.name, 'en', { numeric: true }))
  return [...groups.values()]
}

function levelFromToken(token: string): LogLevel {
  if (token === 'ERROR' || token === 'CRITICAL') return 'error'
  if (token === 'WARNING') return 'warning'
  return 'info'
}

function badgeFromLevel(level: LogLevel): string {
  if (level === 'error') return 'ERR'
  if (level === 'warning') return 'WARN'
  if (level === 'info') return 'INFO'
  return ''
}

/** One entry per line; traceback and other continuation lines take the level and role of the record they follow. */
export function classifyLines(text: string, category: LogCategory = 'runtime'): LogLine[] {
  const lines = text.split(/\r?\n/)
  if (lines.at(-1) === '') lines.pop()
  if (category !== 'runtime') {
    return lines.map((line, index) => ({
      index,
      text: line,
      level: FFMPEG_ERROR.test(line) ? 'error' : FFMPEG_WARNING.test(line) ? 'warning' : '',
      structured: false,
      date: '',
      time: '',
      levelLabel: '',
      role: '',
      logger: '',
      message: line,
      continuation: false,
      tracebackFinal: false,
    }))
  }
  let level: LogLevel = ''
  let role = ''
  let hasActiveRecord = false
  return lines.map((line, index) => {
    const structured = STRUCTURED_RECORD.exec(line)
    if (structured) {
      level = levelFromToken(structured[3])
      role = structured[4]
      hasActiveRecord = true
      return {
        index,
        text: line,
        level,
        structured: true,
        date: structured[1],
        time: structured[2],
        levelLabel: badgeFromLevel(level),
        role,
        logger: structured[5],
        message: structured[6],
        continuation: false,
        tracebackFinal: false,
      }
    }
    const record = RECORD.exec(line)
    if (record) {
      level = levelFromToken(record[1])
      role = ''
      hasActiveRecord = true
      return {
        index,
        text: line,
        level,
        structured: false,
        date: '',
        time: '',
        levelLabel: badgeFromLevel(level),
        role: '',
        logger: '',
        message: line,
        continuation: false,
        tracebackFinal: false,
      }
    }
    const startsUnformattedError = UNFORMATTED_ERROR.test(line)
    if (startsUnformattedError) level = 'error'
    const continuation = hasActiveRecord
    return {
      index,
      text: line,
      level,
      structured: false,
      date: '',
      time: '',
      levelLabel: '',
      role: continuation ? role : '',
      logger: '',
      message: line,
      continuation,
      tracebackFinal: continuation && level === 'error' && TRACEBACK_FINAL.test(line.trim()),
    }
  })
}

/** Count distinct error records so multi-line tracebacks count once rather than once per stack frame. */
export function countErrorRecords(lines: LogLine[]): number {
  let count = 0
  let inUnformattedError = false
  for (const line of lines) {
    if (line.level !== 'error') {
      inUnformattedError = false
      continue
    }
    if (line.structured) {
      count++
      inUnformattedError = false
    } else if (!line.continuation) {
      if (!inUnformattedError) count++
      inUnformattedError = true
    }
  }
  return count
}

/** Distinct runtime roles in canonical display order. */
export function availableRoles(lines: LogLine[]): string[] {
  const canonical = ['api', 'worker', 'live_monitor']
  const found = new Set<string>()
  for (const line of lines) {
    if (line.structured && line.role) found.add(line.role)
  }
  const ordered = canonical.filter((role) => found.has(role))
  for (const role of found) {
    if (!ordered.includes(role)) ordered.push(role)
  }
  return ordered
}

function splitByQuery(text: string, queryLower: string, counter?: { count: number }): TextSegment[] {
  if (!queryLower || !text) return text ? [{ text, kind: 'plain' }] : []
  const lower = text.toLocaleLowerCase()
  const segments: TextSegment[] = []
  let pos = 0
  while (pos < text.length) {
    const found = lower.indexOf(queryLower, pos)
    if (found < 0) {
      segments.push({ text: text.slice(pos), kind: 'plain' })
      break
    }
    if (found > pos) segments.push({ text: text.slice(pos, found), kind: 'plain' })
    const matchIndex = counter ? counter.count++ : undefined
    segments.push({ text: text.slice(found, found + queryLower.length), kind: 'match', matchIndex })
    pos = found + queryLower.length
  }
  return segments
}

/** Split a log message into safe render segments (highlighting search matches and FFmpeg special tokens). */
export function splitLogText(
  text: string,
  query: string,
  options: { formatFfmpeg?: boolean; counter?: { count: number } } = {},
): TextSegment[] {
  if (!text) return [{ text: ' ', kind: 'plain' }]
  const queryLower = query.trim().toLocaleLowerCase()
  const { formatFfmpeg = false, counter } = options
  if (!formatFfmpeg) return splitByQuery(text, queryLower, counter)

  const out: TextSegment[] = []
  let rest = text
  const prefix = FFMPEG_PREFIX.exec(rest)
  if (prefix) {
    out.push({ text: prefix[1], kind: 'ff-tag' })
    rest = rest.slice(prefix[1].length)
  }
  let cursor = 0
  while (cursor < rest.length) {
    const idx = rest.indexOf(REDACTED_STREAM, cursor)
    if (idx < 0) {
      out.push(...splitByQuery(rest.slice(cursor), queryLower, counter))
      break
    }
    if (idx > cursor) out.push(...splitByQuery(rest.slice(cursor, idx), queryLower, counter))
    out.push({ text: REDACTED_STREAM, kind: 'redacted' })
    cursor = idx + REDACTED_STREAM.length
  }
  return out.length ? out : [{ text: ' ', kind: 'plain' }]
}

/** Append a follow-up read, dropping the oldest whole lines once the viewer holds more than `limit` characters. */
export function appendChunk(current: string, truncated: boolean, chunk: LogChunk, limit = VIEW_LIMIT) {
  let text = chunk.reset ? chunk.text : current + chunk.text
  truncated = chunk.reset ? chunk.truncated : truncated
  if (text.length > limit) {
    // Start one character early so a line that begins exactly at the limit is kept whole.
    const cut = text.indexOf('\n', text.length - limit - 1)
    text = cut < 0 ? text.slice(-limit) : text.slice(cut + 1)
    truncated = true
  }
  return { text, truncated }
}
