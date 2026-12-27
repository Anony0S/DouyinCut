const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vue = require('vue')
const ts = require('typescript')
const { parse, compileScript } = require('vue/compiler-sfc')
const { modules } = require('./test-modules.cjs')
const { assertNoRecording, updateCommand } = modules().load('services/updates.ts')

// Test production script + template with a minimal renderer and controlled I/O.
const node = type => ({ type, props: {}, children: [], parent: null, text: '' })
const renderer = vue.createRenderer({
  createElement: node, createComment: node,
  insertStaticContent(html, parent, anchor) {
    const el = Object.assign(node('static'), { text: html, parent })
    const index = parent.children.indexOf(anchor)
    parent.children.splice(index < 0 ? parent.children.length : index, 0, el)
    return [el, el]
  },
  createText: text => Object.assign(node('text'), { text }),
  setText: (el, text) => { el.text = text }, setElementText: (el, text) => { el.text = text },
  patchProp: (el, key, old, value) => { el.props[key] = value },
  insert(el, parent, anchor) { const i = parent.children.indexOf(anchor); parent.children.splice(i < 0 ? parent.children.length : i, 0, el); el.parent = parent },
  remove(el) { if (el.parent) el.parent.children.splice(el.parent.children.indexOf(el), 1); el.parent = null },
  parentNode: el => el.parent, nextSibling: el => el.parent?.children[el.parent.children.indexOf(el) + 1],
})
const all = (root, predicate) => [...(predicate(root) ? [root] : []), ...root.children.flatMap(child => all(child, predicate))]
const text = root => root.text + root.children.map(text).join('')
const button = (root, label) => all(root, el => el.type === 'button' && text(el).trim() === label)[0]
const settle = async () => { for (let i = 0; i < 20; i++) { await Promise.resolve(); await vue.nextTick() } }
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r }); return { promise, resolve } }
const empty = { render: () => null }
let timers = new Map(), timerId = 0
const setTimer = callback => { timers.set(++timerId, callback); return timerId }
const clearTimer = id => timers.delete(id)
const sidebarViewport = Object.assign(new EventTarget(), { matches: false })
global.document = Object.assign(new EventTarget(), { hidden: false })
global.window = Object.assign(new EventTarget(), {
  innerWidth: 1440, innerHeight: 810,
  setTimeout: setTimer, clearTimeout: clearTimer,
  matchMedia(query) {
    assert.equal(query, '(max-width: 1480px)')
    return sidebarViewport
  },
})
function compile(relative, mocks, development = false) {
  let source = fs.readFileSync(path.resolve(__dirname, '../src', relative), 'utf8')
  source = compileScript(parse(source).descriptor, { id: relative, inlineTemplate: true }).content
    .replaceAll('import.meta.env.DEV', String(development))
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
  const module = { exports: {} }
  new Function('require', 'module', 'exports', '__APP_VERSION__', 'setTimeout', 'clearTimeout', code)(
    name => name === 'vue' ? { ...vue, Transition: vue.BaseTransition } : mocks[name] || (() => { throw new Error(`Missing mock ${name}`) })(),
    module, module.exports, '0.2.137', setTimer, clearTimer)
  return module.exports.default
}
async function mount(component) {
  const root = node('root'), app = renderer.createApp(component)
  app.mount(root); await settle()
  return { root, app }
}
async function click(root, label) {
  const el = button(root, label); assert.ok(el, `Expected ${label}`); assert.ok(!el.props.disabled, `${label} enabled`)
  el.props.onClick(); await settle()
}
async function tickStatus() {
  const next = [...timers.entries()][0]; assert.ok(next, 'Status polling scheduled')
  timers.delete(next[0]); await next[1](); await settle()
}

async function verifyUpdateRow() {
  const commands = [], events = []
  const notes = [
    '## 修复',
    '- **直播监控**支持 `最近讲解`。',
    '- [参考链接](https://example.com) ![图片说明](https://example.com/image.png)',
    '',
    '<script>unsafe</script>',
  ].join('\n')
  let status = {
    automatic: true,
    incremental: true,
    changedFiles: 0,
    fullBytes: 850 * 1024 * 1024,
    phase: 'idle',
    currentVersion: '0.2.137',
    latestVersion: null,
    hasUpdate: false,
    notes: '',
    downloadedBytes: 0,
    totalBytes: 0,
    downloadSpeedBps: 0,
    planReady: false,
    message: '',
  }, pending = null
  const internals = { async invoke(command, args) {
    assert.equal(this, internals, 'Preserves the native bridge receiver')
    commands.push(command)
    if (command === 'set_automatic_updates') status.automatic = args.enabled
    if (command === 'download_full_update') {
      status = { ...status, incremental: false, planReady: true, totalBytes: status.fullBytes, downloadedBytes: 0, phase: 'downloading', message: '正在下载完整安装包…' }
    }
    if (command === 'get_update_status') return pending ? pending.promise : { ...status }
    if (command === 'check_for_update') status = { ...status, phase: 'available', latestVersion: '0.3.0', hasUpdate: true, notes, message: '发现新版本' }
    if (command === 'download_update') {
      status = {
        ...status,
        phase: 'downloading',
        planReady: true,
        changedFiles: 3,
        totalBytes: 10 * 1024 * 1024,
        downloadedBytes: Math.round(2.5 * 1024 * 1024),
        downloadSpeedBps: Math.round(4.2 * 1024 * 1024),
        message: '下载中',
      }
    }
    if (command === 'cancel_update_download') status = { ...status, phase: 'available', downloadSpeedBps: 0, message: '下载已取消' }
  } }
  window.__TAURI_INTERNALS__ = internals
  const loaded = modules()
  const service = loaded.load('services/updates.ts')
  const shared = loaded.load('composables/useUpdateStatus.ts')
  shared.resetSharedUpdateStatusForTests()
  const mocks = {
    '../services/updates': service,
    '../composables/useUpdateStatus': shared,
    'markdown-it': { default: require('markdown-it') },
  }
  const component = compile('components/SoftwareUpdate.vue', mocks)
  const handler = () => events.push('install-request')
  window.addEventListener('douyincut-update-request', handler)
  let mounted = await mount(component)
  assert.deepEqual(commands, ['get_update_status'], 'Opening settings does not auto-check GitHub')
  assert.equal(timers.size, 0, 'Idle phase does not schedule continuous polling')
  assert.ok(!text(mounted.root).includes('安装前确认'), 'Static pre-install notice block is removed')
  const toggle = all(mounted.root, el => el.props.role === 'switch')[0]
  assert.equal(toggle.props['aria-checked'], true)
  await toggle.props.onClick()
  await settle()
  assert.equal(status.automatic, false)
  assert.equal(toggle.props['aria-checked'], false)
  await click(mounted.root, '检查更新')
  assert.equal(timers.size, 0, 'Available phase stops polling')
  assert.ok(button(mounted.root, '下载 v0.3.0'))
  assert.ok(text(mounted.root).includes('支持增量更新，将按需下载变动文件'))
  const detailsEl = () => all(mounted.root, el => el.type === 'details')[0]
  assert.equal(detailsEl().props.open, true, 'Release notes expand by default when an update is available')
  // User collapsing release notes stays collapsed across status refreshes of the same version.
  detailsEl().props.onToggle({ target: { open: false } })
  await settle()
  assert.equal(detailsEl().props.open, false)
  const renderedNotes = all(mounted.root, el => typeof el.props.innerHTML === 'string')[0]?.props.innerHTML
  assert.match(renderedNotes, /<h2>修复<\/h2>\s*<ul>/)
  assert.match(renderedNotes, /<strong>直播监控<\/strong>支持 <code>最近讲解<\/code>/)
  assert.match(renderedNotes, /参考链接 图片说明/)
  assert.match(renderedNotes, /&lt;script&gt;unsafe&lt;\/script&gt;/)
  assert.doesNotMatch(renderedNotes, /<(?:script|a|img)\b/i, 'Release notes cannot execute HTML, navigate or load images')
  await click(mounted.root, '下载 v0.3.0')
  assert.ok(text(mounted.root).includes('25%'))
  assert.ok(text(mounted.root).includes('4.2 MB/s'), 'Live download speed is shown during downloading')
  assert.ok(text(mounted.root).includes('增量更新 · 需下载 10.0 MB（3 项变更）'))
  assert.equal(detailsEl().props.open, false, 'Manual collapse survives status refresh for same version')
  assert.equal(button(mounted.root, '检查更新').props.disabled, true)
  assert.ok(timers.size > 0, 'Active download schedules polling')
  await tickStatus()
  await click(mounted.root, '取消下载')
  assert.ok(text(mounted.root).includes('下载已取消'))
  assert.equal(timers.size, 0, 'Cancelling download stops polling')
  // Native stage-change event wakes idle UI even without continuous polling.
  const cancelled = { ...status }
  status = { ...status, phase: 'ready', incremental: true, downloadedBytes: status.totalBytes, downloadSpeedBps: 0, message: '增量已校验' }
  window.dispatchEvent(new Event('douyincut-update-status-changed'))
  await settle()
  assert.ok(!button(mounted.root, '下载完整安装包'))
  assert.ok(!button(mounted.root, '取消下载'))
  assert.equal(button(mounted.root, '检查更新').props.disabled, true)
  assert.ok(button(mounted.root, '退出并安装'))
  assert.ok(!commands.includes('download_full_update'))
  assert.equal(timers.size, 0, 'Ready state does not poll')
  status = cancelled
  window.dispatchEvent(new Event('douyincut-update-status-changed'))
  await settle()
  await click(mounted.root, '下载完整安装包')
  assert.equal(status.incremental, false)
  assert.ok(text(mounted.root).includes('完整安装包 · 850.0 MB'))
  status = { ...status, phase: 'ready', downloadedBytes: status.totalBytes, downloadSpeedBps: 0, message: '校验完成' }
  await tickStatus()
  assert.equal(button(mounted.root, '检查更新').props.disabled, true, 'Ready updates survive offline use')
  await click(mounted.root, '退出并安装')
  assert.deepEqual(events, ['install-request'])
  assert.ok(!commands.includes('install_update'), 'The row must use the global exit guard, not install directly')
  mounted.app.unmount(); assert.equal(timers.size, 0)
  shared.resetSharedUpdateStatusForTests()
  mounted = await mount(component)
  assert.ok(button(mounted.root, '退出并安装'), 'Native ready state survives page navigation')
  // Late async response after unmount cannot restart polling even if it returns downloading.
  pending = deferred()
  window.dispatchEvent(new Event('douyincut-update-status-changed'))
  await settle()
  mounted.app.unmount()
  pending.resolve({ ...status, phase: 'downloading' })
  await settle()
  assert.equal(timers.size, 0, 'Late responses cannot restart polling after unmount')
  pending = null
  shared.resetSharedUpdateStatusForTests()
  mounted = await mount(compile('components/SoftwareUpdate.vue', mocks, true))
  assert.equal(button(mounted.root, '退出并安装').props.disabled, true, 'Development cannot install')
  mounted.app.unmount(); window.removeEventListener('douyincut-update-request', handler)
  shared.resetSharedUpdateStatusForTests()
  delete window.__TAURI_INTERNALS__
  await assert.rejects(updateCommand('check_for_update'), /Windows 桌面/)
}

async function verifyExitCoordination() {
  let monitors = [], summaryError = false, nativeError = false, monitorReads = 0
  const native = [], reports = []
  let sizeMatches = true
  const session = vue.reactive({ busy: false, connected: true, activeJobs: 0, settingsModalOpen: false, hasUpdateAvailable: false, openSettings() { this.settingsModalOpen = true }, closeSettings() { this.settingsModalOpen = false }, error: '', errorRevision: 0, message: '', report: cause => reports.push(String(cause)) })
  const project = vue.reactive({ savedDraft: '', planDirty: false, assetId: null, currentDraft: () => ({}) })
  const mocks = {
    pinia: { storeToRefs: vue.toRefs },
    'vue-router': { RouterView: empty, useRoute: () => ({ name: 'local-settings' }), useRouter: () => ({}) },
    './stores/session': { useSessionStore: () => session }, './stores/project': { useProjectStore: () => project },
    './stores/jobs': { useJobsStore: () => ({}) },
    './floating-island': {
      notifyFloatingIslandRefresh: async () => {},
      takePendingNotificationNavigation: async () => null,
    },
    './composables/useUpdateStatus': {
      useUpdateStatus: () => ({
        status: vue.ref(null),
        error: vue.ref(''),
        commandBusy: vue.ref(false),
        refresh: async () => null,
        perform: async () => {},
      }),
    },
    './workspace': { createWorkspace: () => ({ start() {}, stop() {} }), provideWorkspace() {} },
    './composables/useVideoImport': { provideVideoImport: () => ({ fileInput: vue.ref(null), selectFile() {} }) },
    './components/live/LiveIcon.vue': { default: empty },
    './components/SelectionSlider.vue': { default: empty },
    './window-preferences': { matchesMainWindowSize: async () => sizeMatches },
    './components/WindowTitlebar.vue': { default: empty },
    './components/ActivityIsland.vue': { default: empty },
    './components/UnifiedSettingsModal.vue': { default: empty },
    './components/finecut/FinecutSkillsManagerModal.vue': { default: empty },
    './components/ui/AppModal.vue': {
      default: {
        props: ['open', 'title', 'description'],
        render() {
          if (!this.open) return null
          return vue.h('section', { role: 'dialog' }, [
            this.title ? vue.h('h2', this.title) : null,
            this.description ? vue.h('p', this.description) : null,
            this.$slots.default?.(),
            this.$slots.footer?.(),
          ])
        },
      },
    },
    './views/WorkspaceView.vue': { default: empty },
    './views/FinecutView.vue': { default: empty },
    './appearance': { activityPreferences: vue.ref({ enabled: true }), appearanceReady: vue.ref(true) },
    './exit-guards': { hasUnsavedChanges: () => false },
    './services/jobs': { jobsApi: { summary: async () => { if (summaryError) throw new Error('summary unavailable'); return { active: 125 } }, list: async () => [] } },
    './api': { api: async () => { monitorReads++; return monitors } },
    './services/updates': { assertNoRecording },
  }
  let nativePhase = 'ready'
  window.__TAURI_INTERNALS__ = { async invoke(command) {
    if (command === 'get_update_status') return { phase: nativePhase }
    native.push(command)
    assert.equal(nativePhase, 'ready')
    nativePhase = 'installing'
    if (nativeError) {
      nativePhase = nativeError === 'invalid' ? 'error' : 'ready'
      throw new Error('installer refused')
    }
  } }
  const mounted = await mount(compile('App.vue', mocks))
  const sidebarToggle = () => all(mounted.root, el => el.props['aria-controls'] === 'sidebar-navigation')[0]
  const tooltipLabels = () => all(mounted.root, el => el.props['data-tip']).map(el => el.props['data-tip'])
  assert.equal(sidebarToggle().props['aria-expanded'], true)
  assert.deepEqual(tooltipLabels(), [])
  assert.ok(!text(mounted.root).includes('工作空间'))
  assert.equal(all(mounted.root, el => el.props.id === 'sidebar-navigation')[0].props['aria-label'], '主导航')
  const captions = () => all(mounted.root, el => el.props.class === 'sidebar-caption')
  const labels = captions()
  assert.equal(labels.length, 7)
  assert.ok(labels.every(label => !label.props['aria-hidden']))
  sidebarToggle().props.onClick(); await settle()
  assert.equal(sidebarToggle().props['aria-expanded'], false)
  assert.deepEqual(tooltipLabels(), ['直播监控', '智能粗剪', '智能精剪', '视频项目', '抖音发布', '运行日志', '设置'])
  assert.ok(labels.every((label, index) => label === captions()[index] && label.props['aria-hidden']),
    'Collapsing keeps the same label nodes for the fade transition')
  const workspaceLink = all(mounted.root, el => el.props['aria-label'] === '智能粗剪')[0]
  assert.equal(workspaceLink.props.disabled, false)
  const settingsBtn = all(mounted.root, el => el.props['aria-label'] === '设置')[0]
  assert.ok(settingsBtn, 'Collapsed sidebar exposes 设置 button in footer')
  settingsBtn.props.onClick(); await settle()
  assert.equal(session.settingsModalOpen, true)
  session.settingsModalOpen = false; await settle()
  sidebarToggle().props.onClick(); await settle()
  assert.equal(sidebarToggle().props['aria-expanded'], true)
  const expanded = () => sidebarToggle().props['aria-expanded']
  const instant = () => all(mounted.root, el => el.props.class?.includes('sidebar-instant')).length > 0
  const resize = async width => {
    const matches = width <= 1480
    window.innerWidth = width
    if (matches !== sidebarViewport.matches) {
      sidebarViewport.matches = matches
      sidebarViewport.dispatchEvent(Object.assign(new Event('change'), { matches }))
    }
    window.dispatchEvent(new Event('resize'))
    await settle()
  }
  const setHidden = async hidden => {
    document.hidden = hidden
    document.dispatchEvent(new Event('visibilitychange'))
    await settle()
  }
  const settleSize = async () => {
    assert.equal(timers.size, 1, 'Only the last viewport change is pending')
    const [id, callback] = timers.entries().next().value
    timers.delete(id)
    callback()
    await settle()
  }
  await resize(950)
  assert.equal(expanded(), true, 'A transient narrow size must not start closing the sidebar')
  await resize(1600)
  assert.equal(timers.size, 0)
  await resize(0)
  assert.equal(timers.size, 0, 'Ignore zero size even before the hidden event')
  await setHidden(true)
  await resize(960)
  assert.equal(expanded(), true)
  await setHidden(false)
  await resize(1600)
  await settleSize()
  assert.equal(expanded(), true, 'Minimize and restore stays expanded')

  window.dispatchEvent(new Event('douyincut-window-hiding'))
  await resize(960)
  window.dispatchEvent(new Event('douyincut-window-restored'))
  await settleSize()
  assert.equal(expanded(), true, 'Do not collapse during the first native restore stage')
  await resize(1600)
  await settleSize()
  assert.equal(expanded(), true)

  sidebarToggle().props.onClick(); await settle()
  assert.equal(instant(), false, 'Manual toggles still animate')
  await setHidden(true)
  await resize(900)
  await setHidden(false)
  await resize(1600)
  await settleSize()
  assert.equal(expanded(), false, 'Restoring from tray preserves manual collapse')

  await setHidden(true)
  await resize(1480)
  await setHidden(false)
  await settleSize()
  assert.equal(instant(), true, 'Restore to a different breakpoint without a slide')
  await resize(1481)
  await settleSize()
  assert.equal(expanded(), true)
  assert.equal(instant(), false, 'Normal breakpoint changes still animate')
  await resize(1480)
  await settleSize()
  assert.equal(expanded(), false)
  sidebarToggle().props.onClick(); await settle()
  await resize(0)
  await resize(1024)
  await settleSize()
  assert.equal(expanded(), true, 'Manual expansion survives narrow viewport restoration')
  await resize(1600)
  await settleSize()
  // WebView2 can remain visible and nonzero for longer than the debounce while minimized.
  sidebarToggle().props.onClick(); await settle()
  assert.equal(expanded(), false)
  for (const [hide, show] of [['blur', 'focus'], ['douyincut-window-hiding', 'douyincut-window-restored']]) {
    window.dispatchEvent(new Event(hide))
    await resize(960)
    assert.equal(timers.size, 0, 'Suspended windows must not queue a layout change')
    sizeMatches = false
    window.dispatchEvent(new Event(show))
    await settleSize()
    assert.equal(expanded(), false)
    sizeMatches = true
    await resize(1600)
    await settleSize()
    assert.equal(expanded(), false, 'Restore preserves the manual collapse after a long intermediate size')
    assert.equal(instant(), true)
  }
  window.dispatchEvent(new Event('douyincut-window-hiding'))
  await resize(960)
  window.dispatchEvent(new Event('douyincut-window-restored'))
  await settleSize()
  assert.equal(expanded(), false)
  await resize(1600)
  await settleSize()
  assert.equal(expanded(), false, 'A two-stage native restore cannot expand a manually collapsed sidebar')

  const pendingSize = deferred()
  sizeMatches = pendingSize.promise
  await resize(960)
  await settleSize()
  window.dispatchEvent(new Event('blur'))
  pendingSize.resolve(true)
  await settle()
  sizeMatches = true
  await resize(1600)
  window.dispatchEvent(new Event('focus'))
  await settleSize()
  assert.equal(expanded(), false, 'Stale native result cannot change the last accepted width')
  sidebarToggle().props.onClick(); await settle()
  assert.equal(expanded(), true)
  assert.equal(instant(), false)
  const request = async () => { window.dispatchEvent(new Event('douyincut-update-request')); await settle() }
  const recording = { record_requested: false, sessions: [{ status: 'recording' }] }
  project.planDirty = true
  await request()
  assert.ok(button(mounted.root, '返回保存')); assert.equal(monitorReads, 0)
  await click(mounted.root, '返回保存'); assert.equal(project.planDirty, true)
  await request(); await click(mounted.root, '放弃并继续更新')
  assert.ok(text(mounted.root).includes('125 项后台任务'), 'Uses full summary count rather than first page')
  await click(mounted.root, '继续使用'); assert.deepEqual(native, [])
  project.planDirty = false; monitors = [recording]
  await request(); assert.ok(reports.at(-1).includes('请先')); assert.deepEqual(native, [])
  monitors = [{ record_requested: true, sessions: [] }]
  await request(); assert.ok(reports.at(-1).includes('请先')); assert.deepEqual(native, [])
  monitors = []; summaryError = true
  await request(); assert.ok(reports.at(-1).includes('summary unavailable')); assert.deepEqual(native, [])
  summaryError = false
  await request(); monitors = [recording]
  await click(mounted.root, '退出并安装'); assert.deepEqual(native, [], 'Rechecks recording immediately before install')
  await click(mounted.root, '继续使用'); monitors = []; nativeError = true
  await request(); await click(mounted.root, '退出并安装')
  assert.deepEqual(native, ['install_update']); assert.ok(button(mounted.root, '退出并安装'), 'Failed launch leaves a retry prompt')
  nativeError = 'invalid'
  await click(mounted.root, '退出并安装')
  assert.equal(nativePhase, 'error')
  assert.ok(!button(mounted.root, '退出并安装'), 'Invalid files require a fresh download')
  nativePhase = 'ready'
  nativeError = true
  await request(); await click(mounted.root, '退出并安装')
  nativeError = false
  await click(mounted.root, '退出并安装')
  assert.equal(nativePhase, 'installing')
  assert.deepEqual(native, Array(4).fill('install_update'))
  assert.ok(!native.includes('complete_exit'), 'Update uses the installation handoff')
  mounted.app.unmount(); assert.equal(timers.size, 0)
  sidebarViewport.matches = true
  window.innerWidth = 1024
  const narrow = await mount(compile('App.vue', mocks))
  assert.equal(all(narrow.root, el => el.props['aria-controls'] === 'sidebar-navigation')[0].props['aria-expanded'], false)
  window.innerWidth = 1440
  sidebarViewport.matches = false
  sidebarViewport.dispatchEvent(new Event('change'))
  assert.equal(timers.size, 1)
  narrow.app.unmount()
  assert.equal(timers.size, 0, 'Unmount cancels a pending sidebar check')
}

;(async () => {
  assert.doesNotThrow(() => assertNoRecording([{ record_requested: false, sessions: [{ status: 'ended' }] }]))
  await verifyUpdateRow()
  await verifyExitCoordination()
  console.log('Update behavior passed: check/download/cancel/progress, route lifetime, sidebar resize and restoration, drafts, recording, tasks and confirmed installation.')
})().catch(error => { console.error(error); process.exitCode = 1 })
