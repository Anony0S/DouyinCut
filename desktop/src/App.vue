<script setup lang="ts">
import SelectionSlider from './components/SelectionSlider.vue'
import { computed, defineComponent, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { RouterView, useRoute, useRouter } from 'vue-router'
import { useSessionStore } from './stores/session'
import { useProjectStore } from './stores/project'
import { useJobsStore } from './stores/jobs'
import { createWorkspace, provideWorkspace } from './workspace'
import { provideVideoImport } from './composables/useVideoImport'
import LiveIcon from './components/live/LiveIcon.vue'
import AppModal from './components/ui/AppModal.vue'
import WindowTitlebar from './components/WindowTitlebar.vue'
import ActivityIsland from './components/ActivityIsland.vue'
import UnifiedSettingsModal from './components/UnifiedSettingsModal.vue'
import FinecutSkillsManagerModal from './components/finecut/FinecutSkillsManagerModal.vue'
import WorkspaceView from './views/WorkspaceView.vue'
import FinecutView from './views/FinecutView.vue'
import { activityPreferences, appearanceReady } from './appearance'
import { notifyFloatingIslandRefresh, takePendingNotificationNavigation, type FloatingWorkbenchAction } from './floating-island'
import { matchesMainWindowSize } from './window-preferences'
import { hasUnsavedChanges as hasRegisteredUnsavedChanges } from './exit-guards'
import { useUpdateStatus } from './composables/useUpdateStatus'
import { jobsApi } from './services/jobs'
import { api } from './api'
import type { LiveMonitor } from './services/liveMonitoring'
import { assertNoRecording } from './services/updates'
const route=useRoute(),router=useRouter(),session=useSessionStore(),project=useProjectStore(),jobs=useJobsStore()
// Non-cached placeholder for persistent video routes so KeepAlive never wraps a v-if branch (avoids Vue 3 deactivate error).
const EmptyRouteView = defineComponent({ name: 'EmptyRouteView', render: () => null })
const workspaceVisited=ref(false), finecutVisited=ref(false)
watch(()=>route.name, name => {
  if (name === 'workspace') workspaceVisited.value = true
  else if (name === 'finecut') finecutVisited.value = true
}, { immediate: true })
const {busy,connected,activeJobs,error,errorRevision,message}=storeToRefs(session)
const {savedDraft,planDirty}=storeToRefs(project)
const settingsModalRef=ref<InstanceType<typeof UnifiedSettingsModal> | null>(null)
const skillsManagerRef=ref<InstanceType<typeof FinecutSkillsManagerModal> | null>(null)
const exitPrompt=ref<'drafts'|'activity'|'update'|null>(null), exiting=ref(false)
const exitIntent=ref<'exit'|'update'>('exit'), updateActiveJobs=ref(0)
const exitRequestActive=ref(false), activeLocalJobs=ref(0), activeCloudJobs=ref(0)
const { status: sharedUpdateStatus } = useUpdateStatus()
watch(() => Boolean(sharedUpdateStatus.value?.hasUpdate), available => {
  session.hasUpdateAvailable = available
}, { immediate: true })
function hasUnsavedChanges() {
  return busy.value || planDirty.value ||
    (Boolean(project.assetId) && savedDraft.value !== JSON.stringify(project.currentDraft())) ||
    hasRegisteredUnsavedChanges()
}
type ToastKind = 'success' | 'error'
type ToastMessage = { id: number; kind: ToastKind; text: string }
const toasts=ref<ToastMessage[]>([])
const toastTimers=new Map<number,number>()
let nextToastId=0
const workspace=createWorkspace(router)
provideWorkspace(workspace)
const {fileInput,selectFile}=provideVideoImport(workspace)
const sidebarViewport = window.matchMedia('(max-width: 1480px)')
// Only a change between stable, visible breakpoints may override a manual toggle.
const hasWindowSize = () => window.innerWidth !== 0 && window.innerHeight !== 0
const viewportUnavailable = () => document.hidden || !hasWindowSize()
let restoringSidebar = viewportUnavailable()
let sidebarSuspended = false
let stableWidth = hasWindowSize() ? window.innerWidth : 0
let restoreWidth: number | undefined
let lastNarrow = hasWindowSize() && sidebarViewport.matches
let sidebarTimer: number | undefined
let viewportRevision = 0
const sidebarCollapsed = ref(lastNarrow)
const sidebarInstant = ref(restoringSidebar)
const sidebarToggleLabel = computed(() => sidebarCollapsed.value ? '展开侧边栏' : '收起侧边栏')
const sidebarItems = [
  { route: 'live-monitoring', label: '直播监控', icon: 'radio', open: () => workspace.go('live-monitoring') },
  { route: 'workspace', label: '智能粗剪', icon: 'video', open: () => workspace.goEditor() },
  { route: 'finecut', label: '智能精剪', icon: 'sparkles', open: () => workspace.go('finecut') },
  { route: 'projects', label: '视频项目', icon: 'folder', open: () => workspace.goProjects() },
  { route: 'publish', label: '抖音发布', icon: 'upload', open: () => workspace.go('publish') },
] as const
function openUnifiedSettings() {
  if (session.skillsManagerOpen) {
    skillsManagerRef.value?.requestClose()
    return
  }
  if (session.settingsModalOpen) {
    settingsModalRef.value?.requestClose()
    return
  }
  session.openSettings()
}
function onGlobalKeydown(event: KeyboardEvent) {
  if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key === ',') {
    event.preventDefault()
    openUnifiedSettings()
  }
}
function cancelSidebarCheck() {
  viewportRevision++
  if (sidebarTimer !== undefined) window.clearTimeout(sidebarTimer)
  sidebarTimer = undefined
}

function toggleSidebar() {
  cancelSidebarCheck()
  lastNarrow = sidebarViewport.matches
  stableWidth = window.innerWidth
  restoreWidth = undefined
  restoringSidebar = false
  sidebarInstant.value = false
  sidebarCollapsed.value = !sidebarCollapsed.value
}

function freezeSidebar() {
  if (!restoringSidebar) restoreWidth = stableWidth
  restoringSidebar = true
  sidebarInstant.value = true
}

function suspendSidebar() {
  cancelSidebarCheck()
  sidebarSuspended = true
  freezeSidebar()
}

function resumeSidebar() {
  sidebarSuspended = false
  checkSidebarViewport()
}

function checkSidebarViewport() {
  cancelSidebarCheck()
  if (sidebarSuspended) return
  if (viewportUnavailable()) return freezeSidebar()
  if (!restoringSidebar && sidebarViewport.matches === lastNarrow) return

  const revision = viewportRevision
  sidebarTimer = window.setTimeout(async () => {
    sidebarTimer = undefined
    if (viewportUnavailable()) return
    const matchesWindow = await matchesMainWindowSize()
    if (revision !== viewportRevision || viewportUnavailable()) return
    if (!matchesWindow) return freezeSidebar()
    const narrow = sidebarViewport.matches
    // A maximized window can reappear at its normal width before returning to its original width.
    // Rebase the breakpoint on resume without changing the currently rendered sidebar.
    const resuming = restoreWidth !== undefined && (restoringSidebar || window.innerWidth === restoreWidth)
    if (!resuming && narrow !== lastNarrow) {
      sidebarInstant.value = restoringSidebar
      sidebarCollapsed.value = narrow
    }
    lastNarrow = narrow
    stableWidth = window.innerWidth
    if (!resuming || stableWidth === restoreWidth) restoreWidth = undefined
    restoringSidebar = false
  }, 100)
}

function onWindowResize() {
  if (restoringSidebar || viewportUnavailable()) checkSidebarViewport()
  else if (lastNarrow === sidebarViewport.matches) stableWidth = window.innerWidth
}

onMounted(() => {
  sidebarViewport.addEventListener('change', checkSidebarViewport)
  window.addEventListener('resize', onWindowResize)
  window.addEventListener('blur', suspendSidebar)
  window.addEventListener('focus', resumeSidebar)
  window.addEventListener('douyincut-window-hiding', suspendSidebar)
  window.addEventListener('douyincut-window-restored', resumeSidebar)
  document.addEventListener('visibilitychange', checkSidebarViewport)
  checkSidebarViewport()
})
onUnmounted(() => {
  cancelSidebarCheck()
  sidebarViewport.removeEventListener('change', checkSidebarViewport)
  window.removeEventListener('resize', onWindowResize)
  window.removeEventListener('blur', suspendSidebar)
  window.removeEventListener('focus', resumeSidebar)
  window.removeEventListener('douyincut-window-hiding', suspendSidebar)
  window.removeEventListener('douyincut-window-restored', resumeSidebar)
  document.removeEventListener('visibilitychange', checkSidebarViewport)
})
function dismissToast(id:number) {
  toasts.value=toasts.value.filter(item=>item.id!==id)
  const timer=toastTimers.get(id)
  if(timer!==undefined) window.clearTimeout(timer)
  toastTimers.delete(id)
}
function pushToast(kind:ToastKind,text:string) {
  if(toasts.value.length>=4) dismissToast(toasts.value[0].id)
  const id=++nextToastId
  toasts.value=[...toasts.value,{id,kind,text}]
  toastTimers.set(id,window.setTimeout(()=>dismissToast(id),kind==='error'?9000:6000))
}
watch(errorRevision,()=>{if(error.value) pushToast('error',error.value)})
watch(message,value=>{if(value) pushToast('success',value)})
onMounted(workspace.start)
async function inspectExitRequest(intent: 'exit' | 'update' = 'exit') {
  if(exitRequestActive.value || exiting.value) return
  exitRequestActive.value=true
  exitIntent.value=intent
  try {
    if(hasUnsavedChanges()) {exitPrompt.value='drafts';return}
    await confirmActivityExit()
  } catch(cause) {
    session.report(cause)
    exitRequestActive.value=false
  }
}
async function confirmActivityExit() {
  if(exitIntent.value==='update') {
    const [summary,monitors]=await Promise.all([jobsApi.summary(),api<LiveMonitor[]>('/live/monitors')])
    assertNoRecording(monitors)
    updateActiveJobs.value=summary.active
    exitPrompt.value='update'
    return
  }
  const jobs=await jobsApi.list()
  const activeStates=['queued','running','pause_requested','cancel_requested']
  activeLocalJobs.value=jobs.filter(job=>['import','preview','export','jianying','live_product_clips'].includes(job.kind) &&
    activeStates.includes(job.state)).length
  activeCloudJobs.value=jobs.filter(job=>['analyze','finecut'].includes(job.kind) && activeStates.includes(job.state)).length
  if(activeLocalJobs.value || activeCloudJobs.value) {exitPrompt.value='activity';return}
  await beginExit()
}
async function beginExit() {
  let retryInstall = true
  exitPrompt.value=null
  exiting.value=true
  try {
    await nextTick()
    const tauri=(window as Window & {__TAURI_INTERNALS__?:{invoke:(command:string,args?:Record<string,unknown>)=>Promise<unknown>}}).__TAURI_INTERNALS__
    if(!tauri) throw new Error('无法连接桌面退出控制')
    if(exitIntent.value==='update') {
      assertNoRecording(await api<LiveMonitor[]>('/live/monitors'))
      workspace.stop()
      try {
        await tauri.invoke('install_update')
      } catch (error) {
        const status = await tauri.invoke('get_update_status').catch(() => null) as { phase: string } | null
        retryInstall = status?.phase === 'ready'
        throw error
      }
    } else {
      workspace.stop()
      await tauri.invoke('complete_exit')
    }
  } catch(cause) {
    workspace.start()
    exiting.value=false
    exitRequestActive.value=false
    exitPrompt.value = exitIntent.value === 'update' ? (retryInstall ? 'update' : null) : 'activity'
    session.report(cause)
  }
}
function cancelExit() {
  exitPrompt.value=null
  exitRequestActive.value=false
}
function returnToSave() {
  exitPrompt.value=null
  exitRequestActive.value=false
}
function continueExit() {
  exitPrompt.value=null
  void confirmActivityExit().catch(cause=>{session.report(cause);cancelExit()})
}
function onExitRequest() { void inspectExitRequest() }
function onUpdateRequest() { void inspectExitRequest('update') }
async function navigateWorkbenchAction(action: FloatingWorkbenchAction) {
  if (action.kind === 'restore') return
  if (action.kind === 'settings') {
    if (session.skillsManagerOpen) {
      skillsManagerRef.value?.requestClose()
      if (session.skillsManagerOpen) return
    }
    session.openSettings(action.section)
    return
  }
  if (action.kind === 'publish') {
    if (route.name !== 'publish') await workspace.go('publish')
    return
  }
  if (action.kind === 'live-monitoring') {
    if (route.name !== 'live-monitoring') await workspace.go('live-monitoring')
    if (action.roomId && route.name === 'live-monitoring') {
      session.recordingTarget = { id: action.roomId, sessionId: action.sessionId || '' }
    }
    return
  }
  if (action.kind === 'finecut') {
    await workspace.openFinecut(action.sessionId)
    return
  }
  if (action.kind === 'projects') {
    if (action.assetId && action.scope === 'project') {
      await workspace.openProject(action.assetId)
      return
    }
    if (route.name !== 'projects') await workspace.goProjects()
    if (route.name !== 'projects') return
    if (action.assetId) void jobs.focusProject(action.assetId, action.title || '')
    else void jobs.setScope(action.scope === 'attention' ? 'attention' : action.scope === 'live_clips' ? 'live_clips' : 'all')
    if (!jobs.pinned || window.matchMedia('(max-width: 1160px)').matches) jobs.drawerOpen = true
  }
}
async function onActivityNavigate(event: Event) {
  const action = (event as CustomEvent<FloatingWorkbenchAction>).detail
  if (!action) return
  await navigateWorkbenchAction(action)
}
watch(() => session.activityRevision, () => {
  if (activityPreferences.value.enabled && activityPreferences.value.floating) {
    void notifyFloatingIslandRefresh().catch(() => {})
  }
})
function consumePendingNotificationNavigation() {
  void takePendingNotificationNavigation().then(action=>{if(action) void navigateWorkbenchAction(action)}).catch(()=>{})
}
onMounted(()=>{
  window.addEventListener('douyincut-exit-request',onExitRequest)
  window.addEventListener('douyincut-update-request',onUpdateRequest)
  window.addEventListener('douyincut-activity-navigate',onActivityNavigate)
  window.addEventListener('douyincut-notification-wake',consumePendingNotificationNavigation)
  window.addEventListener('keydown',onGlobalKeydown)
  consumePendingNotificationNavigation()
})
onUnmounted(()=>{window.removeEventListener('douyincut-exit-request',onExitRequest);window.removeEventListener('douyincut-update-request',onUpdateRequest);window.removeEventListener('douyincut-activity-navigate',onActivityNavigate);window.removeEventListener('douyincut-notification-wake',consumePendingNotificationNavigation);window.removeEventListener('keydown',onGlobalKeydown);workspace.stop();for(const timer of toastTimers.values()) window.clearTimeout(timer);toastTimers.clear()})
</script>
<template>
  <div class="app-shell" :class="{ 'sidebar-collapsed': sidebarCollapsed, 'sidebar-instant': sidebarInstant }">
    <WindowTitlebar title="DouyinCut · 服装直播剪辑" :show-icon="false">
      <template v-if="!appearanceReady || activityPreferences.enabled" #center>
        <ActivityIsland v-if="appearanceReady" />
      </template>
    </WindowTitlebar>
    <aside class="sidebar">
      <div class="brand">
        <span class="brand-icon" aria-hidden="true">
          <svg viewBox="0 0 32 32" fill="currentColor">
            <path fill-rule="evenodd" d="M6 5h8a11 11 0 0 1 0 22H6v-8l4-2v6h4a7 7 0 0 0 0-14h-4v5l-4 2z"/>
            <path d="M13 12.5 19 16l-6 3.5z"/>
          </svg>
        </span>
        <div>DouyinCut<small>服装直播剪辑工作台</small></div>
      </div>
      <nav id="sidebar-navigation" class="sidebar-navigation" aria-label="主导航">
        <SelectionSlider :selection="route.name" vertical full-width />
        <div v-for="item in sidebarItems" :key="item.route"
          :class="{ 'ui-tooltip ui-tooltip-right': sidebarCollapsed }" :data-tip="sidebarCollapsed ? item.label : undefined">
          <button type="button" class="sidebar-link" :class="{ active: route.name === item.route }"
            :aria-current="route.name === item.route ? 'page' : undefined" :aria-label="sidebarCollapsed ? item.label : undefined"
            :disabled="busy" @click="item.open">
            <LiveIcon :name="item.icon" />
            <span class="sidebar-caption" :aria-hidden="sidebarCollapsed">
              <span class="nav-text">{{ item.label }}</span>
              <span v-if="item.route === 'projects' && activeJobs > 0" class="nav-badge nav-badge-live" :title="`${activeJobs} 项后台任务进行中`">
                <span class="nav-pulse-dot" aria-hidden="true"></span>{{ activeJobs }}
              </span>
            </span>
          </button>
        </div>
      </nav>
      <div class="sidebar-footer-nav" role="group" aria-label="工具与设置">
        <div :class="{ 'ui-tooltip ui-tooltip-right': sidebarCollapsed }" :data-tip="sidebarCollapsed ? '运行日志' : undefined">
          <button type="button" class="sidebar-link" :class="{ active: route.name === 'logs' }"
            :aria-current="route.name === 'logs' ? 'page' : undefined" :aria-label="sidebarCollapsed ? '运行日志' : undefined"
            :disabled="busy" @click="workspace.go('logs')">
            <LiveIcon name="document" />
            <span class="sidebar-caption" :aria-hidden="sidebarCollapsed">
              <span class="nav-text">运行日志</span>
            </span>
          </button>
        </div>
        <div :class="{ 'ui-tooltip ui-tooltip-right': sidebarCollapsed }" :data-tip="sidebarCollapsed ? '设置' : undefined">
          <button type="button" class="sidebar-link"
            :class="{ active: session.settingsModalOpen || route.name === 'settings' || route.name === 'local-settings' }"
            :aria-label="sidebarCollapsed ? '设置' : undefined"
            :title="sidebarCollapsed ? undefined : (!connected ? '本地服务未连接 · 请检查运行日志或重试连接 (Ctrl+,)' : '设置 (Ctrl+,)')"
            :disabled="busy" @click="openUnifiedSettings">
            <LiveIcon name="settings" />
            <span class="sidebar-caption" :aria-hidden="sidebarCollapsed">
              <span class="nav-text">设置</span>
              <span v-if="session.hasUpdateAvailable" class="sidebar-status-dot bg-primary" title="发现新版本" aria-hidden="true"></span>
              <span v-else-if="!connected" class="sidebar-status-dot bg-warning" title="本地服务未连接" aria-hidden="true"></span>
            </span>
          </button>
        </div>
      </div>
      <button type="button" class="sidebar-edge-toggle"
        :aria-label="sidebarToggleLabel" :title="sidebarToggleLabel"
        :aria-expanded="!sidebarCollapsed" aria-controls="sidebar-navigation"
        @click="toggleSidebar">
        <LiveIcon :name="sidebarCollapsed ? 'sidebar-expand' : 'sidebar-collapse'" />
      </button>
    </aside>

    <main :class="{ 'workspace-main': route.name==='workspace', 'finecut-main': route.name==='finecut', 'live-monitoring-main': route.name==='live-monitoring', 'projects-main': route.name==='projects', 'publish-main': route.name==='publish', 'logs-main': route.name==='logs' }">
      <input ref="fileInput" class="hidden" type="file" accept="video/*,.mkv,.flv,.ts" @change="selectFile"/>
      <div v-if="workspaceVisited" class="persistent-view-host" :class="{ 'is-view-hidden': route.name !== 'workspace' }" :aria-hidden="route.name !== 'workspace'">
        <WorkspaceView :active="route.name === 'workspace'" />
      </div>
      <div v-if="finecutVisited" class="persistent-view-host" :class="{ 'is-view-hidden': route.name !== 'finecut' }" :aria-hidden="route.name !== 'finecut'">
        <FinecutView :active="route.name === 'finecut'" />
      </div>
      <RouterView v-slot="{ Component }">
        <KeepAlive include="LiveMonitoringView,LogsView,DouyinPublishView,ProjectsView">
          <component :is="(route.name === 'workspace' || route.name === 'finecut') ? EmptyRouteView : Component" />
        </KeepAlive>
      </RouterView>
    </main>
    <UnifiedSettingsModal ref="settingsModalRef" />
    <FinecutSkillsManagerModal ref="skillsManagerRef" />
    <div class="ui-toast-stack" aria-live="polite" aria-relevant="additions text">
      <div v-for="toast in toasts" :key="toast.id" class="ui-toast" :class="`ui-toast-${toast.kind}`" :role="toast.kind==='error'?'alert':'status'">
        <LiveIcon :name="toast.kind==='error'?'alert':'check'" />
        <span class="ui-toast-message">{{ toast.text }}</span>
        <button class="ui-btn ui-btn-ghost ui-btn-sm ui-btn-icon -mt-1.5 -mr-1.5" type="button" aria-label="关闭提示" @click="dismissToast(toast.id)">
          <LiveIcon name="close" />
        </button>
      </div>
    </div>
    <AppModal
      :open="Boolean(exitPrompt)"
      :title="exitPrompt==='drafts'?'有未保存的修改':exitPrompt==='update'?'退出并安装更新？':activeCloudJobs?'退出并暂停当前任务？':'退出并暂停本地任务？'"
      size="custom"
      box-class="max-w-[520px]"
      :danger="exitPrompt !== 'update'"
      :show-close="false"
      :close-on-backdrop="false"
      :z-index="100"
      aria-labelledby="exit-title"
      @close="cancelExit">
      <template #icon>
        <LiveIcon :name="exitPrompt === 'update' ? 'refresh' : 'alert'" />
      </template>
      <div class="space-y-2.5 text-[13px] leading-[1.7] text-[var(--text-secondary)]">
        <p id="exit-description" v-if="exitPrompt==='drafts'" class="m-0">当前项目、片段方案或设置中有未保存内容。可以返回保存，或明确放弃这些修改后退出。</p>
        <template v-else-if="exitPrompt==='update'">
          <p id="exit-description" class="m-0">应用将安全退出并自动覆盖安装新版本，安装完成后将自动重新打开应用。项目数据、原始视频和云端连接设置会保留。</p>
          <p v-if="updateActiveJobs" class="m-0">当前有 {{ updateActiveJobs }} 项后台任务。退出会暂停本地工作并中断本机等待；未完成的云端请求重新打开后可能直接重发，产生额外费用。</p>
        </template>
        <template v-else>
          <p v-if="activeLocalJobs" class="m-0">当前有 {{ activeLocalJobs }} 项本地导入、预览或导出工作。退出后会在安全检查点暂停，重新打开应用后可手动恢复。</p>
          <p v-if="activeCloudJobs" id="exit-description" class="m-0">当前有 {{ activeCloudJobs }} 项后台分析任务。退出会中断本机等待，但不等于撤销已到达云端的请求；重新打开后会直接重发未完成阶段，可能重复执行并产生费用。</p>
          <p v-else id="exit-description" class="m-0">退出后本地任务会在安全检查点暂停，重新打开应用后可手动恢复。</p>
        </template>
        <p v-if="exitPrompt==='drafts'" class="hint m-0 pt-1">选择“返回保存”不会自动保存或清除草稿。</p>
      </div>
      <template #footer>
        <button v-if="exitPrompt==='drafts'" type="button" class="ui-btn ui-btn-primary ui-btn-md" autofocus @click="returnToSave">返回保存</button>
        <button v-else type="button" class="ui-btn ui-btn-secondary ui-btn-md" @click="cancelExit">继续使用</button>
        <button v-if="exitPrompt==='drafts' && exitIntent==='update'" type="button" class="ui-btn ui-btn-danger ui-btn-md" @click="continueExit">放弃并继续更新</button>
        <button v-else-if="exitPrompt==='drafts'" type="button" class="ui-btn ui-btn-danger ui-btn-md" @click="continueExit">放弃并退出</button>
        <button v-else-if="exitPrompt==='update'" type="button" class="ui-btn ui-btn-primary ui-btn-md" @click="beginExit">退出并安装</button>
        <button v-else type="button" class="ui-btn ui-btn-danger ui-btn-md" @click="beginExit">退出并暂停</button>
      </template>
    </AppModal>
    <AppModal
      :open="exiting"
      size="custom"
      box-class="max-w-[420px]"
      :closable="false"
      :close-on-backdrop="false"
      :close-on-esc="false"
      :show-close="false"
      flush-body
      :z-index="100"
      aria-label="正在安全退出">
      <div class="exit-progress" role="status" aria-live="polite">
        <span class="ui-spinner ui-spinner-md" aria-hidden="true"></span>
        <h2 class="ui-modal-title">正在安全退出</h2>
        <p class="m-0 text-[13px] text-[var(--text-secondary)]">正在暂停本地任务并关闭应用自己的后台进程。</p>
      </div>
    </AppModal>
  </div>
</template>
