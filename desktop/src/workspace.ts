import { inject, provide, watch, type InjectionKey } from 'vue'
import type { Router } from 'vue-router'
import type { Job, CloudConfig } from './api'
import { subscribeJobEvents, type ProgressJob } from './events'
import { jobsApi } from './services/jobs'
import { preloadWorkspaceLayout } from './services/layout'
import { useSessionStore } from './stores/session'
import { useProjectStore } from './stores/project'
import { useProjectsStore, filterQuery, projectFilter } from './stores/projects'
import type { ProjectFilter } from './services/projects'
import { useJobsStore } from './stores/jobs'

export function createWorkspace(router: Router) {
  const session=useSessionStore(),project=useProjectStore(),list=useProjectsStore(),jobs=useJobsStore()
  let stopEvents: (()=>void) | undefined, disposed=false, checkingImport=false
  let stopNavigation: (() => void) | undefined, stopBusy: (() => void) | undefined
  async function push(destination: Parameters<Router['push']>[0]) {
    try {await router.push(destination)} catch(cause) {session.report(cause)}
  }
  async function goProjects(filter: ProjectFilter = list.filter) {await push({name:'projects',query:filterQuery(filter)})}
  async function openProject(id: string) {await push({name:'workspace',params:{id}})}
  async function openFinecut(sessionId?: string) {
    await push(sessionId ? { name: 'finecut', query: { session: sessionId } } : { name: 'finecut' })
  }
  async function goEditor() {
    if(project.assetId) await openProject(project.assetId)
    else await push({name:'workspace',params:{id:''}})
  }
  async function go(name: 'settings'|'local-settings'|'logs'|'live-monitoring'|'publish'|'finecut') {await push({name})}
  let pageRequest: { key: string; promise: Promise<void> } | undefined
  function refreshProjects(filter: ProjectFilter, invalidated = false) {
    const key = JSON.stringify(filter)
    const pending = pageRequest?.key === key ? pageRequest.promise : undefined
    if (pending && !invalidated) return pending
    const request = (async () => {
      // A route load already in progress may predate a completion event.
      if (pending) await pending
      if (!session.connected) await session.connect()
      const onPage = () => {
        const route = router.currentRoute.value
        return route.name === 'projects' && JSON.stringify(projectFilter(route.query)) === key
      }
      if (disposed || (invalidated && !onPage())) return
      await list.load(filter)
      if (onPage() && list.projectPage.page !== filter.page) {
        const query: Record<string, string | undefined> = filterQuery({...filter,page:list.projectPage.page})
        const kind = router.currentRoute.value.query.kind
        if (kind === 'finecut' || kind === 'roughcut') query.kind = kind
        await router.replace({name:'projects',query})
      }
    })().catch(session.report).finally(() => {
      if (pageRequest?.promise === request) pageRequest = undefined
    })
    pageRequest = { key, promise: request }
    return request
  }
  async function checkImport() {
    if(!session.pendingImportId || checkingImport || session.navigating || session.busy) return
    checkingImport=true
    const id=session.pendingImportId
    try {
      const job=await jobsApi.get(id)
      if (disposed || session.pendingImportId !== id) return
      if(job.state==='succeeded' && typeof job.result?.asset_id==='string') {
        await openProject(job.result.asset_id)
        if(router.currentRoute.value.name==='workspace' && project.assetId===job.result.asset_id) session.pendingImportId=''
      } else if(['failed','cancelled'].includes(job.state)) {session.error=job.error||'视频导入失败';session.pendingImportId=''}
    } finally {checkingImport=false}
  }
  async function refreshView(changes: ProgressJob[] | undefined, fetchSummary: boolean) {
    await session.connect()
    if (fetchSummary) await session.refreshSummary().catch(session.report)
    if (disposed) return
    if (session.navigating) {
      fullRefresh = true
      return
    }
    const route = router.currentRoute.value
    const tasks: Promise<unknown>[] = []
    const dockVisible = route.name === 'projects' && (jobs.pinned || jobs.drawerOpen)
    if (!dockVisible) jobs.initialized = false
    if (route.name === 'projects') {
      if (!changes || changes.some(job => job.kind !== 'live_product_clips')) {
        tasks.push(refreshProjects(projectFilter(route.query), true))
      }
      if (dockVisible && (!changes || changes.some(job => jobs.jobs.some(row => row.id === job.id)))) {
        tasks.push(jobs.refreshVisible())
      }
      if (!jobs.pinned && (session.liveClipsActive || session.liveClipsAttention) &&
          (!changes || changes.some(job => job.kind === 'live_product_clips'))) {
        tasks.push(jobs.refreshLiveClips())
      }
    }
    const workspaceId = route.name === 'workspace' && typeof route.params.id === 'string' ? route.params.id : ''
    if (workspaceId && (!changes || changes.some(job =>
      project.jobs.some(row => row.id === job.id) || project.latestAnalysis?.id === job.id || project.pendingAnalyzeId === job.id
    ))) {
      tasks.push(project.load(workspaceId, () =>
        !disposed && !session.navigating && router.currentRoute.value.fullPath === route.fullPath))
    }
    const results = await Promise.allSettled(tasks)
    if (!changes && !disposed) await checkImport()
    for (const result of results) if (result.status === 'rejected') throw result.reason
  }

  // Keep one request batch in flight. Changes received after it started need
  // one more pass, even when the first batch fails or a navigation intervenes.
  let tail = Promise.resolve()
  let queued: Promise<void> | undefined
  let fullRefresh = false, needSummary = false
  const progress = new Map<string, ProgressJob>()
  function scheduleRefresh(changes?: ProgressJob[], fetchSummary = false) {
    if (!changes) fullRefresh = true
    else for (const job of changes) progress.set(job.id, job)
    needSummary ||= fetchSummary
    // Manual actions wait for their own batch, never for a stream of later events.
    if (!queued) {
      queued = tail.then(runQueued).catch(session.report)
      tail = queued
    }
    return queued
  }
  async function runQueued() {
    queued = undefined
    if (disposed || session.navigating) return
    const changes = fullRefresh ? undefined : [...progress.values()]
    const fetchSummary = needSummary
    progress.clear()
    fullRefresh = needSummary = false
    await refreshView(changes, fetchSummary)
  }
  function refresh() { return scheduleRefresh(undefined, true) }
  async function controlJob(job: Pick<Job, 'id' | 'kind'>, action: string) {
    await session.act(async()=>{
      const updated=await jobsApi.control(job.id,action)
      if(['retry','acknowledge_asr_uncertain'].includes(action) && job.kind==='analyze' && updated.payload?.asset_id===project.assetId) {
        project.trackRetry(updated)
        session.message=action==='acknowledge_asr_uncertain'
          ? `已解除第 ${job.id.slice(-6)} 个 ASR 未确定标记，使用语音模型 ${String((updated.payload?.config as CloudConfig).asr_model)} 重试`
          : `已使用保存的语音模型 ${String((updated.payload?.config as CloudConfig).asr_model)} 重试`
      }
      await refresh()
    })
  }
  async function start() {
    try {
      disposed = false
      await router.isReady();await session.connect()
      if(disposed || stopEvents) return
      void preloadWorkspaceLayout().catch(() => {})
      stopNavigation = router.afterEach(() => {
        if (fullRefresh || progress.size) void scheduleRefresh()
      })
      stopBusy = watch(() => session.busy, busy => {
        if (!busy && session.pendingImportId) void scheduleRefresh()
      })
      let receivedSummary = false
      stopEvents=subscribeJobEvents({
        onJobs:event=>{
          if (disposed) return
          receivedSummary = true
          if (event) {
            needSummary = false
            session.applySummary(event)
          }
          void scheduleRefresh(event?.progress_jobs, !event)
        },
        onStatusChanged:()=>{
          const invoke=(window as Window & {__TAURI_INTERNALS__?:{invoke?:(command:string)=>Promise<void>}})
            .__TAURI_INTERNALS__?.invoke
          if(invoke) void invoke('flash_taskbar_for_job_status_change').catch(()=>{})
        },
        onOpen:()=>{if(session.error==='任务连接中断，正在尝试重连') session.error=''},
        onError:message=>{
          session.error=message
          if (!receivedSummary && message==='任务连接中断，正在尝试重连') {
            receivedSummary = true
            void session.refreshSummary().catch(session.report)
          }
        },
      })
    } catch(cause) {session.report(cause)}
  }
  function stop() {
    disposed=true
    stopNavigation?.()
    stopBusy?.()
    stopEvents?.()
    stopEvents=undefined
    fullRefresh=needSummary=false
    progress.clear()
  }
  return {goProjects,openProject,openFinecut,goEditor,go,refreshProjects,refresh,controlJob,start,stop}
}
export type Workspace = ReturnType<typeof createWorkspace>
const key: InjectionKey<Workspace> = Symbol.for('douyincut.workspace')
export function provideWorkspace(workspace: Workspace) {provide(key,workspace)}
export function useWorkspace() {
  const workspace=inject(key)
  if(!workspace) throw new Error('工作台服务未初始化')
  return workspace
}
