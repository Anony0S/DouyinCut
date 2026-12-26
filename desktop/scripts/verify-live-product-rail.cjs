const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vue = require('vue')
const ts = require('typescript')
const { parse, compileScript, compileStyle } = require('vue/compiler-sfc')

const src = path.resolve(__dirname, '../src')
let previewRequests = 0
const originalSetInterval = global.setInterval
const originalClearInterval = global.clearInterval
global.setInterval = () => 1
global.clearInterval = () => {}
const listeners = new Map()
global.window = { innerWidth: 1200, innerHeight: 800,
  addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type).add(fn) },
  removeEventListener(type, fn) { listeners.get(type)?.delete(fn) },
}
const viewedSources = []

const session = {
  id: 'session', started: 1000, ended: 1100, status: 'recording',
  product_periods: [{
    id: 'period', session_id: 'session', promotion_id: 'product', product_name: '商品',
    started: 1000, ended: 1100, mapping_error: '', clip_job: null,
    sources: [
      { segment_id: 'sealed', segment_index: 1, state: 'ready', start: 1000, end: 1080, clip_start: 12 },
      { segment_id: 'recording', segment_index: 2, state: 'recording', start: 1080, end: 1100 },
    ],
  }],
}

const makeNode = (type, text = '') => ({
  type, text, props: {}, children: [], parent: null,
  focus() {}, setPointerCapture() {},
  contains(node) { return node === this || this.children.some(child => child.contains(node)) },
  getBoundingClientRect() { return { left: 200, width: 800, right: 1000, top: 0, height: 34, bottom: 34 } },
})
const renderer = vue.createRenderer({
  createElement: type => makeNode(type),
  createComment: () => makeNode('comment'),
  createText: text => makeNode('text', text),
  setText: (element, text) => { element.text = text },
  setElementText: (element, text) => { element.text = text },
  patchProp: (element, key, _previous, value) => { element.props[key] = value },
  insert(element, parent, anchor) {
    if (element.parent) this.remove(element)
    const index = parent.children.indexOf(anchor)
    parent.children.splice(index < 0 ? parent.children.length : index, 0, element)
    element.parent = parent
  },
  remove(element) {
    if (element.parent) element.parent.children.splice(element.parent.children.indexOf(element), 1)
    element.parent = null
  },
  parentNode: element => element.parent,
  nextSibling: element => element.parent?.children[element.parent.children.indexOf(element) + 1],
  querySelector: () => teleportBody,
})
const all = (element, predicate) => [
  ...(predicate(element) ? [element] : []),
  ...element.children.flatMap(child => all(child, predicate)),
]
function actionButton(root, label) {
  const text = el => el.props['aria-hidden'] === 'true' ? '' : el.text + el.children.map(text).join('')
  const matches = all(root, el => el.type === 'button' && (el.props['aria-label'] || text(el)).trim() === label)
  assert.equal(matches.length, 1, 'expected one action: ' + label)
  return matches[0]
}

// Keep this unit test independent of dist. The browser contrast test also checks the final cascade.
function periodColorSelectors() {
  const selectors = new Set()
  for (const file of fs.readdirSync(src, { recursive: true })) {
    if (!/\.(?:vue|css)$/.test(file)) continue
    const source = fs.readFileSync(path.join(src, file), 'utf8')
    if (!source.includes('--period-color')) continue
    const styles = file.endsWith('.vue') ? parse(source).descriptor.styles : [{ content: source }]
    for (const { content } of styles) {
      const result = compileStyle({ source: content, filename: file, id: 'rail' })
      assert.deepEqual(result.errors, [], file)
      result.rawResult.root.walkDecls('color', decl => {
        if (decl.value.replace(/\s+/g, '') === 'var(--period-color)') {
          for (const selector of decl.parent.selectors) selectors.add(selector.replace(/\s+/g, ' '))
        }
      })
    }
  }
  return selectors
}
const teleportBody = makeNode('body')
// The thumbnail mock returns a real Response; reading its Blob needs event-loop turns, not only microtasks.
const settle = async () => { for (let i = 0; i < 12; i++) { await new Promise(resolve => setImmediate(resolve)); await vue.nextTick() } }
const load = file => {
  let source = fs.readFileSync(file, 'utf8')
  if (file.endsWith('.vue')) {
    source = compileScript(parse(source).descriptor, { id: file, inlineTemplate: true }).content
  }
  const module = { exports: {} }
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
  new Function('require', 'module', 'exports', code)((name) => {
    if (name === '../../api') return {
      apiRequest: async () => { previewRequests++; return new Response(new Blob(['frame'], { type: 'image/jpeg' })) },
      duration: us => `${Math.floor(us / 60_000_000)}:${String(Math.floor((us / 1_000_000) % 60)).padStart(2, '0')}`,
    }
    if (name === 'vue') return { ...vue, Transition: vue.BaseTransition, vModelText: {}, vModelCheckbox: {} }
    if (name.endsWith('.css')) return {}
    if (!name.startsWith('.')) return require(name)
    const dependency = path.resolve(path.dirname(file), name)
    const resolved = path.extname(dependency) ? dependency : `${dependency}.ts`
    return load(resolved)
  }, module, module.exports)
  return module.exports
}

async function verify() {
  const { buildSessionProductColors, productPeriodColor } = load(path.join(src, 'components/live/presentation.ts'))
  const expectedColor = productPeriodColor(session.product_periods[0].promotion_id)
  assert.equal(productPeriodColor('product'), expectedColor, 'a product keeps the same color across views and renders')
  const distinctColors = new Set(Array.from({ length: 30 }, (_, index) => productPeriodColor(`3742819042158239${String(index).padStart(3, '0')}`)))
  assert.ok(distinctColors.size >= 29, 'many sequential numeric product IDs receive distinct colors without a small repeating palette')

  const parseHue = color => {
    const match = /oklch\([\d.]+\s+[\d.]+\s+([\d.]+)\)/.exec(color)
    assert.ok(match, `expected oklch color, got: ${color}`)
    return Number(match[1])
  }
  const hueGap = (a, b) => {
    const diff = Math.abs((((a - b) % 360) + 360) % 360)
    return Math.min(diff, 360 - diff)
  }
  const manyPeriods = Array.from({ length: 24 }, (_, index) => ({
    id: `p-${index}`,
    promotion_id: `3742819042158239${String(index < 20 ? index : index % 5).padStart(3, '0')}`,
    started: 1000 + index * 120,
  }))
  const sessionColors = buildSessionProductColors(manyPeriods)
  assert.equal(sessionColors.size, 20, 'each distinct product in a session gets its own entry')
  assert.equal(new Set(sessionColors.values()).size, 20, 'all 20 distinct products in a session receive unique colors')
  for (let i = 1; i < manyPeriods.length; i++) {
    const prevId = manyPeriods[i - 1].promotion_id
    const curId = manyPeriods[i].promotion_id
    if (prevId !== curId) {
      const gap = hueGap(parseHue(sessionColors.get(prevId)), parseHue(sessionColors.get(curId)))
      assert.ok(gap >= 40, `adjacent different products should keep distinct hues, got ${gap.toFixed(1)}° between ${prevId} and ${curId}`)
    }
  }
  const { default: Component } = load(path.join(src, 'components/live/LiveProductTimeline.vue'))
  const mergeProps = { mergePeriodIds: [], onMerge: async () => ({ state: 'noop', message: 'done' }) }
  const root = makeNode('root')
  const app = renderer.createApp(Component, {
    ...mergeProps,
    session, selectedPeriodId: 'period', busy: false,
    onSplit: async () => ({ state: 'noop', message: 'done' }),
    onViewSource: (id, offset) => viewedSources.push({ id, offset }),
  })
  app.mount(root)
  try {
    await settle()
    const periodButton = all(root, element => element.props.class?.includes('live-product-rail-period'))[0]
    assert.equal(periodButton.props.style['--period-color'], expectedColor, 'the rail uses the shared product color mapping')
    const track = all(root, element => element.props.class?.includes('live-product-rail-track'))[0]
    await track.props.onContextmenu({ currentTarget: track, clientX: 600, clientY: 795, preventDefault() {} })
    await settle()
    let menu = all(teleportBody, element => element.props['aria-label'] === '片段操作')[0]
    assert.ok(menu, 'right click opens a source menu without requiring a prior hover')
    assert.ok(parseFloat(menu.props.style.top) <= 758, 'context menu stays inside the viewport')
    track.props.onPointermove({ currentTarget: track, clientX: 700, pointerType: 'mouse' })
    await settle()
    all(menu, element => element.type === 'button')[0].props.onClick()
    await settle()
    assert.deepEqual(viewedSources, [{ id: 'sealed', offset: 62 }], 'action maps the original right-click time into the source file')
    assert.equal(all(teleportBody, element => element.props['aria-label'] === '片段操作').length, 0)
    await track.props.onContextmenu({ currentTarget: track, clientX: 920, clientY: 20, preventDefault() {} })
    await settle()
    menu = all(teleportBody, element => element.props['aria-label'] === '片段操作')[0]
    assert.equal(all(menu, element => element.type === 'button')[0].props.disabled, true, 'unsealed source cannot be opened')
    assert.ok(all(menu, element => element.text.includes('等待录制封存后查看')).length)
    await track.props.onContextmenu({ currentTarget: track, clientX: 1000, clientY: 20, preventDefault() {} })
    await settle()
    assert.equal(all(teleportBody, element => element.props['aria-label'] === '片段操作').length, 0, 'gaps do not open a source menu')
    for (const type of ['keydown', 'pointerdown', 'resize', 'scroll']) {
      await track.props.onContextmenu({ currentTarget: track, clientX: 600, clientY: 20, preventDefault() {} })
      await settle()
      for (const listener of listeners.get(type) || []) listener({ key: 'Escape', target: root, preventDefault() {} })
      await settle()
      assert.equal(all(teleportBody, element => element.props['aria-label'] === '片段操作').length, 0, `${type} dismisses the context menu`)
    }
    track.props.onPointermove({ currentTarget: track, clientX: 600, pointerType: 'mouse' })
    await settle()
    assert.equal(previewRequests, 1, 'first hover starts decoding immediately')
    assert.equal(all(teleportBody, element => element.type === 'img').length, 1, 'hover renders a thumbnail')
    const frame = all(teleportBody, element => element.type === 'img')[0]
    frame.props.onLoad({ currentTarget: { src: frame.props.src, naturalWidth: 180, naturalHeight: 320 } })
    await settle()
    const preview = all(teleportBody, element => element.props.role === 'tooltip')[0]
    assert.equal(preview.props.style['--preview-image-height'], '270px', 'portrait preview uses the available vertical space')
    assert.ok(parseFloat(preview.props.style.width) < 160, 'portrait preview has a portrait width')
    assert.equal(all(teleportBody, element => element.type === 'time')[0].text, '00:50', 'pointer maps to the session-relative time')
    assert.ok(all(teleportBody, element => element.props.class === 'live-product-hover-name' && element.text === '商品').length, 'hover preview footer displays the hovered product name')
    assert.ok(all(teleportBody, element => element.props.class === 'live-product-hover-dot' && element.props.style?.backgroundColor === expectedColor).length, 'hover preview footer displays the product color dot')
    track.props.onPointerleave()
    await settle()
    assert.equal(all(teleportBody, element => element.props.role === 'tooltip').length, 0)
    track.props.onPointermove({ currentTarget: track, clientX: 600, pointerType: 'mouse' })
    await settle()
    assert.equal(previewRequests, 1, 'returning to a cached second does not decode again')
    track.props.onPointermove({ currentTarget: track, clientX: 920, pointerType: 'mouse' })
    await settle()
    assert.equal(all(teleportBody, element => element.type === 'img').length, 0, 'unsealed media never shows a stale frame')
    assert.ok(all(teleportBody, element => element.text.includes('等待录制封存')).length)
    track.props.onPointerleave()
    await settle()
    const splitButton = actionButton(root, '切分商品')
    await splitButton.props.onClick()
    await settle()
    const overlay = all(root, element => element.props.class === 'live-product-range-overlay')[0]
    const handles = all(overlay, element => element.props.role === 'slider')
    assert.equal(overlay.props.style.width, '80%', 'selectable overlay ends at the sealed-media boundary')
    assert.equal(handles[0].props.style.left, '0%', 'start thumb center aligns with the selectable interval start')
    assert.equal(handles[1].props.style.left, '100%', 'end thumb center aligns with the selectable interval end')
    assert.equal(handles[1].props['aria-valuemax'], 80)
    handles[0].props.onPointerdown({ currentTarget: handles[0], button: 2, pointerId: 9, clientX: 700, preventDefault() {} })
    handles[0].props.onPointermove({ pointerId: 9, clientX: 700 })
    await settle()
    assert.equal(handles[0].props['aria-valuenow'], 0, 'right click does not start a selection drag')

    handles[1].props.onPointermove({ clientX: 600 })
    await settle()
    assert.equal(handles[1].props['aria-valuenow'], 80, 'hover pointer movement does not move an idle handle')

    handles[1].props.onPointerdown({ currentTarget: handles[1], button: 0, pointerId: 1, clientX: 1000, preventDefault() {} })
    handles[1].props.onPointermove({ clientX: 1800, button: 0, pointerId: 1 })
    await settle()
    assert.equal(handles[1].props['aria-valuenow'], 80, 'dragging beyond the track clamps to the sealed boundary')
    assert.equal(handles[1].props.style.left, '100%', 'right thumb stays aligned at the boundary after dragging')
    assert.equal(overlay.props.style.width, '80%', 'dragging does not resize or shift the selectable interval')

    session.product_periods[0].sources.push({ segment_id: 'new-sealed', segment_index: 3, state: 'ready', start: 1080, end: 1090 })
    await settle()
    assert.equal(handles[1].props['aria-valuemax'], 80, 'newly sealed media does not shift handles during the active selection')
    assert.equal(handles[1].props.style.left, '100%')
    handles[1].props.onPointerup({ button: 0, pointerId: 1 })

    handles[0].props.onPointerdown({ currentTarget: handles[0], button: 0, pointerId: 2, clientX: 200, preventDefault() {} })
    handles[0].props.onPointermove({ clientX: 300, button: 0, pointerId: 2 })
    await settle()
    assert.equal(handles[0].props['aria-valuenow'], 10, 'pointer coordinates map to the overlay track without native range insets')
    assert.equal(handles[0].props.style.left, '12.5%')
    assert.ok(Number(handles[1].props['aria-valuenow']) - Number(handles[0].props['aria-valuenow']) >= 1, 'the handles preserve a one-second minimum interval')
    handles[0].props.onPointerup({ button: 0, pointerId: 2 })
    handles[0].props.onPointermove({ clientX: 700, button: 0, pointerId: 2 })
    await settle()
    assert.equal(handles[0].props['aria-valuenow'], 10, 'pointer movement after release does not move the handle')
  } finally {
    app.unmount()
  }

  const waitingSession = vue.reactive({
    ...session,
    product_periods: [{ ...session.product_periods[0], sources: [
      { segment_id: 'tail', segment_index: 1, state: 'recording', start: 1000, end: 1100 },
    ] }],
  })
  const waitingRoot = makeNode('root')
  const waitingApp = renderer.createApp(Component, {
    ...mergeProps,
    session: waitingSession, selectedPeriodId: 'period', busy: false,
    onSplit: async () => ({ state: 'noop', message: 'done' }),
  })
  waitingApp.mount(waitingRoot)
  try {
    const button = actionButton(waitingRoot, '切分商品')
    assert.equal(button.props.disabled, true)
    assert.ok(all(waitingRoot, node => node.props.role === 'status' && node.text.includes('等待录制分块封存')).length)
    waitingSession.product_periods[0].sources[0].state = 'ready'
    await settle()
    assert.equal(button.props.disabled, false, 'a newly sealed source enables cutting without reselecting')
    assert.equal(all(waitingRoot, node => node.props.role === 'status').length, 0)
  } finally {
    waitingApp.unmount()
  }

  const longSession = {
    id: 'long-session', started: 1000, ended: 5000, status: 'stopped',
    product_periods: [{
      id: 'long-period', session_id: 'long-session', promotion_id: 'long-product', product_name: '长视频商品',
      started: 1000, ended: 4000, mapping_error: '', clip_job: null,
      sources: [{ segment_id: 'long-segment', segment_index: 1, state: 'ready', start: 1000, end: 4000 }],
    }],
  }
  let submittedRange = null
  const longRoot = makeNode('root')
  const longApp = renderer.createApp(Component, {
    ...mergeProps,
    session: longSession, selectedPeriodId: 'long-period', busy: false,
    onSplit: async (_id, _confirmed, range) => { submittedRange = range; return { state: 'noop', message: 'done' } },
  })
  longApp.mount(longRoot)
  try {
    await settle()
    const splitButton = actionButton(longRoot, '切分商品')
    await splitButton.props.onClick()
    await settle()
    const overlay = all(longRoot, element => element.props.class === 'live-product-range-overlay')[0]
    assert.equal(overlay.props.style.left, '0%', 'zoomed split mode anchors the selected period at track start')
    assert.equal(overlay.props.style.width, '100%', 'zoomed split mode expands a fully sealed period to full track width')
    assert.ok(all(longRoot, element => element.text.includes('已放大当前讲解')).length, 'zoomed split mode displays a focused indicator badge')
    const fill = all(overlay, element => element.props.class === 'live-product-range-fill')[0]
    const handles = all(overlay, element => element.props.role === 'slider')
    assert.equal(handles[0].props['aria-valuenow'], 0)
    assert.equal(handles[1].props['aria-valuenow'], 1200, 'long lectures initially select only 20 minutes')

    fill.props.onPointerdown({ currentTarget: fill, button: 0, pointerId: 3, clientX: 200, preventDefault() {} })
    fill.props.onPointermove({ button: 0, pointerId: 3, clientX: 280 })
    await settle()
    assert.equal(handles[0].props['aria-valuenow'], 300, 'dragging the selected range moves its start')
    assert.equal(handles[1].props['aria-valuenow'], 1500, 'dragging the selected range preserves its duration')
    fill.props.onPointerup({ button: 0, pointerId: 3 })

    handles[1].props.onPointerdown({ currentTarget: handles[1], button: 0, pointerId: 4, clientX: 600, preventDefault() {} })
    handles[1].props.onPointermove({ button: 0, pointerId: 4, clientX: 653.333 })
    await settle()
    assert.equal(handles[1].props['aria-valuenow'], 1700, 'a handle may move away from the previous duration grid when outside the snap zone')
    handles[1].props.onPointerup({ button: 0, pointerId: 4 })

    handles[1].props.onPointerdown({ currentTarget: handles[1], button: 0, pointerId: 5, clientX: 653.333, preventDefault() {} })
    handles[1].props.onPointermove({ button: 0, pointerId: 5, clientX: 674.667 })
    await settle()
    assert.equal(handles[1].props['aria-valuenow'], 1800, 'the selected duration snaps to a five-minute multiple from the opposite handle')
    assert.ok(handles[1].props.class.includes('is-snapped'), 'a handle shows a visual state while snapped')
    handles[1].props.onPointerup({ button: 0, pointerId: 5 })
    await settle()
    assert.equal(handles[1].props.class.includes('is-snapped'), false, 'the visual snap state clears after releasing the handle')

    const confirmButton = actionButton(longRoot, '确认切分')
    await confirmButton.props.onClick({ currentTarget: confirmButton, target: confirmButton, preventDefault() {}, stopPropagation() {} })
    await settle()
    assert.deepEqual(submittedRange, { start: 1300, end: 2800 }, 'confirmation submits only the selected absolute range')
  } finally {
    longApp.unmount()
  }

  const sessionPanel = fs.readFileSync(path.join(src, 'components/live/LiveSessionPanel.vue'), 'utf8')
  const selectors = periodColorSelectors()
  assert.match(sessionPanel, /:style="productColorStyle\(period\.promotion_id\)"/, 'lecture list entries use the shared product color')
  assert.match(sessionPanel, /<span v-else-if="clipPeriodTime\(clip\.period_id\)" class="live-clip-period-time" :style="productColorStyle\(clip\.promotion_id\)">/, 'clip lecture labels use the shared product color in the metadata row')
  assert.ok(selectors.has('.live-event-time time'), 'lecture timestamps display their product color')
  assert.ok(selectors.has('.live-clip-period-time'), 'clip lecture labels display their product color')

  session.product_periods[0].sources.pop()
  session.status = 'stopped'
  const endedRoot = makeNode('root')
  const endedApp = renderer.createApp(Component, {
    ...mergeProps,
    session, selectedPeriodId: 'period', busy: false,
    onSplit: async () => ({ state: 'noop', message: 'done' }),
  })
  endedApp.mount(endedRoot)
  try {
    await settle()
    const splitButton = actionButton(endedRoot, '切分商品')
    await splitButton.props.onClick()
    await settle()
    const overlay = all(endedRoot, element => element.props.class === 'live-product-range-overlay')[0]
    const handles = all(overlay, element => element.props.role === 'slider')
    assert.equal(handles[1].props['aria-valuemax'], 100, 'ended sessions allow selection through the lecture end despite a stale recording source state')
    assert.equal(handles[1].props.style.left, '100%')
  } finally {
    endedApp.unmount()
  }

  // Verify same-product multi-occurrence highlighting, split indicator, and zoomed hover mapping.
  const multiSession = {
    id: 'multi-session', started: 1000, ended: 1000 + 4 * 3600, status: 'stopped',
    product_clips: [{ id: 'clip-1', period_id: 'p-1', promotion_id: 'promo-a', status: 'completed', source_periods: [] }],
    product_periods: [
      {
        id: 'p-1', session_id: 'multi-session', promotion_id: 'promo-a', product_name: '商品A',
        started: 1000, ended: 1360, mapping_error: '', clip_job: null,
        sources: [{ segment_id: 's-1', segment_index: 1, state: 'ready', start: 1000, end: 1360, clip_status: 'completed' }],
      },
      {
        id: 'p-2', session_id: 'multi-session', promotion_id: 'promo-b', product_name: '商品B',
        started: 1360, ended: 1720, mapping_error: '', clip_job: null,
        sources: [{ segment_id: 's-1', segment_index: 1, state: 'ready', start: 1360, end: 1720 }],
      },
      {
        id: 'p-3', session_id: 'multi-session', promotion_id: 'promo-a', product_name: '商品A',
        started: 5000, ended: 5360, mapping_error: '', clip_job: null,
        sources: [{ segment_id: 's-2', segment_index: 2, state: 'ready', start: 5000, end: 5360 }],
      },
    ],
  }
  const multiRoot = makeNode('root')
  const emittedMerges = []
  const multiState = vue.reactive({ selectedPeriodId: 'p-1', mergePeriodIds: [] })
  const multiApp = renderer.createApp({
    render: () => vue.h(Component, {
      ...mergeProps,
      session: multiSession,
      selectedPeriodId: multiState.selectedPeriodId,
      mergePeriodIds: multiState.mergePeriodIds,
      busy: false,
      onSplit: async () => ({ state: 'noop', message: 'done' }),
      'onUpdate:selectedPeriodId': id => { multiState.selectedPeriodId = id },
      'onUpdate:mergePeriodIds': ids => { multiState.mergePeriodIds = ids; emittedMerges.push([...ids]) },
    }),
  })
  multiApp.mount(multiRoot)
  try {
    await settle()
    const railButtons = all(multiRoot, element => element.props.class?.includes('live-product-rail-period'))
    assert.equal(railButtons.length, 3)
    assert.ok(railButtons[0].props.class.includes('is-selected') && railButtons[0].props.class.includes('is-split'), 'split period shows the split indicator class')
    assert.equal(railButtons[1].props.class.includes('is-same-product'), false, 'different product is not marked as same-product')
    assert.ok(railButtons[2].props.class.includes('is-same-product'), 'other occurrences of the selected product are highlighted on the rail')
    assert.ok(all(multiRoot, element => element.text.includes('本场 2 次')).length, 'header shows total occurrence count for repeated products')

    // Clicking the repeated-count pill toggles selecting all same-product occurrences for merging.
    const selectAllBtn = all(multiRoot, element => element.type === 'button' && all(element, n => n.text.includes('本场 2 次')).length > 0)[0]
    assert.ok(selectAllBtn, 'repeated-count pill is an interactive button')
    selectAllBtn.props.onClick()
    await settle()
    assert.deepEqual(multiState.mergePeriodIds, ['p-1', 'p-3'], 'clicking repeated-count button selects all occurrences of that product')
    assert.ok(all(multiRoot, element => element.text.includes('已全选 2 次')).length, 'button updates label when all occurrences are selected')
    selectAllBtn.props.onClick()
    await settle()
    assert.deepEqual(multiState.mergePeriodIds, [], 'clicking again clears all-selected merge periods')

    // Ctrl+click another occurrence of the same product selects both for merging.
    railButtons[2].props.onClick({ ctrlKey: true, metaKey: false })
    await settle()
    assert.deepEqual(multiState.mergePeriodIds, ['p-1', 'p-3'], 'Ctrl+click on a same-product period adds both current and clicked period to merge selection')
    assert.ok(all(multiRoot, element => element.text.includes('合并切分 2 段')).length, 'rail button switches to merge split after Ctrl+multi-select')

    // Ctrl+click again toggles that period off.
    railButtons[2].props.onClick({ ctrlKey: true, metaKey: false })
    await settle()
    assert.deepEqual(multiState.mergePeriodIds, ['p-1'], 'Ctrl+click on an already-selected period removes it from merge selection')

    // Ctrl+click a different product switches selection and clears old merge selection.
    railButtons[1].props.onClick({ ctrlKey: true, metaKey: false })
    await settle()
    assert.equal(multiState.selectedPeriodId, 'p-2')
    assert.deepEqual(multiState.mergePeriodIds, [], 'Ctrl+click on a different product resets merge selection')

    // Restore p-1 selection before testing zoomed split mode.
    multiState.selectedPeriodId = 'p-1'
    await settle()

    // Entering split on a 6-minute segment inside a 4-hour session zooms it to 100% width and maps hover into that segment.
    const splitBtn = actionButton(multiRoot, '切分商品')
    await splitBtn.props.onClick()
    await settle()
    const overlay = all(multiRoot, element => element.props.class === 'live-product-range-overlay')[0]
    assert.equal(overlay.props.style.left, '0%')
    assert.equal(overlay.props.style.width, '100%')
    const track = all(multiRoot, element => element.props.class?.includes('live-product-rail-track'))[0]
    track.props.onPointermove({ currentTarget: track, clientX: 600, pointerType: 'mouse' })
    await settle()
    assert.equal(all(teleportBody, element => element.type === 'time')[0].text, '03:00', 'hover midpoint on zoomed 6-minute period maps to 03:00')
    track.props.onPointerleave()
    await settle()
    assert.match(sessionPanel, /'is-same-product'/, 'lecture list highlights same-product sibling rows')
    assert.match(sessionPanel, /'is-merge-selected'/, 'lecture list highlights merge-selected rows')
    assert.match(sessionPanel, /只看同商品/, 'lecture list provides a same-product filter toggle')
    assert.match(sessionPanel, /onPeriodRowClick/, 'lecture list supports Ctrl+click multi-selection on rows')
  } finally {
    multiApp.unmount()
  }

  // Verify partial split range indicators (single 20m slice in 2h lecture, multiple slices, overlap merging, failed clip exclusion, zoomed mode).
  const partialSession = {
    id: 'partial-session', started: 1000, ended: 1000 + 3 * 3600, status: 'stopped',
    product_clips: [
      { id: 'c-1', period_id: 'p-long', promotion_id: 'promo-1', clip_kind: 'single', status: 'completed', start: 2000, end: 3200, source_periods: [] },
      { id: 'c-2', period_id: 'p-long', promotion_id: 'promo-1', clip_kind: 'single', status: 'imported', start: 5600, end: 6800, source_periods: [] },
      { id: 'c-3', period_id: 'p-long', promotion_id: 'promo-1', clip_kind: 'single', status: 'completed', start: 6500, end: 7400, source_periods: [] },
      { id: 'c-failed', period_id: 'p-long', promotion_id: 'promo-1', clip_kind: 'single', status: 'failed', start: 7600, end: 8800, source_periods: [] },
    ],
    product_periods: [
      {
        id: 'p-first', session_id: 'partial-session', promotion_id: 'promo-0', product_name: '商品0',
        started: 1000, ended: 2000, mapping_error: '', clip_job: null,
        sources: [{ segment_id: 's-1', segment_index: 1, state: 'ready', start: 1000, end: 2000 }],
      },
      {
        id: 'p-long', session_id: 'partial-session', promotion_id: 'promo-1', product_name: '长讲解商品',
        started: 2000, ended: 9200, mapping_error: '', clip_job: null,
        sources: [{ segment_id: 's-1', segment_index: 1, state: 'ready', start: 2000, end: 9200, clip_status: 'completed' }],
      },
    ],
  }
  const partialRoot = makeNode('root')
  const partialApp = renderer.createApp(Component, {
    ...mergeProps,
    session: partialSession, selectedPeriodId: 'p-long', busy: false,
    onSplit: async () => ({ state: 'noop', message: 'done' }),
  })
  partialApp.mount(partialRoot)
  try {
    await settle()
    const buttons = all(partialRoot, element => element.props.class?.includes('live-product-rail-period'))
    assert.equal(all(buttons[0], element => element.props.class === 'live-product-rail-split-mark').length, 0, 'unsplit period renders no green split marks')
    const marks = all(buttons[1], element => element.props.class === 'live-product-rail-split-mark')
    assert.equal(marks.length, 2, 'partial slices render exact sub-ranges and merge overlapping clips while ignoring failed clips')
    assert.ok(Math.abs(parseFloat(marks[0].props.style.left) - 0) < 0.01)
    assert.ok(Math.abs(parseFloat(marks[0].props.style.width) - (1200 / 7200 * 100)) < 0.05, 'first 20m slice covers only 1/6 of the 2h lecture')
    assert.ok(Math.abs(parseFloat(marks[1].props.style.left) - (3600 / 7200 * 100)) < 0.05)
    assert.ok(Math.abs(parseFloat(marks[1].props.style.width) - (1800 / 7200 * 100)) < 0.05, 'overlapping second and third slices merge into one 30m mark')

    const splitBtn = actionButton(partialRoot, '切分商品')
    await splitBtn.props.onClick()
    await settle()
    const zoomedMarks = all(partialRoot, element => element.props.class === 'live-product-rail-split-mark')
    assert.equal(zoomedMarks.length, 2, 'zoomed split editing mode also renders already-split sub-ranges')
    assert.ok(Math.abs(parseFloat(zoomedMarks[0].props.style.width) - (1200 / 7200 * 100)) < 0.05)
  } finally {
    partialApp.unmount()
    assert.ok([...listeners.values()].every(set => set.size === 0), 'unmount removes all window listeners')
    global.setInterval = originalSetInterval
    global.clearInterval = originalClearInterval
    delete global.window
  }
}

verify().then(() => console.log('live product rail range checks passed')).catch(error => {
  console.error(error)
  process.exitCode = 1
})
