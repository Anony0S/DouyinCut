const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vue = require('vue')
const ts = require('typescript')
const { parse, compileScript } = require('vue/compiler-sfc')
const { createPinia, setActivePinia } = require('pinia')

// Mount the real log page; substitute only the network, the clipboard, timers and document visibility.
const src = path.resolve(__dirname, '../src')
const polls = new Set()
const originalSetInterval = global.setInterval, originalClearInterval = global.clearInterval
global.setInterval = callback => { polls.add(callback); return callback }
global.clearInterval = callback => { polls.delete(callback) }

const job = `job_${'a'.repeat(32)}`, clipId = `product_clip_${'b'.repeat(32)}`, liveSession = `session_${'c'.repeat(32)}`
const file = (category, name, extra = {}) => ({ category, name, size: 2048, modified: 1792700000, group: null, group_type: null, job_kind: null, product_name: null, monitor_name: null, session_started: null, session_status: null, ...extra })
let files, contents, requests, clearResult, failList, opened, copied
function reset() {
  files = [
    file('runtime', 'desktop-runtime.log'),
    file('live', `${liveSession}.log`, { group: 'live_1', group_type: 'live_session', monitor_name: '米妮mini', session_started: 1792700000, session_status: 'failed' }),
    file('task', `${job}-10.log`, { group: job, group_type: 'job', job_kind: 'export' }),
    file('task', `${job}-2.log`, { group: job, group_type: 'job', job_kind: 'export' }),
    file('task', `${job}-concat.log`, { group: job, group_type: 'job', job_kind: 'export' }),
    file('task', `product-clip-${clipId}-h264_amf.log`, { group: clipId, group_type: 'product_clip', product_name: '针织开衫' }),
  ]
  contents = {
    'runtime/desktop-runtime.log': [
      '2026-11-11 10:00:00 INFO     [worker] douyincut.worker: 任务开始',
      '2026-11-11 10:00:01 ERROR    [worker] douyincut.worker: job failed: ProviderError',
      'Traceback (most recent call last):',
      '  File "worker.py", line 1, in run',
      '2026-11-11 10:00:02 WARNING  [live_monitor] app.live_monitoring.notifications: 无法发送提醒',
      '2026-11-11 10:00:03 INFO     [api] douyincut.runtime: api 已启动',
    ].join('\n') + '\n',
    [`live/${liveSession}.log`]: "[https @ 0x1] Opening '<stream-url>' for reading\n[extract_extradata @ 0x1] Failed to parse header of NALU (type 50)\n[in#0/hls] skipping 2 segments ahead\n",
    [`task/${job}-2.log`]: '[h264 @ 000001] Missing reference picture\n',
  }
  requests = []; clearResult = { runtime_cleared: true, deleted_files: 3, retained_files: 1, bytes_reclaimed: 4096 }
  failList = false; opened = []; copied = []
}
const api = async (url, method = 'GET', body) => {
  requests.push(`${method} ${url}`)
  if (url === '/logs' && method === 'GET') {
    if (failList) throw new Error('本地服务不可用')
    return { files: structuredClone(files), runtime_available: true }
  }
  if (url === '/logs' && method === 'DELETE') { files = files.slice(1, 2); return clearResult }
  if (url === '/logs/open') { opened.push(body); return { opened: true } }
  const read = /^\/logs\/(runtime|live|task)\/([^?]+)(?:\?after=(\d+))?$/.exec(url)
  if (read) {
    const text = contents[`${read[1]}/${decodeURIComponent(read[2])}`]
    if (text === undefined) throw new Error('找不到对应记录')
    if (read[3] === undefined) return { text, start: 0, next: text.length, size: text.length, truncated: false, reset: false }
    const after = Number(read[3])
    if (after > text.length) return { text, start: 0, next: text.length, size: text.length, truncated: false, reset: true }
    return { text: text.slice(after), start: after, next: text.length, size: text.length, truncated: false, reset: false }
  }
  throw new Error(`Unexpected request: ${method} ${url}`)
}
const overrides = new Map([
  [path.join(src, 'api.ts'), { api }],
  [path.join(src, 'clipboard.ts'), { writeClipboard: async value => { copied.push(value) } }],
  [path.join(src, 'components/live/LiveIcon.vue'), { __esModule: true, default: { render: () => null } }],
])
const cache = new Map()
function load(target) {
  target = path.resolve(target)
  if (overrides.has(target)) return overrides.get(target)
  if (cache.has(target)) return cache.get(target).exports
  if (target.endsWith('.css')) return {}
  let source = fs.readFileSync(target, 'utf8')
  if (target.endsWith('.vue')) source = compileScript(parse(source).descriptor, { id: target, inlineTemplate: true }).content
  const result = { exports: {} }; cache.set(target, result)
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
  new Function('require', 'module', 'exports', code)(name => {
    if (name === 'vue') return { ...vue, Transition: vue.BaseTransition, vModelText: {}, vModelCheckbox: {} }
    if (!name.startsWith('.')) return require(name)
    const dep = path.resolve(path.dirname(target), name)
    return load(path.extname(dep) ? dep : `${dep}.ts`)
  }, result, result.exports)
  return result.exports
}
const keydownListeners = new Set()
global.window = {
  innerWidth: 1200,
  innerHeight: 800,
  addEventListener(type, listener) { if (type === 'keydown') keydownListeners.add(listener) },
  removeEventListener(type, listener) { if (type === 'keydown') keydownListeners.delete(listener) },
}
const visibilityListeners = new Set()
global.document = {
  hidden: false,
  addEventListener(type, listener) { if (type === 'visibilitychange') visibilityListeners.add(listener) },
  removeEventListener(type, listener) { if (type === 'visibilitychange') visibilityListeners.delete(listener) },
}
global.ResizeObserver = class { observe() {} disconnect() {} }
const node = type => {
  const el = {
    type, props: {}, style: {}, children: [], parent: null, text: '', scrollTop: 0, scrollHeight: 1000, clientHeight: 400,
    getBoundingClientRect: () => ({ left: 40, right: 90, top: 120, bottom: 150 }),
    focus() {},
    select() {},
    querySelector() { return null },
    querySelectorAll() { return [] },
    contains(target) { return target === el || el.children.some(child => child.contains(target)) },
  }
  return el
}
const body = node('body')
const remove = el => {
  if (el.parent) el.parent.children.splice(el.parent.children.indexOf(el), 1)
  el.parent = null
}
const renderer = vue.createRenderer({
  createElement: node, createComment: () => node('comment'), createText: text => Object.assign(node('text'), { text }),
  setText: (el, text) => { el.text = text }, setElementText: (el, text) => { el.text = text },
  patchProp: (el, key, old, value) => { el.props[key] = value },
  insert(el, parent, anchor) { remove(el); const i = parent.children.indexOf(anchor); parent.children.splice(i < 0 ? parent.children.length : i, 0, el); el.parent = parent },
  remove,
  parentNode: el => el.parent, nextSibling: el => el.parent?.children[el.parent.children.indexOf(el) + 1], querySelector: () => body,
})
const all = (el, predicate) => [...(predicate(el) ? [el] : []), ...el.children.flatMap(child => all(child, predicate))]
const text = el => el.text + el.children.map(text).join('')
const hasClass = (el, name) => String(el.props.class || '').split(/\s+/).includes(name)
const settle = async () => { for (let i = 0; i < 16; i++) { await Promise.resolve(); await vue.nextTick() } }
const click = async el => {
  assert.ok(el, 'button exists')
  assert.ok(!el.props.disabled, 'button is enabled')
  await el.props.onClick({ currentTarget: el, target: el, stopPropagation() {} })
  await settle()
}
const button = (root, label) => all(root, el => el.type === 'button' && text(el).trim().startsWith(label))[0]
const logRows = root => all(root, el => hasClass(el, 'logs-line'))
const lineMessages = root => logRows(root).map(row => {
  const cells = all(row, el => hasClass(el, 'logs-msg') || hasClass(el, 'logs-raw'))
  return cells.map(text).join('')
})
const fileButtons = root => all(root, el => el.type === 'button' && hasClass(el, 'logs-file'))
const setModel = async (input, value) => { await input.props['onUpdate:modelValue'](value); await settle() }
const viewer = root => all(root, el => hasClass(el, 'logs-content'))[0]

async function mount() {
  const pinia = createPinia(); setActivePinia(pinia)
  const root = node('root')
  const page = load(path.join(src, 'views/LogsView.vue')).default
  const shown = vue.ref(true)
  const app = renderer.createApp({ render: () => vue.h(vue.KeepAlive, null, () => shown.value ? vue.h(page) : null) })
  app.use(pinia); app.mount(root); await settle()
  return { root, app, shown, session: load(path.join(src, 'stores/session.ts')).useSessionStore(pinia) }
}

function verifyPresentation() {
  const { classifyLines, countErrorRecords, availableRoles, splitLogText, appendChunk, groupTaskLogs, fileLabel } = load(path.join(src, 'logPresentation.ts'))
  const legacy = classifyLines('ERROR:    Exception in ASGI application\n  + frame\nTraceback (most recent call last):\n')
  assert.deepEqual(legacy.map(line => line.level), ['error', 'error', 'error'], 'lines written before the shared format are still recognised as errors')
  assert.equal(countErrorRecords(legacy), 1, 'consecutive unformatted error lines count as one error record')

  const parsed = classifyLines([
    '2026-11-11 10:00:00 INFO     [api] app.api: ok',
    'plain continuation',
    '2026-11-11 10:00:01 ERROR    [worker] app.worker: boom',
    'Traceback (most recent call last):',
    'ValueError: bad input',
  ].join('\n') + '\n')
  assert.deepEqual(parsed.map(line => line.level), ['info', 'info', 'error', 'error', 'error'])
  assert.equal(parsed[0].structured, true)
  assert.equal(parsed[0].time, '10:00:00')
  assert.equal(parsed[0].role, 'api')
  assert.equal(parsed[1].continuation, true)
  assert.equal(parsed[1].role, 'api', 'continuation lines inherit parent role')
  assert.equal(parsed[4].tracebackFinal, true, 'final exception line is marked for emphasis')
  assert.equal(countErrorRecords(parsed), 1)
  assert.deepEqual(availableRoles(parsed), ['api', 'worker'])

  const counter = { count: 0 }
  const ffSegments = splitLogText("[https @ 0x1] Opening '<stream-url>' failed", 'failed', { formatFfmpeg: true, counter })
  assert.deepEqual(ffSegments.map(s => s.kind), ['ff-tag', 'plain', 'redacted', 'plain', 'match'])
  assert.equal(counter.count, 1)

  assert.deepEqual(classifyLines(''), [], 'an empty file has no lines')
  const grown = appendChunk('one\ntwo\n', false, { text: 'three\n', reset: false, truncated: false }, 10)
  assert.deepEqual(grown, { text: 'two\nthree\n', truncated: true }, 'the oldest whole lines are dropped once the limit is exceeded')
  assert.deepEqual(appendChunk('old\n', true, { text: 'new\n', reset: true, truncated: false }), { text: 'new\n', truncated: false },
    'a cleared file replaces the shown content')
  reset()
  const groups = groupTaskLogs(files)
  assert.deepEqual(groups.map(group => group.title), ['成片导出', '商品片段编码 · 针织开衫'])
  assert.deepEqual(groups[0].files.map(fileLabel), ['片段 3', '片段 11', '拼接'], 'clip logs sort numerically and use 1-based labels')
  assert.equal(groupTaskLogs([file('task', `${job}-0.log`, { group: job, group_type: 'job' })])[0].title, '已删除的任务')
  assert.equal(fileLabel(file('task', `${job}-jianying-0.log`, { group: job, group_type: 'job' })), '剪映片段 1')
}

async function verify() {
  verifyPresentation()
  reset()
  const { root, app, session } = await mount()
  try {
    assert.deepEqual(requests, ['GET /logs', 'GET /logs/runtime/desktop-runtime.log'], 'the application log is opened by default')
    assert.equal(logRows(root).length, 6)
    assert.ok(text(root).includes('成片导出') && text(root).includes('商品片段编码 · 针织开衫'), 'task logs are grouped by their job')
    assert.equal(fileButtons(root)[0].props['aria-pressed'], true)
    const errorLines = all(root, el => hasClass(el, 'logs-line') && hasClass(el, 'is-error'))
    assert.equal(errorLines.length, 3, 'a traceback is shown with the level of its record')

    // Level chip filter + case-insensitive search + highlight + copy visible
    await click(button(root, '1 错误'))
    assert.equal(logRows(root).length, 3)
    assert.ok(text(root).includes('显示 3 / 6 行'))
    const searchInput = all(root, el => el.type === 'input' && el.props.type === 'search')[0]
    await setModel(searchInput, 'TRACEBACK')
    assert.deepEqual(lineMessages(root), ['Traceback (most recent call last):'], 'search is case-insensitive and combines with the error filter')
    assert.equal(all(root, el => el.type === 'mark' && hasClass(el, 'logs-hl')).length, 1, 'matched search term is highlighted')
    await click(button(root, '复制'))
    assert.deepEqual(copied, ['Traceback (most recent call last):'], 'copy takes the filtered lines')
    assert.equal(session.message, '已复制筛选后的 1 行')
    await setModel(searchInput, '没有这样的内容')
    assert.ok(text(root).includes('没有匹配的内容'))
    await setModel(searchInput, '')
    await click(all(root, el => el.type === 'button' && hasClass(el, 'logs-filter-chip') && text(el).trim() === '全部')[0])

    // Runtime role filter
    await click(button(root, 'api'))
    assert.equal(logRows(root).length, 1, 'role chip filters runtime lines by process role')
    assert.deepEqual(lineMessages(root), ['api 已启动'])
    await click(button(root, '全进程'))
    assert.equal(logRows(root).length, 6)

    // Explorer category tab & file filter
    const liveTab = all(root, el => el.type === 'button' && el.props.role === 'tab' && text(el).includes('直播'))[0]
    await click(liveTab)
    assert.equal(fileButtons(root).length, 1, 'category tab filters explorer list')
    const allTab = all(root, el => el.type === 'button' && el.props.role === 'tab' && text(el).includes('全部'))[0]
    await click(allTab)
    assert.equal(fileButtons(root).length, 6)

    // Following reads only what was appended, and keeps a reader who scrolled up in place.
    const box = viewer(root)
    box.scrollTop = 600; box.scrollHeight = 1000
    contents['runtime/desktop-runtime.log'] += '2026-11-11 10:00:04 INFO     [api] douyincut.runtime: 新增一行\n'
    const before = requests.length
    for (const poll of polls) poll()
    await settle()
    assert.match(requests.at(-1), /^GET \/logs\/runtime\/desktop-runtime\.log\?after=\d+$/)
    assert.equal(requests.length, before + 1)
    assert.equal(logRows(root).length, 7, 'appended content is added to the view')
    box.scrollTop = 100; box.scrollHeight = 2000
    contents['runtime/desktop-runtime.log'] += '2026-11-11 10:00:05 INFO     [api] douyincut.runtime: 又一行\n'
    for (const poll of polls) poll()
    await settle()
    assert.equal(box.scrollTop, 100, 'new lines do not move a reader who scrolled away from the end')

    const hiddenBefore = requests.length
    document.hidden = true
    for (const poll of polls) poll()
    await settle()
    assert.equal(requests.length, hiddenBefore, 'a hidden window does not poll')
    document.hidden = false
    await click(button(root, '自动跟随'))
    for (const poll of polls) poll()
    await settle()
    assert.equal(requests.length, hiddenBefore, 'following can be switched off')
    await click(button(root, '已暂停跟随'))

    const liveFile = fileButtons(root).find(el => text(el).includes('异常结束'))
    await click(liveFile)
    assert.equal(logRows(root).length, 3, 'live recording ffmpeg log is readable')
    assert.ok(text(root).includes('米妮mini'), 'live log header displays monitor name')
    assert.ok(text(root).includes('1 错误') && text(root).includes('1 告警'), 'FFmpeg error and warning counts are summarised')
    assert.equal(all(root, el => hasClass(el, 'logs-redacted')).length, 1, 'sanitized stream URL renders as redacted token')
    assert.equal(button(root, '全进程'), undefined, 'FFmpeg logs hide runtime process role filters')

    const taskFile = fileButtons(root).find(el => text(el).includes('片段 3'))
    await click(taskFile)
    assert.deepEqual(lineMessages(root), ['[h264 @ 000001] Missing reference picture'])
    await click(button(root, '在文件夹中显示'))
    assert.deepEqual(opened, [{ category: 'task', name: `${job}-2.log` }])

    await click(fileButtons(root).find(el => text(el).includes('拼接')))
    assert.ok(text(root).includes('读取日志失败：找不到对应记录'), 'a failed read is reported in place')
    const failedAt = requests.length
    for (const poll of polls) poll()
    await settle()
    assert.equal(requests.length, failedAt, 'a file that failed to load is not polled')

    await click(button(root, '清理日志'))
    const dialog = all(body, el => el.props.role === 'dialog')[0]
    assert.ok(text(dialog).includes('进行中的录制和任务日志会保留'))
    assert.ok(!requests.includes('DELETE /logs'), 'clearing waits for confirmation')
    await click(button(dialog, '确定清理'))
    assert.ok(requests.includes('DELETE /logs'))
    assert.equal(session.message, '已清空运行日志，删除 3 个日志文件；保留 1 个进行中任务或被占用的日志')
    assert.equal(fileButtons(root).length, 1, 'the list is reloaded after clearing')
    assert.equal(fileButtons(root)[0].props['aria-pressed'], true, 'the first remaining file is selected')

    failList = true
    await click(button(root, '刷新'))
    assert.ok(text(root).includes('读取日志列表失败：本地服务不可用'))
    assert.equal(fileButtons(root).length, 1, 'a failed refresh keeps the last list')
  } finally { app.unmount() }
  assert.equal(polls.size, 0, 'leaving the page stops the follow timer')
  assert.equal(visibilityListeners.size, 0, 'leaving the page removes its visibility listener')
  assert.equal(keydownListeners.size, 0, 'leaving the page removes its keydown listener')

  reset()
  const fullText = Array.from({ length: 2400 }, (_, i) => 'sample record ' + i).join('\n')
  contents['runtime/desktop-runtime.log'] = fullText
  const large = await mount()
  try {
    const { root, shown } = large
    assert.ok(logRows(root).length < 100, 'only a window of long logs is mounted')
    assert.equal(lineMessages(root).at(-1), 'sample record 2399', 'the initial window covers the tail')
    await setModel(all(root, el => el.props.type === 'search')[0], 'sample')
    assert.equal(lineMessages(root)[0], 'sample record 0')
    await click(all(root, el => el.props['aria-label'] === '上一处匹配')[0])
    assert.equal(lineMessages(root).at(-1), 'sample record 2399', 'previous wraps to a distant match')
    await click(button(root, '复制'))
    assert.equal(copied.at(-1), fullText, 'copy includes filtered rows outside the mounted window')
    const box = viewer(root)
    // Simulate an upward wheel scroll while the incoming batches above the
    // visible text turn out to be much taller than the initial estimate.
    box.scrollHeight = 60000
    box.querySelectorAll = selector => selector === '.logs-batch'
      ? all(box, el => hasClass(el, 'logs-batch')).map(el => ({
          dataset: { start: el.props['data-start'] }, offsetHeight: 960,
        }))
      : []
    box.scrollTop = 28000
    box.props.onScrollPassive()
    await settle()
    assert.equal(box.scrollTop, 28000, 'measuring wrapped batches must not interrupt native scrolling')
    assert.ok(logRows(root).length < 150, 'scrolling keeps the mounted window bounded')
    shown.value = false
    await settle()
    assert.equal(polls.size + visibilityListeners.size + keydownListeners.size, 0, 'inactive logs do not poll or capture keys')
    const before = requests.length
    contents['runtime/desktop-runtime.log'] += '\nsample record 2400'
    shown.value = true
    await vue.nextTick()
    assert.equal(viewer(root), box, 'the cached viewer is immediately present')
    assert.equal(box.scrollTop, 28000, 'reactivation restores the position reached during wheel scrolling')
    assert.ok(logRows(root).length > 0, 'no blank stage while refreshing')
    await settle()
    assert.deepEqual(requests.slice(before), ['GET /logs', 'GET /logs/runtime/desktop-runtime.log?after=' + fullText.length])
    assert.equal(polls.size, 1)
    assert.ok(text(root).includes('2401 行'), 'returning catches up with appended content')
    await click(button(root, '自动跟随'))
    shown.value = false
    await settle()
    shown.value = true
    await settle()
    assert.equal(requests.at(-1), 'GET /logs', 'paused follow stays paused after returning')
  } finally { large.app.unmount() }

  reset(); files = []
  const empty = await mount()
  try {
    assert.ok(text(empty.root).includes('暂无日志'))
    assert.equal(button(empty.root, '清理日志').props.disabled, true, 'nothing to clear')
    assert.ok(button(empty.root, '打开运行日志目录'), 'empty state offers runtime folder shortcut when available')
  } finally { empty.app.unmount() }

  const localSettings = fs.readFileSync(path.join(src, 'views/LocalSettingsView.vue'), 'utf8')
  assert.ok(!localSettings.includes('日志'), 'local settings no longer carries log management')
  for (const native of ['src-tauri/src/main.rs', 'src-tauri/src/workspace.rs', 'src-tauri/permissions/default.toml']) {
    assert.doesNotMatch(fs.readFileSync(path.join(__dirname, '..', native), 'utf8'), /open_log_directory|clear_logs/,
      `${native} no longer exposes the native log commands`)
  }
  console.log('Runtime log page checks passed: listing, grouping, structured parsing, filters, following, visibility, reveal, clear and failures.')
}
verify().catch(error => { console.error(error); process.exitCode = 1 }).finally(() => {
  global.setInterval = originalSetInterval; global.clearInterval = originalClearInterval
})
