const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vue = require('vue')
const ts = require('typescript')
const { parse, compileScript } = require('vue/compiler-sfc')

const node = type => ({ type, props: {}, children: [], parent: null, text: '' })
const renderer = vue.createRenderer({
  createElement: node,
  createComment: node,
  createText: text => Object.assign(node('text'), { text }),
  setText: (el, text) => { el.text = text },
  setElementText: (el, text) => { el.text = text },
  patchProp: (el, key, old, value) => { el.props[key] = value },
  insert(el, parent, anchor) {
    const index = parent.children.indexOf(anchor)
    parent.children.splice(index < 0 ? parent.children.length : index, 0, el)
    el.parent = parent
  },
  remove(el) {
    if (el.parent) el.parent.children.splice(el.parent.children.indexOf(el), 1)
    el.parent = null
  },
  parentNode: el => el.parent,
  nextSibling: el => el.parent?.children[el.parent.children.indexOf(el) + 1],
})

const all = (root, predicate) => [
  ...(predicate(root) ? [root] : []),
  ...root.children.flatMap(child => all(child, predicate)),
]
const textOf = root => root.text + root.children.map(textOf).join('')
const byTestId = (root, id) => all(root, el => el.props['data-testid'] === id)[0]
const byId = (root, id) => all(root, el => el.props.id === id)[0]
const buttonByText = (root, label) => all(root, el => el.type === 'button' && textOf(el).trim() === label)[0]
const settle = async () => {
  for (let i = 0; i < 20; i++) {
    await Promise.resolve()
    await vue.nextTick()
  }
}

let timers = new Map()
let timerId = 0
const setTimer = callback => { timers.set(++timerId, callback); return timerId }
const clearTimer = id => timers.delete(id)
global.window = Object.assign(new EventTarget(), {
  setTimeout: setTimer,
  clearTimeout: clearTimer,
})

function compileSfc(relative, mocks) {
  const source = fs.readFileSync(path.resolve(__dirname, '../src', relative), 'utf8')
  const compiled = compileScript(parse(source).descriptor, { id: relative, inlineTemplate: true })
  const code = ts.transpileModule(compiled.content, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  const module = { exports: {} }
  new Function('require', 'module', 'exports', 'setTimeout', 'clearTimeout', code)(
    name => (name === 'vue' ? vue : mocks[name] || (() => { throw new Error(`Missing mock ${name}`) })()),
    module,
    module.exports,
    setTimer,
    clearTimer,
  )
  return module.exports.default
}

const DEFAULT_STYLE = {
  font_size: 5,
  transform_y: -0.8,
  text_color: '#ffffff',
  border_enabled: true,
  border_color: '#000000',
  border_width: 35,
  background_enabled: false,
  background_color: '#000000',
  background_alpha: 0.6,
  max_chars_per_line: 0,
  is_default: true,
}

async function mountComponent(apiMock) {
  const component = compileSfc('components/JianyingDraftsSetting.vue', {
    '../api': { api: apiMock },
  })
  const root = node('root')
  const app = renderer.createApp(component)
  app.mount(root)
  await settle()
  return { root, app }
}

async function fireInput(el, value) {
  assert.ok(el, 'Expected input element')
  el.props.onInput({ currentTarget: { value: String(value) } })
  await settle()
}

async function fireToggle(el, checked) {
  assert.ok(el, 'Expected toggle element')
  el.props.onChange({ currentTarget: { checked } })
  await settle()
}

async function main() {
  const calls = []
  let currentStyle = { ...DEFAULT_STYLE }
  let failSaveWith = null

  const apiMock = async (endpoint, method = 'GET', body) => {
    calls.push({ endpoint, method, body })
    if (endpoint === '/settings/jianying-drafts' && method === 'GET') {
      return {
        configured_dir: null,
        detected_dir: 'C:\\JianyingPro\\Drafts',
        effective_dir: 'C:\\JianyingPro\\Drafts',
        source: 'detected',
        exists: true,
      }
    }
    if (endpoint === '/settings/jianying-subtitle-style' && method === 'GET') {
      return { ...currentStyle }
    }
    if (endpoint === '/settings/jianying-subtitle-style' && method === 'PUT') {
      if (failSaveWith) {
        const message = failSaveWith
        failSaveWith = null
        throw new Error(message)
      }
      if (body && body.reset === true) {
        currentStyle = { ...DEFAULT_STYLE }
      } else {
        currentStyle = { ...body, is_default: false }
      }
      return { ...currentStyle }
    }
    throw new Error(`Unexpected API call: ${method} ${endpoint}`)
  }

  // 1. Initial load: default style, preview styles, disabled save/reset
  const { root, app } = await mountComponent(apiMock)
  assert.ok(calls.some(c => c.endpoint === '/settings/jianying-subtitle-style' && c.method === 'GET'))
  assert.equal(byTestId(root, 'subtitle-font-size-value') && textOf(byTestId(root, 'subtitle-font-size-value')).trim(), '5.0')
  assert.match(textOf(byTestId(root, 'subtitle-transform-y-value')), /-0\.80 · 靠底/)
  assert.equal(textOf(byTestId(root, 'subtitle-max-chars-value')).trim(), '自动换行')
  assert.equal(byTestId(root, 'subtitle-unsaved-indicator'), undefined)
  assert.equal(buttonByText(root, '保存字幕样式').props.disabled, true)
  assert.equal(buttonByText(root, '恢复默认').props.disabled, true)
  assert.ok(byTestId(root, 'subtitle-border-controls'), 'Border controls visible by default')
  assert.equal(byTestId(root, 'subtitle-background-controls'), undefined, 'Background controls hidden when off')

  const initialAnchor = byTestId(root, 'subtitle-preview-anchor')
  assert.equal(initialAnchor.props.style.top, '90.0%')
  const initialPreview = byTestId(root, 'subtitle-preview-text')
  assert.equal(initialPreview.props.style.color, '#ffffff')
  assert.equal(initialPreview.props.style.backgroundColor, 'transparent')
  assert.notEqual(initialPreview.props.style.textShadow, 'none')
  assert.ok(!textOf(initialPreview).includes('\n'), '0 max chars does not insert manual breaks')

  // 2. Live preview updates: font size, Y position, color, wrapping without orphaned punctuation, border off, background on
  await fireInput(byId(root, 'jy-subtitle-font-size'), 10)
  await fireInput(byId(root, 'jy-subtitle-transform-y'), 0.4)
  await fireInput(byId(root, 'jy-subtitle-text-color'), '#FFE066')
  await fireInput(byId(root, 'jy-subtitle-max-chars'), 7)
  await fireToggle(byId(root, 'jy-subtitle-border-enabled'), false)
  await fireToggle(byId(root, 'jy-subtitle-bg-enabled'), true)
  await fireInput(byId(root, 'jy-subtitle-bg-color'), '#102030')
  await fireInput(byId(root, 'jy-subtitle-bg-alpha'), 0.75)

  assert.ok(byTestId(root, 'subtitle-unsaved-indicator'), 'Unsaved indicator appears after edits')
  assert.equal(buttonByText(root, '保存字幕样式').props.disabled, false)
  assert.equal(buttonByText(root, '恢复默认').props.disabled, false)
  assert.equal(byTestId(root, 'subtitle-border-controls'), undefined)
  assert.ok(byTestId(root, 'subtitle-background-controls'))
  assert.match(textOf(byTestId(root, 'subtitle-transform-y-value')), /\+0\.40 · 靠顶/)
  assert.equal(textOf(byTestId(root, 'subtitle-max-chars-value')).trim(), '7 字/行')
  assert.equal(byTestId(root, 'subtitle-preview-anchor').props.style.top, '30.0%')

  const updatedPreview = byTestId(root, 'subtitle-preview-text')
  assert.equal(updatedPreview.props.style.color, '#ffe066')
  assert.equal(updatedPreview.props.style.textShadow, 'none')
  assert.equal(updatedPreview.props.style.backgroundColor, 'rgba(16, 32, 48, 0.75)')
  const wrappedLines = textOf(updatedPreview).split('\n')
  assert.ok(wrappedLines.length >= 3, `Expected wrapped preview lines, got: ${JSON.stringify(wrappedLines)}`)
  for (const line of wrappedLines) {
    assert.doesNotMatch(line, /^[，。！？、；：,.!?;:]/, `Orphaned leading punctuation in line: ${line}`)
  }

  // 3. Error feedback on failed save preserves unsaved state
  failSaveWith = '保存字幕样式参数校验失败'
  buttonByText(root, '保存字幕样式').props.onClick()
  await settle()
  assert.match(textOf(root), /保存字幕样式参数校验失败/)
  assert.ok(byTestId(root, 'subtitle-unsaved-indicator'), 'Failed save keeps unsaved indicator')

  // 4. Successful save clears unsaved indicator & sends normalized payload
  buttonByText(root, '保存字幕样式').props.onClick()
  await settle()
  const saveCall = [...calls].reverse().find(c => c.endpoint === '/settings/jianying-subtitle-style' && c.method === 'PUT')
  assert.deepEqual(saveCall.body, {
    font_size: 10,
    transform_y: 0.4,
    text_color: '#ffe066',
    border_enabled: false,
    border_color: '#000000',
    border_width: 35,
    background_enabled: true,
    background_color: '#102030',
    background_alpha: 0.75,
    max_chars_per_line: 7,
  })
  assert.equal(byTestId(root, 'subtitle-unsaved-indicator'), undefined)
  assert.equal(buttonByText(root, '保存字幕样式').props.disabled, true)
  assert.equal(buttonByText(root, '恢复默认').props.disabled, false, 'Custom saved style can still reset to default')
  assert.match(textOf(root), /已保存剪映草稿字幕样式/)

  // 5. Reset to default sends { reset: true } and restores preview
  buttonByText(root, '恢复默认').props.onClick()
  await settle()
  const resetCall = [...calls].reverse().find(c => c.endpoint === '/settings/jianying-subtitle-style' && c.method === 'PUT')
  assert.deepEqual(resetCall.body, { reset: true })
  assert.equal(byTestId(root, 'subtitle-preview-anchor').props.style.top, '90.0%')
  assert.equal(byTestId(root, 'subtitle-preview-text').props.style.color, '#ffffff')
  assert.equal(byTestId(root, 'subtitle-preview-text').props.style.backgroundColor, 'transparent')
  assert.equal(buttonByText(root, '恢复默认').props.disabled, true)
  assert.match(textOf(root), /已恢复默认剪映字幕样式/)

  app.unmount()
  assert.equal(timers.size, 0, 'Unmounting cleans up notice timers')

  // 6. Initial load error displays readable error message
  const failing = await mountComponent(async endpoint => {
    if (endpoint === '/settings/jianying-subtitle-style') throw new Error('本地服务暂不可用')
    return { configured_dir: null, detected_dir: null, effective_dir: null, source: 'missing', exists: false }
  })
  assert.match(textOf(failing.root), /本地服务暂不可用/)
  failing.app.unmount()

  console.log('Jianying subtitle style UI verification passed: load, live preview, wrapping, save, error and reset.')
}

main().catch(error => {
  console.error(error)
  process.exitCode = 1
})
