// Exercise the actual App workflow without network, credentials or a real video.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vue = require('vue')
const { parse, compileScript } = require('vue/compiler-sfc')
const ts = require('typescript')

const {modules}=require('./test-modules.cjs')
const {createPinia,setActivePinia,storeToRefs}=require('pinia')
const {createMemoryHistory}=require('vue-router')
const copy = value => JSON.parse(JSON.stringify(value))
let bindings, uploaded, analyzeBody, savedDraft
let failDefaultSave=false
let releaseOtherProject
const requests=[]
const coverSearches=[]
let coverRequest
let coverPrompts=[{id:'default',name:'默认提示词',prompt:'# 默认生成要求'}]
let editingPrompts=[{id:'default',name:'通用商品口播',prompt:'保留上身效果、版型、面料和穿着感受的介绍，去掉价格、优惠、催单、无关互动及重复口播，保持表达完整。',is_default:true}]
let localCoverReferences=[{id:'local',url:'/reference-local.png'}]
const networkCoverReference={id:'network',url:'/reference-network.png'}
const xingdongliCoverReference={id:'xingdongli',url:'/reference-xingdongli.png'}
const asset = { id: 'video', name: '奶黄千层.mp4', path: 'local.mp4', duration_us: 250e6, width: 160, height: 120 }
const lists = { '/assets': [], '/products': [], '/candidates': [], '/plans': [], '/jobs': [], '/exports': [] }
const config = { region: 'cn', base_url: 'https://service.example/v1', planner_model: 'text', asr_model: 'audio',
  oss_endpoint: 'https://oss.example', oss_bucket: 'bucket',
  chat_timeout_seconds: 300 }
const api = async (url, method = 'GET', body) => {
  requests.push(url)
  if (url === '/auth') return {}
  if (url === '/product-platform/products/search') {
    coverSearches.push(body.keyword)
    if (body.keyword === '星动力取图失败') {
      return {product:{id:'xingdongli-product',title:body.keyword},reference_images:[],
        reference_image_error:'星动力商品图片超过 20 MiB'}
    }
    if (body.keyword === '星动力商品') {
      assert.equal(body.refresh,true)
      return {product:{id:'xingdongli-product',title:body.keyword},reference_images:[xingdongliCoverReference]}
    }
    return {product:{id:body.keyword,title:body.keyword}}
  }
  if (url === '/product-platform/products/images') return {images:[networkCoverReference]}
  if (url === '/assets/video/cover-references') return {images:copy(localCoverReferences)}
  if (url === '/assets/video/cover-references/local' && method === 'DELETE') {
    localCoverReferences=[]
    return {deleted:true}
  }
  if (url === '/assets/video/covers') {
    coverRequest=copy(body)
    return {id:'cover',state:'queued'}
  }
  if (url === '/settings/cover-prompts') {
    if (method === 'GET') return copy(coverPrompts)
    const added = {id:'custom', ...body}
    coverPrompts.push(added)
    return copy(added)
  }
  if (url === '/settings/cover-prompts/custom') {
    if (method === 'DELETE') {
      coverPrompts = coverPrompts.filter(item => item.id !== 'custom')
      return {deleted:true}
    }
    const updated = {id:'custom', ...body}
    coverPrompts = coverPrompts.map(item => item.id === updated.id ? updated : item)
    return copy(updated)
  }
  if (url === '/settings/editing-prompts') {
    if (method === 'GET') return copy(editingPrompts)
    const makeDefault = Boolean(body.is_default) || !editingPrompts.length
    if (makeDefault) editingPrompts = editingPrompts.map(item => ({...item, is_default: false}))
    const added = {id:'edit-custom', name:body.name.trim(), prompt:body.prompt.trim(), is_default:makeDefault}
    editingPrompts.push(added)
    return copy(added)
  }
  if (url === '/settings/editing-prompts/edit-custom/default' && method === 'POST') {
    if (failDefaultSave) throw new Error('默认要求保存失败')
    editingPrompts = editingPrompts.map(item => ({...item, is_default: item.id === 'edit-custom'}))
    return copy(editingPrompts)
  }
  if (url === '/settings/editing-prompts/edit-custom') {
    if (method === 'DELETE') {
      const removed = editingPrompts.find(item => item.id === 'edit-custom')
      editingPrompts = editingPrompts.filter(item => item.id !== 'edit-custom')
      if (removed?.is_default && editingPrompts.length) editingPrompts[0].is_default = true
      return {deleted:true}
    }
    const makeDefault = Boolean(body.is_default)
    if (makeDefault) editingPrompts = editingPrompts.map(item => ({...item, is_default: false}))
    const updated = {id:'edit-custom', name:body.name.trim(), prompt:body.prompt.trim(), is_default:makeDefault}
    editingPrompts = editingPrompts.map(item => item.id === updated.id ? updated : item)
    if (!editingPrompts.some(item => item.is_default) && editingPrompts.length) editingPrompts[0].is_default = true
    return copy(editingPrompts.find(item => item.id === updated.id))
  }
  if (url === '/jobs-summary') return {active:0}
  if (url.startsWith('/projects?')) return {items:lists['/assets'].map(item=>({...item,product_name:savedDraft?.product_name||'',status:'pending',updated_at:1,plan_id:null,output_duration_us:null})),total:lists['/assets'].length,page:1,page_size:20,pages:1}
  if (url.startsWith('/jobs/') && !url.endsWith('/retry') && !url.endsWith('/transcript')) return copy(lists['/jobs'].find(task=>url===`/jobs/${task.id}`))
  if (url === '/projects/video') {
    if(method==='PATCH') { savedDraft=copy(body); return copy(body) }
    return copy({asset,draft:savedDraft||{product_name:'',prompt_id:'default',prompt_name:'通用商品口播',instructions:bindings.defaultInstructions,supplement:'',target_duration_us:60e6,duration_tolerance_us:15e6},
      plans:lists['/plans'],candidates:lists['/candidates'],artifacts:lists['/exports'],jobs:lists['/jobs'],latest_analysis:lists['/jobs'].find(task=>task.kind==='analyze')||null})
  }
  if (url === '/projects/other') {
    if(method==='GET') {
      await new Promise(resolve=>{releaseOtherProject=resolve})
      return copy({asset:{...asset,id:'other',name:'其他商品.mp4'},
        draft:{product_name:'另一款商品',prompt_id:null,prompt_name:'',instructions:'保留面料介绍',supplement:'重点突出面料',target_duration_us:90e6,duration_tolerance_us:10e6},
        plans:[],candidates:[],artifacts:[],jobs:[],latest_analysis:null})
    }
    return copy(body)
  }
  if (url === '/settings/cloud') return { config, secrets: {}, secret_previews: {} }
  if (url === '/jobs/analysis/transcript') return { ready: true, sentences: [
    {start_us: 0, end_us: 5e6, text: '上身显瘦。'}, {start_us: 20e6, end_us: 25e6, text: '面料柔软。'}] }
  if (url === '/jobs/analysis/retry') {
    const task = lists['/jobs'].find(job => job.id === 'analysis')
    task.state = 'queued'; task.error = null; task.payload.config = copy(config)
    return copy(task)
  }
  if (lists[url]) return copy(lists[url])
  if (url === '/assets/video/analyze') {
    analyzeBody = copy(body)
    const job = { id: 'analysis', kind: 'analyze', state: 'queued', progress: 0, payload: { asset_id: 'video', ...body } }
    lists['/jobs'].unshift(job)
    return copy(job)
  }
  if (url === '/plans/roughcut' && method === 'PATCH') {
    const saved = { ...copy(body), revision: body.revision + 1, status: 'needs_review' }
    lists['/plans'] = [saved]
    return copy(saved)
  }
  throw new Error(`Unexpected route ${url}`)
}
const uploadVideo = async file => {
  uploaded = file
  const job = { id: 'import', kind: 'import', state: 'queued', progress: 0, payload: {} }
  lists['/jobs'].unshift(job)
  return copy(job)
}
const loaded=modules({[path.resolve(__dirname,'../src/api.ts')]:{api,uploadVideo},
  [path.resolve(__dirname,'../src/events.ts')]:{subscribeJobEvents:()=>()=>{}}})
const pinia=createPinia();setActivePinia(pinia)
const {createAppRouter}=loaded.load('router.ts')
const router=createAppRouter(pinia,createMemoryHistory())
const project=loaded.load('stores/project.ts').useProjectStore(pinia)
// Cross-check the reactive index against the original strict overlap predicate.
{
  const { transcriptSelection, isTranscriptSentenceSelected } = loaded.load('stores/project.ts')
  const lines = vue.ref(Array.from({length:5000}, (_,i)=>({start_us:i,end_us:i+1,text:String(i)})))
  const span = (source_start_us,source_end_us)=>({source_start_us,source_end_us})
  const plan = vue.ref({clips:[span(42,80),span(1,20),span(6,9),span(79,100)]})
  const rows = vue.computed(()=>transcriptSelection(lines.value,plan.value?.clips ?? []))
  function verifySelection() {
    assert.deepEqual(rows.value.map(row=>row.selected),
      lines.value.map(line=>isTranscriptSentenceSelected(line,plan.value?.clips ?? [])))
  }
  verifySelection()
  plan.value.clips[0].source_start_us = 71
  verifySelection()
  plan.value.clips.splice(0,2,span(4500,5000))
  verifySelection()
  plan.value = {clips:[span(0,1)]}
  verifySelection()
  lines.value[0].start_us = 1
  lines.value = [{start_us:0,end_us:1,text:'replacement'}, ...lines.value.slice(1,10)]
  verifySelection()
  plan.value = null
  verifySelection()
}
const session=loaded.load('stores/session.ts').useSessionStore(pinia)
const workspace=loaded.load('workspace.ts').createWorkspace(router)
const {provideVideoImport}=loaded.load('composables/useVideoImport.ts')
const node = type => ({ type, children: [], parent: null })
const renderer = vue.createRenderer({
  createElement: node, createText: node, createComment: node,
  setText() {}, setElementText() {}, patchProp() {},
  insert(el, parent) { parent.children.push(el); el.parent = parent }, remove() {},
  parentNode: el => el.parent, nextSibling: () => null,
})
const settle = async () => { for (let i = 0; i < 12; i++) { await Promise.resolve(); await vue.nextTick() } }

async function verify() {
  const app = renderer.createApp({ setup() {
    bindings={...storeToRefs(project),...storeToRefs(session),...project,
      ...storeToRefs(project),...storeToRefs(session),...workspace,...provideVideoImport(workspace),
      defaultInstructions:project.defaultInstructions,
      page:vue.computed(()=>router.currentRoute.value.name),
      navigate:name=>name==='projects' ? workspace.goProjects() : workspace.go(name)}
    return () => vue.h('div')
  } })
  app.use(pinia);app.mount(node('root'));await router.push('/projects');await router.isReady();await workspace.refresh(); await settle()
  try {
    assert.equal(bindings.error.value, '')
    assert.equal(bindings.page.value,'projects')
    const file = { name: '奶黄千层.mp4' }
    const input = { files: [file], value: 'selected-file' }
    await bindings.selectFile({ target: input })
    assert.equal(uploaded, file)
    assert.equal(input.value, '')
    assert.equal(bindings.pendingImportId.value, 'import')
    lists['/assets'] = [asset]
    Object.assign(lists['/jobs'][0], { state: 'succeeded', result: { asset_id: 'video' } })
    await bindings.refresh()
    assert.equal(bindings.assetId.value, 'video')
    assert.equal(bindings.page.value, 'workspace')
    assert.equal(bindings.assets.value.length, 1)
    await bindings.analyze()
    assert.equal(bindings.error.value, '请先填写商品名称')
    assert.equal(analyzeBody, undefined)
    bindings.productName.value = ' 奶黄千层 '
    bindings.toleranceSeconds.value = 8
    bindings.instructions.value = ''
    bindings.refreshAsr.value = true
    await bindings.analyze()
    assert.equal(analyzeBody.product_name, '奶黄千层')
    assert.ok(!('product_info' in analyzeBody))
    assert.ok(!('short_filler_filter' in analyzeBody))
    assert.equal(analyzeBody.duration_tolerance_us,8e6)
    assert.equal(analyzeBody.target_duration_us, 60e6)
    assert.equal(analyzeBody.refresh_asr, true)
    assert.equal(bindings.refreshAsr.value, false, 'Explicit ASR refresh must not remain enabled for future tasks')
    assert.ok(analyzeBody.instructions.includes('去掉价格'))
    assert.equal(bindings.analyzingAsset.value, true)
    const clip = (id, start, timeline) => ({ candidate_id: id, source_asset_id: 'video', source_start_us: start,
      source_end_us: start + 5e6, timeline_start_us: timeline, audio_gain_db: 0 })
    const plan = { id: 'roughcut', product_id: 'product', revision: 1, status: 'needs_review', schema_version: '1.0',
      target_duration_us: 60e6, canvas: { width: 160, height: 120, fps: 30 },
      clips: [clip('fabric', 20e6, 0), clip('fit', 0, 5e6)], subtitles: [], warnings: [], instructions: 'default' }
    lists['/plans'] = [plan]
    Object.assign(lists['/jobs'][0], { state: 'succeeded', result: { asset_id: 'video', plan_id: 'roughcut' } })
    lists['/exports'] = [{ id: 'preview1', plan_id: 'roughcut', revision: 1, format: 'preview' }]
    await bindings.refresh()
    assert.equal(bindings.selectedPlan.value.id, 'roughcut')
    assert.equal(bindings.previewArtifact.value.id, 'preview1')
    assert.equal(bindings.analyzingAsset.value, false)
    await bindings.loadTranscript()
    assert.equal(bindings.transcriptVisible.value, true)
    assert.equal(bindings.transcript.value.sentences.length, 2)
    bindings.moveClip(1, -1)
    assert.equal(bindings.planDirty.value, true)
    assert.equal(bindings.plans.value[0].clips[0].candidate_id, 'fabric', 'Draft must be isolated from saved state')
    await bindings.savePlan()
    assert.equal(bindings.selectedPlan.value.revision, 2)
    assert.equal(bindings.selectedPlan.value.clips[1].timeline_start_us, 5e6)
    assert.equal(bindings.planDirty.value, false)
    assert.equal(bindings.previewArtifact.value, undefined, 'Previous revision cannot represent changed cuts')
    lists['/exports'].unshift({ id: 'preview2', plan_id: 'roughcut', revision: 2, format: 'preview' })
    await bindings.refresh()
    assert.equal(bindings.previewArtifact.value.id, 'preview2', 'The saved revision shows its own preview')
    // Drag reordering moves a clip to an insertion slot; the slot counts positions before the move.
    const order = () => bindings.selectedPlan.value.clips.map(item => item.candidate_id)
    const saved = order()
    bindings.moveClipTo(0, 2)
    assert.deepEqual(order(), [saved[1], saved[0]], 'Dropping after the last clip moves the first clip to the end')
    assert.equal(bindings.planDirty.value, true, 'A dragged order is an unsaved adjustment')
    for (const [from, slot] of [[0, 0], [0, 1], [1, 2], [-1, 0], [0, 3], [2, 0]]) bindings.moveClipTo(from, slot)
    assert.deepEqual(order(), [saved[1], saved[0]], 'Dropping beside itself or outside the list changes nothing')
    bindings.moveClipTo(1, 0)
    assert.deepEqual(order(), saved, 'Dropping before the first clip moves a clip to the start')
    assert.equal(bindings.planDirty.value, false, 'Restoring the saved order leaves nothing to save')
    assert.equal(typeof bindings.approveAndExport, 'undefined', 'The workbench no longer exports MP4 files')
    // Selecting a saved plan uses a clone even when objects are already Vue proxies.
    await bindings.openProject('video')
    assert.equal(bindings.selectedPlan.value.id, 'roughcut')
    const failed = lists['/jobs'].find(job => job.id === 'analysis')
    failed.state = 'failed'; failed.error = '模型调用失败'
    config.asr_model = 'qwen-audio-3.1-asr-flash'
    await bindings.controlJob(copy(failed), 'retry')
    assert.equal(bindings.pendingAnalyzeId.value, 'analysis')
    assert.equal(bindings.transcript.value, null)
    assert.ok(bindings.message.value.includes('qwen-audio-3.1-asr-flash'), 'Retry reports the saved speech model actually used')
    bindings.instructions.value='已保存的剪辑要求'
    await bindings.saveProjectInfo()
    await bindings.navigate('projects')
    assert.equal(savedDraft.instructions,'已保存的剪辑要求')
    assert.equal(savedDraft.supplement,'')
    assert.equal(bindings.page.value,'projects')
    await bindings.openProject('video')
    assert.equal(bindings.instructions.value,'已保存的剪辑要求')
    assert.equal(bindings.supplement.value,'')
    assert.equal(bindings.selectedPlan.value.id,'roughcut')
    bindings.moveClip(1,-1)
    await bindings.openProject('other')
    assert.ok(bindings.error.value.includes('未保存调整'))
    assert.equal(bindings.assetId.value,'video')
    await bindings.navigate('projects')
    await bindings.openProject('video')
    assert.equal(bindings.planDirty.value,true,'Returning to the same project preserves unsaved clip edits')
    bindings.selectedPlan.value=copy(bindings.plans.value[0])
    const opening=bindings.openProject('other')
    await settle()
    assert.equal(typeof releaseOtherProject,'function')
    await bindings.refresh()
    releaseOtherProject();await opening
    assert.equal(bindings.assetId.value,'other','Background refresh cannot invalidate explicit project opening')
    assert.equal(bindings.productName.value,'另一款商品')
    assert.equal(bindings.targetSeconds.value,90)
    assert.equal(bindings.toleranceSeconds.value,10,'Opening another project restores its own tolerance')
    assert.equal(bindings.selectedPlan.value,null,'New projects do not display another project’s plan')
    assert.equal(bindings.transcriptVisible.value,false)
    await bindings.openProject('video')
    assert.equal(bindings.instructions.value,'已保存的剪辑要求')
    assert.equal(bindings.selectedPlan.value.id,'roughcut')
    assert.ok(!requests.includes('/assets') && !requests.includes('/plans') && !requests.includes('/candidates'), 'Editor must not fetch the full library')
    assert.ok(!requests.includes('/exports'),'The editor must not fetch a global export list')
    console.log('ASR roughcut workflow checks passed (local file, product input, automatic preview, edit and reorder).')
  } finally { app.unmount() }
}
async function verifyEditingControls() {
  const split={setup(_, {slots}) { return ()=>vue.h('div',[slots.left?.(),slots.right?.()]) }}
  const empty={render(){return null}}
  const confirm={props:['title'],setup(props,{slots}){
    return ()=>vue.h('div',{'data-confirm-title':props.title},slots.default?.({}))
  }}
  function loadSfc(relPath, id, resolver) {
    const source = fs.readFileSync(path.join(__dirname, '../src', relPath), 'utf8')
    const compiled = compileScript(parse(source).descriptor, { id, inlineTemplate: true })
    const code = ts.transpileModule(compiled.content, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
    }).outputText
    const mod = { exports: {} }
    new Function('require', 'module', 'exports', code)(name => {
      const resolved = resolver?.(name)
      if (resolved !== undefined) return resolved
      if (name === 'vue') return { ...vue, Transition: vue.BaseTransition, vModelText: {}, vModelSelect: {}, vModelCheckbox: {} }
      if (name.endsWith('LiveIcon.vue')) return { __esModule: true, default: empty }
      if (name.startsWith('./ui/') && name.endsWith('.vue')) return loadSfc(`components/ui/${name.slice(5)}`, `ui-${name}`)
      if (name.startsWith('./App') && name.endsWith('.vue')) return loadSfc(`components/ui/${name.slice(2)}`, `ui-${name}`)
      if (name.startsWith('../services/')) return loaded.load(name.slice(3) + '.ts')
      if (name.startsWith('../stores/')) return loaded.load(name.slice(3) + '.ts')
      if (name.startsWith('../utils/') || name.startsWith('../composables/')) return loaded.load(name.slice(3) + '.ts')
      if (name.startsWith('../../composables/')) return loaded.load(name.slice(6) + '.ts')
      return require(name)
    }, mod, mod.exports)
    return mod.exports
  }
  const modalModule = loadSfc('components/PromptMarkdownModal.vue', 'prompt-markdown-modal-check')
  const coverPickerModule = loadSfc('components/CoverPromptPicker.vue', 'cover-prompt-check', name => {
    if (name === './PromptMarkdownModal.vue') return modalModule
  })
  const editingPickerModule = loadSfc('components/EditingPromptPicker.vue', 'editing-prompt-check', name => {
    if (name === './PromptMarkdownModal.vue') return modalModule
  })
  let chooseNewVideoCalls = 0
  const componentModule = {
    exports: loadSfc('views/WorkspaceView.vue', 'editing-controls-check', name => {
      if (name === 'vue-router') return { ...require(name), useRoute: () => new Proxy({}, { get: (_, prop) => router.currentRoute.value[prop] }), useRouter: () => router }
      if (name === '../api') return { duration: value => String(value / 1e6), seconds: value => String(value / 1e6) }
      if (name === '../presentation') return loaded.load('presentation.ts')
      if (name === '../workspace') return { useWorkspace: () => workspace }
      if (name === '../composables/useVideoImport') return { useVideoImport: () => ({ chooseNewVideo() { chooseNewVideoCalls++ } }) }
      if (name.endsWith('WorkspaceSplit.vue')) return { __esModule: true, default: split }
      if (name.endsWith('ConfirmPopover.vue')) return { __esModule: true, default: confirm }
      if (name.endsWith('CoverPromptPicker.vue')) return coverPickerModule
      if (name.endsWith('EditingPromptPicker.vue')) return editingPickerModule
      if (name.startsWith('../components/ui/') && name.endsWith('.vue')) return loadSfc(name.slice(3), `ui-${name}`)
      if (name.endsWith('.vue')) return { __esModule: true, default: empty }
    }),
  }
  const element=type=>({
    type,props:{},children:[],parent:null,text:'',open:false,
    showModal(){this.open=true},close(){this.open=false},
  })
  const body=element('body')
  const native=vue.createRenderer({
    querySelector:()=>body,
    createElement:element,createText:text=>({...element('text'),text}),createComment:()=>element('comment'),
    setText(el,text){el.text=text},setElementText(el,text){el.text=text;el.children=[]},
    patchProp(el,key,previous,value){el.props[key]=value},
    insert(el,parent,anchor){if(el.parent){const index=el.parent.children.indexOf(el);if(index>=0)el.parent.children.splice(index,1)}
      const index=anchor?parent.children.indexOf(anchor):-1;if(index<0)parent.children.push(el);else parent.children.splice(index,0,el);el.parent=parent},
    remove(el){if(el.parent){const index=el.parent.children.indexOf(el);if(index>=0)el.parent.children.splice(index,1)}},
    parentNode:el=>el.parent,nextSibling:el=>el.parent?.children[el.parent.children.indexOf(el)+1]||null,
  })
  const all=(el,predicate)=>[...(predicate(el)?[el]:[]),...el.children.flatMap(child=>all(child,predicate))]
  const text=el=>el.type==='comment'?'':el.text+el.children.map(text).join('')
  project.jobs=[];project.projectAnalysis=null;session.connected=true
  const root=element('root'),app=native.createApp(componentModule.exports.default)
  const paidBefore=requests.filter(url=>url.endsWith('/analyze')).length
  try {
    app.use(pinia);app.mount(root);await settle()
    const oldPlan = copy(project.plans[0])
    const newPlan = {...oldPlan, id:'newer-plan', revision:1, prompt_name:'服饰上身模板'}
    project.plans = [newPlan, oldPlan]
    await settle()
    const planRows = all(root, el => el.props.class === 'saved-plan-row')
    assert.deepEqual(planRows.map(row => text(row).trim().match(/^方案 (\d+)/)?.[1]), ['2', '1'])
    assert.ok(text(planRows[0]).includes('服饰上身模板'), 'Plan row shows prompt template name when present')
    assert.deepEqual(all(root, el => /^删除方案 \d+$/.test(el.props['aria-label'])).map(el => el.props['aria-label']),
      ['删除方案 2', '删除方案 1'])
    assert.deepEqual(all(root, el => /^删除方案 \d/.test(el.props['data-confirm-title']))
      .map(el => el.props['data-confirm-title']), ['删除方案 2（修订 1）？', `删除方案 1（修订 ${oldPlan.revision}）？`])
    project.selectedPlan = copy(oldPlan)
    await settle()
    const savePlanBtn = () => all(root, el => el.type === 'button' && text(el).trim() === '保存并重新预览')[0]
    assert.equal(savePlanBtn().props.disabled, true, 'Save & preview button stays disabled when plan has no unsaved edits')
    project.selectedPlan.clips[0].source_end_us += 1
    await settle()
    assert.equal(savePlanBtn().props.disabled, false, 'Save & preview button enables once clips are modified')
    const switchDialog = () => all(body, el => el.props['aria-labelledby'] === 'switch-plan-title')[0]
    const chooseNewPlan = () => all(planRows[0], el => el.type === 'button')[0].props.onClick()
    chooseNewPlan()
    await settle()
    assert.ok(switchDialog())
    all(switchDialog(), el => el.type === 'button' && text(el).trim() === '取消')[0].props.onClick()
    await settle()
    assert.equal(switchDialog(), undefined)
    assert.equal(project.selectedPlan.id, oldPlan.id)
    assert.equal(project.planDirty, true)
    chooseNewPlan()
    await settle()
    all(switchDialog(), el => el.type === 'button' && text(el).trim() === '放弃调整并切换')[0].props.onClick()
    await settle()
    assert.equal(project.selectedPlan.id, newPlan.id)
    assert.equal(project.planDirty, false)
    project.selectedPlan = copy(oldPlan)
    project.plans = [oldPlan]
    project.jobs = ['running', 'succeeded', 'failed', 'paused', 'cancelled'].map(state => ({
      id: state, kind: 'analyze', state, progress: 0.4, payload: { asset_id: project.assetId },
    }))
    await settle()
    const taskRows = all(root, el => typeof el.props.class === 'string' && el.props.class.split(' ').includes('roughcut-job'))
    const statuses = ['处理中', '已完成', '失败', '已暂停', '已取消']
    assert.equal(taskRows.length, statuses.length)
    taskRows.forEach((row, index) => {
      assert.ok(text(row).includes('语音分析与粗剪'))
      const labels = all(row, el => !el.children.length && statuses.includes(el.text.trim()))
      assert.deepEqual(labels.map(el => el.text.trim()), [statuses[index]], 'each job shows exactly its current state')
      const finished = ['已完成', '已取消'].includes(statuses[index])
      assert.equal(all(row, el => el.type === 'progress').length, finished ? 0 : 1)
    })
    assert.deepEqual(all(root, el => el.type === 'progress').map(el => el.props.value), [0.4, 0.4, 0.4])
    project.jobs = []
    await settle()
    assert.equal(all(root,el=>el.props.id==='product-info').length,0,'Supplementary-info control is removed')
    assert.ok(!text(root).includes('过滤短语气词') && !text(root).includes('语气词'), 'Short filler filter control is removed')
    const targetRange=all(root,el=>el.props.id==='target-duration')[0]
    assert.equal(targetRange.props.type,'range')
    assert.equal(targetRange.props.min,'15');assert.equal(targetRange.props.max,'120');assert.equal(targetRange.props.step,'15')
    targetRange.props['onUpdate:modelValue'](75);await settle()
    assert.equal(project.targetSeconds,75)
    assert.ok(text(root).includes('约 75 秒'))
    const range=all(root,el=>el.props.id==='duration-tolerance')[0]
    assert.equal(range.props.type,'range')
    assert.equal(range.props.min,'0');assert.equal(range.props.max,'30');assert.equal(range.props.step,'1')
    assert.equal(range.props.disabled,false)
    range.props['onUpdate:modelValue'](0);await settle()
    assert.equal(project.toleranceSeconds,0)
    assert.ok(text(root).includes('± 0 秒'),'Slider output shows zero without restoring a fallback')
    range.props['onUpdate:modelValue'](30);await settle()
    assert.ok(text(root).includes(String(project.targetSeconds+30)+' 秒'))

    const button=label=>all(root,el=>el.type==='button'&&text(el).trim()===label)[0]
    assert.ok(!text(root).includes('本视频补充要求'), 'Supplement input section must be removed')
    assert.equal(button('切换'), undefined, 'Header switch button must be removed')
    const promptPopover=all(root,el=>el.props.id==='editing-prompt-popover')[0]
    assert.ok(promptPopover && String(promptPopover.props.class||'').includes('is-bottom'), 'Prompt picker popover opens below the trigger')
    assert.equal(all(promptPopover,el=>el.props['aria-label']==='关闭模板列表').length, 0, 'Prompt picker popover must not have a close button')
    const promptTrigger=all(root,el=>el.type==='button'&&el.props['aria-controls']==='editing-prompt-popover')[0]
    assert.ok(promptTrigger, 'Clicking the active template chip opens the prompt picker')
    await promptTrigger.props.onClick()
    await settle()
    assert.ok(String(promptPopover.props.class||'').includes('is-open'), 'Prompt picker opens below when clicking template chip')
    const editingEditor=()=>all(body,el=>el.props['aria-labelledby']==='editing-prompt-editor-title')[0]
    const editingField=id=>all(editingEditor(),el=>el.props.id===id)[0]
    const editingEditorButton=label=>all(editingEditor(),el=>el.type==='button'&&text(el).trim()===label)[0]
    const editingForm=()=>all(editingEditor(),el=>el.type==='form'&&el.props.onSubmit&&el.props.method!=='dialog')[0]
    const submitEditingPrompt=()=>editingForm().props.onSubmit({preventDefault(){}})
    const addTemplateBtn=all(promptPopover,el=>el.type==='button'&&text(el).trim()==='新增模板')[0]
    assert.ok(addTemplateBtn, '新增模板 button lives in the prompt picker popover header')
    await addTemplateBtn.props.onClick()
    await settle()
    assert.ok(editingEditor())
    assert.equal(editingForm().props.autocomplete,'off')
    assert.ok('novalidate' in editingForm().props)
    assert.ok(editingEditorButton('保存').props.disabled)
    editingField('editing-prompt-name').props['onUpdate:modelValue']('   ')
    editingField('editing-prompt-content').props['onUpdate:modelValue']('内容')
    await settle()
    await submitEditingPrompt()
    await settle()
    assert.ok(editingEditor())
    assert.ok(editingEditorButton('保存').props.disabled)
    editingField('editing-prompt-name').props['onUpdate:modelValue']('强卖点模板')
    editingField('editing-prompt-content').props['onUpdate:modelValue']('# 卖点优先\n\n- 突出面料')
    await settle()
    assert.ok(all(editingEditor(),el=>el.props.innerHTML?.includes('<h1>卖点优先</h1>')).length,'Live markdown preview renders immediately')
    await submitEditingPrompt()
    await settle()
    assert.equal(editingEditor(),undefined)
    assert.equal(project.promptId,'edit-custom')
    assert.equal(project.promptName,'强卖点模板')
    assert.equal(project.instructions,'# 卖点优先\n\n- 突出面料')
    const promptAction=label=>all(root,el=>el.props['aria-label']===label)[0]
    failDefaultSave=true
    await promptAction('设为默认 强卖点模板').props.onClick()
    await settle()
    assert.equal(session.error,'默认要求保存失败')
    failDefaultSave=false
    await promptAction('设为默认 强卖点模板').props.onClick()
    await settle()
    assert.equal(promptAction('设为默认 强卖点模板'),undefined,'Default prompt no longer shows set-default action')
    await promptAction('编辑剪辑要求 强卖点模板').props.onClick()
    await settle()
    editingField('editing-prompt-content').props['onUpdate:modelValue']('# 卖点升级')
    await submitEditingPrompt()
    await settle()
    assert.equal(project.instructions,'# 卖点升级')
    await promptAction('查看剪辑要求 强卖点模板').props.onClick()
    await settle()
    assert.ok(all(editingEditor(),el=>el.props.innerHTML?.includes('<h1>卖点升级</h1>')).length)
    await editingEditorButton('关闭').props.onClick()
    await settle()
    await promptAction('删除剪辑要求 强卖点模板').props.onClick()
    await settle()
    await editingEditorButton('删除').props.onClick()
    await settle()
    assert.equal(project.promptId,'default','Deleting selected editing prompt falls back to default prompt')
    assert.equal(requests.filter(url=>url.endsWith('/analyze')).length,paidBefore,'Managing editing templates never creates paid analysis')
    console.log('Editing controls passed: template CRUD, live markdown preview, set-default, 15s target duration slider and plan prompt name.')
    await button('生成带封面剪映草稿').props.onClick()
    await settle()
    const coverButton = label => all(body, el => el.type === 'button' && text(el).trim() === label)[0]
    const coverAction = label => all(body, el => el.props['aria-label'] === label)[0]
    const search=all(body,el=>el.props.id==='cover-image-keyword')[0]
    const projectName=project.productName
    const promptEditor=()=>all(body,el=>el.props['aria-labelledby']==='cover-prompt-editor-title')[0]
    const editorButton=label=>all(promptEditor(),el=>el.type==='button'&&text(el).trim()===label)[0]
    const promptField=id=>all(promptEditor(),el=>el.props.id===id)[0]
    const submitPrompt=()=>all(promptEditor(),el=>el.type==='form'&&el.props.onSubmit&&el.props.method!=='dialog')[0].props.onSubmit({preventDefault(){}})
    await coverButton('新增提示词').props.onClick()
    await settle()
    assert.ok(promptEditor())
    promptField('cover-prompt-name').props['onUpdate:modelValue']('商品特写')
    promptField('cover-prompt-content').props['onUpdate:modelValue']('# 特写\n\n- 保留面料')
    await settle()
    assert.ok(all(promptEditor(),el=>el.props.innerHTML?.includes('<h1>特写</h1>')).length,'Cover prompt modal renders live markdown preview')
    await submitPrompt()
    await settle()
    assert.equal(promptEditor(),undefined)
    await coverAction('编辑 商品特写').props.onClick()
    await settle()
    promptField('cover-prompt-content').props['onUpdate:modelValue']('# 原有生成要求')
    await submitPrompt()
    await settle()
    await coverAction('查看 商品特写').props.onClick()
    await settle()
    assert.ok(all(promptEditor(),el=>el.props.innerHTML?.includes('<h1>原有生成要求</h1>')).length)
    await editorButton('关闭').props.onClick()
    await settle()
    search.props['onUpdate:modelValue']('换一个图片搜索标题')
    const searchForm=all(body,el=>el.type==='form'&&el.props.class==='cover-image-search')[0]
    await searchForm.props.onSubmit({preventDefault(){}})
    await settle()
    assert.equal(coverSearches.at(-1),'换一个图片搜索标题')
    assert.deepEqual(all(searchForm,el=>el.type==='button').map(el=>text(el).trim()),['获取图片','上传图片'])
    const separateImageRequests=requests.filter(url=>url==='/product-platform/products/images').length
    search.props['onUpdate:modelValue']('星动力取图失败')
    await searchForm.props.onSubmit({preventDefault(){}})
    await settle()
    assert.ok(text(body).includes('匹配商品：星动力取图失败'))
    assert.ok(text(body).includes('星动力商品图片超过 20 MiB'))
    assert.ok(all(body,el=>el.props.src==='/reference-local.png').length)
    search.props['onUpdate:modelValue']('星动力商品')
    await searchForm.props.onSubmit({preventDefault(){}})
    await settle()
    assert.equal(requests.filter(url=>url==='/product-platform/products/images').length,separateImageRequests)
    const removeReference=()=>all(body,el=>el.props['aria-label']==='删除上传的参考图')
    assert.equal(removeReference().length,1)
    await removeReference()[0].props.onClick()
    await settle()
    assert.equal(removeReference().length,0)
    const networkImage=all(body,el=>el.props.src===xingdongliCoverReference.url)[0]
    networkImage.props.onLoad()
    await settle()
    assert.equal(coverButton('生成封面').props.disabled,false)
    await coverButton('生成封面').props.onClick()
    assert.equal(coverRequest.reference_id,xingdongliCoverReference.id)
    assert.equal(coverRequest.prompt,'# 原有生成要求\n商品名称：'+projectName.trim())
    assert.equal(project.productName,projectName)
    await coverAction('删除 商品特写').props.onClick()
    await settle()
    await editorButton('删除').props.onClick()
    await settle()
    assert.equal(coverAction('查看 商品特写'),undefined)
    assert.ok(all(body,el=>el.props['aria-pressed']===true&&text(el).includes('默认提示词')).length)
    console.log('Cover dialog passed: independent search title, action order, local-only deletion and prompt submission.')
    // Empty workspace state when no project is opened: show new-project & live-monitoring actions.
    project.clear()
    await workspace.goEditor()
    await settle()
    assert.equal(router.currentRoute.value.fullPath, '/projects/edit')
    assert.ok(text(root).includes('暂无打开的视频项目'))
    const createBtn = button('新建视频项目')
    const liveBtn = button('前往直播监控')
    assert.ok(createBtn && !createBtn.props.disabled, 'Empty workspace shows enabled 新建视频项目 button')
    assert.ok(liveBtn && !liveBtn.props.disabled, 'Empty workspace shows enabled 前往直播监控 button')
    createBtn.props.onClick()
    assert.equal(chooseNewVideoCalls, 1)
    await liveBtn.props.onClick()
    await settle()
    assert.equal(router.currentRoute.value.name, 'live-monitoring', 'Empty workspace live-monitoring button navigates to live-monitoring')
    console.log('Empty workspace checks passed: new video project and live monitoring actions.')
  } finally {failDefaultSave=false;app.unmount()}
}
verify().then(verifyEditingControls).catch(error => { console.error(error); process.exitCode = 1 })
