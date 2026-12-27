const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vue = require('vue')
const ts = require('typescript')
const { parse, compileScript } = require('vue/compiler-sfc')

const src = path.resolve(__dirname, '../src')

const makeNode = (type, text = '') => ({
  type,
  text,
  props: {},
  children: [],
  parent: null,
  focus() {},
})

function removeNode(element) {
  if (element.parent) element.parent.children.splice(element.parent.children.indexOf(element), 1)
  element.parent = null
}

const teleportBody = makeNode('body')
const renderer = vue.createRenderer({
  createElement: type => makeNode(type),
  createComment: () => makeNode('comment'),
  createText: text => makeNode('text', text),
  setText: (element, text) => { element.text = text },
  setElementText: (element, text) => { element.text = text },
  patchProp: (element, key, _previous, value) => { element.props[key] = value },
  insert(element, parent, anchor) {
    if (element.parent) removeNode(element)
    const index = parent.children.indexOf(anchor)
    parent.children.splice(index < 0 ? parent.children.length : index, 0, element)
    element.parent = parent
  },
  remove: removeNode,
  parentNode: element => element.parent,
  nextSibling: element => element.parent?.children[element.parent.children.indexOf(element) + 1],
  querySelector: () => teleportBody,
})

const all = (element, predicate) => [
  ...(predicate(element) ? [element] : []),
  ...element.children.flatMap(child => all(child, predicate)),
]

const textOf = element =>
  (element.text || '') + element.children.map(child => textOf(child)).join('')

const settle = async () => {
  for (let i = 0; i < 6; i++) {
    await new Promise(resolve => setImmediate(resolve))
    await vue.nextTick()
  }
}

const apiCalls = []

const load = file => {
  let source = fs.readFileSync(file, 'utf8')
  if (file.endsWith('.vue')) {
    source = compileScript(parse(source).descriptor, { id: file, inlineTemplate: true }).content
  }
  const module = { exports: {} }
  const code = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  new Function('require', 'module', 'exports', code)((name) => {
    if (name === '../api' || name === '../../api') {
      return {
        api: async (url, method = 'GET', body) => {
          apiCalls.push({ url, method, body })
          return { queued: [], skipped: [], queued_count: 0, skipped_count: 0, auto_roughcut: false }
        },
        duration: us => `${Math.floor(us / 60_000_000)}:${String(Math.floor(us / 1_000_000) % 60).padStart(2, '0')}`,
      }
    }
    if (name === '../ConfirmPopover.vue' || name === '../product/ProductSearchDialog.vue') {
      return { default: vue.defineComponent({ name: 'Stub', setup: () => () => null }) }
    }
    if (name === 'vue') return { ...vue, vModelText: {}, vModelCheckbox: {} }
    if (name.endsWith('.css')) return {}
    if (!name.startsWith('.')) return require(name)
    const dependency = path.resolve(path.dirname(file), name)
    const resolved = path.extname(dependency) ? dependency : `${dependency}.ts`
    return load(resolved)
  }, module, module.exports)
  return module.exports
}

function makeClip(overrides) {
  return {
    id: 'clip-1',
    segment_id: 'seg-1',
    segment_index: 1,
    period_id: 'period-1',
    promotion_id: 'promo-1',
    product_name: '夏季连衣裙',
    start: 1010,
    end: 1060,
    path: 'C:/recordings/clip-1.mp4',
    status: 'completed',
    project_status: null,
    size_bytes: 1024 * 1024,
    duration_us: 50_000_000,
    asset_id: null,
    import_job_id: null,
    error: '',
    clip_kind: 'single',
    source_periods: [],
    ...overrides,
  }
}

function makeSession(id, clips) {
  return {
    id,
    status: 'completed',
    started: 1000,
    ended: 1200,
    end_time_source: 'observed',
    segments: [],
    product_clips: clips,
    product_periods: [
      {
        id: 'period-1',
        session_id: id,
        promotion_id: 'promo-1',
        product_name: '夏季连衣裙',
        started: 1010,
        ended: 1060,
        sources: [],
        mapping_error: '',
        clip_job: null,
      },
    ],
    current_product: null,
    product_events: [],
    product_listener: { status: 'connected', detail: '商品消息连接已建立', updated: 1100 },
    product_catalog_error: null,
  }
}

async function verifyServiceApi() {
  const { liveMonitoringApi } = load(path.join(src, 'services/liveMonitoring.ts'))
  apiCalls.length = 0

  await liveMonitoringApi.importProductClip('clip-a')
  await liveMonitoringApi.importProductClip('clip-a', { autoRoughcut: false })
  await liveMonitoringApi.importProductClip('clip-a', { autoRoughcut: true })
  await liveMonitoringApi.importProductClip('clip-a', { autoFinecut: true })

  assert.deepEqual(apiCalls, [
    { url: '/live/product-clips/clip-a/import', method: 'POST', body: undefined },
    { url: '/live/product-clips/clip-a/import', method: 'POST', body: undefined },
    { url: '/live/product-clips/clip-a/import', method: 'POST', body: { auto_roughcut: true } },
    { url: '/live/product-clips/clip-a/import', method: 'POST', body: { auto_finecut: true } },
  ])
  assert.equal('batchImportProductClips' in liveMonitoringApi, false, 'batchImportProductClips API is removed')
}

async function verifyPanelInteractions() {
  const { default: LiveSessionPanel } = load(path.join(src, 'components/live/LiveSessionPanel.vue'))
  const importEvents = []
  const openFinecutEvents = []

  const state = vue.reactive({
    monitorId: 'mon-1',
    session: makeSession('sess-1', [
      makeClip({ id: 'clip-named-1', product_name: '显瘦连衣裙', status: 'completed', start: 1300, end: 1330, created: 5000 }),
      makeClip({ id: 'clip-unnamed', product_name: '   ', promotion_id: 'promo-2', status: 'completed', start: 1050, end: 1080, created: 4000 }),
      makeClip({ id: 'clip-named-2', product_name: '冰丝开衫', promotion_id: 'promo-3', status: 'completed', start: 1150, end: 1180, created: 3000 }),
      makeClip({ id: 'clip-imported', product_name: '已导入商品', status: 'imported', asset_id: 'asset-1', start: 1400, end: 1430, created: 2000 }),
      makeClip({ id: 'clip-importing', product_name: '导入中商品', status: 'importing', start: 1020, end: 1040, created: 1000 }),
    ]),
  })

  const Host = vue.defineComponent({
    setup() {
      return () => vue.h(LiveSessionPanel, {
        session: state.session,
        monitorId: state.monitorId,
        busy: false,
        selectedPeriodId: '',
        mergePeriodIds: [],
        onDeleteProductClip: async () => {},
        onRetryProductListener: async () => {},
        onImportProductClip: (id, autoRoughcut) => importEvents.push({ id, autoRoughcut }),
        onOpenFinecut: sessionId => openFinecutEvents.push(sessionId),
      })
    },
  })

  const root = makeNode('root')
  const app = renderer.createApp(Host)
  app.mount(root)

  try {
    await settle()

    // 1. Batch import toolbar & selection checkboxes are removed
    assert.equal(
      all(root, el => el.type === 'input' && el.props.type === 'checkbox').length,
      0,
      'product clip list renders no batch selection checkboxes',
    )
    assert.equal(all(root, el => el.type === 'button' && textOf(el).includes('批量导入')).length, 0)

    // 2. Single clip actions & default sort (newest split first = created DESC)
    const clipRows = all(root, el => el.type === 'article' && String(el.props.class || '').includes('live-product-clip-row'))
    assert.equal(clipRows.length, 5)
    const rowTitle = row => textOf(all(row, el => el.type === 'strong')[0])
    assert.deepEqual(
      clipRows.map(rowTitle),
      ['显瘦连衣裙', '   ', '冰丝开衫', '已导入商品', '导入中商品'],
      'defaults to split creation order (newest first)',
    )

    // Toggle to timeline order (start ASC) and back to split creation order
    const sortTimelineBtn = all(root, el => el.type === 'button' && textOf(el).trim() === '时间线')[0]
    const sortCreatedBtn = all(root, el => el.type === 'button' && textOf(el).trim() === '切分先后')[0]
    assert.ok(sortTimelineBtn && sortCreatedBtn, 'sort toggle buttons exist')
    assert.equal(sortCreatedBtn.props['aria-pressed'], true)
    assert.equal(sortTimelineBtn.props['aria-pressed'], false)

    sortTimelineBtn.props.onClick()
    await settle()
    const timelineRows = all(root, el => el.type === 'article' && String(el.props.class || '').includes('live-product-clip-row'))
    assert.deepEqual(
      timelineRows.map(rowTitle),
      ['导入中商品', '   ', '冰丝开衫', '显瘦连衣裙', '已导入商品'],
      'switches cleanly to recording timeline order (start ASC)',
    )

    sortCreatedBtn.props.onClick()
    await settle()

    const namedRowAutoBtn = all(clipRows[0], el => el.type === 'button' && el.props['aria-label'] === '智能粗剪')[0]
    const namedRowFinecutBtn = all(clipRows[0], el => el.type === 'button' && el.props['aria-label'] === '智能精剪')[0]
    const namedRowImportBtn = all(clipRows[0], el => el.type === 'button' && el.props['aria-label'] === '仅导入项目')[0]
    assert.ok(namedRowAutoBtn && namedRowFinecutBtn && namedRowImportBtn, 'completed row renders inline 粗剪/精剪 + icon 仅导入项目 without dropdown')
    assert.equal(textOf(namedRowAutoBtn).trim(), '粗剪')
    assert.equal(textOf(namedRowFinecutBtn).trim(), '精剪')
    assert.equal(all(clipRows[0], el => el.type === 'button' && el.props['aria-label'] === '更多剪辑方式').length, 0)
    assert.equal(namedRowAutoBtn.props.disabled, false)
    assert.equal(namedRowFinecutBtn.props.disabled, false)
    assert.equal(namedRowImportBtn.props.disabled, false)
    assert.ok(textOf(clipRows[0]).includes('播放片段') && textOf(clipRows[0]).includes('定位文件'))
    assert.ok(textOf(clipRows[0]).includes('导入并自动分析'))

    namedRowImportBtn.props.onClick()
    await settle()
    namedRowAutoBtn.props.onClick()
    assert.deepEqual(importEvents, [
      { id: 'clip-named-1', autoRoughcut: undefined },
      { id: 'clip-named-1', autoRoughcut: true },
    ])

    const unnamedRowAutoBtn = all(clipRows[1], el => el.type === 'button' && el.props['aria-label'] === '智能粗剪')[0]
    const unnamedRowFinecutBtn = all(clipRows[1], el => el.type === 'button' && el.props['aria-label'] === '智能精剪')[0]
    const unnamedRowImportBtn = all(clipRows[1], el => el.type === 'button' && el.props['aria-label'] === '仅导入项目')[0]
    assert.equal(unnamedRowAutoBtn.props.disabled, true, 'auto-roughcut button is disabled when product_name is empty')
    assert.equal(unnamedRowFinecutBtn.props.disabled, true, 'finecut button is disabled when product_name is empty')
    assert.equal(unnamedRowImportBtn.props.disabled, false, 'import-only button remains enabled when product_name is empty')
    assert.ok(textOf(clipRows[1]).includes('暂无商品名称，无法自动分析'))

    // 3. Imported clip with finecut status renders clickable finecut status chip
    state.session = makeSession('sess-2', [
      makeClip({
        id: 'clip-imported',
        product_name: '已导入商品',
        status: 'imported',
        asset_id: 'asset-1',
        finecut_status: {
          session_id: 'session-fc-99',
          job_id: 'job-fc-99',
          state: 'succeeded',
          has_question: true,
          approved_count: 0,
          version_count: 1,
          error: '',
        },
      }),
    ])
    await settle()
    const fcChip = all(root, el => el.type === 'button' && String(el.props.class || '').includes('live-clip-finecut-chip'))[0]
    assert.ok(fcChip, 'imported clip with finecut status renders clickable finecut status chip')
    assert.ok(textOf(fcChip).includes('精剪待确认'))
    fcChip.props.onClick()
    assert.deepEqual(openFinecutEvents, ['session-fc-99'])

    // 10. Lecture list shows compact "已切分" badge (single / merged / clip_used), excludes failed/processing, and omits "已生成 N 个片段 · M 个可切分"
    state.session = {
      id: 'sess-used',
      status: 'recording',
      started: 1000,
      ended: null,
      end_time_source: null,
      segments: [],
      product_events: [],
      product_listener: null,
      product_catalog_error: null,
      product_clips: [
        makeClip({ id: 'clip-single', period_id: 'p-single', status: 'completed', clip_kind: 'single' }),
        makeClip({ id: 'clip-merged', period_id: 'p-merged-a', status: 'imported', clip_kind: 'merged', source_periods: [{ id: 'p-merged-a', started: 1060, ended: 1120 }, { id: 'p-merged-b', started: 1120, ended: 1180 }] }),
        makeClip({ id: 'clip-failed', period_id: 'p-failed', status: 'failed', clip_kind: 'single' }),
        makeClip({ id: 'clip-proc', period_id: 'p-proc', status: 'processing', clip_kind: 'single' }),
      ],
      product_periods: [
        {
          id: 'p-single', session_id: 'sess-used', promotion_id: 'promo-1', product_name: '单切商品',
          started: 1000, ended: 1060, mapping_error: '', clip_job: null,
          sources: [{ segment_id: 's1', segment_index: 1, state: 'ready', start: 1000, end: 1060, clip_start: 0, clip_end: 60, clip_status: 'completed', clip_id: 'clip-single' }],
        },
        {
          id: 'p-merged-a', session_id: 'sess-used', promotion_id: 'promo-2', product_name: '合切商品',
          started: 1060, ended: 1120, mapping_error: '', clip_job: null,
          sources: [{ segment_id: 's1', segment_index: 1, state: 'ready', start: 1060, end: 1120, clip_start: 60, clip_end: 120, clip_status: null, clip_id: null }],
        },
        {
          id: 'p-cross', session_id: 'sess-used', promotion_id: 'promo-3', product_name: '跨场合切商品',
          started: 1180, ended: 1240, mapping_error: '', clip_job: null, clip_used: true,
          sources: [{ segment_id: 's1', segment_index: 1, state: 'ready', start: 1180, end: 1240, clip_start: 180, clip_end: 240, clip_status: null, clip_id: null }],
        },
        {
          id: 'p-failed', session_id: 'sess-used', promotion_id: 'promo-4', product_name: '失败商品',
          started: 1240, ended: 1300, mapping_error: '', clip_job: null,
          sources: [{ segment_id: 's1', segment_index: 1, state: 'ready', start: 1240, end: 1300, clip_start: 240, clip_end: 300, clip_status: 'failed', clip_id: 'clip-failed' }],
        },
        {
          id: 'p-proc', session_id: 'sess-used', promotion_id: 'promo-5', product_name: '生成中商品',
          started: 1300, ended: null, mapping_error: '', clip_job: null,
          sources: [{ segment_id: 's2', segment_index: 2, state: 'recording', start: 1300, end: 1360, clip_start: 0, clip_end: 60, clip_status: 'processing', clip_id: 'clip-proc' }],
        },
      ],
    }
    await settle()
    const eventArticles = all(root, el => el.type === 'article' && String(el.props.id || '').startsWith('live-period-'))
    const byArticleId = new Map(eventArticles.map(el => [el.props.id, el]))
    for (const usedId of ['live-period-p-single', 'live-period-p-merged-a', 'live-period-p-cross']) {
      const card = byArticleId.get(usedId)
      assert.ok(card, `missing card ${usedId}`)
      assert.ok(String(card.props.class || '').includes('is-used'), `${usedId} should have is-used class`)
      assert.equal(all(card, el => String(el.props.class || '').includes('live-event-used-badge')).length, 1, `${usedId} should render 已切分 badge`)
    }
    for (const unusedId of ['live-period-p-failed', 'live-period-p-proc']) {
      const card = byArticleId.get(unusedId)
      assert.ok(card, `missing card ${unusedId}`)
      assert.ok(!String(card.props.class || '').includes('is-used'), `${unusedId} should not have is-used class`)
      assert.equal(all(card, el => String(el.props.class || '').includes('live-event-used-badge')).length, 0, `${unusedId} should not render 已切分 badge`)
    }
    const allPeriodText = eventArticles.map(textOf).join('\n')
    assert.ok(!allPeriodText.includes('已生成'), 'lecture list must no longer display 已生成 N 个片段')
    assert.ok(!allPeriodText.includes('可切分'), 'lecture list must no longer display M 个可切分')
    assert.ok(textOf(byArticleId.get('live-period-p-proc')).includes('待封存'), 'pending recording note is preserved')

    // 11. Finecut-only vs roughcut vs dual-track clip badges and inline icon action bars (no split dropdown)
    const sendFinecutEvents = []
    const openProjectEvents = []
    const finecutState = vue.reactive({
      session: makeSession('sess-fc-states', [
        makeClip({
          id: 'fc-done',
          product_name: '云朵裤精剪完成',
          status: 'imported',
          asset_id: 'asset-fc-done',
          project_status: 'finecut_only',
          created: 6000,
          finecut_status: {
            session_id: 'sess-fc-done',
            job_id: 'job-fc-done',
            state: 'succeeded',
            has_question: false,
            approved_count: 1,
            version_count: 1,
            error: '',
          },
        }),
        makeClip({
          id: 'fc-failed',
          product_name: '云朵裤精剪失败',
          status: 'imported',
          asset_id: 'asset-fc-failed',
          project_status: 'finecut_only',
          created: 5000,
          finecut_status: {
            session_id: 'sess-fc-failed',
            job_id: 'job-fc-failed',
            state: 'failed',
            has_question: false,
            approved_count: 0,
            version_count: 0,
            error: '超时',
          },
        }),
        makeClip({
          id: 'fc-no-job',
          product_name: '云朵裤待精剪',
          status: 'imported',
          asset_id: 'asset-fc-nojob',
          project_status: 'finecut_only',
          created: 4000,
          finecut_status: null,
        }),
        makeClip({
          id: 'dual-done',
          product_name: '双轨已完成',
          status: 'imported',
          asset_id: 'asset-dual-done',
          project_status: 'roughcut_completed',
          created: 3000,
          finecut_status: {
            session_id: 'sess-dual-done',
            job_id: 'job-dual-done',
            state: 'succeeded',
            has_question: false,
            approved_count: 1,
            version_count: 1,
            error: '',
          },
        }),
        makeClip({
          id: 'rc-only',
          product_name: '纯粗剪待剪',
          status: 'imported',
          asset_id: 'asset-rc-only',
          project_status: 'roughcut_pending',
          created: 2000,
          finecut_status: null,
        }),
      ]),
    })
    const fcImportEvents = []
    const fcOpenEvents = []
    const FcHost = vue.defineComponent({
      setup() {
        return () => vue.h(LiveSessionPanel, {
          session: finecutState.session,
          monitorId: 'mon-1',
          busy: false,
          selectedPeriodId: '',
          mergePeriodIds: [],
          onDeleteProductClip: async () => {},
          onRetryProductListener: async () => {},
          onImportProductClip: (id, autoRoughcut) => fcImportEvents.push({ id, autoRoughcut }),
          onSendToFinecut: clip => sendFinecutEvents.push(clip.id),
          onOpenFinecut: sessionId => fcOpenEvents.push(sessionId),
          onOpen: assetId => openProjectEvents.push(assetId),
        })
      },
    })
    const fcRoot = makeNode('root')
    const fcApp = renderer.createApp(FcHost)
    fcApp.mount(fcRoot)
    try {
      await settle()
      const rows = all(fcRoot, el => el.type === 'article' && String(el.props.class || '').includes('live-product-clip-row'))
      assert.equal(rows.length, 5)
      const [rowFcDone, rowFcFailed, rowFcNoJob, rowDualDone, rowRcOnly] = rows

      // a) finecut_only + succeeded: NO "已导入 · 待粗剪", ONLY "精剪已完成", icon actions=["新建粗剪", "查看精剪成片"]
      const rowFcDoneText = textOf(rowFcDone)
      assert.ok(!rowFcDoneText.includes('已导入 · 待粗剪'), 'finecut_only completed clip must not show 已导入 · 待粗剪')
      assert.ok(!rowFcDoneText.includes('待精剪'), 'finecut_only clip with finecut_status must not show fallback badge')
      assert.ok(rowFcDoneText.includes('精剪已完成'))
      const fcDoneOpenBtn = all(rowFcDone, el => el.type === 'button' && el.props['aria-label'] === '查看精剪成片')[0]
      const fcDoneNewRoughcutBtn = all(rowFcDone, el => el.type === 'button' && el.props['aria-label'] === '新建粗剪')[0]
      assert.ok(fcDoneOpenBtn && fcDoneNewRoughcutBtn, 'finecut_only completed clip exposes 新建粗剪 and 查看精剪成片 side-by-side')
      assert.ok(String(fcDoneOpenBtn.props.class || '').includes('is-success'))
      assert.equal(all(rowFcDone, el => el.type === 'button' && el.props['aria-label'] === '重新精剪').length, 0)
      fcDoneOpenBtn.props.onClick()
      assert.deepEqual(fcOpenEvents, ['sess-fc-done'])
      fcDoneNewRoughcutBtn.props.onClick()
      await settle()
      assert.deepEqual(fcImportEvents, [{ id: 'fc-done', autoRoughcut: undefined }])

      // b) finecut_only + failed: icon actions=["新建粗剪", "查看失败原因", "重新精剪"]
      assert.ok(!textOf(rowFcFailed).includes('已导入 · 待粗剪'))
      assert.ok(textOf(rowFcFailed).includes('精剪失败'))
      const fcFailedOpenBtn = all(rowFcFailed, el => el.type === 'button' && el.props['aria-label'] === '查看失败原因')[0]
      const fcFailedRetryBtn = all(rowFcFailed, el => el.type === 'button' && el.props['aria-label'] === '重新精剪')[0]
      const fcFailedNewRoughcutBtn = all(rowFcFailed, el => el.type === 'button' && el.props['aria-label'] === '新建粗剪')[0]
      assert.ok(fcFailedOpenBtn && fcFailedRetryBtn && fcFailedNewRoughcutBtn)
      assert.ok(String(fcFailedOpenBtn.props.class || '').includes('is-error'))
      fcFailedRetryBtn.props.onClick()
      await settle()
      assert.deepEqual(sendFinecutEvents, ['fc-failed'])

      // c) finecut_only fallback (no finecut_status): shows "已导入 · 待精剪", icon actions=["新建粗剪", "智能精剪"]
      assert.ok(textOf(rowFcNoJob).includes('已导入 · 待精剪'))
      assert.ok(all(rowFcNoJob, el => el.type === 'button' && el.props['aria-label'] === '新建粗剪')[0])
      assert.ok(all(rowFcNoJob, el => el.type === 'button' && el.props['aria-label'] === '智能精剪')[0])

      // d) dual-track (roughcut_completed + finecut succeeded): shows both badges, icon actions=["打开粗剪", "查看精剪成片"]
      const rowDualText = textOf(rowDualDone)
      assert.ok(rowDualText.includes('粗剪已完成') && rowDualText.includes('精剪已完成'))
      const dualOpenRoughcut = all(rowDualDone, el => el.type === 'button' && el.props['aria-label'] === '打开粗剪')[0]
      const dualOpenFinecut = all(rowDualDone, el => el.type === 'button' && el.props['aria-label'] === '查看精剪成片')[0]
      assert.ok(dualOpenRoughcut && dualOpenFinecut)
      assert.equal(all(rowDualDone, el => el.type === 'button' && el.props['aria-label'] === '智能精剪').length, 0)
      dualOpenRoughcut.props.onClick()
      assert.deepEqual(openProjectEvents, ['asset-dual-done'])
      dualOpenFinecut.props.onClick()
      await settle()
      assert.deepEqual(fcOpenEvents, ['sess-fc-done', 'sess-dual-done'])

      // e) roughcut-only (roughcut_pending + no finecut): shows "已导入 · 待粗剪", icon actions=["打开粗剪", "智能精剪"]
      assert.ok(textOf(rowRcOnly).includes('已导入 · 待粗剪'))
      assert.ok(all(rowRcOnly, el => el.type === 'button' && el.props['aria-label'] === '打开粗剪')[0])
      assert.ok(all(rowRcOnly, el => el.type === 'button' && el.props['aria-label'] === '智能精剪')[0])

      // f) finecut_only states: running / confirm / cancelled / unknown state (unknown must NOT expose 重新精剪)
      finecutState.session = makeSession('sess-fc-extra', [
        makeClip({
          id: 'fc-running',
          product_name: '运行中商品',
          status: 'imported',
          asset_id: 'asset-fc-run',
          project_status: 'finecut_only',
          created: 4000,
          finecut_status: { session_id: 's-run', job_id: 'j-run', state: 'running', has_question: false, approved_count: 0, version_count: 0, error: '' },
        }),
        makeClip({
          id: 'fc-confirm',
          product_name: '待确认商品',
          status: 'imported',
          asset_id: 'asset-fc-conf',
          project_status: 'finecut_only',
          created: 3000,
          finecut_status: { session_id: 's-conf', job_id: 'j-conf', state: 'succeeded', has_question: true, approved_count: 0, version_count: 1, error: '' },
        }),
        makeClip({
          id: 'fc-cancelled',
          product_name: '已取消商品',
          status: 'imported',
          asset_id: 'asset-fc-can',
          project_status: 'finecut_only',
          created: 2000,
          finecut_status: { session_id: 's-can', job_id: 'j-can', state: 'cancelled', has_question: false, approved_count: 0, version_count: 0, error: '' },
        }),
        makeClip({
          id: 'fc-unknown',
          product_name: '未知状态商品',
          status: 'imported',
          asset_id: 'asset-fc-unk',
          project_status: 'finecut_only',
          created: 1000,
          finecut_status: { session_id: 's-unk', job_id: 'j-unk', state: 'future_state', has_question: false, approved_count: 0, version_count: 0, error: '' },
        }),
      ])
      await settle()
      const extraRows = all(fcRoot, el => el.type === 'article' && String(el.props.class || '').includes('live-product-clip-row'))
      const [rowRun, rowConf, rowCan, rowUnk] = extraRows
      const runBtn = all(rowRun, el => el.type === 'button' && el.props['aria-label'] === '查看精剪进度')[0]
      const confBtn = all(rowConf, el => el.type === 'button' && el.props['aria-label'] === '去确认精剪')[0]
      const canBtn = all(rowCan, el => el.type === 'button' && el.props['aria-label'] === '查看精剪详情')[0]
      assert.ok(runBtn && String(runBtn.props.class || '').includes('is-primary'))
      assert.ok(confBtn && String(confBtn.props.class || '').includes('is-warning'))
      assert.ok(canBtn)
      assert.equal(all(rowConf, el => el.type === 'button' && el.props['aria-label'] === '重新精剪').length, 0)
      assert.equal(all(rowCan, el => el.type === 'button' && el.props['aria-label'] === '重新精剪').length, 1)
      assert.ok(textOf(rowUnk).includes('精剪状态未知'), 'unknown future finecut state must display 精剪状态未知 instead of 精剪已取消')
      assert.ok(!textOf(rowUnk).includes('精剪已取消'))
      assert.equal(
        all(rowUnk, el => el.type === 'button' && el.props['aria-label'] === '重新精剪').length,
        0,
        'unknown future finecut state must not expose 重新精剪',
      )

      // g) non-interactive finecutClipBadge omits clickable hints for cross-session static badge
      const { finecutClipBadge } = load(path.join(src, 'components/live/presentation.ts'))
      const staticDoneBadge = finecutClipBadge({ session_id: 's1', job_id: 'j1', state: 'succeeded', has_question: false, approved_count: 1, version_count: 1, error: '' }, false)
      assert.ok(staticDoneBadge && !staticDoneBadge.title.includes('点击'))
      const staticUnknownBadge = finecutClipBadge({ session_id: 's2', job_id: 'j2', state: 'future_state', has_question: false, approved_count: 0, version_count: 0, error: '' }, false)
      assert.equal(staticUnknownBadge?.label, '精剪状态未知')
      assert.ok(!staticUnknownBadge?.title.includes('点击'))
    } finally {
      fcApp.unmount()
    }
  } finally {
    app.unmount()
  }
}

async function main() {
  await verifyServiceApi()
  await verifyPanelInteractions()
  console.log('verify-live-batch-import: OK')
}

main().catch(err => {
  console.error(err)
  process.exit(1)
})
