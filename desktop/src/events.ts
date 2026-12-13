import { apiRequest, type JobSummary } from './api'

export type ProgressJob = { id: string; kind: string }
type JobEvent = JobSummary & { progress_jobs?: ProgressJob[] }

function parseJobs(data: string): JobEvent | undefined {
  try {
    const value = JSON.parse(data)
    if (!['active', 'attention', 'total', 'updated_at', 'live_clips_active', 'live_clips_attention']
      .every(key => Number.isFinite(value[key]))) return
    const changes = value.progress_jobs
    if (changes !== undefined && (!Array.isArray(changes) || !changes.length ||
        !changes.every(job => typeof job?.id === 'string' && typeof job.kind === 'string'))) return
    return value
  } catch {
    // A malformed notification still invalidates the view via the HTTP fallback.
    return undefined
  }
}

type JobEventHandlers = {
  onJobs: (event?: JobEvent) => void
  onStatusChanged: () => void
  onOpen?: () => void
  onError: (message: string) => void
}

async function readJobEvents(
  response: Response,
  signal: AbortSignal,
  onJobs: JobEventHandlers['onJobs'],
  onStatusChanged: () => void,
) {
  if (!response.body) throw new Error('Event stream unavailable')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = '', event = ''
  const lines: string[] = []
  // Parse lines independently of transport chunks, including CRLF and split UTF-8.
  const line = (value: string) => {
    if (!value) {
      if (lines.length && !signal.aborted) {
        if (event === 'jobs') onJobs(parseJobs(lines.join('\n')))
        if (event === 'job-status-changed') onStatusChanged()
      }
      event = ''; lines.length = 0
      return
    }
    if (value.startsWith(':')) return
    const separator = value.indexOf(':')
    const field = separator < 0 ? value : value.slice(0, separator)
    let data = separator < 0 ? '' : value.slice(separator + 1)
    if (data.startsWith(' ')) data = data.slice(1)
    if (field === 'event') event = data
    if (field === 'data') lines.push(data)
  }
  // A proxy can keep the downstream response open after the backend dies.
  // Ten missed 2s heartbeats retire only this reader, preserving the retry loop.
  const cancel = () => { void reader.cancel().catch(() => {}) }
  signal.addEventListener('abort', cancel, { once: true })
  try {
    while (!signal.aborted) {
      const timeout = setTimeout(cancel, 20_000)
      const { value, done } = await reader.read().finally(() => clearTimeout(timeout))
      if (signal.aborted) return
      buffer += decoder.decode(value, { stream: !done })
      let end: number
      while ((end = buffer.indexOf('\n')) >= 0) {
        line(buffer.slice(0, end).replace(/\r$/, ''))
        buffer = buffer.slice(end + 1)
      }
      if (done) return
    }
  } finally {
    signal.removeEventListener('abort', cancel)
    try { await reader.cancel() } finally { reader.releaseLock() }
  }
}

function retryDelay(signal: AbortSignal, milliseconds: number): Promise<void> {
  return new Promise(resolve => {
    if (signal.aborted) { resolve(); return }
    const finish = () => {
      clearTimeout(timer)
      signal.removeEventListener('abort', finish)
      resolve()
    }
    const timer = setTimeout(finish, milliseconds)
    signal.addEventListener('abort', finish, { once: true })
  })
}

export function subscribeJobEvents(handlers: JobEventHandlers): () => void {
  const controller = new AbortController()
  const { signal } = controller
  void (async () => {
    let delay = 2000
    while (!signal.aborted) {
      try {
        const response = await apiRequest('/events', {
          headers: { Accept: 'text/event-stream' }, signal,
        })
        if (signal.aborted) return
        if (response.status === 401 || response.status === 403) {
          handlers.onError('本地会话已失效，请刷新页面；服务重启后请通过统一启动器重新打开')
          return
        }
        if (!response.ok || !response.headers.get('content-type')?.includes('text/event-stream')) {
          throw new Error('Event connection failed')
        }
        handlers.onOpen?.()
        await readJobEvents(response, signal, handlers.onJobs, handlers.onStatusChanged)
      } catch {
        if (signal.aborted) return
      }
      if (signal.aborted) return
      handlers.onError('任务连接中断，正在尝试重连')
      await retryDelay(signal, delay)
      delay = Math.min(delay * 2, 15000)
    }
  })()
  return () => controller.abort()
}
