// Verify the real Vue component with mocked credentials and an in-memory renderer.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vue = require('vue')
const { parse, compileScript } = require('vue/compiler-sfc')
const ts = require('typescript')
const {modules}=require('./test-modules.cjs')
const {createPinia,setActivePinia}=require('pinia')

const source = fs.readFileSync(path.join(__dirname, '../src/components/SecretInput.vue'), 'utf8')
const { descriptor } = parse(source)
const compiled = compileScript(descriptor, { id: 'secret-input-check', inlineTemplate: true })
const code = ts.transpileModule(compiled.content, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText
let reads = 0, pending
const clipboardWrites = []
let clipboardFails = false
const mockClipboard = async value => {
  if (clipboardFails) throw new Error('Clipboard permission denied')
  clipboardWrites.push(value)
}
const fakeApi = async (url, method) => {
  reads++
  assert.equal(url, '/settings/secrets/llm_api_key/reveal')
  assert.equal(method, 'POST')
  return new Promise(resolve => { pending = resolve })
}
const moduleResult = { exports: {} }
new Function('require', 'module', 'exports', code)(
  name => name === 'vue' ? vue : name === '../api' ? { api: fakeApi } : name === '../clipboard' ? { writeClipboard: mockClipboard } : require(name),
  moduleResult, moduleResult.exports,
)
const component = moduleResult.exports.default
const node = type => ({ type, props: {}, children: [], parent: null })
const renderer = vue.createRenderer({
  createElement: node,
  createText: text => ({ ...node('text'), text }),
  createComment: text => ({ ...node('comment'), text }),
  setText: (element, text) => { element.text = text },
  setElementText: (element, text) => { element.text = text },
  patchProp: (element, key, previous, value) => { element.props[key] = value },
  insert(element, parent, anchor) {
    if (element.parent) this.remove(element)
    const index = parent.children.indexOf(anchor)
    parent.children.splice(index < 0 ? parent.children.length : index, 0, element)
    element.parent = parent
  },
  remove(element) {
    const siblings = element.parent?.children
    if (siblings) siblings.splice(siblings.indexOf(element), 1)
    element.parent = null
  },
  parentNode: element => element.parent,
  nextSibling: element => element.parent?.children[element.parent.children.indexOf(element) + 1] || null,
})

async function verify() {
  const state = vue.reactive({ modelValue: '', saved: true, preview: 'sk-exa*****1234', disabled: false })
  const emitted = []
  const app = renderer.createApp({
    render: () => vue.h(component, {
      id: 'test-key', secretName: 'llm_api_key', ...state,
      'onUpdate:modelValue': value => { emitted.push(value); state.modelValue = value },
    }),
  })
  const root = node('root')
  app.mount(root)
  const input = root.children[0].children[0].children.find(child => child.type === 'input')
  const eye = root.children[0].children[0].children.find(child => child.type === 'button')
  const copy = root.children[0].children[0].children.find(child => child.props.class === 'secret-copy')
  const settle = async () => { await Promise.resolve(); await vue.nextTick() }
  const type = async value => { input.props.onInput({ target: { value } }); await settle() }

  assert.equal(input.props.type, 'text')
  assert.equal(input.props.value, state.preview)
  assert.equal(reads, 0, 'Mounting must not read full credentials')
  input.props.onFocus(); input.props.onClick?.(); await settle()
  assert.equal(input.props.value, state.preview, 'Clicking and focusing must preserve preview')
  assert.equal(emitted.length, 0, 'Focusing must not create a replacement draft')
  const hiddenCopy = copy.props.onClick()
  pending({ value: 'sk-example-private-1234' })
  await hiddenCopy; await settle()
  assert.equal(clipboardWrites.at(-1), 'sk-example-private-1234', 'Hidden copy must use full saved credential')
  assert.equal(input.props.value, state.preview, 'Copy must preserve hidden display')
  assert.equal(emitted.length, 0, 'Copy must not create a draft')
  assert.equal(copy.props.title, '已复制')
  const reveal = eye.props.onClick()
  pending({ value: 'sk-example-private-1234' })
  await reveal; await settle()
  assert.equal(input.props.value, 'sk-example-private-1234')
  input.props.onFocus(); input.props.onClick?.(); await settle()
  assert.equal(input.props.value, 'sk-example-private-1234', 'Focusing must preserve revealed credential')
  assert.equal(state.modelValue, '', 'Viewing must not change replacement draft')
  const readsBeforeCopy = reads
  await copy.props.onClick(); await settle()
  assert.equal(reads, readsBeforeCopy, 'Revealed copy reuses full value')
  assert.equal(clipboardWrites.at(-1), 'sk-example-private-1234')
  clipboardFails = true
  await copy.props.onClick(); await settle()
  assert.notEqual(copy.props.title, '已复制', 'Clipboard failure must not report success')
  assert.equal(root.children[0].children.find(child => child.type === 'p').text, '复制失败，请重试或查看完整值后手动复制')
  clipboardFails = false
  await eye.props.onClick(); await settle()
  assert.equal(input.props.value, state.preview)

  input.props.onFocus(); await settle()
  assert.equal(input.props.value, state.preview)
  await type('sk-exa*****1234x')
  assert.equal(state.modelValue, '', 'Partially edited preview must not become a credential')
  assert.equal(input.props.value, state.preview)
  await type('replacement')
  input.props.onClick?.(); await settle()
  assert.equal(input.props.value, 'replacement', 'Clicking draft must preserve entered text')
  assert.equal(eye.props.disabled, true)
  await copy.props.onClick(); await settle()
  assert.equal(clipboardWrites.at(-1), 'replacement', 'Copy new draft instead of old saved value')
  await type('')
  assert.equal(input.props.value, '', 'Deleting draft stays empty until blur')
  input.props.onBlur(); await settle()
  assert.equal(input.props.value, state.preview)

  const lateReveal = eye.props.onClick()
  input.props.onFocus(); await settle()
  await type('new-key-5678')
  pending({ value: 'sk-example-private-1234' })
  await lateReveal; await settle()
  assert.equal(input.props.value, 'new-key-5678', 'Late response must not overwrite editing')
  state.disabled = true; await settle()
  state.modelValue = ''; state.preview = 'new-*****5678'; await settle()
  state.disabled = false; await settle()
  assert.equal(input.props.value, 'new-*****5678', 'Saving restores updated preview')
  assert.ok(!emitted.includes('sk-example-private-1234'))

  const writesBeforeStaleCopy = clipboardWrites.length
  const staleCopy = copy.props.onClick()
  await type('updated-key-9012')
  pending({ value: 'sk-example-private-1234' })
  await staleCopy; await settle()
  assert.equal(clipboardWrites.length, writesBeforeStaleCopy, 'Editing during read cancels copying outdated value')
  state.disabled = true; state.modelValue = ''; await settle()
  state.disabled = false; await settle()

  const editRevealed = eye.props.onClick()
  pending({ value: 'sk-example-private-1234' })
  await editRevealed; await settle()
  await type('sk-example-private-9999')
  assert.equal(state.modelValue, 'sk-example-private-9999', 'Explicitly editing full value creates a draft')
  state.disabled = true; state.modelValue = ''; await settle()
  state.disabled = false; await settle()

  const unmountedReveal = eye.props.onClick()
  app.unmount()
  pending({ value: 'sk-example-private-1234' })
  await unmountedReveal; await settle()
  console.log('SecretInput interaction checks passed (mock credentials only).')
}

async function verifySettings() {
  const secretPreview = value => `${value.slice(0, value.startsWith('sk-') ? 6 : 4)}*****${value.slice(-4)}`
  const values = {}, submissions = []
  let bindings, savedConfig
  const settingsApi = async (url, method = 'GET', body) => {
    if (url === '/auth') return {}
    if (url === '/jobs-summary') return { active: 0 }
    if (url.startsWith('/projects?')) return { items: [], total: 0, page: 1, page_size: 20, pages: 1 }
    if (['/assets', '/products', '/candidates', '/plans', '/jobs', '/exports'].includes(url)) return []
    if (url === '/settings/models') {
      return {
        version: 1,
        providers: [],
        assignments: { roughcut: null, finecut: null, asr: null, cover_image: null, publish_copy: null },
        runtime: { chat_timeout_seconds: 300, image_timeout_seconds: 240, asr_timeout_seconds: 300, asr_concurrency: 2 },
        presets: [],
      }
    }
    if (url === '/settings/cloud/oss' && method === 'PATCH') {
      savedConfig = { ...(savedConfig || bindings.config.value), oss_endpoint: body.oss_endpoint, oss_bucket: body.oss_bucket }
      return savedConfig
    }
    if (url === '/settings/cloud') {
      if (method === 'PATCH') { savedConfig = structuredClone(body); return savedConfig }
      savedConfig ||= JSON.parse(JSON.stringify(bindings.config.value))
      return {
        config: { ...savedConfig },
        secrets: Object.fromEntries(Object.keys(values).map(name => [name, true])),
        secret_previews: Object.fromEntries(Object.entries(values).map(([name, value]) => [name, secretPreview(value)])),
      }
    }
    if (url === '/settings/secrets') {
      values[body.name] = body.value
      submissions.push({ ...body })
      return { saved: true, preview: secretPreview(body.value) }
    }
    throw new Error(`Unexpected API route: ${url}`)
  }
  const appSource = fs.readFileSync(path.join(__dirname, '../src/views/SettingsView.vue'), 'utf8')
  assert.ok(appSource.includes('<ModelProvidersCard'), 'SettingsView mounts ModelProvidersCard')
  assert.ok(appSource.includes('<ModelAssignmentsCard'), 'SettingsView mounts ModelAssignmentsCard')
  assert.ok(!appSource.includes('settings-step'), 'Settings are not numbered steps')
  const appScript = compileScript(parse(appSource).descriptor, { id: 'settings-save-check' })
  const appCode = ts.transpileModule(appScript.content, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText
  const pinia = createPinia(); setActivePinia(pinia)
  const loaded = modules({ [path.resolve(__dirname, '../src/api.ts')]: { api: settingsApi } })
  const sessionStore = loaded.load('stores/session.ts').useSessionStore(pinia)
  sessionStore.connected = true
  const appModule = { exports: {} }
  new Function('require', 'module', 'exports', appCode)(name => {
    if (name === 'vue') return vue
    if (name === 'vue-router') return { useRoute: () => ({ query: {} }) }
    if (name === '../components/models/ModelProvidersCard.vue') return { __esModule: true, default: {} }
    if (name === '../components/models/ModelAssignmentsCard.vue') return { __esModule: true, default: {} }
    if (name === '../components/product/ProductPlatformLoginCard.vue' || name === '../components/product/DaduoduoSettingsCard.vue') return { __esModule: true, default: {} }
    if (name === '../components/product/XingdongliSettingsCard.vue') return { __esModule: true, default: {} }
    if (name === '../components/finecut/FinecutCloudSettingsCard.vue') return { __esModule: true, default: {} }
    if (name === '../services/cloud') return loaded.load('services/cloud.ts')
    if (name === '../services/models') return loaded.load('services/models.ts')
    if (name === '../api') return { api: settingsApi }
    if (name === '../stores/session') return loaded.load('stores/session.ts')
    if (name === '../exit-guards') return loaded.load('exit-guards.ts')
    if (name === '../components/SecretInput.vue') return { __esModule: true, default: component }
    if (name === '../components/SelectionSlider.vue') return { __esModule: true, default: { render: () => null } }
    if (name === '../components/live/LiveIcon.vue') return { __esModule: true, default: { render: () => null } }
    return require(name)
  }, appModule, appModule.exports)
  const fields = ['oss_access_key_id', 'oss_access_key_secret']
  const root = node('root')
  const originalEventSource = global.EventSource
  global.EventSource = class { addEventListener() {} close() {} }
  const app = renderer.createApp({
    setup() {
      bindings = appModule.exports.default.setup({}, { expose() {}, emit() {} })
      return () => vue.h('section', fields.map(name => vue.h(component, {
        id: name, secretName: name, disabled: bindings.busy.value,
        saved: Boolean(bindings.secrets.value[name]),
        preview: bindings.secretPreviews.value[name] || '',
        modelValue: bindings.secretDrafts.value[name],
        'onUpdate:modelValue': value => { bindings.secretDrafts.value[name] = value },
      })))
    },
  })
  const settle = async () => { for (let i = 0; i < 12; i++) { await Promise.resolve(); await vue.nextTick() } }
  try {
    app.use(pinia); app.mount(root)
    await settle()
    assert.equal(sessionStore.error, '')
    const inputs = root.children[0].children.filter(child => child.type === 'div').map(child => child.children[0].children[0])
    const keys = ['LTAI-example-9012', 'oss-example-3456']
    bindings.config.value.oss_endpoint = 'https://oss-cn-beijing.aliyuncs.com'
    bindings.config.value.oss_bucket = 'demo-bucket'
    for (let i = 0; i < fields.length; i++) {
      inputs[i].props.onFocus()
      inputs[i].props.onInput({ target: { value: keys[i] } })
      await settle()
    }
    await bindings.saveOssSettings(); await settle()
    assert.equal(sessionStore.error, '', 'Saving OSS should not fail')
    assert.deepEqual(inputs.map(input => input.props.value), keys.map(secretPreview), 'OSS keys show preview immediately')
    assert.equal(submissions.length, 2)
    bindings.secretPreviews.value = {}
    await bindings.loadSettings(); await settle()
    assert.deepEqual(inputs.map(input => input.props.value), keys.map(secretPreview), 'Saved keys reload from backend metadata')
    bindings.secretDrafts.value.oss_access_key_id = '  '
    await bindings.saveOssSettings(); await settle()
    assert.equal(submissions.length, 2, 'Blank OSS drafts preserve saved keys')
    console.log('Settings save/reload checks passed (OSS credentials and model hub loading).')
  } finally {
    app.unmount()
    global.EventSource = originalEventSource
  }
}

async function verifyOssTestButtonAndTabs() {
  const all = (el, predicate) => [...(predicate(el) ? [el] : []), ...el.children.flatMap(child => all(child, predicate))]
  const text = el => el.type === 'comment' ? '' : (el.text || '') + el.children.map(text).join('')
  const settle = async () => { for (let i = 0; i < 16; i++) { await Promise.resolve(); await vue.nextTick() } }
  const pending = () => { let resolve; const promise = new Promise(ok => { resolve = ok }); return { promise, resolve } }
  const config = {
    region: 'cn', base_url: '', planner_model: '', image_base_url: '', image_model: '', image_timeout_seconds: 240,
    asr_base_url: '', asr_model: '', asr_timeout_seconds: 300, asr_concurrency: 2,
    oss_endpoint: 'https://oss-cn-beijing.aliyuncs.com', oss_bucket: 'test-bucket', chat_timeout_seconds: 300,
  }
  const ossRequests = []
  let ossRespond = () => ({ ok: true, elapsed_ms: 200, message: 'OSS 上传测试成功' })
  const testApi = async (url, method = 'GET', body) => {
    if (url === '/settings/models' && method === 'GET') {
      return {
        version: 1,
        providers: [],
        assignments: { roughcut: null, finecut: null, asr: null, cover_image: null, publish_copy: null },
        runtime: { chat_timeout_seconds: 300, image_timeout_seconds: 240, asr_timeout_seconds: 300, asr_concurrency: 2 },
        presets: [],
      }
    }
    if (url === '/settings/cloud' && method === 'GET') {
      return { config: { ...config }, secrets: { oss_access_key_id: true, oss_access_key_secret: true }, secret_previews: {} }
    }
    if (url === '/settings/cloud/test-oss' && method === 'POST') {
      ossRequests.push(structuredClone(body)); return ossRespond(body)
    }
    throw new Error(`Unexpected API route: ${url}`)
  }
  const loaded = modules({ [path.resolve(__dirname, '../src/api.ts')]: { api: testApi } })
  const pinia = createPinia(); setActivePinia(pinia)
  const session = loaded.load('stores/session.ts').useSessionStore(pinia)
  session.connected = true
  const source = fs.readFileSync(path.join(__dirname, '../src/views/SettingsView.vue'), 'utf8')
  const compiled = compileScript(parse(source).descriptor, { id: 'settings-oss-test', inlineTemplate: true })
  const code = ts.transpileModule(compiled.content, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
  const result = { exports: {} }
  const vShow = {
    beforeMount(element, { value }) { element.props.style = { ...element.props.style, display: value ? '' : 'none' } },
    updated(element, { value }) { element.props.style = { ...element.props.style, display: value ? '' : 'none' } },
  }
  new Function('require', 'module', 'exports', code)(name => {
    if (name === 'vue') return { ...vue, vModelText: {}, vShow }
    if (name === 'vue-router') return { useRoute: () => ({ query: {} }) }
    if (name === '../components/models/ModelProvidersCard.vue') return { __esModule: true, default: { render: () => null } }
    if (name === '../components/models/ModelAssignmentsCard.vue') return { __esModule: true, default: { render: () => null } }
    if (name === '../components/product/ProductPlatformLoginCard.vue' || name === '../components/product/DaduoduoSettingsCard.vue') return { __esModule: true, default: {} }
    if (name === '../components/product/XingdongliSettingsCard.vue') return { __esModule: true, default: {} }
    if (name === '../components/finecut/FinecutCloudSettingsCard.vue') return { __esModule: true, default: { render: () => null } }
    if (name === '../services/cloud') return loaded.load('services/cloud.ts')
    if (name === '../services/models') return loaded.load('services/models.ts')
    if (name === '../api') return { api: testApi }
    if (name === '../stores/session') return loaded.load('stores/session.ts')
    if (name === '../exit-guards') return loaded.load('exit-guards.ts')
    if (name === '../components/SecretInput.vue') return { __esModule: true, default: component }
    if (name === '../components/SelectionSlider.vue') return { __esModule: true, default: { render: () => null } }
    if (name === '../components/live/LiveIcon.vue') return { __esModule: true, default: { render: () => null } }
    return require(name)
  }, result, result.exports)
  const root = node('root'), app = renderer.createApp(result.exports.default)
  let unmounted = false
  try {
    app.use(pinia); app.mount(root); await settle()
    assert.deepEqual(
      all(root, el => el.props.role === 'tab').map(el => text(el).trim()),
      ['模型服务商', '默认模型', 'OSS 存储', '智能精剪', '抖音登录', '平台'],
    )
    const ossPanel = all(root, el => el.props.id === 'settings-panel-oss')[0]
    const ossForms = all(ossPanel, el => el.type === 'form')
    assert.equal(ossForms.length, 1, 'OSS fields share one form without nested secret forms')
    const ossSaveButtons = all(ossPanel, el => el.type === 'button' && text(el).trim().startsWith('保存'))
    assert.equal(ossSaveButtons.length, 1, 'OSS has one save button for all configuration')
    assert.equal(text(ossSaveButtons[0]).trim(), '保存 OSS 配置')
    const ossButton = all(ossPanel, el => el.type === 'button' && text(el).trim() === '测试 OSS')[0]
    assert.ok(ossButton, 'OSS card renders its test button')
    assert.equal(ossRequests.length, 0, 'Opening settings does not submit an OSS test')
    await ossButton.props.onClick(); await settle()
    assert.deepEqual(ossRequests[0], { config: { oss_endpoint: config.oss_endpoint, oss_bucket: config.oss_bucket }, access_key_id: '', access_key_secret: '' })
    assert.ok(text(ossPanel).includes('OSS 上传测试成功'))
    const ossBucket = all(ossPanel, el => el.props.id === 'oss-bucket')[0]
    ossBucket.props['onUpdate:modelValue']('draft-bucket'); await settle()
    assert.ok(!text(ossPanel).includes('OSS 上传测试成功'), 'Editing OSS configuration clears its old result')
    const ossKey = all(ossPanel, el => el.type === 'input' && el.props.id === 'oss_access_key_secret')[0]
    ossKey.props.onInput({ target: { value: 'draft-oss-secret' } }); await settle()
    const ossDelayed = pending(); ossRespond = () => ossDelayed.promise
    const ossRun = ossButton.props.onClick(); await settle()
    assert.equal(ossButton.props.disabled, true)
    assert.equal(ossSaveButtons[0].props.disabled, true)
    assert.equal(session.busy, false, 'OSS test does not lock other settings cards')
    ossBucket.props['onUpdate:modelValue']('new-bucket'); await settle()
    ossDelayed.resolve({ ok: true, elapsed_ms: 2, message: 'stale-oss-success' })
    await ossRun; await settle()
    assert.ok(!text(ossPanel).includes('stale-oss-success'))
    ossRespond = () => ({ ok: false, elapsed_ms: 30000, message: 'OSS 测试超时（30 秒）' })
    await ossButton.props.onClick(); await settle()
    assert.ok(all(ossPanel, el => el.props.role === 'alert').some(el => text(el).includes('超时')))
    assert.equal(ossButton.props.disabled, false, 'OSS failure allows explicit retry')
    assert.equal(ossKey.props.value, 'draft-oss-secret', 'Testing preserves replacement secret')
    console.log('Cloud settings tabs and OSS test checks passed.')
  } finally { if (!unmounted) app.unmount() }
}

async function main() {
  await verify()
  await verifySettings()
  await verifyOssTestButtonAndTabs()
}
main().catch(error => { console.error(error); process.exitCode = 1 })
