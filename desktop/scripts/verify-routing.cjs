// Exercise real Router guards/history and Pinia stores against an isolated API fixture.
const assert=require('node:assert/strict')
const path=require('node:path')
const {createPinia,setActivePinia}=require('pinia')
const {createMemoryHistory,isNavigationFailure,NavigationFailureType}=require('vue-router')
const {modules}=require('./test-modules.cjs')
const copy=value=>JSON.parse(JSON.stringify(value))
const draft={product_name:'奶黄千层',instructions:'去掉价格',target_duration_us:60e6,duration_tolerance_us:15e6}
const clip={candidate_id:'candidate',source_asset_id:'a',source_start_us:0,source_end_us:3e6,timeline_start_us:0,audio_gain_db:0}
const plan={id:'plan-a',product_id:'product-a',revision:1,status:'needs_review',schema_version:'1.0',
  canvas:{width:160,height:288,fps:25},target_duration_us:60e6,instructions:'去掉价格',warnings:[],subtitles:[],clips:[clip]}
let requests=[],saveFailure=false,releaseB,holdB=false
const drafts={a:copy(draft),b:{...draft,product_name:'其他商品'}}
const api=async(url,method='GET',body)=>{
  requests.push({url,method,body})
  if(url==='/auth') return {}
  if(url==='/jobs-summary') return {active:0,total:0,updated_at:0}
  if(url.startsWith('/projects?')) {
    const query=new URLSearchParams(url.split('?')[1]),page=Number(query.get('page'))
    return {items:[],total:43,page:Math.min(page,3),page_size:20,pages:3}
  }
  if(url==='/finecut') return []
  if(url==='/jobs') return []
  if(url.startsWith('/projects/')) {
    const id=url.split('/').at(-1)
    if(!drafts[id]) throw new Error('找不到对应记录')
    if(method==='PATCH') {
      if(saveFailure) throw new Error('资料保存失败')
      drafts[id]=copy(body);return copy(body)
    }
    if(id==='b' && holdB) await new Promise(resolve=>{releaseB=resolve})
    return copy({asset:{id,name:`${id}.mp4`,path:'mock.mp4',width:160,height:288,duration_us:180e6},
      draft:drafts[id],plans:id==='a'?[plan]:[],candidates:[],artifacts:[],jobs:[],latest_analysis:null})
  }
  throw new Error(`Unexpected request ${method} ${url}`)
}
function environment(request=api, subscribeJobEvents=()=>()=>{}) {
  const pinia=createPinia();setActivePinia(pinia)
  const loaded=modules({[path.resolve(__dirname,'../src/api.ts')]:{api:request},
    [path.resolve(__dirname,'../src/events.ts')]:{subscribeJobEvents}})
  const router=loaded.load('router.ts').createAppRouter(pinia,createMemoryHistory())
  return {pinia,router,loaded,session:loaded.load('stores/session.ts').useSessionStore(pinia),
    project:loaded.load('stores/project.ts').useProjectStore(pinia),
    list:loaded.load('stores/projects.ts').useProjectsStore(pinia),
    workspace:loaded.load('workspace.ts').createWorkspace(router)}
}
async function verifyEvents() {
  let events, release, releaseSummary, detailReads=0, listReads=0, summaryReads=0, flashes=0
  let state='running', hold=false
  const settle=()=>new Promise(resolve=>setImmediate(resolve))
  const summary={total:1,active:1,updated_at:1,attention:0,live_clips_active:0,live_clips_attention:0}
  const changed=(id,kind='analyze')=>({...summary,progress_jobs:[{id,kind}]})
  const env=environment(async(url,...args)=>{
    if(url==='/jobs-summary') {
      summaryReads++
      await new Promise(resolve=>{releaseSummary=resolve})
      return summary
    }
    if(url==='/jobs/imported') return {state:'succeeded',result:{asset_id:'a'}}
    if(url.startsWith('/projects?')) {
      listReads++
      if (hold) await new Promise(resolve=>{release=resolve})
    }
    const result=await api(url,...args)
    if(url==='/projects/a' && args[0]!=='PATCH') {
      detailReads++
      result.jobs=[{id:'mine',kind:'analyze',state,payload:{asset_id:'a'}}]
      result.latest_analysis=result.jobs[0]
      if(hold) await new Promise(resolve=>{release=resolve})
    }
    return result
  }, handlers=>{events=handlers;return ()=>{}})
  const {router,workspace,project,session}=env
  await router.push('/projects/a/edit')
  await workspace.start()
  project.productName='编辑中'
  project.selectedPlan.clips[0].source_end_us=1234
  events.onJobs(summary)
  await settle()
  assert.equal(summaryReads,0,'The first SSE snapshot supplies the summary')
  assert.equal(session.activeJobs,1)
  assert.equal(detailReads,2)
  events.onJobs(changed('other'))
  events.onJobs(changed('clip','live_product_clips'))
  await settle()
  assert.equal(detailReads,2,'Other projects and live progress cannot reload the editor')
  hold=true
  events.onJobs(changed('mine'))
  await settle()
  assert.equal(detailReads,3)
  state='succeeded'
  for(let i=0;i<8;i++) events.onJobs(changed('mine'))
  events.onJobs({...summary,active:0})
  const previousWindow=global.window
  try {
    global.window={__TAURI_INTERNALS__:{invoke:async command=>{
      assert.equal(command,'flash_taskbar_for_job_status_change');flashes++
    }}}
    events.onStatusChanged()
    assert.equal(flashes,1)
  } finally { global.window=previousWindow }
  await settle()
  assert.equal(detailReads,3,'Only one detail fetch may be in flight')
  hold=false;release();await settle()
  assert.equal(detailReads,4,'Burst requires one trailing refresh')
  assert.equal(project.jobs[0].state,'succeeded')
  assert.equal(session.activeJobs,0)
  assert.equal(project.productName,'编辑中')
  assert.equal(project.selectedPlan.clips[0].source_end_us,1234)
  await workspace.goProjects()
  events.onJobs(changed('clip','live_product_clips'))
  await settle()
  assert.equal(listReads,0,'Live progress does not invalidate project cards')
  events.onError('任务连接中断，正在尝试重连')
  events.onOpen()
  events.onJobs({...summary,active:0})
  await settle()
  assert.equal(session.error,'')
  assert.equal(listReads,1,'Reconnect resynchronizes even if counts match')
  events.onJobs()
  await settle()
  assert.equal(summaryReads,1)
  events.onJobs({...summary,active:0,attention:1})
  releaseSummary();await settle()
  assert.equal(session.attentionJobs,1,'A delayed HTTP fallback must not overwrite SSE')
  const before=listReads
  hold=true
  const first=workspace.refreshProjects(env.list.filter)
  const duplicate=workspace.refreshProjects({...env.list.filter})
  await settle()
  assert.equal(listReads,before+1,'Duplicate route requests share one page load')
  events.onJobs({...summary,active:0})
  await settle()
  assert.equal(listReads,before+1,'A completion cannot start a concurrent request for the same page')
  hold=false;release()
  await Promise.all([first,duplicate]);await settle()
  assert.equal(listReads,before+2,'A later completion still invalidates the old page')
  session.busy=true
  session.pendingImportId='imported'
  events.onJobs({...summary,active:0})
  await settle()
  assert.equal(router.currentRoute.value.name,'projects')
  session.busy=false
  await settle()
  assert.equal(router.currentRoute.value.name,'workspace')
  assert.equal(session.pendingImportId,'')
  workspace.stop()
  console.log('SSE checks passed: coalescing, taskbar, progress scope, final results, imports and draft retention.')
}
async function travel(router,delta) {
  await new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>{remove();reject(Error('History navigation did not finish'))},2000)
    const remove=router.afterEach(()=>{clearTimeout(timer);remove();resolve()})
    router.go(delta)
  })
}
async function verify() {
  const env=environment(),{router,project,list,session,workspace,loaded}=env
  await router.push('/');await router.isReady()
  assert.equal(router.currentRoute.value.name,'live-monitoring','Startup opens live monitoring')
  const requestsBeforeEmptyEditor = requests.length
  await workspace.goEditor()
  assert.equal(router.currentRoute.value.name,'workspace','Sidebar editor entry opens workspace even without an active project')
  assert.equal(router.currentRoute.value.fullPath,'/projects/edit')
  assert.equal(project.assetId,'')
  await workspace.refresh()
  assert.ok(!requests.slice(requestsBeforeEmptyEditor).some(r=>r.url.startsWith('/projects/')),
    'Opening or refreshing empty workspace must not request /projects/:id')
  await router.push('/projects?page=2&search=奶黄&status=completed');await router.isReady()
  assert.equal(session.connected,true)
  await workspace.refresh()
  assert.deepEqual({...list.filter},{page:2,search:'奶黄',status:'completed',sort:'created'})
  const listUrl=router.currentRoute.value.fullPath
  await workspace.openProject('a')
  assert.equal(router.currentRoute.value.fullPath,'/projects/a/edit')
  assert.equal(project.assetId,'a');assert.equal(project.selectedPlan.id,'plan-a')
  project.instructions='离开自动保存';project.toleranceSeconds=7
  project.selectedPlan.clips[0].source_end_us=2e6
  assert.equal(project.planDirty,true)
  await workspace.goProjects()
  assert.equal(drafts.a.instructions,'离开自动保存')
  await travel(router,-1)
  assert.equal(router.currentRoute.value.fullPath,'/projects/a/edit')
  assert.equal(project.planDirty,true,'Returning with browser Back preserves the session draft')
  await travel(router,1)
  assert.equal(router.currentRoute.value.name,'projects')
  const rejected=await router.push('/projects/b/edit')
  assert.ok(isNavigationFailure(rejected,NavigationFailureType.aborted))
  assert.equal(router.currentRoute.value.name,'projects')
  assert.equal(project.assetId,'a');assert.ok(session.error.includes('未保存调整'))
  await workspace.goProjects()
  assert.equal(decodeURI(router.currentRoute.value.fullPath),decodeURI(listUrl))
  await workspace.openProject('a')
  assert.equal(project.selectedPlan.clips[0].source_end_us,2e6)
  project.selectedPlan=copy(project.plans[0])
  project.productName='保存失败时保留输入'
  saveFailure=true
  await workspace.go('settings')
  assert.equal(router.currentRoute.value.name,'workspace')
  assert.equal(project.productName,'保存失败时保留输入')
  assert.equal(session.error,'资料保存失败')
  saveFailure=false
  session.busy=true
  await workspace.goProjects()
  assert.equal(router.currentRoute.value.name,'workspace','An in-flight mutation cannot navigate into another project')
  session.busy=false
  await workspace.go('settings')
  assert.equal(router.currentRoute.value.name,'settings')
  await router.push('/settings?section=update')
  assert.equal(router.currentRoute.value.name,'local-settings','Legacy update settings link redirects to local about section')
  assert.equal(router.currentRoute.value.query.section,'about')
  await workspace.go('local-settings')
  assert.equal(router.currentRoute.value.name,'local-settings','Local settings is reachable as its own sidebar destination')
  assert.equal(router.hasRoute('appearance'),false,'Appearance is part of local settings')
  await workspace.go('logs')
  assert.equal(router.currentRoute.value.name,'logs','Runtime logs are reachable as their own sidebar destination')
  // Navigation cancellation must also prevent the old detail request from replacing Pinia state.
  holdB=true
  const pending=router.push('/projects/b/edit')
  for(let n=0;n<30 && !releaseB;n++) await Promise.resolve()
  assert.equal(typeof releaseB,'function')
  await workspace.refresh()
  await router.push('/projects')
  releaseB();await pending;holdB=false
  assert.equal(router.currentRoute.value.name,'projects')
  assert.equal(project.assetId,'a','Cancelled project loads cannot commit stale state')
  await router.push('/projects/b/edit')
  assert.equal(project.assetId,'b');assert.equal(project.selectedPlan,null)
  await router.push('/projects/missing/edit')
  assert.equal(router.currentRoute.value.fullPath,'/projects/b/edit')
  assert.equal(project.assetId,'b')
  await workspace.go('live-monitoring')
  await workspace.goEditor()
  assert.equal(router.currentRoute.value.fullPath,'/projects/b/edit','goEditor reopens the active project when one is loaded')
  await workspace.goProjects()
  project.clear()
  await workspace.goEditor()
  assert.equal(router.currentRoute.value.fullPath,'/projects/edit','Clearing active project makes goEditor open the empty workspace')
  // A new Pinia/router pair simulates refreshing a bookmarked project URL.
  const reopened=environment()
  await reopened.router.push('/projects/a/edit')
  assert.equal(reopened.project.productName,'保存失败时保留输入')
  assert.equal(reopened.project.instructions,'离开自动保存')
  assert.equal(reopened.project.toleranceSeconds,7,'Tolerance survives navigation and reload')
  assert.equal(reopened.project.selectedPlan.clips[0].source_end_us,3e6,'Reload restores only the saved cut')
  assert.ok(!requests.some(r=>r.url.endsWith('/analyze')),'Deep links/history must not trigger paid analysis')
  const invalid=loaded.load('stores/projects.ts').projectFilter({page:'-2',search:['ignored'],status:'toString',sort:'invalid'})
  assert.deepEqual(invalid,{page:1,search:'',status:'all',sort:'created'})
  await reopened.router.push('/projects?page=-2&status=toString')
  assert.equal(reopened.router.currentRoute.value.fullPath,'/projects')
  await reopened.router.push('/projects?page=99&search=针织')
  await reopened.workspace.refresh()
  assert.equal(reopened.router.currentRoute.value.query.page,'3','Server page clamping updates the URL')
  await reopened.router.push('/unknown-url')
  assert.equal(reopened.router.currentRoute.value.name,'live-monitoring')
  assert.ok(!requests.some(r=>['/assets','/plans','/candidates','/exports'].includes(r.url)))
  console.log('Router/Pinia checks passed: deep links, query/history restore, draft/save guards, cancellation, isolation and no cloud submission.')
}
async function verifyProjectsUnifiedLoading() {
  let releaseFinecut
  let finecutFail = false
  const settle = () => new Promise(resolve => setImmediate(resolve))
  const env = environment(async (url, ...args) => {
    if (url.startsWith('/projects?')) {
      return {
        items: [{ id: 'p1', name: '粗剪项目.mp4', product_name: '粗剪商品', updated_at: 100, created_at: 100, status: 'completed', output_duration_us: 30e6 }],
        total: 1, page: 1, page_size: 24, pages: 1,
        status_counts: { all: 1, processing: 0, attention: 0, paused: 0, failed: 0, pending: 0, completed: 1, cancelled: 0 },
        pending_imports: [],
      }
    }
    if (url === '/finecut') {
      if (finecutFail) throw new Error('finecut transient error')
      await new Promise(resolve => { releaseFinecut = resolve })
      return [{ id: 'f1', product: '精剪商品', created: 200, updated: 200, state: 'succeeded' }]
    }
    return api(url, ...args)
  })
  const { router, workspace, list, session } = env
  await router.push('/projects')
  assert.equal(session.connected, true)
  const loadingPromise = workspace.refreshProjects({ page: 1, search: '', status: 'all', sort: 'created' })
  // Must enter loading synchronously when already connected to avoid an empty-state flash.
  assert.equal(list.loading, true, 'refreshProjects sets loading synchronously once connected')
  await settle()
  // Roughcut /projects has already resolved, but /finecut is still pending: neither should leak early.
  assert.equal(list.projectPage.items.length, 0, 'Roughcut projects must wait for finecut sessions before first commit')
  assert.equal(list.finecutSessions.length, 0)
  assert.equal(list.loading, true)
  releaseFinecut()
  await loadingPromise
  assert.equal(list.loading, false)
  assert.equal(list.projectPage.items.length, 1, 'Roughcut projects commit once both endpoints resolve')
  assert.equal(list.finecutSessions.length, 1, 'Finecut sessions persist in projects store alongside roughcut projects')
  assert.equal(list.finecutSessions[0].id, 'f1')
  // Transient finecut failure during a subsequent refresh must preserve cached finecut sessions.
  finecutFail = true
  await workspace.refreshProjects({ page: 1, search: '', status: 'all', sort: 'created' }, true)
  assert.equal(list.finecutSessions.length, 1, 'Cached finecut sessions are preserved on transient refresh error')
  console.log('Projects unified loading checks passed: atomic commit, synchronous loading and cached finecut retention.')
}
async function verifyKeepAliveWithPersistentVideoRoutes() {
  const vue = require('vue')
  const { createRouter, createMemoryHistory, RouterView, useRoute } = require('vue-router')
  const node = type => ({ type, children: [], parent: null, props: {} })
  const renderer = vue.createRenderer({
    createElement: t => node(t),
    createText: t => ({ type: '#text', text: t, parent: null }),
    createComment: t => ({ type: '#comment', text: t, parent: null }),
    setText: (n, t) => { n.text = t },
    setElementText: (n, t) => { n.children = [{ type: '#text', text: t, parent: n }] },
    insert: (el, p, anchor) => {
      if (el.parent) el.parent.children = el.parent.children.filter(c => c !== el)
      el.parent = p
      const i = anchor ? p.children.indexOf(anchor) : -1
      if (i >= 0) p.children.splice(i, 0, el); else p.children.push(el)
    },
    remove: el => { if (el.parent) { el.parent.children = el.parent.children.filter(c => c !== el); el.parent = null } },
    parentNode: el => el.parent,
    nextSibling: el => { if (!el.parent) return null; const i = el.parent.children.indexOf(el); return el.parent.children[i + 1] || null },
    patchProp: () => {},
  })
  const Live = vue.defineComponent({ name: 'LiveMonitoringView', render: () => vue.h('div', 'live') })
  const Logs = vue.defineComponent({ name: 'LogsView', render: () => vue.h('div', 'logs') })
  let projectsMounts = 0
  const Projects = vue.defineComponent({
    name: 'ProjectsView',
    setup() {
      projectsMounts++
      return () => vue.h('div', 'projects')
    },
  })
  const Finecut = vue.defineComponent({ name: 'FinecutView', render: () => vue.h('div', 'finecut') })
  const EmptyRouteView = vue.defineComponent({ name: 'EmptyRouteView', render: () => null })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/live-monitoring', name: 'live-monitoring', component: Live },
      { path: '/projects', name: 'projects', component: Projects },
      { path: '/finecut', name: 'finecut', component: Finecut },
      { path: '/logs', name: 'logs', component: Logs },
    ],
  })
  await router.push('/live-monitoring')
  await router.isReady()
  const Shell = vue.defineComponent({
    setup() {
      const route = useRoute()
      return () => vue.h(RouterView, null, {
        default: ({ Component }) => vue.h(vue.KeepAlive, { include: 'LiveMonitoringView,LogsView,DouyinPublishView,ProjectsView' }, {
          default: () => vue.h(route.name === 'finecut' ? EmptyRouteView : Component),
        }),
      })
    },
  })
  const errors = []
  const app = renderer.createApp(Shell)
  app.config.errorHandler = err => errors.push(err)
  app.use(router).mount(node('root'))
  for (const target of ['/projects', '/finecut', '/projects', '/logs', '/finecut', '/live-monitoring', '/projects', '/logs', '/live-monitoring']) {
    await router.push(target)
    await vue.nextTick()
  }
  assert.deepEqual(errors, [], 'Switching between KeepAlive views and persistent video routes must not throw deactivate errors')
  assert.equal(projectsMounts, 1, 'ProjectsView must stay cached in KeepAlive across repeated route switches')
  app.unmount()
  // Verify App.vue actually includes ProjectsView in KeepAlive
  const appVueSource = require('node:fs').readFileSync(path.resolve(__dirname, '../src/App.vue'), 'utf8')
  const keepAliveMatch = appVueSource.match(/<KeepAlive\s+include="([^"]+)"/)
  assert.ok(keepAliveMatch, 'App.vue must declare KeepAlive include list')
  assert.ok(keepAliveMatch[1].split(',').includes('ProjectsView'), 'App.vue KeepAlive must include ProjectsView')
  // Verify loadedFilterKey distinguishes same-filter silent refresh from filter/page changes (M3)
  const filterEnv = environment(async (url, ...args) => {
    if (url.startsWith('/projects?')) {
      const q = new URLSearchParams(url.split('?')[1])
      return {
        items: [], total: 48, page: Number(q.get('page') || 1), page_size: 24, pages: 2,
        status_counts: { all: 48, processing: 0, attention: 0, paused: 0, failed: 0, pending: 48, completed: 0, cancelled: 0 },
        pending_imports: [],
      }
    }
    return api(url, ...args)
  })
  await filterEnv.list.load({ page: 1, search: '', status: 'all', sort: 'created' })
  assert.equal(filterEnv.list.hasLoaded, true)
  assert.equal(filterEnv.list.loadedFilterKey, JSON.stringify({ page: 1, search: '', status: 'all', sort: 'created' }))
  const page2Load = filterEnv.list.load({ page: 2, search: '', status: 'all', sort: 'created' })
  assert.notEqual(filterEnv.list.loadedFilterKey, JSON.stringify(filterEnv.list.filter), 'Changing page must mark loadedFilterKey stale while loading')
  await page2Load
  assert.equal(filterEnv.list.loadedFilterKey, JSON.stringify({ page: 2, search: '', status: 'all', sort: 'created' }))
  const silentReload = filterEnv.list.load({ page: 2, search: '', status: 'all', sort: 'created' })
  assert.equal(filterEnv.list.loadedFilterKey, JSON.stringify(filterEnv.list.filter), 'Same-filter revisit refresh keeps loadedFilterKey matching')
  await silentReload
  console.log('KeepAlive + persistent video route checks passed: zero deactivate errors across transitions.')
}
verify().then(verifyEvents).then(verifyProjectsUnifiedLoading).then(verifyKeepAliveWithPersistentVideoRoutes).catch(error=>{console.error(error);process.exitCode=1})
