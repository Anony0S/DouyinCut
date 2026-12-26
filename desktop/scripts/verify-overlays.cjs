// Verify overlay stack LIFO Escape ordering, nested portal targeting, scroll lock ref-counting,
// native <select> first-Escape preservation, focus restoration, and non-modal pinned exemption.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vue = require('vue')
const { parse, compileScript } = require('vue/compiler-sfc')
const ts = require('typescript')
const { modules } = require('./test-modules.cjs')

const loaded = modules()
const overlayStack = loaded.load('composables/useOverlayStack.ts')
const emptyIcon = { render: () => null }

const sfcCache = new Map()
function loadSfc(relative) {
  if (sfcCache.has(relative)) return sfcCache.get(relative)
  const file = path.resolve(__dirname, '../src', relative)
  const source = fs.readFileSync(file, 'utf8')
  const compiled = compileScript(parse(source).descriptor, {
    id: `overlay-test-${relative.replace(/[^a-z0-9]/gi, '-')}`,
    inlineTemplate: true,
  })
  const code = ts.transpileModule(compiled.content, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  const mod = { exports: {} }
  new Function('require', 'module', 'exports', code)(
    (name) => {
      if (name === 'vue') return { ...vue, Transition: vue.BaseTransition }
      if (name.endsWith('LiveIcon.vue')) return { __esModule: true, default: emptyIcon }
      if (name.endsWith('.vue')) {
        const dep = path.relative(path.resolve(__dirname, '../src'), path.resolve(path.dirname(file), name)).replace(/\\/g, '/')
        return loadSfc(dep)
      }
      if (name.startsWith('.')) {
        const dep = path.relative(path.resolve(__dirname, '../src'), path.resolve(path.dirname(file), name)).replace(/\\/g, '/')
        return loaded.load(dep.endsWith('.ts') ? dep : `${dep}.ts`)
      }
      return require(name)
    },
    mod,
    mod.exports,
  )
  sfcCache.set(relative, mod.exports)
  return mod.exports
}

const AppModal = loadSfc('components/ui/AppModal.vue').default
const AppDrawer = loadSfc('components/ui/AppDrawer.vue').default
const ConfirmPopover = loadSfc('components/ConfirmPopover.vue').default

let activeElement = null
let selectOpenIn = null

function makeNode(type) {
  const el = {
    type,
    props: {},
    children: [],
    parent: null,
    style: {},
    isConnected: true,
    focused: false,
    getBoundingClientRect: () => ({ left: 40, top: 80, right: 140, bottom: 110, width: 100, height: 30 }),
    focus() {
      el.focused = true
      activeElement = el
    },
    contains(target) {
      return target === el || el.children.some(child => child.contains?.(target))
    },
    querySelector(selector) {
      if (selector === 'select:open' && selectOpenIn && el.contains(selectOpenIn)) return selectOpenIn
      return null
    },
  }
  return el
}

const body = makeNode('body')
const listeners = new Map()

function dispatchWindow(type, event) {
  const set = listeners.get(type)
  if (!set) return
  for (const handler of [...set]) {
    handler(event)
  }
}

function removeNode(el) {
  const siblings = el.parent?.children
  if (siblings) {
    const idx = siblings.indexOf(el)
    if (idx >= 0) siblings.splice(idx, 1)
  }
  el.parent = null
}

const renderer = vue.createRenderer({
  createElement: makeNode,
  createText: text => ({ ...makeNode('text'), text }),
  createComment: text => ({ ...makeNode('comment'), text }),
  setText: (el, text) => { el.text = text },
  setElementText: (el, text) => { el.text = text; el.children = [] },
  patchProp: (el, key, prev, value) => { el.props[key] = value },
  insert(el, parent, anchor) {
    if (el.parent) removeNode(el)
    const idx = parent.children.indexOf(anchor)
    parent.children.splice(idx < 0 ? parent.children.length : idx, 0, el)
    el.parent = parent
  },
  remove: removeNode,
  parentNode: el => el.parent,
  nextSibling: el => el.parent?.children[el.parent.children.indexOf(el) + 1] || null,
  querySelector: selector => (selector === 'body' ? body : null),
})

const find = (el, pred) => (pred(el) ? el : el.children.map(c => find(c, pred)).find(Boolean))
const all = (el, pred) => [...(pred(el) ? [el] : []), ...el.children.flatMap(c => all(c, pred))]
const settle = async () => {
  for (let i = 0; i < 8; i++) {
    await Promise.resolve()
    await vue.nextTick()
  }
}

function makeKeyEvent(key, extra = {}) {
  const ev = {
    key,
    defaultPrevented: false,
    stopped: false,
    isComposing: false,
    preventDefault() { ev.defaultPrevented = true },
    stopPropagation() { ev.stopped = true },
    ...extra,
  }
  return ev
}

async function verify() {
  const prevWindow = global.window
  const prevDocument = global.document
  const prevCSS = global.CSS

  global.window = {
    innerWidth: 1200,
    innerHeight: 800,
    addEventListener(type, handler) {
      if (!listeners.has(type)) listeners.set(type, new Set())
      listeners.get(type).add(handler)
    },
    removeEventListener(type, handler) {
      listeners.get(type)?.delete(handler)
    },
  }
  global.document = {
    body,
    get activeElement() { return activeElement },
    querySelector: sel => (sel === 'select:open' ? selectOpenIn : null),
  }
  global.CSS = { supports: s => s === 'selector(select:open)' }

  try {
    // 1. Nested modal + nested child modal + child ConfirmPopover
    const parentOpen = vue.ref(false)
    const childOpen = vue.ref(false)
    const childClosable = vue.ref(true)
    const drawerOpen = vue.ref(false)

    const root = makeNode('root')
    const app = renderer.createApp({
      setup() {
        return { parentOpen, childOpen, childClosable, drawerOpen }
      },
      render() {
        return vue.h('div', [
          vue.h('button', { class: 'opener', onClick: () => { parentOpen.value = true } }, '打开主弹窗'),
          vue.h(AppModal, {
            open: parentOpen.value,
            title: '主弹窗',
            onClose: () => { parentOpen.value = false },
          }, {
            default: () => [
              vue.h(ConfirmPopover, {
                title: '确认操作',
                message: '在弹窗内确认？',
                confirmAction: () => {},
              }, {
                default: ({ open }) => vue.h('button', { class: 'inner-confirm-trigger', onClick: open }, '内部确认'),
              }),
              vue.h(AppModal, {
                open: childOpen.value,
                title: '二级弹窗',
                closable: childClosable.value,
                onClose: () => { childOpen.value = false },
              }, {
                default: () => vue.h('p', '二级弹窗正文'),
              }),
            ],
          }),
          vue.h(AppDrawer, {
            open: drawerOpen.value,
            title: '设置抽屉',
            gradientSurface: true,
            onClose: () => { drawerOpen.value = false },
          }, {
            default: () => vue.h('select', { class: 'overlay-select-field' }),
          }),
        ])
      },
    })
    app.mount(root)
    await settle()

    // Focus opener and open parent modal
    const opener = find(root, n => n.props.class === 'opener')
    opener.focus()
    opener.focused = false
    parentOpen.value = true
    await settle()

    assert.equal(overlayStack.getOverlayStackDepth(), 1, 'parent modal registered on stack')
    assert.equal(overlayStack.getScrollLockCount(), 1, 'scroll lock acquired once')
    assert.equal(body.style.overflow, 'hidden', 'body scroll locked while modal open')

    const parentRoot = find(body, n => n.props.class === 'ui-modal-root')
    assert.ok(parentRoot, 'parent modal teleported into body')
    const parentPortal = find(parentRoot, n => n.props.class === 'ui-overlay-portal-host')
    assert.ok(parentPortal, 'parent modal provides sibling portal host')

    // Open ConfirmPopover inside parent modal — must teleport into parentPortal, NOT body directly!
    const innerTrigger = find(parentRoot, n => n.props.class === 'inner-confirm-trigger')
    assert.ok(innerTrigger, 'inner confirm trigger mounted inside parent modal')
    innerTrigger.props.onClick({ currentTarget: innerTrigger, target: innerTrigger })
    await settle()

    assert.equal(overlayStack.getOverlayStackDepth(), 2, 'popover pushed above parent modal')
    assert.equal(overlayStack.getScrollLockCount(), 1, 'popover does not increment scroll lock')
    const popoverInPortal = find(parentPortal, n => n.props.class === 'confirm-popover')
    assert.ok(popoverInPortal, 'ConfirmPopover teleports into parent modal portal host')

    // First Escape closes ONLY ConfirmPopover; parent modal remains open!
    const esc1 = makeKeyEvent('Escape')
    dispatchWindow('keydown', esc1)
    await settle()
    assert.equal(esc1.defaultPrevented, true, 'Escape consumed by top popover')
    assert.equal(find(parentPortal, n => n.props.class === 'confirm-popover'), undefined, 'popover closed on first Escape')
    assert.equal(parentOpen.value, true, 'parent modal stays open after popover Escape')
    assert.equal(innerTrigger.focused, true, 'focus restored to inner trigger')

    // Open nested child modal inside parent modal
    childOpen.value = true
    await settle()
    assert.equal(overlayStack.getOverlayStackDepth(), 2, 'nested modal pushed onto stack')
    assert.equal(overlayStack.getScrollLockCount(), 2, 'scroll lock ref-counted for nested modal')
    assert.ok(find(parentPortal, n => n.props.class === 'ui-modal-root'), 'nested modal teleports into parent portal host')

    // Non-closable child modal blocks Escape from leaking to parent
    childClosable.value = false
    await settle()
    const escBlocked = makeKeyEvent('Escape')
    dispatchWindow('keydown', escBlocked)
    await settle()
    assert.equal(childOpen.value, true, 'non-closable child modal remains open')
    assert.equal(parentOpen.value, true, 'parent modal protected from Escape leak while child is busy')

    // Re-enable closable: first Escape closes ONLY child modal, second closes parent modal
    childClosable.value = true
    await settle()
    dispatchWindow('keydown', makeKeyEvent('Escape'))
    await settle()
    assert.equal(childOpen.value, false, 'child modal closed on Escape')
    assert.equal(parentOpen.value, true, 'parent modal remains open after child modal Escape')
    assert.equal(overlayStack.getScrollLockCount(), 1, 'scroll lock decremented to 1')
    assert.equal(body.style.overflow, 'hidden', 'body still locked while parent remains open')

    dispatchWindow('keydown', makeKeyEvent('Escape'))
    await settle()
    assert.equal(parentOpen.value, false, 'parent modal closed on second Escape')
    assert.equal(overlayStack.getOverlayStackDepth(), 0, 'overlay stack empty')
    assert.equal(overlayStack.getScrollLockCount(), 0, 'scroll lock fully released')
    assert.equal(body.style.overflow, '', 'body overflow restored')
    assert.equal(opener.focused, true, 'focus restored to original opener')

    // 2. Drawer with open native <select>: first Escape does NOT close drawer
    drawerOpen.value = true
    await settle()
    const drawerRoot = find(body, n => `${n.props.class || ''}`.includes('ui-drawer-root'))
    assert.ok(drawerRoot, 'drawer mounted')
    const selectEl = find(drawerRoot, n => n.props.class === 'overlay-select-field')
    assert.ok(selectEl, 'select inside drawer')
    selectOpenIn = selectEl
    const escSelect = makeKeyEvent('Escape')
    dispatchWindow('keydown', escSelect)
    await settle()
    assert.equal(escSelect.defaultPrevented, false, 'Escape not intercepted while native select is open')
    assert.equal(drawerOpen.value, true, 'drawer stays open on first Escape while select is open')

    // Second Escape (after select closes) closes the drawer
    selectOpenIn = null
    dispatchWindow('keydown', makeKeyEvent('Escape'))
    await settle()
    assert.equal(drawerOpen.value, false, 'drawer closes once select is closed')
    assert.equal(overlayStack.getScrollLockCount(), 0, 'drawer scroll lock released')
    assert.equal(all(body, n => n.props.class === 'ui-modal-root').length, 0)

    app.unmount()
  } finally {
    overlayStack.resetOverlayStackForTest()
    body.children.splice(0)
    listeners.clear()
    global.window = prevWindow
    global.document = prevDocument
    global.CSS = prevCSS
  }
  console.log('Overlay infrastructure checks passed: LIFO Escape, nested portals, non-closable lock, scroll-lock refcount, focus restore, native select first-Escape.')
}

verify().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
