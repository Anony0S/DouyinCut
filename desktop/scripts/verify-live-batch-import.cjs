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
  await liveMonitoringApi.batchImportProductClips(['clip-1', 'clip-2'])
  await liveMonitoringApi.batchImportProductClips(['clip-1', 'clip-2'], { autoRoughcut: true })

  assert.deepEqual(apiCalls, [
    { url: '/live/product-clips/clip-a/import', method: 'POST', body: undefined },
    { url: '/live/product-clips/clip-a/import', method: 'POST', body: undefined },
    { url: '/live/product-clips/clip-a/import', method: 'POST', body: { auto_roughcut: true } },
    { url: '/live/product-clips/clip-a/import', method: 'POST', body: { auto_finecut: true } },
    {
      url: '/live/product-clips/batch-import',
      method: 'POST',
      body: { clip_ids: ['clip-1', 'clip-2'], auto_roughcut: false },
    },
    {
      url: '/live/product-clips/batch-import',
      method: 'POST',
      body: { clip_ids: ['clip-1', 'clip-2'], auto_roughcut: true },
    },
  ])
}

async function verifyPanelInteractions() {
  const { default: LiveSessionPanel } = load(path.join(src, 'components/live/LiveSessionPanel.vue'))
  const importEvents = []
  const batchEvents = []
  const openFinecutEvents = []

  const state = vue.reactive({
    monitorId: 'mon-1',
    resetSelectionKey: '2026-01-01:0',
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
        resetSelectionKey: state.resetSelectionKey,
        onDeleteProductClip: async () => {},
        onRetryProductListener: async () => {},
        onImportProductClip: (id, autoRoughcut) => importEvents.push({ id, autoRoughcut }),
        onBatchImportProductClips: (clipIds, autoRoughcut) => batchEvents.push({ clipIds, autoRoughcut }),
        onOpenFinecut: sessionId => openFinecutEvents.push(sessionId),
      })
    },
  })

  const root = makeNode('root')
  const app = renderer.createApp(Host)
  app.mount(root)

  try {
    await settle()

    // 1. Checkboxes: 1 select-all checkbox + 3 completed clip checkboxes (non-completed clips excluded)
    const selectAll = all(root, el => el.type === 'input' && el.props.type === 'checkbox' && el.props['aria-label'] === '全选待导入（3）')[0]
    assert.ok(selectAll, 'select-all checkbox shows exact count of completed clips')
    const rowCheckboxes = all(root, el => el.type === 'input' && el.props.type === 'checkbox' && String(el.props['aria-label'] || '').startsWith('选择商品片段 '))
    assert.equal(rowCheckboxes.length, 3, 'only completed clips render a selection checkbox')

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

    const namedRowAutoBtn = all(clipRows[0], el => el.type === 'button' && el.props['aria-label'] === '导入并粗剪')[0]
    const namedRowCaretBtn = all(clipRows[0], el => el.type === 'button' && el.props['aria-label'] === '更多剪辑方式')[0]
    assert.ok(namedRowAutoBtn && namedRowCaretBtn, 'completed row renders split auto-roughcut button and dropdown caret')
    assert.equal(namedRowAutoBtn.props.disabled, false)
    assert.equal(namedRowAutoBtn.props.title, '导入后按默认剪辑模板自动开始粗剪')

    namedRowCaretBtn.props.onClick({ currentTarget: { closest: () => null, getBoundingClientRect: () => ({ right: 400, bottom: 200, top: 170 }) } })
    await settle()
    const namedRowImportBtn = all(teleportBody, el => el.type === 'button' && el.props['aria-label'] === '导入剪辑')[0]
    assert.ok(namedRowImportBtn, 'split dropdown exposes 仅导入剪辑 action')
    namedRowImportBtn.props.onClick()
    await settle()
    namedRowAutoBtn.props.onClick()
    assert.deepEqual(importEvents, [
      { id: 'clip-named-1', autoRoughcut: undefined },
      { id: 'clip-named-1', autoRoughcut: true },
    ])

    const unnamedRowAutoBtn = all(clipRows[1], el => el.type === 'button' && el.props['aria-label'] === '导入并粗剪')[0]
    assert.equal(unnamedRowAutoBtn.props.disabled, true, 'auto-roughcut button is disabled when product_name is empty')
    assert.equal(unnamedRowAutoBtn.props.title, '暂无商品名称，无法自动粗剪')

    // 3. Batch action buttons are hidden until at least 1 clip is checked
    assert.equal(all(root, el => el.type === 'button' && textOf(el).includes('批量导入')).length, 0)

    // 4. Select only the unnamed clip -> batch import enabled, batch auto-roughcut disabled
    rowCheckboxes[1].props.onChange({ target: { checked: true } })
    await settle()
    const batchImport1 = all(root, el => el.type === 'button' && textOf(el).includes('批量导入 (1)'))[0]
    const batchAuto1 = all(root, el => el.type === 'button' && textOf(el).includes('批量导入并粗剪 (1)'))[0]
    assert.ok(batchImport1 && batchAuto1)
    assert.equal(batchImport1.props.disabled, false)
    assert.equal(batchAuto1.props.disabled, true, 'batch auto-roughcut disabled when all selected clips lack product_name')

    // 5. Select all pending clips -> triggers batch import & batch auto-roughcut with all 3 completed IDs
    selectAll.props.onChange({ target: { checked: true } })
    await settle()
    const batchImport3 = all(root, el => el.type === 'button' && textOf(el).includes('批量导入 (3)'))[0]
    const batchAuto3 = all(root, el => el.type === 'button' && textOf(el).includes('批量导入并粗剪 (3)'))[0]
    assert.ok(batchImport3 && batchAuto3)
    assert.equal(batchAuto3.props.disabled, false)

    batchImport3.props.onClick()
    batchAuto3.props.onClick()
    assert.deepEqual(batchEvents, [
      { clipIds: ['clip-named-1', 'clip-unnamed', 'clip-named-2'], autoRoughcut: false },
      { clipIds: ['clip-named-1', 'clip-unnamed', 'clip-named-2'], autoRoughcut: true },
    ])

    // 6. List refresh prunes clips that are no longer completed
    state.session = makeSession('sess-1', [
      makeClip({ id: 'clip-named-1', product_name: '显瘦连衣裙', status: 'importing', created: 5000 }),
      makeClip({ id: 'clip-unnamed', product_name: '   ', promotion_id: 'promo-2', status: 'completed', created: 4000 }),
      makeClip({ id: 'clip-named-2', product_name: '冰丝开衫', promotion_id: 'promo-3', status: 'completed', created: 3000 }),
    ])
    await settle()
    const batchImport2 = all(root, el => el.type === 'button' && textOf(el).includes('批量导入 (2)'))[0]
    assert.ok(batchImport2, 'refresh automatically prunes non-completed clip IDs from selection')
    batchImport2.props.onClick()
    assert.deepEqual(batchEvents[2], { clipIds: ['clip-unnamed', 'clip-named-2'], autoRoughcut: false })

    // 7. Clear button empties selection
    const clearBtn = all(root, el => el.type === 'button' && textOf(el).trim() === '清空')[0]
    assert.ok(clearBtn)
    clearBtn.props.onClick()
    await settle()
    assert.equal(all(root, el => el.type === 'button' && textOf(el).includes('批量导入')).length, 0)

    // 8. Switching session / monitor / date clears selection
    const selectAll2 = all(root, el => el.type === 'input' && el.props.type === 'checkbox' && el.props['aria-label'] === '全选待导入（2）')[0]
    selectAll2.props.onChange({ target: { checked: true } })
    await settle()
    assert.equal(all(root, el => el.type === 'button' && textOf(el).includes('批量导入 (2)')).length, 1)

    state.resetSelectionKey = '2026-01-02:0'
    await settle()
    assert.equal(all(root, el => el.type === 'button' && textOf(el).includes('批量导入')).length, 0, 'date/reset key change clears selection')

    selectAll2.props.onChange({ target: { checked: true } })
    await settle()
    state.session = makeSession('sess-2', [
      makeClip({ id: 'clip-unnamed', product_name: '   ', promotion_id: 'promo-2', status: 'completed' }),
      makeClip({ id: 'clip-named-2', product_name: '冰丝开衫', promotion_id: 'promo-3', status: 'completed' }),
    ])
    await settle()
    assert.equal(all(root, el => el.type === 'button' && textOf(el).includes('批量导入')).length, 0, 'session switch clears selection')

    // 9. When no completed clips remain, batch bar is hidden & finecut status chip navigates directly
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
    assert.equal(
      all(root, el => el.type === 'input' && el.props.type === 'checkbox' && String(el.props['aria-label'] || '').startsWith('全选待导入')).length,
      0,
      'batch bar is hidden when no completed clips exist',
    )
    const fcChip = all(root, el => el.type === 'button' && String(el.props.class || '').includes('live-clip-finecut-chip'))[0]
    assert.ok(fcChip, 'imported clip with finecut status renders clickable finecut status chip')
    assert.ok(textOf(fcChip).includes('精剪待确认'))
    fcChip.props.onClick()
    assert.deepEqual(openFinecutEvents, ['session-fc-99'])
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
