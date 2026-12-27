const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vue = require('vue')
const ts = require('typescript')
const { parse, compileScript } = require('vue/compiler-sfc')
const { createPinia, setActivePinia } = require('pinia')

const src = path.resolve(__dirname, '../src')
const cache = new Map()
const calls = []
const winListeners = {}
globalThis.window = {
  setTimeout,
  clearTimeout,
  addEventListener(type, fn) { (winListeners[type] ||= []).push(fn) },
  removeEventListener(type, fn) { winListeners[type] = (winListeners[type] || []).filter(f => f !== fn) },
}
const dispatchWindowKey = key => {
  for (const fn of [...(winListeners.keydown || [])]) fn({ key, preventDefault() {} })
}

const routeState = vue.reactive({ query: {} })
const pushedRoutes = []
const router = {
  useRoute: () => routeState,
  useRouter: () => ({ push: async target => { pushedRoutes.push(target) } }),
  RouterLink: { setup: (_props, { slots }) => () => vue.h('a', slots.default?.()) },
}
const vShow = {
  beforeMount(el, { value }) { el.hidden = !value },
  updated(el, { value }) { el.hidden = !value },
}
const vModelText = {
  beforeMount(el, { value }) { el.value = value ?? '' },
  updated(el, { value }) { el.value = value ?? '' },
}

function load(file) {
  file = path.resolve(src, file)
  if (file.endsWith('.css')) return {}
  if (cache.has(file)) return cache.get(file).exports
  let source = fs.readFileSync(file, 'utf8')
  if (file.endsWith('.vue')) {
    source = compileScript(parse(source).descriptor, {
      id: file,
      inlineTemplate: true,
      templateOptions: { compilerOptions: { hoistStatic: false } },
    }).content
  }
  source = source.replace("import.meta.env.VITE_SESSION_TOKEN || ''", "'isolated-local-session'")
  const module = { exports: {} }
  cache.set(file, module)
  const code = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  new Function('require', 'module', 'exports', code)(name => {
    if (name === 'vue') return { ...vue, Transition: vue.BaseTransition, vModelText, vModelCheckbox: {}, vModelSelect: {}, vShow }
    if (name === 'vue-router') return router
    if (name.endsWith('.css')) return {}
    if (!name.startsWith('.')) return require(name)
    const dep = path.resolve(path.dirname(file), name)
    return load(path.extname(dep) ? dep : dep + '.ts')
  }, module, module.exports)
  return module.exports
}

const node = type => ({
  type,
  props: {},
  children: [],
  parent: null,
  text: '',
  currentTime: 0,
  duration: 2.5,
  readyState: 0,
  focus() {},
})
const body = node('body')
const removeNode = el => {
  if (el.parent) el.parent.children.splice(el.parent.children.indexOf(el), 1)
  el.parent = null
}
const insertNode = (el, parent, anchor) => {
  if (el.parent) removeNode(el)
  const index = parent.children.indexOf(anchor)
  parent.children.splice(index < 0 ? parent.children.length : index, 0, el)
  el.parent = parent
}
const renderer = vue.createRenderer({
  createElement: node,
  createComment: node,
  createText: text => Object.assign(node('text'), { text }),
  setText: (el, text) => { el.text = text },
  setElementText: (el, text) => { el.text = text },
  patchProp: (el, key, _old, value) => { el.props[key] = value },
  insert: insertNode,
  remove: removeNode,
  parentNode: el => el.parent,
  nextSibling: el => el.parent?.children[el.parent.children.indexOf(el) + 1],
  querySelector: () => body,
  insertStaticContent(content, parent, anchor) {
    const el = Object.assign(node('static'), { text: content })
    insertNode(el, parent, anchor)
    return [el, el]
  },
})

const all = (root, pred) => [...(pred(root) ? [root] : []), ...root.children.flatMap(c => all(c, pred))]
const text = root => root.text + root.children.map(text).join('')
const buttonsContaining = (root, sub) => all(root, el => el.type === 'button' && text(el).includes(sub))
const settle = async () => {
  for (let i = 0; i < 30; i++) {
    await Promise.resolve()
    await vue.nextTick()
  }
}
const click = async el => {
  assert.ok(el, 'Expected button to exist')
  assert.ok(!el.props.disabled, `Expected button "${text(el).trim()}" to be enabled`)
  await el.props.onClick?.({ currentTarget: el, target: el, preventDefault() {}, stopPropagation() {} })
  await settle()
}
const deferred = () => {
  let resolve
  const promise = new Promise(r => { resolve = r })
  return { promise, resolve }
}

let respond
globalThis.fetch = async (url, init = {}) => {
  const method = (init.method || 'GET').toUpperCase()
  calls.push({ method, url: String(url), body: init.body })
  const payload = await respond(method, String(url), init.body)
  return {
    ok: true,
    status: 200,
    headers: { get: () => 'application/json' },
    json: async () => payload,
    text: async () => JSON.stringify(payload),
  }
}

async function run() {
  // 1. Pure service helpers
  const svc = load('services/finecut.ts')
  const scenes = [
    { duration: 1000, panels: [{ source: 0, start: 0 }], voice: { source: 0, start: 0 }, caption: '开场', evidence: '实拍' },
    { duration: 1500, panels: [{ source: 0, start: 1000 }], voice: null, caption: '补镜', evidence: '细节' },
  ]
  const tl = svc.sceneTimeline(scenes)
  assert.equal(tl[0].start, 0)
  assert.equal(tl[0].end, 1000)
  assert.equal(tl[1].start, 1000)
  assert.equal(tl[1].end, 2500)
  assert.equal(svc.activeSceneAt(scenes, 1200).index, 1)

  const v1 = {
    id: 'v1', work: 'w1', job: 'j1', revision: 1, base: '', position: 0, moved: false, duration: 2500, approved: true, product: '马甲', reviews: [], video: '', cover: '',
    cut: {
      angle: '工艺',
      title: 'T1',
      publish_title: '白色收腰羽绒服实拍上身，显瘦不臃肿',
      publish_body: '170 实穿 2 码，可拆卸大毛领与窄绗缝实拍细节。',
      hashtags: ['#雪山物语', '#显瘦羽绒服', '#冬季穿搭'],
      music: 'pulse',
      changes: '首版',
      alternatives: [],
      cover: { title: 'C1', headline: '白色羽绒服', brand_kicker: '雪山物语', subheadline: '收腰也能叠穿？', caption_note: '170cm 实穿 2 码' },
      scenes,
    },
  }
  const v2 = {
    ...v1,
    id: 'v2',
    revision: 2,
    base: 'v1',
    approved: false,
    repair_stop_reason: 'media_unreadable',
    reviews: [{
      verdict: '待确认',
      summary: '未收到可播放的混音成片，封面存在促销文字',
      can_inspect_video: false,
      can_inspect_audio: false,
      findings: [
        { level: '必须修复', where: '独立封面顶部', observation: '残留促销文字', remedy: '更换无促销挂件的实拍封面' },
        { level: '必须修复', where: '00:00–00:30 主视频', observation: '没有可播放的混音成片', remedy: '补交混音成片后核实' },
      ],
    }],
    cut: { ...v1.cut, changes: '二版', cover: { title: 'C2' } },
  }
  const v3 = { ...v1, id: 'v3', revision: 3, base: 'v1', position: 1200, approved: true, cut: { ...v1.cut, changes: '基于V1改封面', cover: { title: 'C3' } } }
  assert.equal(svc.compareBaseVersion([v1, v2, v3], v3)?.id, 'v1', 'V3 branched from V1 must compare against V1')
  assert.equal(svc.reviewDiagnosis(v2).kind, 'media_unreadable', 'Unreadable video/audio must diagnose media_unreadable')
  assert.match(svc.reviewDiagnosis(v1).title, /本机核验已通过/, 'Local-verified approved version without cloud review rounds should show local verification message')
  const held = { ...v2, evidence_gap: '贴纸与口播不一致' }
  assert.equal(svc.reviewDiagnosis(held).kind, 'needs_confirmation')
  assert.match(svc.reviewDiagnosis(held).detail, /贴纸与口播不一致/)
  assert.equal(svc.reviewRepairDraft(held).scope, 'all')
  assert.equal(svc.reviewRepairDraft(held).text, '')
  const legacyUnreadable = { ...v2, repair_stop_reason: undefined, reviews: [{ ...v2.reviews[0], can_inspect_video: undefined, can_inspect_audio: undefined }] }
  assert.equal(svc.reviewDiagnosis(legacyUnreadable).kind, 'media_unreadable', 'Legacy 待确认 review mentioning 未收到可播放 must also diagnose media_unreadable')
  assert.equal(svc.versionEvidenceStatus({ ...v1, evidence_status: 'approved' }), 'approved')
  assert.equal(svc.versionEvidenceStatus({ ...v2, evidence_status: 'needs_confirmation' }), 'needs_confirmation')
  assert.equal(svc.versionEvidenceStatus({ ...v2, manual_confirmed: true, evidence_status: 'manual_confirmed' }), 'manual_confirmed')
  const legacyInvalidPlain = { ...v2, approved: false, manual_confirmed: false, evidence_gap: '历史版本缺少当前价格、商品或音频核验记录，请重新创作。', evidence_status: 'invalid' }
  const legacyInvalidManual = { ...legacyInvalidPlain, id: 'v_legacy_manual', manual_confirmed: true, manual_confirmed_at: 100 }
  assert.equal(svc.versionEvidenceStatus(legacyInvalidPlain), 'invalid')
  assert.equal(svc.versionEvidenceStatus(legacyInvalidManual), 'invalid', 'evidence_status=invalid must override historical manual_confirmed=true')
  assert.equal(svc.reviewDiagnosis(legacyInvalidPlain).kind, 'blocked')
  assert.equal(svc.reviewDiagnosis(legacyInvalidManual).kind, 'blocked', 'Legacy manual_confirmed=true with invalid evidence_status must not diagnose approved')
  assert.ok(!svc.reviewDiagnosis(legacyInvalidManual).detail.includes('确认放行'))
  const repairDraft = svc.reviewRepairDraft(v2)
  assert.equal(repairDraft.scope, 'review')
  assert.ok(!repairDraft.text.includes('更换无促销挂件的实拍封面'))
  assert.equal(svc.rangeValue({ id: 'a', start: 0, end: 5000 }, 'end', Number.NaN, 10_000_000), null)
  assert.equal(svc.rangeValue({ id: 'a', start: 0, end: 5000 }, 'end', 0.2, 10_000_000), null)
  assert.equal(svc.rangeValue({ id: 'a', start: 0, end: 5000 }, 'end', 4.5, 10_000_000), 4500)
  assert.equal(svc.revisionBrief(svc.blank(), 'v1', 1200, 'position', 'pulse', '这里换画面顺便不要配乐').target, 'position')
  assert.equal(svc.revisionBrief(svc.blank(), 'v1', 1200, 'subtitle', 'pulse', '改第二镜字幕').position, 1200)
  const libParent = { ...svc.blank(), music: 'library', track: 'lib_01', music_dir: 'D:/bgm' }
  const keepFromLib = svc.revisionBrief(libParent, 'v1', 0, 'cover', 'keep', '换封面')
  assert.equal(keepFromLib.music, 'keep')
  assert.equal(keepFromLib.track, 'lib_01')
  const switchToNone = svc.revisionBrief(libParent, 'v1', 0, 'agent', 'none', '改标题并去配乐')
  assert.equal(switchToNone.music, 'none')
  assert.equal(switchToNone.track, '')
  assert.equal(svc.inferRevisionScope('重新生成封面', false, true), 'cover', 'Cover regeneration routes to lightweight cover fast-path')
  assert.equal(svc.inferRevisionScope('把封面主标题改成显瘦神裤', false, true), 'cover', 'Cover title edit routes to cover fast-path')
  assert.equal(svc.inferRevisionScope('重绘封面背景', false, true), 'cover_redraw', 'Pure AI backdrop redraw routes to 0-LLM cover_redraw when ready')
  assert.equal(svc.inferRevisionScope('重绘封面背景', false, false), 'cover', 'Redraw falls back to cover fast-path when AI cover is unavailable')
  assert.equal(svc.inferRevisionScope('重新生成封面，顺便把开头字幕改短', false, true), 'agent', 'Mixed cover + subtitle edit routes to Orchestrator Agent')
  assert.equal(svc.inferRevisionScope('把发布标题改口语一点', false, true), 'agent', 'Copy-only revision routes to Orchestrator Agent')
  assert.equal(svc.inferRevisionScope('', true, true), 'music', 'Music-only change with empty text routes to music')

  // 2. Mount FinecutView & cover all Round 3 + Round 4 invariants
  const baseDetail = {
    jobs: [{
      id: 'j1', kind: 'finecut', state: 'succeeded', progress: 1, error: null, result: null, created: 100, updated: 120,
      request: { ...svc.blank(), session: 's1', product: '羽绒马甲', sources: [{ id: 'p1', confirmed: true, start: 0, end: 12000 }] },
      history: {
        events: [{ label: '已保留本次结果', time: 119 }],
        tool_traces: [
          { tool: 'search_speech', summary: '检索「收腰」命中 2 句原话', ms: 12, cached: false, ok: true },
          { tool: 'browse_contact_sheet', summary: '浏览 4×4 网格 0–12000ms', ms: 180, cached: false, ok: true },
          { tool: 'preview_scene_frame', summary: '自检第 1 镜构图无裁头', ms: 95, cached: true, ok: true },
        ],
        usage: [{ stage: 'create', cached: false, input: 100, output: 50, ms: 420 }],
      },
    }],
    versions: [v1, v2, v3],
    source_info: { p1: { name: '07号马甲.mp4', duration_us: 12_000_000, available: true, has_audio: true, has_transcript: true } },
    handed_off: [],
  }

  const cancelledDetail = {
    jobs: [{
      id: 'j_cancel', kind: 'finecut', state: 'cancelled', progress: 0.2, error: null, result: null, created: 200, updated: 205,
      request: { ...svc.blank(), session: 's_cancel', product: '已取消商品', sources: [{ id: 'p1', confirmed: true, start: 0, end: 12000 }] },
      history: { events: [{ label: '核验素材 1 · 原件与授权范围', time: 201 }], usage: [] },
    }],
    versions: [],
    source_info: { p1: { name: '07号马甲.mp4', duration_us: 12_000_000, available: true } },
    handed_off: [],
  }

  const failedUncertainDetail = {
    jobs: [{
      id: 'j_fail', kind: 'finecut', state: 'failed', progress: 0.6, error: '云端响应不确定，请核查后重试', result: null, created: 300, updated: 310,
      request: { ...svc.blank(), session: 's_fail', product: '失败商品', sources: [{ id: 'p1', confirmed: true, start: 0, end: 12000 }] },
      history: {
        events: [
          { label: '核验素材 1 · 原件与授权范围', time: 301 },
          { label: '规划作品 · 筛选购买疑问与实拍依据', time: 302 },
          { label: '作品 1 · 剪辑与混音 · 版型', time: 303 },
        ],
        usage: [],
      },
    }],
    versions: [],
    source_info: { p1: { name: '07号马甲.mp4', duration_us: 12_000_000, available: true } },
    handed_off: [],
  }

  const questionDetail = {
    ...failedUncertainDetail,
    jobs: [{
      ...failedUncertainDetail.jobs[0], state: 'succeeded', error: null, progress: 1,
      request: { ...failedUncertainDetail.jobs[0].request, session: 's_question', instructions: '保留主播原声' },
      history: {
        question: '请核对主视频和商品。前后一致，未见换款。',
        events: [
          { label: '核验素材 1 · 原件与授权范围', time: 301 },
          { label: '分析素材 1 · 检查款式与无声动作', time: 302 },
        ],
      },
    }],
  }
  const legacyDetail = {
    jobs: [{
      id: 'j_legacy', kind: 'finecut', state: 'succeeded', progress: 1, error: null, result: null, created: 90, updated: 95,
      request: { ...svc.blank(), session: 's_legacy', product: '历史旧版羽绒服', sources: [{ id: 'p1', confirmed: true, start: 0, end: 12000 }] },
      history: { events: [{ label: '已保留本次结果', time: 94 }], usage: [] },
    }],
    versions: [
      {
        ...v1,
        id: 'v_legacy_plain',
        job: 'j_legacy',
        revision: 1,
        approved: false,
        manual_confirmed: false,
        repair_stop_reason: 'local_evidence',
        evidence_gap: '历史版本缺少当前价格、商品或音频核验记录，请重新创作。',
        evidence_status: 'invalid',
        cut: { ...v1.cut, changes: 'v0.32.0 旧版', cover: { ...v1.cut.cover, title: '旧版封面1' } },
      },
      {
        ...v1,
        id: 'v_legacy_manual',
        job: 'j_legacy',
        revision: 2,
        base: 'v_legacy_plain',
        approved: false,
        manual_confirmed: true,
        manual_confirmed_at: 100,
        repair_stop_reason: 'local_evidence',
        evidence_gap: '历史版本缺少当前价格、商品或音频核验记录，请重新创作。',
        evidence_status: 'invalid',
        cut: { ...v1.cut, changes: '旧版曾人工确认', cover: { ...v1.cut.cover, title: '旧版封面2' } },
      },
    ],
    source_info: { p1: { name: '07号马甲.mp4', duration_us: 12_000_000, available: true, has_audio: true, has_transcript: true } },
    handed_off: [],
  }

  const stage2FailDetail = {
    jobs: [{
      id: 'j_plan_fail', kind: 'finecut', state: 'failed', progress: 0.3, error: '第 1 镜口播句号范围 0..99 无效', has_error_detail: true, result: null, created: 350, updated: 355,
      request: { ...svc.blank(), session: 's_plan_fail', product: '规划失败商品', sources: [{ id: 'p1', confirmed: true, start: 0, end: 12000 }] },
      history: {
        events: [
          { label: '核验素材 1 · 原件与授权范围', time: 351 },
          { label: '分析素材 1 · 检查款式与无声动作', time: 352 },
          { label: '规划作品 · 筛选购买疑问与实拍依据', time: 353 },
          { label: '已保留本次结果', time: 354 },
        ],
        usage: [],
      },
    }],
    versions: [],
    source_info: { p1: { name: '07号马甲.mp4', duration_us: 12_000_000, available: true } },
    handed_off: [],
  }

  let savedSettings = {
    music_dir: '',
    export_dir: '',
    review_base_url: '',
    review_model_id: '',
    review_api_key_slot: '',
    has_review_api_key: false,
    review_api_key_preview: '',
  }
  const copiedTexts = []
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: async value => { copiedTexts.push(value) } },
  })

  let freshSession = null
  let runningJobState = 'running'
  let slowSessionGate = null
  let slowSettingsGate = null
  let mockSkills = [
    { id: 'product-seeding-flow', name: '商品种草 · 购买逻辑五段式', category: 'editing', category_label: '剪辑流程', description: '纯种草购买逻辑', body: '- 吸睛开头\n- 商品种草', default: true, is_builtin: true, is_override: false, tags: ['种草', '五段式'] },
    { id: 'apparel-live-selling', name: '服装直播带货 · 五段式实拍', category: 'editing', category_label: '剪辑流程', description: '五段式带货节奏', body: '五段式说明', default: false, is_builtin: true, is_override: false, tags: ['服装'] },
    { id: 'fast-hook-short', name: '高能快剪 · 25s 强钩子', category: 'editing', category_label: '剪辑流程', description: '强钩子快节奏', body: '快剪说明', default: false, is_builtin: true, is_override: false, tags: ['快剪'] },
    { id: 'cover-editorial-studio', name: '极简画报棚拍封面', category: 'cover', category_label: '封面美学', description: '顶部留白画报', body: '封面说明', default: true, is_builtin: true, is_override: false, tags: ['杂志风'] },
    { id: 'copy-douyin-natural', name: '抖音自然口语种草文案', category: 'copy', category_label: '发布文案', description: '口语化种草标题', body: '文案说明', default: true, is_builtin: true, is_override: false, tags: ['抖音'] },
  ]
  const computeMockActiveDefaults = () => {
    const byId = new Map(mockSkills.map(s => [s.id, s]))
    const active = []
    const seenIds = new Set()
    const configured = Array.isArray(savedSettings.default_skills) ? savedSettings.default_skills : []
    for (const rawId of configured) {
      const sid = String(rawId || '').trim().toLowerCase()
      const sk = byId.get(sid)
      if (sk && !seenIds.has(sk.id)) {
        active.push(sk)
        seenIds.add(sk.id)
      }
    }
    const coveredCats = new Set(active.map(s => s.category))
    for (const sk of mockSkills) {
      if (sk.default && !coveredCats.has(sk.category) && !seenIds.has(sk.id)) {
        active.push(sk)
        coveredCats.add(sk.category)
        seenIds.add(sk.id)
      }
    }
    return active.map(s => s.id)
  }
  respond = async (method, url, bodyStr) => {
    if (url.endsWith('/settings/workspace-layout')) {
      const patch = method === 'PUT' && bodyStr ? JSON.parse(bodyStr) : {}
      return { left_width: null, finecut_left_width: null, finecut_single_width: patch.finecut_single_width ?? null, projects_tasks_pinned: false }
    }
    if (url.endsWith('/finecut/skills') && method === 'GET') {
      return {
        skills: mockSkills.map(s => ({ ...s, tags: [...(s.tags || [])] })),
        active_default_ids: computeMockActiveDefaults(),
        categories: [{ id: 'editing', label: '剪辑流程' }, { id: 'cover', label: '封面美学' }, { id: 'copy', label: '发布文案' }],
      }
    }
    if (url.includes('/finecut/skills/') && method === 'PUT') {
      const sid = decodeURIComponent(url.split('/finecut/skills/')[1])
      const patch = JSON.parse(bodyStr)
      const existing = mockSkills.find(s => s.id === sid)
      const next = {
        id: sid,
        name: patch.name,
        category: patch.category || 'editing',
        category_label: patch.category === 'cover' ? '封面美学' : patch.category === 'copy' ? '发布文案' : '剪辑流程',
        description: patch.description || patch.name,
        body: patch.body,
        default: patch.default === undefined ? Boolean(existing?.default) : Boolean(patch.default),
        ai_cover_prompt: patch.ai_cover_prompt || '',
        is_builtin: Boolean(existing?.is_builtin),
        is_override: Boolean(existing?.is_builtin),
        tags: Array.isArray(patch.tags) ? patch.tags : [],
      }
      mockSkills = existing ? mockSkills.map(s => (s.id === sid ? next : s)) : [...mockSkills, next]
      return next
    }
    if (url.includes('/finecut/skills/') && method === 'DELETE') {
      const sid = decodeURIComponent(url.split('/finecut/skills/')[1])
      const existing = mockSkills.find(s => s.id === sid)
      if (existing?.is_builtin) {
        existing.is_override = false
        existing.default = ['product-seeding-flow', 'cover-editorial-studio', 'copy-douyin-natural'].includes(sid)
        return { id: sid, deleted: false, reset_to_builtin: true }
      }
      mockSkills = mockSkills.filter(s => s.id !== sid)
      return { id: sid, deleted: true, reset_to_builtin: false }
    }
    if (url.endsWith('/finecut/settings') && method === 'GET') {
      if (slowSettingsGate) {
        const g = slowSettingsGate
        slowSettingsGate = null
        await g.promise
      }
      return savedSettings
    }
    if (url.endsWith('/finecut/settings/test-review') && method === 'POST') {
      return { ok: true, endpoint: 'https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions', model: 'qwen-omni-turbo', key_source: '独立审片密钥', elapsed_ms: 120, reply_preview: 'OK' }
    }
    if (url.endsWith('/finecut/settings') && method === 'PUT') {
      const patch = JSON.parse(bodyStr)
      savedSettings = {
        music_dir: patch.music_dir !== undefined ? patch.music_dir : (savedSettings.music_dir ?? ''),
        export_dir: patch.export_dir !== undefined ? (patch.export_dir || '') : (savedSettings.export_dir || ''),
        default_skills: patch.default_skills !== undefined ? [...patch.default_skills] : (savedSettings.default_skills || []),
        review_base_url: patch.review_base_url || '',
        review_model_id: patch.review_model_id || '',
        review_api_key_slot: patch.review_api_key_slot || (patch.review_api_key ? 'finecut_review_api_key' : ''),
        has_review_api_key: patch.clear_review_api_key ? false : Boolean(patch.review_api_key || savedSettings.has_review_api_key),
        review_api_key_preview: patch.clear_review_api_key ? '' : (patch.review_api_key ? 'sk-rev*****9999' : savedSettings.review_api_key_preview),
      }
      return savedSettings
    }
    if (url.endsWith('/finecut/music-library/scan') && method === 'POST') {
      const req = JSON.parse(bodyStr)
      return {
        directory: req.directory,
        tracks: [
          { id: 'lib_abcdef012345', name: '暖冬轻快.mp3', duration_ms: 42000, rms_db: -18.4 },
        ],
      }
    }
    if (url.endsWith('/finecut/scope')) {
      const req = JSON.parse(bodyStr || '{}')
      if (req.id === 'p1' && Number(req.end) > 10000) return { boundary: 2500, has_speech: true }
      return { boundary: null, has_speech: true }
    }
    if (url.includes('/assets/upload?filename=')) {
      const assetId = url.includes(encodeURIComponent('07号马甲.mp4')) ? 'p1' : 'p4'
      return { id: 'import1', state: 'succeeded', result: { asset_id: assetId } }
    }
    if (url.endsWith('/projects/p1')) return { asset: { id: 'p1', name: '07号马甲.mp4', duration_us: 12_000_000 }, draft: { product_name: '羽绒马甲' } }
    if (url.endsWith('/projects/p4')) return { asset: { id: 'p4', name: '样片.mp4', duration_us: 7000000 }, draft: { product_name: '测试样片' } }
    if (url.includes('/settings/cloud')) return { config: { planner_model: 'qwen-vl-max', asr_model: 'paraformer-v2', base_url: 'https://example.test' }, secrets: {}, secret_previews: {} }
    if (url.includes('/projects?')) {
      const p2 = url.includes('page=2')
      return {
        items: p2
          ? [{ id: 'p3', name: '第二页辅助.mp4', product_name: '羽绒马甲', duration_us: 9_000_000, width: 720, height: 1280, status: 'completed', created_at: 3, updated_at: 3 }]
          : [
              { id: 'p1', name: '07号马甲.mp4', product_name: '羽绒马甲', duration_us: 12_000_000, width: 720, height: 1280, status: 'completed', created_at: 1, updated_at: 1 },
              { id: 'p2', name: '07号细节补镜.mp4', product_name: '羽绒马甲', duration_us: 8_000_000, width: 720, height: 1280, status: 'completed', created_at: 2, updated_at: 2 },
            ],
        total: 3, page: p2 ? 2 : 1, page_size: 24, pages: 2, status_counts: {}, pending_imports: [],
      }
    }
    if (url.endsWith('/finecut') && method === 'GET') return [
      { id: 's1', product: '羽绒马甲', created: 100, updated: 600, state: 'succeeded', work_count: 1, version_count: 3, cover_version_id: 'v3' },
      { id: 's_cancel', product: '已取消商品', created: 200, updated: 500, state: 'cancelled', work_count: 0, version_count: 0 },
      { id: 's_fail', product: '失败商品', created: 300, updated: 400, state: 'failed', work_count: 0, version_count: 0 },
      { id: 's_plan_fail', product: '规划失败商品', created: 350, updated: 355, state: 'failed', work_count: 0, version_count: 0 },
      { id: 's_question', product: '云水蓝羽绒服', created: 310, updated: 320, state: 'succeeded', has_question: true, work_count: 0, version_count: 0 },
      { id: 's_older', product: '更早第六条商品', created: 50, updated: 60, state: 'succeeded', work_count: 1, version_count: 1 },
    ]
    if (url.endsWith('/finecut') && method === 'POST') {
      const req = JSON.parse(bodyStr)
      const request = { ...req, session: req.session || 's_uploaded' }
      if (request.session === 's_uploaded') {
        freshSession = {
          jobs: [{...questionDetail.jobs[0], request, id: 'j_new'}],
          source_info: {p4: {name: '样片.mp4', duration_us: 7000000, available: true}},
          versions: [],
        }
      }
      return { id: 'j_new', payload: { request } }
    }
    if (url.endsWith('/finecut/s_running')) return {
      jobs: [{
        id: 'j_run', state: runningJobState, error: '', has_error_detail: false,
        request: {
          product: '高领拉链针织开衫', facts: '', instructions: '开头突出上身效果', count: 1, target_duration: 60,
          music: 'auto', track: '', session: 's_running', base: '', target: 'all', position: 0,
          sources: [{ id: 'p1', start: 0, end: 12000, confirmed: true }],
        },
        history: {
          events: [
            { label: '核验素材 · 已核对 1 段素材', time: 400 },
            { label: '规划作品 · 正在查找拉链与领口特写', time: 405 },
          ],
          usage: [], tool_traces: [], question: '',
        },
      }],
      source_info: { p1: { name: '07号马甲.mp4', duration_us: 12_000_000, available: true } },
      versions: [],
    }
    if (url.endsWith('/jobs/j_run/pause') && method === 'POST') {
      runningJobState = 'paused'
      return { id: 'j_run', state: 'paused' }
    }
    if (url.endsWith('/jobs/j_run/resume') && method === 'POST') {
      runningJobState = 'running'
      return { id: 'j_run', state: 'running' }
    }
    if (url.endsWith('/finecut/s_uploaded')) return freshSession
    if (url.endsWith('/finecut/s1')) {
      if (slowSessionGate) {
        const g = slowSessionGate
        slowSessionGate = null
        await g.promise
      }
      return baseDetail
    }
    if (url.endsWith('/finecut/s_cancel')) return cancelledDetail
    if (url.endsWith('/finecut/s_fail')) return failedUncertainDetail
    if (url.endsWith('/finecut/s_plan_fail')) return stage2FailDetail
    if (url.endsWith('/finecut/s_question')) return questionDetail
    if (url.endsWith('/finecut/s_legacy')) return legacyDetail
    if (url.endsWith('/finecut/v2/confirm') && method === 'POST') return { version: 'v2', manual_confirmed: true, manual_confirmed_at: 400, can_handoff: true, evidence_status: 'manual_confirmed' }
    if (url.endsWith('/finecut/v2/handoff') && method === 'POST') return { version: 'v2', created: true }
    if (url.endsWith('/finecut/v3/handoff') && method === 'POST') return { version: 'v3', created: true }
    if (url.endsWith('/finecut/v3/export') && method === 'POST') {
      const req = JSON.parse(bodyStr || '{}')
      const dir = `${req.directory || 'D:\\Exports'}\\${req.title || '导出'}`
      return { version: 'v3', directory: dir, video: `${dir}\\video.mp4`, cover: `${dir}\\cover.jpg`, opened: false }
    }
    if ((url.endsWith('/finecut/v_legacy_plain/export') || url.endsWith('/finecut/v_legacy_manual/export')) && method === 'POST') {
      const req = JSON.parse(bodyStr || '{}')
      const vid = url.includes('v_legacy_manual') ? 'v_legacy_manual' : 'v_legacy_plain'
      const dir = `${req.directory || 'D:\\Exports'}\\${req.title || '导出'}`
      return { version: vid, directory: dir, video: `${dir}\\video.mp4`, cover: `${dir}\\cover.jpg`, opened: false }
    }
    throw new Error(`Unexpected request: ${method} ${url}`)
  }

  const pinia = createPinia()
  setActivePinia(pinia)
  const root = node('root')
  const FinecutView = load('views/FinecutView.vue').default
  const app = renderer.createApp(FinecutView)
  const vueErrors = []
  app.config.errorHandler = err => { vueErrors.push(err); console.error('VUE_ERROR:', err) }
  app.use(pinia).mount(root)
  await settle()
  const openSessionRoute = async sid => {
    routeState.query = { session: sid }
    await settle()
  }
  const splitHandles = () => all(root, e => e.props.role === 'separator' && String(e.props.class || '').includes('workspace-splitter'))
  const singleEdges = () => all(root, e => e.props.role === 'separator' && String(e.props.class || '').includes('fc-single-edge'))
  // Empty state: progressive single-card layout (no dual-card splitter, two symmetric content edges, no product input before video)
  assert.equal(splitHandles().length, 0, 'Empty Finecut page must start in single-card mode without dual-card splitter')
  assert.equal(singleEdges().length, 2, 'Single-card mode must expose left and right content width resize edges')
  await singleEdges()[1].props.onKeydown?.({ key: 'ArrowRight', shiftKey: false, preventDefault() {} })
  await settle()
  const singleWidthSave = calls.filter(c => c.method === 'PUT' && c.url.endsWith('/settings/workspace-layout')).pop()
  assert.equal(JSON.parse(singleWidthSave.body).finecut_single_width, 784, 'Nudging single-card edge must persist updated finecut_single_width')
  await singleEdges()[1].props.onDblclick?.()
  await settle()
  const singleWidthReset = calls.filter(c => c.method === 'PUT' && c.url.endsWith('/settings/workspace-layout')).pop()
  assert.equal(JSON.parse(singleWidthReset.body).finecut_single_width, null, 'Double-clicking single-card edge must reset finecut_single_width')
  assert.equal(all(root, e => e.type === 'input' && e.props.id === 'fc-product-name').length, 0, 'Product input must stay hidden until a video is added')
  assert.ok(all(root, e => e.props.role === 'separator' && e.props['aria-orientation'] === 'horizontal').length === 1, 'Finecut composer must render upward resize handle')
  assert.ok(all(root, e => e.type === 'textarea' && e.props['aria-label'] === '剪辑要求').length === 1)
  assert.ok(text(root).includes('拖入视频') && !text(root).includes('从已有视频项目选择'), 'Empty stage shows local upload only and omits project picker')
  assert.ok(buttonsContaining(root, '约 60s').length > 0 && buttonsContaining(root, '自动配乐').length > 0, 'Brief parameter chips must stay visible before adding a video')
  assert.ok(buttonsContaining(root, '开始剪辑')[0].props.disabled)

  // Composer settings chip replaces "更多" & header "设置"/"历史"; left floating recent button starts collapsed and toggles on click (visible in both single & split modes)
  assert.equal(buttonsContaining(root, '历史').length, 0, 'Header must no longer show 历史 button')
  const recentCard = all(root, e => e.type === 'aside' && String(e.props.class || '').includes('fc-float-recent-morph'))[0]
  assert.ok(recentCard, 'Floating recent morph card must render')
  assert.ok(!String(recentCard.props.class || '').includes('is-open'), 'Recent card must start collapsed by default')
  assert.equal(recentCard.props.onMouseenter, undefined, 'Hovering recent card must not auto-open it')
  const recentToggleBtn = all(root, e => e.type === 'button' && String(e.props.class || '').includes('fc-recent-title-btn'))[0]
  assert.ok(recentToggleBtn, 'Recent toggle button must render')
  await click(recentToggleBtn)
  assert.ok(String(recentCard.props.class || '').includes('is-open'), 'Clicking recent button must expand morph card')
  await click(recentToggleBtn)
  assert.ok(!String(recentCard.props.class || '').includes('is-open'), 'Clicking recent button again must collapse morph card')
  await click(recentToggleBtn)
  assert.ok(String(recentCard.props.class || '').includes('is-open'), 'Clicking recent button must reopen morph card')
  assert.ok(text(root).includes('最近精剪') && text(root).includes('羽绒马甲') && !text(root).includes('更早第六条商品'), 'Left floating recent card must display at most 5 newest finecut items')
  const recentItems = all(root, e => e.type === 'button' && String(e.props.class || '').includes('fc-recent-item'))
  assert.equal(recentItems.length, 5, 'Left floating recent card must show 5 recent finecut sessions')
  await click(buttonsContaining(root, '设置')[0])
  const settingsSession = load('stores/session.ts').useSessionStore(pinia)
  assert.equal(settingsSession.settingsModalOpen, true)
  assert.equal(settingsSession.settingsSection, 'finecut')
  settingsSession.closeSettings()
  const recentMoreBtn = all(root, e => e.type === 'button' && String(e.props.class || '').includes('fc-recent-more'))[0]
  await click(recentMoreBtn)
  assert.deepEqual(pushedRoutes.at(-1), { name: 'projects', query: { kind: 'finecut' } })
  assert.ok(!String(recentCard.props.class || '').includes('is-open'), 'Clicking 更多 must collapse recent card')
  const dropZone = all(root, e => e.props.onDrop)[0]
  await dropZone.props.onDrop({ preventDefault() {}, dataTransfer: { files: [{name: '样片.mp4', type: 'video/mp4'}] } })
  await settle()
  assert.ok(calls.some(c => c.url.includes('/assets/upload?') && c.url.includes('purpose=finecut')), 'Finecut local upload must pass purpose=finecut')
  assert.ok(text(root).includes('样片.mp4'))
  assert.equal(buttonsContaining(root, '已有素材').length, 0, 'Prepare stage must not show 已有素材 picker button')
  // Finecut v2: no mandatory pre-cut checkbox gate; dropping a video enables 开始剪辑 directly.
  assert.equal(all(root, e => e.type === 'input' && e.props.type === 'checkbox').length, 0, 'Must not require manual confirmation checkbox before starting')
  assert.ok(!buttonsContaining(root, '开始剪辑')[0].props.disabled, 'Dropping a video with product name enables 开始剪辑 immediately')
  await all(root, e => e.type === 'form')[0].props.onSubmit({ preventDefault() {} })
  await settle()
  const request = JSON.parse(calls.find(c => c.method === 'POST' && c.url.endsWith('/finecut')).body)
  assert.equal(request.authorized, true)
  assert.equal(request.instructions, '')
  assert.equal(request.product, '测试样片')
  assert.deepEqual(request.sources, [{id:'p4',start:0,end:7000,confirmed:true}])
  assert.ok(!text(root).includes('确认本次云端创作'))
  assert.ok(text(root).includes('待确认'))
  all(root, e => e.type === 'textarea')[0].props['onUpdate:modelValue']('只用同款画面')
  await settle()
  await all(root, e => e.type === 'form')[0].props.onSubmit({ preventDefault() {} })
  await settle()
  const followup = JSON.parse(calls.filter(c => c.method === 'POST' && c.url.endsWith('/finecut')).pop().body)
  assert.equal(followup.session, 's_uploaded')
  assert.equal(followup.instructions, '只用同款画面')
  await click(buttonsContaining(root, '新建会话')[0])
  const freshDropZone = all(root, e => e.props.onDrop)[0]
  await freshDropZone.props.onDrop({ preventDefault() {}, dataTransfer: { files: [{name: '07号马甲.mp4', type: 'video/mp4'}] } })
  await settle()
  const productInput = all(root, el => el.type === 'input' && el.props.maxlength === '200')[0]
  assert.ok(productInput, 'Product input must appear after adding a video and enforce maxlength=200')
  assert.ok(text(root).includes('2.500s 附近提及换款词（仅供参考，可直接开剪）'), 'Boundary cue should render as a non-blocking hint')
  assert.ok(!buttonsContaining(root, '开始剪辑')[0].props.disabled, 'Boundary regex hint must not disable 开始剪辑')
  assert.ok(text(root).includes('07号马甲.mp4'), 'Uploaded video name must render in material list')
  assert.ok(text(root).includes('原片 12.000s'), 'Uploaded video duration must render in material list')
  // Clicking 预览 / 裁剪 expands right detail card with draggable splitter & range editor; 收起 folds it back
  await click(buttonsContaining(root, '预览 / 裁剪')[0])
  assert.equal(splitHandles().length, 1, 'Expanding source preview must render draggable vertical splitter')
  assert.equal(singleEdges().length, 2, 'Expanding source preview keeps left content & composer resize edges')
  const endInput = all(root, el => el.type === 'input' && el.props.type === 'number')[1]
  await endInput.props.onChange({ target: { value: '10' } })
  await settle()
  assert.equal(all(root, el => el.type === 'input' && el.props.type === 'number')[1].props.value, '10.000', 'Range adjustment must succeed')
  await click(buttonsContaining(root, '收起')[0])
  assert.equal(splitHandles().length, 0, 'Collapsing detail panel must return to single-card mode')
  assert.equal(singleEdges().length, 2, 'Collapsing detail panel restores single-card edges')
  assert.ok(!buttonsContaining(root, '开始剪辑')[0].props.disabled)

  // Finecut v2: Roughcut-style compact toolbar chips & upward popovers (约 60s / 1条 / 自动配乐 / 设置)
  await click(all(root, e => e.type === 'button' && e.props.title === '建议时长')[0])
  assert.ok(text(root).includes('建议时长') && text(root).includes('180 秒') && !text(root).includes('允许偏差'))
  await click(buttonsContaining(root, '90s')[0])
  assert.ok(text(root).includes('约 90 秒') && text(root).includes('180 秒'))
  await click(all(root, e => e.type === 'button' && e.props.title === '生成数量')[0])
  await click(all(root, e => e.type === 'button' && text(e).trim() === '2 条')[0])
  await click(all(root, e => e.type === 'button' && e.props.title === '成片配乐')[0])
  assert.ok(text(root).includes('成片配乐'))
  // Upgraded Skills Popover: category tabs + inline rule preview + direct manager trigger
  const skillsChip = all(root, e => e.type === 'button' && text(e).includes('技能'))[0]
  assert.ok(skillsChip, 'Finecut toolbar must expose upgraded Skills chip')
  // Regression: first open must measure with target width & cleared maxHeight, and handle up/down flips cleanly
  const paramPopover = all(root, e => e.props.id === 'finecut-param-popover')[0]
  assert.ok(paramPopover, 'Finecut param popover must exist')
  window.innerWidth = 1280
  window.innerHeight = 800
  let chipRect = { left: 420, right: 520, top: 620, bottom: 648, width: 100, height: 28 }
  skillsChip.getBoundingClientRect = () => chipRect
  paramPopover.style = { maxHeight: '180px' }
  const measuredAt = []
  Object.defineProperty(paramPopover, 'offsetHeight', {
    configurable: true,
    get() {
      measuredAt.push({ width: paramPopover.style.width, maxHeight: paramPopover.style.maxHeight })
      if (paramPopover.style.maxHeight !== 'none') return 180
      return paramPopover.style.width === '404px' ? 400 : 320
    },
  })
  await click(skillsChip)
  assert.ok(measuredAt.length > 0, 'Opening skills popover must measure offsetHeight')
  assert.equal(measuredAt[0].width, '404px', 'Target width must be applied before measuring offsetHeight')
  assert.equal(measuredAt[0].maxHeight, 'none', 'Prior maxHeight must be cleared before measuring offsetHeight')
  assert.equal(paramPopover.props.style.width, '404px', 'Skills popover must apply its 404px width on first open')
  assert.equal(paramPopover.props.style.bottom, '188px', 'Upward skills popover must pin its bottom 8px above the chip on first open')
  assert.equal(paramPopover.props.style.top, undefined, 'Upward skills popover must anchor by bottom rather than fixed top')
  // Flip scenario: chip near top (spaceAbove 260 < natural 400, spaceBelow 492 > spaceAbove) must flip downward
  chipRect = { left: 420, right: 520, top: 280, bottom: 308, width: 100, height: 28 }
  paramPopover.style = { maxHeight: '180px', width: '404px' }
  await click(all(root, e => e.type === 'button' && text(e).includes('封面美学'))[0])
  assert.equal(paramPopover.props.style.top, '316px', 'When spaceAbove < natural height and spaceBelow is larger, popover must flip downward')
  assert.equal(paramPopover.props.style.bottom, undefined, 'Downward popover must clear bottom positioning')
  assert.equal(paramPopover.props.style.maxHeight, '472px', 'Downward popover maxHeight must match available space below')
  // Switch back to editing tab near bottom for remaining assertions
  chipRect = { left: 420, right: 520, top: 620, bottom: 648, width: 100, height: 28 }
  await click(all(root, e => e.type === 'button' && text(e).includes('剪辑流程'))[0])
  assert.equal(paramPopover.props.style.bottom, '188px', 'Returning near bottom must flip back to bottom anchoring')
  assert.equal(paramPopover.props.style.top, undefined, 'Returning upward must clear top positioning')
  assert.ok(text(root).includes('本次精剪 Skills') && text(root).includes('商品种草'), 'Skills popover must display categorized skills')
  await click(all(root, e => e.type === 'button' && text(e).trim() === '预览')[0])
  assert.ok(text(root).includes('吸睛开头'), 'Clicking 预览 in skills popover must expand inline rule preview')
  await click(all(root, e => e.type === 'button' && text(e).includes('封面美学'))[0])
  assert.ok(text(root).includes('极简画报棚拍封面'), 'Switching Skills popover tab must show cover skills')
  dispatchWindowKey('Escape')
  await settle()

  // Cloud Settings -> Finecut Agent card scans local music directory & saves defaults (order-independent skills defaults!)
  const settingsGate = deferred()
  slowSettingsGate = settingsGate
  const settingsRoot = node('settings-root')
  const FinecutCloudSettingsCard = load('components/finecut/FinecutCloudSettingsCard.vue').default
  const settingsApp = renderer.createApp(FinecutCloudSettingsCard)
  settingsApp.config.errorHandler = err => { vueErrors.push(err); console.error('VUE_ERROR:', err) }
  const sessionStore = load('stores/session.ts').useSessionStore(pinia)
  sessionStore.connected = true
  settingsApp.use(pinia).mount(settingsRoot)
  await settle()
  // listSkills resolved first; now release delayed GET /finecut/settings (with empty default_skills)
  settingsGate.resolve()
  await settle()
  assert.equal(buttonsContaining(settingsRoot, '默认启用').length, 3, 'Delayed GET /finecut/settings with empty default_skills must not wipe active default skills')
  assert.equal(all(settingsRoot, el => el.type === 'input' && el.props.id === 'finecut-review-base-url').length, 0, 'Review model config must be removed from Finecut settings')
  const musicDirInput = all(settingsRoot, el => el.type === 'input' && el.props.id === 'finecut-music-dir')[0]
  assert.ok(musicDirInput, 'Music directory input must exist in Cloud Settings Finecut card')
  musicDirInput.props['onUpdate:modelValue']('D:\\Music\\BGM')
  await settle()
  await click(buttonsContaining(settingsRoot, '扫描曲库')[0])
  assert.ok(text(settingsRoot).includes('暖冬轻快.mp3'), 'Scanned local music track must appear in Cloud Settings')
  const aiCoverToggle = all(settingsRoot, el => el.type === 'input' && el.props.id === 'finecut-ai-cover-enabled')[0]
  assert.ok(aiCoverToggle, 'Cloud Settings Finecut card must expose AI cover backdrop toggle')
  assert.equal(all(settingsRoot, el => el.type === 'textarea' && el.props.id === 'finecut-ai-cover-prompt').length, 0, 'Global AI cover prompt input must be removed in favor of Cover Skills')
  assert.equal(all(settingsRoot, el => el.type === 'textarea' && el.props['aria-label'] === '默认剪辑要求（选填）').length, 0, 'Default instructions input must be removed in favor of Editing Skills')
  assert.equal(all(settingsRoot, el => el.type === 'input' && el.props.id === 'finecut-export-dir').length, 0, 'Export dir input must be removed from Settings (managed in Export modal)')
  await settle()
  await all(settingsRoot, el => el.type === 'form')[0].props.onSubmit({ preventDefault() {} })
  await settle()
  const settingsPut = calls.filter(c => c.method === 'PUT' && c.url.endsWith('/finecut/settings')).pop()
  assert.ok(settingsPut, 'Saving settings must call PUT /finecut/settings')
  const settingsPutBody = JSON.parse(settingsPut.body)
  assert.equal(settingsPutBody.ai_cover_enabled, true)

  // Plan A: Clicking 管理技能库 opens FinecutSkillsManagerModal, suspends settings modal, and restores it on close
  await click(buttonsContaining(settingsRoot, '管理技能库')[0])
  assert.equal(sessionStore.skillsManagerOpen, true, 'Clicking 管理技能库 must open dedicated Skills Manager modal')
  const skillsModalRoot = node('skills-modal-root')
  const FinecutSkillsManagerModal = load('components/finecut/FinecutSkillsManagerModal.vue').default
  const skillsModalApp = renderer.createApp(FinecutSkillsManagerModal)
  skillsModalApp.config.errorHandler = err => { vueErrors.push(err); console.error('VUE_ERROR:', err) }
  skillsModalApp.use(pinia).mount(skillsModalRoot)
  await settle()
  assert.ok(text(skillsModalRoot).includes('技能库管理器') && text(skillsModalRoot).includes('商品种草'), 'Skills Manager modal must load catalog in Master-Detail layout')

  // Regression #1: Editing built-in product-seeding-flow while default_skills is empty must preserve its file default=true
  // and keep active_default_ids consistent between backend and manager (never flipping to apparel-live-selling).
  savedSettings.default_skills = []
  await click(buttonsContaining(skillsModalRoot, '商品种草')[0])
  const modalBodyInput = () => all(skillsModalRoot, el => el.type === 'textarea' && el.props.id === 'fsm-skill-body')[0]
  const modalNameInput = () => all(skillsModalRoot, el => el.type === 'input' && el.props.id === 'fsm-skill-name')[0]
  modalBodyInput().props['onUpdate:modelValue']('- 吸睛开头\n- 商品种草（编辑保留文件默认）')
  await settle()
  await all(skillsModalRoot, el => el.type === 'form')[0].props.onSubmit({ preventDefault() {} })
  await settle()
  const seedingPut = calls.filter(c => c.method === 'PUT' && c.url.endsWith('/finecut/skills/product-seeding-flow')).pop()
  assert.ok(seedingPut, 'Saving built-in product-seeding-flow must call PUT /finecut/skills/product-seeding-flow')
  assert.equal(JSON.parse(seedingPut.body).default, true, 'Saving built-in default skill must send its file default=true')
  assert.ok(computeMockActiveDefaults().includes('product-seeding-flow'), 'active_default_ids must still include product-seeding-flow')
  const seedingItemBtn = all(skillsModalRoot, el => el.type === 'button' && String(el.props.class || '').includes('fsm-skill-item') && text(el).includes('商品种草'))[0]
  const apparelItemBtn = all(skillsModalRoot, el => el.type === 'button' && String(el.props.class || '').includes('fsm-skill-item') && text(el).includes('服装直播带货'))[0]
  assert.ok(text(seedingItemBtn).includes('默认') && !text(apparelItemBtn).includes('默认'), 'Manager must keep product-seeding-flow as default and NOT mark apparel-live-selling')

  // Also verify frontend-backend consistency when a category has no active default (e.g. file default explicitly false & default_skills empty)
  {
    const seedingSkill = mockSkills.find(s => s.id === 'product-seeding-flow')
    seedingSkill.default = false
    assert.deepEqual(computeMockActiveDefaults(), ['cover-editorial-studio', 'copy-douyin-natural'])
    sessionStore.closeSkillsManager()
    await settle()
    sessionStore.openSkillsManager({ returnToSettings: false })
    await settle()
    const apparelNoDefaultBtn = all(skillsModalRoot, el => el.type === 'button' && String(el.props.class || '').includes('fsm-skill-item') && text(el).includes('服装直播带货'))[0]
    assert.ok(!text(apparelNoDefaultBtn).includes('默认'), 'Manager must NOT fabricate apparel-live-selling as default when backend active_default_ids has no editing default')
    seedingSkill.default = true
    sessionStore.closeSkillsManager()
    await settle()
    sessionStore.openSkillsManager({ returnToSettings: false })
    await settle()
  }

  // Select non-default editing skill and immediately set it as user default; editing it must still send file default=false!
  await click(buttonsContaining(skillsModalRoot, '服装直播带货')[0])
  await click(buttonsContaining(skillsModalRoot, '设为该分类默认')[0])
  assert.ok(computeMockActiveDefaults().includes('apparel-live-selling'), 'Setting default in Skills Manager must persist immediately')
  modalBodyInput().props['onUpdate:modelValue']('五段式说明（用户选中默认但文件默认仍为 false）')
  await settle()
  await all(skillsModalRoot, el => el.type === 'form')[0].props.onSubmit({ preventDefault() {} })
  await settle()
  const apparelPut = calls.filter(c => c.method === 'PUT' && c.url.endsWith('/finecut/skills/apparel-live-selling')).pop()
  assert.equal(JSON.parse(apparelPut.body).default, false, 'Editing user-selected default skill must preserve its file default=false')

  // Regression #3A: 取消新建 with unsaved edits must go through unsaved confirmation guard
  await click(buttonsContaining(skillsModalRoot, '新建')[0])
  modalNameInput().props['onUpdate:modelValue']('未保存的新技能')
  modalBodyInput().props['onUpdate:modelValue']('这是尚未保存的新建正文')
  await settle()
  await click(buttonsContaining(skillsModalRoot, '取消新建')[0])
  assert.ok(text(skillsModalRoot).includes('有未保存的 Skill 修改'), 'Clicking 取消新建 with dirty draft must show unsaved confirmation')
  assert.equal(modalNameInput().value, '未保存的新技能', 'Draft must remain intact before confirming discard')
  await click(buttonsContaining(skillsModalRoot, '继续编辑')[0])
  assert.ok(!text(skillsModalRoot).includes('有未保存的 Skill 修改'), 'Clicking 继续编辑 must dismiss confirmation')
  assert.equal(modalNameInput().value, '未保存的新技能', 'Cancelling discard must keep unsaved new skill name')
  assert.equal(modalBodyInput().value, '这是尚未保存的新建正文', 'Cancelling discard must keep unsaved new skill body')
  await click(buttonsContaining(skillsModalRoot, '取消新建')[0])
  await click(buttonsContaining(skillsModalRoot, '放弃修改')[0])
  assert.equal(buttonsContaining(skillsModalRoot, '取消新建').length, 0, 'Confirming discard on 取消新建 must exit create mode')

  // Regression #3B & #3C: Importing .md with unsaved edits must preserve draft on read/parse failure and require confirmation before replacing
  await click(buttonsContaining(skillsModalRoot, '商品种草')[0])
  modalBodyInput().props['onUpdate:modelValue']('保留我手写但未保存的原稿内容')
  await settle()
  const importFileInput = all(skillsModalRoot, el => el.type === 'input' && el.props.type === 'file')[0]
  assert.ok(importFileInput, 'Skills Manager must render hidden .md import file input')
  // Failing read preserves dirty draft without opening discard dialog
  await importFileInput.props.onChange({
    target: {
      value: 'C:\\fake\\broken.md',
      files: [{ name: 'broken.md', text: async () => { throw new Error('磁盘读取失败') } }],
    },
  })
  await settle()
  assert.ok(!text(skillsModalRoot).includes('有未保存的 Skill 修改'), 'Failed file import must not open discard confirmation')
  assert.equal(modalBodyInput().value, '保留我手写但未保存的原稿内容', 'Failed file import must preserve dirty draft')
  // Empty file fails cleanly and preserves dirty draft
  await importFileInput.props.onChange({
    target: {
      value: 'C:\\fake\\empty.md',
      files: [{ name: 'empty.md', text: async () => '   \n  ' }],
    },
  })
  await settle()
  assert.ok(!text(skillsModalRoot).includes('有未保存的 Skill 修改'), 'Empty .md import must fail without opening discard confirmation')
  assert.equal(modalBodyInput().value, '保留我手写但未保存的原稿内容', 'Empty .md import must preserve dirty draft')
  // Valid .md import triggers unsaved confirmation; cancelling preserves original, confirming replaces
  const validImportMd = '---\nid: imported-flow\nname: "导入的剪辑流程"\ncategory: editing\ndescription: "外部导入简介"\n---\n导入后的全新正文'
  await importFileInput.props.onChange({
    target: {
      value: 'C:\\fake\\imported-flow.md',
      files: [{ name: 'imported-flow.md', text: async () => validImportMd }],
    },
  })
  await settle()
  assert.ok(text(skillsModalRoot).includes('有未保存的 Skill 修改'), 'Importing .md over dirty draft must trigger unsaved confirmation')
  assert.equal(modalBodyInput().value, '保留我手写但未保存的原稿内容', 'Original dirty draft must not be overwritten before confirmation')
  await click(buttonsContaining(skillsModalRoot, '继续编辑')[0])
  assert.equal(modalBodyInput().value, '保留我手写但未保存的原稿内容', 'Cancelling import confirmation must keep original dirty draft')
  await importFileInput.props.onChange({
    target: {
      value: 'C:\\fake\\imported-flow.md',
      files: [{ name: 'imported-flow.md', text: async () => validImportMd }],
    },
  })
  await settle()
  await click(buttonsContaining(skillsModalRoot, '放弃修改')[0])
  assert.equal(modalNameInput().value, '导入的剪辑流程', 'Confirming discard must replace draft with imported skill name')
  assert.equal(modalBodyInput().value, '导入后的全新正文', 'Confirming discard must replace draft with imported skill body')
  // Discard imported draft to close cleanly
  await click(buttonsContaining(skillsModalRoot, '关闭')[0])
  assert.ok(text(skillsModalRoot).includes('有未保存的 Skill 修改'), 'Closing modal with unsaved imported draft must confirm')
  await click(buttonsContaining(skillsModalRoot, '放弃修改')[0])
  assert.equal(sessionStore.skillsManagerOpen, false, 'Closing Skills Manager modal must restore parent modal state')
  skillsModalApp.unmount()
  settingsApp.unmount()

  // Regression #2: Fresh FinecutView with initially EMPTY default_skills (and delayed GET /finecut/settings):
  // 1) Switching default in Skills Manager without manual pick updates toolbar display & POST /finecut payload
  // 2) User temporary manual selection in Finecut toolbar is preserved when global default changes
  // 3) Historical session skills are preserved when global default changes
  {
    const prevSavedDefaultSkills = savedSettings.default_skills
    savedSettings = { ...savedSettings, default_skills: [] }
    const freshPinia = createPinia()
    setActivePinia(freshPinia)
    const freshSessionStore = load('stores/session.ts').useSessionStore(freshPinia)
    freshSessionStore.connected = true
    const freshRoot = node('fresh-finecut-root')
    const freshSettingsGate = deferred()
    slowSettingsGate = freshSettingsGate
    const prevRouteQuery = { ...routeState.query }
    routeState.query = {}
    const freshApp = renderer.createApp(FinecutView)
    freshApp.config.errorHandler = err => { vueErrors.push(err); console.error('VUE_ERROR:', err) }
    freshApp.use(freshPinia).mount(freshRoot)
    await settle()
    // Release delayed GET /finecut/settings returning empty default_skills after listSkills already resolved
    freshSettingsGate.resolve()
    await settle()
    const freshSkillsChip = () => all(freshRoot, e => e.type === 'button' && text(e).includes('技能'))[0]
    assert.ok(text(freshSkillsChip()).includes('商品种草'), 'Fresh FinecutView with empty default_skills must initially display product-seeding-flow')

    // Open Skills Manager directly from FinecutView and set apparel-live-selling as default
    const freshModalRoot = node('fresh-skills-modal')
    const freshModalApp = renderer.createApp(FinecutSkillsManagerModal)
    freshModalApp.config.errorHandler = err => { vueErrors.push(err); console.error('VUE_ERROR:', err) }
    freshModalApp.use(freshPinia).mount(freshModalRoot)
    freshSessionStore.openSkillsManager({ returnToSettings: false })
    await settle()
    await click(buttonsContaining(freshModalRoot, '服装直播带货')[0])
    await click(buttonsContaining(freshModalRoot, '设为该分类默认')[0])
    await click(buttonsContaining(freshModalRoot, '关闭')[0])
    await settle()

    // Toolbar must immediately reflect 服装直播带货 and POST /finecut must send apparel-live-selling
    assert.ok(text(freshSkillsChip()).includes('服装直播带货'), 'Returning from Skills Manager must sync FinecutView chip to apparel-live-selling even when initial default_skills was empty')
    const dropA = all(freshRoot, e => e.props.onDrop)[0]
    await dropA.props.onDrop({ preventDefault() {}, dataTransfer: { files: [{ name: '样片.mp4', type: 'video/mp4' }] } })
    await settle()
    await all(freshRoot, e => e.type === 'form')[0].props.onSubmit({ preventDefault() {} })
    await settle()
    const postAfterSwitch = JSON.parse(calls.filter(c => c.method === 'POST' && c.url.endsWith('/finecut')).pop().body)
    assert.ok(postAfterSwitch.skills.includes('apparel-live-selling'), 'POST /finecut must send newly selected default apparel-live-selling')
    assert.ok(!postAfterSwitch.skills.includes('product-seeding-flow'), 'POST /finecut must not send stale product-seeding-flow')

    // Start new session, manually pick a temporary skill (product-seeding-flow), then change global default to fast-hook-short -> temporary selection MUST be preserved!
    await click(buttonsContaining(freshRoot, '新建会话')[0])
    assert.ok(text(freshSkillsChip()).includes('服装直播带货'), 'New session must start with current default apparel-live-selling')
    await click(freshSkillsChip())
    const tempSeedingBtn = all(freshRoot, e => e.type === 'button' && text(e).includes('商品种草'))[0]
    assert.ok(tempSeedingBtn, 'Skills popover must list 商品种草 for manual temporary selection')
    await click(tempSeedingBtn)
    dispatchWindowKey('Escape')
    await settle()
    assert.ok(text(freshSkillsChip()).includes('商品种草'), 'Manual temporary selection must update toolbar chip to 商品种草')

    freshSessionStore.openSkillsManager({ returnToSettings: false })
    await settle()
    await click(buttonsContaining(freshModalRoot, '高能快剪')[0])
    await click(buttonsContaining(freshModalRoot, '设为该分类默认')[0])
    await click(buttonsContaining(freshModalRoot, '关闭')[0])
    await settle()

    assert.ok(text(freshSkillsChip()).includes('商品种草'), 'Changing global default must preserve user temporary selection on FinecutView')
    const dropB = all(freshRoot, e => e.props.onDrop)[0]
    await dropB.props.onDrop({ preventDefault() {}, dataTransfer: { files: [{ name: '样片.mp4', type: 'video/mp4' }] } })
    await settle()
    await all(freshRoot, e => e.type === 'form')[0].props.onSubmit({ preventDefault() {} })
    await settle()
    const postTemp = JSON.parse(calls.filter(c => c.method === 'POST' && c.url.endsWith('/finecut')).pop().body)
    assert.ok(postTemp.skills.includes('product-seeding-flow'), 'POST /finecut must submit preserved temporary selection product-seeding-flow')
    assert.ok(!postTemp.skills.includes('fast-hook-short'), 'POST /finecut must not overwrite temporary selection with new global default')

    // Opening a historical session preserves its skills when global default changes, while 新建会话 picks up new global default
    baseDetail.jobs[0].request.skills = ['apparel-live-selling', 'cover-editorial-studio', 'copy-douyin-natural']
    routeState.query = { session: 's1' }
    await settle()
    freshSessionStore.openSkillsManager({ returnToSettings: false })
    await settle()
    await click(buttonsContaining(freshModalRoot, '商品种草')[0])
    await click(buttonsContaining(freshModalRoot, '设为该分类默认')[0])
    await click(buttonsContaining(freshModalRoot, '关闭')[0])
    await settle()
    await click(buttonsContaining(freshRoot, '另做一条')[0])
    assert.ok(text(freshSkillsChip()).includes('服装直播带货'), 'Historical session skills must remain preserved when global default changes')
    await click(buttonsContaining(freshRoot, '新建会话')[0])
    assert.ok(text(freshSkillsChip()).includes('商品种草'), 'New session after historical session must pick up latest global default')

    freshModalApp.unmount()
    freshApp.unmount()
    routeState.query = prevRouteQuery
    savedSettings = { ...savedSettings, default_skills: prevSavedDefaultSkills }
    setActivePinia(pinia)
  }

  // 【高 7】Race protection: slow openSession('s1') followed immediately by startNewSession() must not overwrite new state!
  const gate = deferred()
  slowSessionGate = gate
  routeState.query = { session: 's1' }
  await vue.nextTick()
  await Promise.resolve()
  await click(buttonsContaining(root, '新建会话')[0])
  gate.resolve()
  await settle()
  assert.ok(text(root).includes('拖入视频'), 'Stale openSession response must not overwrite new session')

  // Restore V3 at the saved position when reopening a session via route query -> auto-expands dual-card review workbench!
  routeState.query = {}
  await settle()
  await openSessionRoute('s1')
  assert.equal(splitHandles().length, 1, 'Completed review session must auto-expand into dual-card split with draggable splitter')
  assert.equal(singleEdges().length, 2, 'Dual-card mode must also expose left/right content & composer width resize edges')
  // Dual-card shell must use proportional width expression so wide->narrow window resize preserves left/right ratio
  const fcShell = all(root, e => String(e.props.class || '').includes('fc-shell'))[0]
  assert.ok(String(fcShell?.props?.style?.['--workspace-left-width'] || '').includes('calc((100% - 8px) * '), 'Dual-card split must scale proportionally via CSS ratio')
  // Dual-card splitter drag & keyboard adjustment must resize and persist finecut_left_width
  await splitHandles()[0].props.onKeydown?.({ key: 'ArrowRight', shiftKey: true, preventDefault() {} })
  await settle()
  const leftWidthSave = calls.filter(c => c.method === 'PUT' && c.url.endsWith('/settings/workspace-layout')).pop()
  assert.equal(JSON.parse(leftWidthSave.body).finecut_left_width, 450, 'Widening dual-card splitter must persist finecut_left_width')
  await splitHandles()[0].props.onDblclick?.()
  await settle()
  const leftWidthReset = calls.filter(c => c.method === 'PUT' && c.url.endsWith('/settings/workspace-layout')).pop()
  assert.equal(JSON.parse(leftWidthReset.body).finecut_left_width, null, 'Double-clicking dual-card splitter must reset finecut_left_width')
  assert.equal(all(root, e => e.type === 'aside' && String(e.props.class || '').includes('fc-float-recent-morph')).length, 1, 'Recent finecut morph button must remain visible when detail panel is expanded')
  assert.equal(buttonsContaining(root, '版本对比').length, 0, 'Version diff tab must be removed')
  // Review tab removed & process moved into left chat column as collapsible conversation process turns
  assert.equal(buttonsContaining(root, '审片').length, 0, 'Review tab must be removed')
  assert.equal(all(root, e => e.props.role === 'tab' && text(e).includes('过程')).length, 0, 'Right-side process tab must stay removed')
  const procToggle = all(root, e => e.type === 'button' && String(e.props.class || '').includes('fc-chat-proc-toggle'))[0]
  assert.ok(procToggle, 'Left chat column must render collapsible conversation process toggle')
  assert.ok(text(procToggle).includes('3 次工具'), 'Collapsed chat process toggle must summarize tool traces')
  assert.ok(!text(root).includes('检索「收腰」命中 2 句原话'), 'Completed version process must start collapsed')
  await click(procToggle)
  assert.ok(text(root).includes('检索「收腰」命中 2 句原话') && text(root).includes('构图自检'), 'Expanding chat process toggle must reveal timeline and tool traces')
  assert.ok(buttonsContaining(root, '交给发布助手').length > 0, 'Delivery section must render 交给发布助手 button')
  assert.ok(buttonsContaining(root, '导出成片与封面').length > 0, 'Delivery section must render 导出成片与封面 button')
  assert.equal(buttonsContaining(root, '设置导出文件夹').length, 0, 'Standalone 设置导出文件夹 button must be removed')
  // Clicking 导出成片与封面 opens unified export modal with prefilled title & remembered export folder
  await click(buttonsContaining(root, '导出成片与封面')[0])
  const exportDialog = all(root, el => el.props?.['aria-labelledby'] === 'fc-export-modal-title')[0]
  assert.ok(exportDialog, 'Clicking 导出成片与封面 must open export modal')
  const exportInputs = all(exportDialog, el => el.type === 'input')
  assert.equal(exportInputs.length, 2, 'Export modal must contain title and directory inputs')
  assert.equal(exportInputs[0].value, '白色收腰羽绒服实拍上身，显瘦不臃肿', 'Export title must default to current publish title')
  exportInputs[0].props['onUpdate:modelValue']('自定义导出标题')
  exportInputs[1].props['onUpdate:modelValue']('D:\\Exports\\Finecut')
  await settle()
  await click(buttonsContaining(exportDialog, '开始导出')[0])
  const exportCall = calls.filter(c => c.method === 'POST' && c.url.endsWith('/finecut/v3/export')).pop()
  assert.ok(exportCall, 'Submitting export modal must call POST /finecut/v3/export')
  const exportBody = JSON.parse(exportCall.body)
  assert.equal(exportBody.title, '自定义导出标题')
  assert.equal(exportBody.directory, 'D:\\Exports\\Finecut')
  assert.equal(savedSettings.export_dir, 'D:\\Exports\\Finecut', 'Successful export must remember export_dir in settings')
  // Reopening export modal must default to the remembered folder
  await click(buttonsContaining(root, '导出成片与封面')[0])
  const exportDialogAgain = all(root, el => el.props?.['aria-labelledby'] === 'fc-export-modal-title')[0]
  const exportInputsAgain = all(exportDialogAgain, el => el.type === 'input')
  assert.equal(exportInputsAgain[1].value, 'D:\\Exports\\Finecut', 'Reopened export modal must default to remembered export folder')
  await click(buttonsContaining(exportDialogAgain, '取消')[0])
  // Finecut v2: publish title, body, hashtags and one-click copy
  assert.ok(text(root).includes('白色收腰羽绒服实拍上身，显瘦不臃肿'), 'Publish title card must render')
  assert.ok(text(root).includes('#雪山物语'), 'Hashtag pills must render')
  await click(buttonsContaining(root, '全部复制')[0])
  assert.ok(copiedTexts.some(item => item.includes('白色收腰羽绒服实拍上身') && item.includes('#雪山物语')), 'Copy-all must copy title, body and hashtags')
  // Free-form revision mode: no redundant scope selector row; compact playhead reference badge & music chip stay available.
  assert.equal(buttonsContaining(root, '全片重编').length, 0, 'Revision mode must not render redundant scope buttons')
  assert.ok(buttonsContaining(root, '配乐').length > 0, 'Revision mode must keep compact music picker chip')
  const videoEl = all(root, el => el.type === 'video')[0]
  assert.ok(videoEl, 'Video element must be mounted')
  videoEl.props.onLoadedmetadata?.()
  await settle()
  assert.equal(videoEl.currentTime, 1.2, 'Opening V3 must seek video to version.position (1.2s) on loadedmetadata')

  // Switch between V3 and V1 -> video preview remains mounted cleanly
  await click(buttonsContaining(root, 'V1')[0])
  assert.ok(all(root, el => el.type === 'video').length === 1, 'Switching to V1 must keep video preview mounted')

  // Seek to Shot #2 (1000ms), type direct instruction to Agent, submit -> POST sends target='all', position=0, music='keep' without default playhead pin!
  await click(buttonsContaining(root, 'V3')[0])
  await click(buttonsContaining(root, '#2 00:01')[0])
  assert.equal(all(root, el => el.props?.class?.includes?.('fc-anchor-badge')).length, 0, 'Revision composer must not render pinned anchor badge')
  const chatArea = all(root, el => el.type === 'textarea')[0]
  assert.ok(String(chatArea?.props?.placeholder || '').includes('基于 V3 修改'), 'Revision textarea placeholder must indicate target version')
  chatArea.props['onUpdate:modelValue']?.('把第二镜字幕改短')
  await settle()
  const chatForm = all(root, el => el.type === 'form')[0]
  await chatForm.props.onSubmit?.({ preventDefault() {} })
  await settle()
  assert.ok(!text(root).includes('确认本次云端创作'), 'Revision must submit directly without cloud auth modal')
  const subCall = calls.filter(c => c.method === 'POST' && c.url.endsWith('/finecut')).pop()
  const subBody = JSON.parse(subCall.body)
  assert.equal(subBody.target, 'agent', 'Free-form natural-language revision routes to Orchestrator Agent')
  assert.equal(subBody.music, 'keep', 'Free-form revision without explicit music change must preserve existing music')
  assert.equal(subBody.position, 0, 'Free-form revision must not send default playhead position')

  // Adding another work keeps the prior result available.
  await click(buttonsContaining(root, '另做一条')[0])
  assert.ok(text(root).includes('商品（已锁定）'), 'Extra work enters locked input mode')
  const createForm = all(root, el => el.type === 'form')[0]
  await createForm.props.onSubmit?.({ preventDefault() {} })
  await settle()
  assert.ok(text(root).includes('本会话作品列表') || text(root).includes('交给发布助手'), 'Submitting extra work must return directly to Stage 3 complete view')
  assert.ok(all(root, el => el.props['aria-label'] === '修改要求').length, 'Restore revision composer')

  // Direct handoff without review gate (even for legacy unapproved V2) + Frozen Handoff
  await click(buttonsContaining(root, 'V2')[0])
  assert.ok(!buttonsContaining(root, '交给发布助手')[0]?.props.disabled, 'Handoff must stay directly available without review gate')
  await click(buttonsContaining(root, 'V3')[0])
  await click(buttonsContaining(root, '交给发布助手')[0])
  assert.ok(text(root).includes('白色收腰羽绒服实拍上身') && text(root).includes('#雪山物语'), 'Handoff modal must preview publish title and hashtags')
  await click(buttonsContaining(root, '确认交给发布助手')[0])
  assert.ok(calls.some(c => c.method === 'POST' && c.url.endsWith('/finecut/v3/handoff')))
  await click(buttonsContaining(root, '关闭')[0])

  // Running session: stays in single-column left conversation without bulky stepper card, docked pause/cancel controls above composer & next-version idea staging
  await openSessionRoute('s_running')
  assert.equal(splitHandles().length, 0, 'Running session without results must stay single-column on the left')
  assert.equal(singleEdges().length, 2, 'Running single-card session retains symmetric content width resize edges')
  assert.ok(text(root).includes('第 2 / 3 步'), 'Inline left progress header must show 3-step ratio')
  assert.equal(all(root, e => String(e.props.class || '').includes('fc-inline-steps-card')).length, 0, 'Redundant horizontal 3-step stepper card must be removed')
  assert.equal(all(root, e => e.props['aria-label'] === '剪辑阶段进度').length, 0, 'Horizontal 3-step list must be removed')
  assert.equal(buttonsContaining(root, '展开详情').length, 0, 'Progress-only state must not offer redundant right-panel expand button')
  const runDock = all(root, e => String(e.props.class || '').includes('fc-run-dock') && e.props['aria-label'] === '当前任务控制')[0]
  assert.ok(runDock, 'Running session must render docked task control bar above composer')
  assert.ok(buttonsContaining(runDock, '暂停').length === 1 && buttonsContaining(runDock, '取消').length === 1, 'Docked task control bar must contain Pause and Cancel buttons')
  const jobHead = all(root, e => String(e.props.class || '').includes('fc-job-head'))[0]
  assert.equal(buttonsContaining(jobHead, '暂停').length, 0, 'Message header must no longer host floating Pause button')
  assert.equal(buttonsContaining(jobHead, '取消').length, 0, 'Message header must no longer host floating Cancel button')
  const stageTextarea = all(root, el => el.type === 'textarea' && el.props['aria-label'] === '暂存下一版想法')[0]
  assert.ok(stageTextarea && !stageTextarea.props.disabled, 'Running session must allow staging next-version ideas')
  stageTextarea.props['onUpdate:modelValue']('下一版开头换成拉链特写')
  await settle()
  await click(buttonsContaining(root, '暂存想法')[0])
  // Clicking Pause in docked control bar transitions it into paused state with Resume + Cancel controls
  await click(buttonsContaining(runDock, '暂停')[0])
  const pausedDock = all(root, e => String(e.props.class || '').includes('fc-run-dock') && String(e.props.class || '').includes('is-paused'))[0]
  assert.ok(pausedDock, 'Paused job must keep docked task control bar visible in paused state')
  assert.ok(buttonsContaining(pausedDock, '恢复').length === 1 && buttonsContaining(pausedDock, '取消').length === 1, 'Paused docked bar must expose Resume and Cancel buttons')
  await click(buttonsContaining(pausedDock, '恢复')[0])
  assert.equal(runningJobState, 'running', 'Clicking Resume in docked bar must call POST /jobs/j_run/resume')

  // 【高 6】Cancelled/Failed/Question sessions all stay single-column on the left with inline Codex-style feedback cards
  await openSessionRoute('s_cancel')
  assert.equal(splitHandles().length, 0, 'Cancelled session without results must stay single-column')
  assert.equal(buttonsContaining(root, '重试').length, 0, 'Cancelled job must not show invalid Retry button')
  assert.ok(buttonsContaining(root, '重新创作').length > 0, 'Cancelled job offers 重新创作 instead')

  await openSessionRoute('s_fail')
  assert.equal(splitHandles().length, 0, 'Failed session without results must stay single-column')
  assert.ok(buttonsContaining(root, '重试').length > 0, 'Failed job shows Retry')
  assert.ok(buttonsContaining(root, '核查云端请求').length > 0, 'Uncertain failed job shows unlock button')
  assert.ok(text(root).includes('合成成片'))
  await openSessionRoute('s_plan_fail')
  assert.equal(splitHandles().length, 0, 'Plan-failed session without results must stay single-column')
  assert.ok(text(root).includes('编排剪辑'))
  assert.ok(!text(root).includes('合成成片'))
  await openSessionRoute('s_question')
  assert.equal(splitHandles().length, 0, 'Confirmation session without results must stay single-column with inline ask card')
  assert.ok(text(root).includes('核对素材待确认'))
  assert.ok(!text(root).includes('成片预览'))
  const skipBtn = buttonsContaining(root, '确认是同款，继续剪辑')[0]
  assert.ok(skipBtn, 'Question card without output must show direct confirm-and-continue button on the left')
  await click(skipBtn)
  const skippedBody = JSON.parse(calls.filter(c => c.method === 'POST' && c.url.endsWith('/finecut')).pop().body)
  assert.equal(skippedBody.skip_product_check, true)
  await all(root, el => el.type === 'form')[0].props.onSubmit({ preventDefault() {} })
  await settle()
  const continued = JSON.parse(calls.filter(c => c.method === 'POST' && c.url.endsWith('/finecut')).pop().body)
  assert.ok(continued.instructions.includes('保留主播原声'))
  questionDetail.jobs[0].history.events.push(
    { label: '素材 1 · 可作封面，建议审片时复核', time: 303 },
    { label: '规划作品 · 筛选购买疑问与实拍依据', time: 304 },
  )
  questionDetail.jobs[0].history.confirm_action = 'allow_duration_overflow'
  questionDetail.jobs[0].history.question = '已自动精简 2 轮，当前方案总时长仍为 91.3 秒（超出目标 60 秒允许上限 75 秒）。'
  routeState.query = {}
  await settle()
  await openSessionRoute('s_question')
  assert.equal(splitHandles().length, 0, 'Overflow confirmation must render inline on the left without opening right panel')
  assert.ok(text(root).includes('编排剪辑待确认'))
  assert.ok(!text(root).includes('合成成片'))
  const keepOverflowBtn = buttonsContaining(root, '保留超长版本并出片')[0]
  assert.ok(keepOverflowBtn, 'Overflow confirmation must offer 保留超长版本并出片 button')
  await click(keepOverflowBtn)
  const overflowBody = JSON.parse(calls.filter(c => c.method === 'POST' && c.url.endsWith('/finecut')).pop().body)
  assert.equal(overflowBody.allow_duration_overflow, true)

  // Historical failed-tool question must render as inline error card ("本次剪辑未生效") rather than misleading "需要你的确认" / "确认是同款"
  questionDetail.jobs[0].history.confirm_action = undefined
  questionDetail.jobs[0].history.question = '请稍后重试，我会继续按原要求仅修复分镜5。'
  questionDetail.jobs[0].history.tool_traces = [
    { tool: 'recompose_full_cut', summary: 'recompose_full_cut 执行失败：云端连接失败', ms: 1200, ok: false },
  ]
  routeState.query = {}
  await settle()
  await openSessionRoute('s_question')
  assert.equal(splitHandles().length, 0, 'Failed-tool question must stay on the left')
  assert.ok(text(root).includes('本次剪辑未生效'), 'Failed tool trace + question must render as 本次剪辑未生效')
  assert.ok(text(root).includes('recompose_full_cut 执行失败'), 'Failed tool trace summary must be shown')
  assert.equal(buttonsContaining(root, '确认是同款，继续剪辑').length, 0, 'Must not show irrelevant product confirm button on tool failure')
  assert.ok(all(root, el => String(el.props.class || '').includes('fc-ask-card') && String(el.props.class || '').includes('is-error')).length > 0, 'Tool failure card must use fc-ask-card is-error style')

  // Right result panel must remain pure (no error/question/progress cards) even when latest revision job failed
  baseDetail.jobs.unshift({
    id: 'j_rev_fail',
    state: 'failed',
    error: '云端连接失败，请稍后重试',
    has_error_detail: true,
    request: {
      ...baseDetail.jobs[0].request,
      base: 'v3',
      target: 'agent',
      instructions: '把分镜5的画中画换一下',
    },
    history: {
      events: [{ label: 'Agent 决策 · 按需调用工具修改作品', time: 500 }],
      tool_traces: [{ tool: 'edit_scene_visuals', summary: '替换分镜画面失败', ms: 200, ok: false }],
    },
  })
  routeState.query = {}
  await settle()
  await openSessionRoute('s1')
  assert.equal(splitHandles().length, 1, 'Completed work with failed follow-up revision keeps right result panel open')
  const rightResultPanel = all(root, el => el.type === 'section' && el.props['aria-label'] === '剪辑结果')[0]
  assert.ok(rightResultPanel, 'Right result panel must render')
  assert.ok(!text(rightResultPanel).includes('云端连接失败'), 'Right result panel must never show revision error messages')
  assert.ok(!text(rightResultPanel).includes('本次修改未生效'), 'Right result panel must never show revision failure cards')
  assert.ok(!text(rightResultPanel).includes('待确认'), 'Right result panel must never show confirmation notices')
  const leftAssistantPanel = all(root, el => el.type === 'section' && el.props['aria-label'] === '精剪助手')[0]
  assert.ok(text(leftAssistantPanel).includes('本次修改未生效') && text(leftAssistantPanel).includes('云端连接失败'), 'Failed follow-up revision card must render inside left conversation stream')

  // Manual confirmation UI loop: select unapproved v2 with local evidence_gap -> click confirm -> modal shows gap ->
  // submit calls POST /finecut/v2/confirm (never auto-handoff) -> updates state -> enables handoff -> handoff succeeds.
  const v2InBase = baseDetail.versions.find(v => v.id === 'v2')
  v2InBase.evidence_gap = '含未经核实的价格或优惠，请核对原声、标题、字幕、封面与发布文案。'
  v2InBase.evidence_status = 'needs_confirmation'
  baseDetail.versions.find(v => v.id === 'v3').evidence_status = 'approved'
  routeState.query = {}
  await settle()
  await openSessionRoute('s1')
  const v2Btn = all(root, el => el.type === 'button' && String(el.props.class || '').includes('fc-version-link') && text(el).includes('V2'))[0]
  assert.ok(v2Btn, 'V2 version card button must exist')
  await click(v2Btn)
  const leftPanelAfterV2 = all(root, el => el.type === 'section' && el.props['aria-label'] === '精剪助手')[0]
  const rightPanelAfterV2 = all(root, el => el.type === 'section' && el.props['aria-label'] === '剪辑结果')[0]
  assert.ok(text(leftPanelAfterV2).includes('含未经核实的价格或优惠'), 'Left stream must display exact evidence_gap for V2')
  assert.ok(!text(rightPanelAfterV2).includes('待确认'), 'Right result panel must stay pure without confirmation notices')
  const rightConfirmTrigger = buttonsContaining(rightPanelAfterV2, '人工核实后交接')[0]
  assert.ok(rightConfirmTrigger, 'Unconfirmed version must gate handoff button behind manual confirmation')
  const handoffCallsBefore = calls.filter(c => c.url.endsWith('/finecut/v2/handoff')).length
  await click(rightConfirmTrigger)
  const confirmDialog = all(root, el => el.props.role === 'dialog' && el.props['aria-labelledby'] === 'fc-confirm-title')[0]
  assert.ok(confirmDialog, 'Clicking manual confirm entry must open FinecutActionModals confirmation dialog')
  assert.ok(text(confirmDialog).includes('V2') && text(confirmDialog).includes('含未经核实的价格或优惠'), 'Confirmation dialog must bind current version and show exact evidence_gap')
  const confirmSubmitBtn = buttonsContaining(confirmDialog, '确认无误并放行')[0]
  assert.ok(confirmSubmitBtn, 'Confirmation dialog must render explicit submit button')
  await click(confirmSubmitBtn)
  assert.equal(calls.filter(c => c.method === 'POST' && c.url.endsWith('/finecut/v2/confirm')).length, 1, 'Submitting confirmation modal must call POST /finecut/v2/confirm')
  assert.equal(calls.filter(c => c.url.endsWith('/finecut/v2/handoff')).length, handoffCallsBefore, 'Manual confirmation must not automatically trigger handoff')
  assert.equal(all(root, el => el.props.role === 'dialog' && el.props['aria-labelledby'] === 'fc-confirm-title').length, 0, 'Confirmation dialog must close after success')
  assert.ok(text(leftPanelAfterV2).includes('已人工核实'), 'Confirmed version must update state badge to 已人工核实')
  const unlockedHandoffBtn = buttonsContaining(rightPanelAfterV2, '交给发布助手')[0]
  assert.ok(unlockedHandoffBtn, 'Confirmed version must unlock 交给发布助手 button')
  await click(unlockedHandoffBtn)
  const handoffDialog = all(root, el => el.props.role === 'dialog' && el.props['aria-labelledby'] === 'fc-handoff-title')[0]
  assert.ok(handoffDialog, 'Unlocked handoff button must open handoff confirmation dialog')
  await click(buttonsContaining(handoffDialog, '确认交给发布助手')[0])
  assert.equal(calls.filter(c => c.method === 'POST' && c.url.endsWith('/finecut/v2/handoff')).length, handoffCallsBefore + 1, 'Handoff after manual confirmation must call POST /finecut/v2/handoff')

  // Legacy invalid versions (both plain legacy and historical manual_confirmed=true legacy):
  // Must show "需生成新版" hint on left, NEVER show unworkable confirm/handoff/approved badges or buttons,
  // NEVER auto-submit any job, keep right panel pure, and retain preview + revision + intact export.
  const callsBeforeLegacy = calls.length
  routeState.query = {}
  await settle()
  await openSessionRoute('s_legacy')
  const legacyLeft = all(root, el => el.type === 'section' && el.props['aria-label'] === '精剪助手')[0]
  const legacyRight = all(root, el => el.type === 'section' && el.props['aria-label'] === '剪辑结果')[0]
  assert.ok(legacyLeft && legacyRight, 'Legacy session must render both left stream and right preview panel')
  // Default selected is latest (V2: legacy with manual_confirmed=true)
  for (const label of ['V2', 'V1']) {
    const verBtn = all(root, el => el.type === 'button' && String(el.props.class || '').includes('fc-version-link') && text(el).includes(label))[0]
    assert.ok(verBtn, `Legacy ${label} card button must render for preview`)
    await click(verBtn)
    const leftTxt = text(legacyLeft)
    const rightTxt = text(legacyRight)
    assert.ok(leftTxt.includes('需生成新版') && leftTxt.includes('历史核验记录已失效'), `Legacy ${label} must display new-version hint on left`)
    assert.ok(!leftTxt.includes('已人工核实'), `Legacy ${label} must NEVER show 已人工核实 badge`)
    assert.ok(!leftTxt.includes('待人工核实'), `Legacy ${label} must NEVER show 待人工核实 badge`)
    assert.equal(buttonsContaining(legacyLeft, '人工核实并放行').length, 0, `Legacy ${label} must NEVER show 人工核实并放行 button`)
    assert.equal(buttonsContaining(legacyRight, '人工核实后交接').length, 0, `Legacy ${label} must NEVER show 人工核实后交接 button`)
    assert.equal(buttonsContaining(legacyRight, '交给发布助手').length, 0, `Legacy ${label} must NEVER show 交给发布助手 button`)
    assert.equal(buttonsContaining(legacyRight, '已交给发布助手').length, 0, `Legacy ${label} must NEVER show 已交给发布助手 button`)
    assert.ok(!rightTxt.includes('待确认'), `Legacy ${label} right result panel must stay pure without 待确认 notices`)
    assert.ok(buttonsContaining(legacyRight, '导出成片与封面').length === 1, `Legacy ${label} must keep 导出成片与封面 button`)
  }
  const callsAfterLegacySelect = calls.slice(callsBeforeLegacy)
  assert.equal(callsAfterLegacySelect.filter(c => c.method === 'POST').length, 0, 'Viewing/switching legacy versions must never auto-submit confirm/handoff/finecut jobs')
  // Intact export still works for legacy version
  await click(buttonsContaining(legacyRight, '导出成片与封面')[0])
  const legacyExportDialog = all(root, el => el.props.role === 'dialog' && el.props['aria-labelledby'] === 'fc-export-modal-title')[0]
  assert.ok(legacyExportDialog, 'Legacy version export button must open export modal')
  await click(buttonsContaining(legacyExportDialog, '开始导出')[0])
  assert.equal(calls.filter(c => c.method === 'POST' && c.url.endsWith('/finecut/v_legacy_plain/export')).length, 1, 'Legacy version intact export must call POST /finecut/v_legacy_plain/export')

  assert.equal(vueErrors.length, 0, 'Expected zero Vue runtime errors')
  console.log('verify-finecut.cjs passed (composer, progress, revision, recovery and handoff)!')
}

run().catch(err => {
  console.error(err)
  process.exit(1)
})
