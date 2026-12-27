import { createRouter, createWebHashHistory, type RouterHistory } from 'vue-router'
import type { Pinia } from 'pinia'
import { useSessionStore } from './stores/session'
import { useProjectStore } from './stores/project'
import { filterQuery, projectFilter } from './stores/projects'
import FinecutView from './views/FinecutView.vue'
import ProjectsView from './views/ProjectsView.vue'
import WorkspaceView from './views/WorkspaceView.vue'
import SettingsView from './views/SettingsView.vue'
import LocalSettingsView from './views/LocalSettingsView.vue'
import LogsView from './views/LogsView.vue'
import LiveMonitoringView from './views/LiveMonitoringView.vue'
import DouyinPublishView from './views/DouyinPublishView.vue'

export function createAppRouter(pinia: Pinia, history: RouterHistory = createWebHashHistory()) {
  const session=useSessionStore(pinia),project=useProjectStore(pinia)
  const router=createRouter({history,routes:[
    {path:'/',redirect:'/live-monitoring'},
    {path:'/projects',name:'projects',component:ProjectsView},
    {path:'/projects/:id?/edit',name:'workspace',component:WorkspaceView},
    {path:'/live-monitoring',name:'live-monitoring',component:LiveMonitoringView},
    {path:'/finecut',name:'finecut',component:FinecutView},
    {path:'/publish',name:'publish',component:DouyinPublishView},
    {path:'/settings',name:'settings',component:SettingsView},
    {path:'/local-settings',name:'local-settings',component:LocalSettingsView},
    {path:'/logs',name:'logs',component:LogsView},
    {path:'/:pathMatch(.*)*',redirect:'/live-monitoring'},
  ],scrollBehavior:(_to,_from,saved)=>saved || {left:0,top:0}})
  let navigation=0
  router.beforeEach(async(to,from)=>{
    const current=++navigation
    session.navigating=true;project.invalidate()
    try {
      if(session.busy && from.matched.length) throw new Error('当前操作正在保存或提交，请完成后再切换页面')
      session.error=''
      if(to.name==='settings' && (to.query.section==='about' || to.query.section==='update')) {
        return {name:'local-settings',query:{section:'about'},replace:true}
      }
      if(to.name==='projects') {
        const query: Record<string, string | undefined>=filterQuery(projectFilter(to.query))
        if(to.query.kind==='finecut' || to.query.kind==='roughcut') query.kind=to.query.kind
        if(JSON.stringify(query)!==JSON.stringify(to.query)) return {name:'projects',query,replace:true}
      }
      await session.connect()
      if(current!==navigation) return false
      const workspaceId=to.name==='workspace' && typeof to.params.id==='string' ? to.params.id : ''
      if(workspaceId) project.checkSwitch(workspaceId)
      await project.persistDraft()
      if(current!==navigation) return false
      if(workspaceId) await project.load(workspaceId,()=>current===navigation)
      return current===navigation
    } catch(cause) {
      if(current===navigation) session.report(cause)
      // On a failed direct entry keep the requested address and render a retryable empty view.
      return !from.matched.length && current===navigation
    } finally {if(current===navigation) session.navigating=false}
  })
  router.onError(session.report)
  return router
}
