const assert = require('node:assert/strict')
const path = require('node:path')
const vue = require('vue')
const { modules } = require('./test-modules.cjs')

const timers = new Map(), listeners = new Map()
let sequence = 0
const schedule = (callback, delay) => {
  const id = ++sequence
  timers.set(id, { callback, delay })
  return id
}
const cancel = id => timers.delete(id)
global.window = { setTimeout: schedule, clearTimeout: cancel, setInterval: schedule, clearInterval: cancel }
global.document = {
  hidden: false,
  addEventListener(name, fn) { listeners.set(name, fn) },
  removeEventListener(name) { listeners.delete(name) },
}
async function run(delay) {
  const entry = [...timers].find(([, timer]) => timer.delay === delay)
  assert.ok(entry, 'no timer for ' + delay)
  cancel(entry[0])
  await entry[1].callback()
  await vue.nextTick()
}
const root = path.resolve(__dirname, '../src')
const result = { id: 'j', state: 'succeeded', updated: 90 }
const initial = { time: 100, active: 0, jobs: [], paused: [], recordings: [], recent: [result] }
let response = initial, reads = 0, fail = false
const prefs = vue.ref({ jobs: true, results: true, recordings: true, resources: true, updates: true })
const normal = { cpu_percent: 34, memory_percent: 55, free_bytes: 10 * 1024 ** 3 }
const status = { hasUpdate: true, latestVersion: '1.1.0', phase: 'available' }
let resourceReads = 0, statusReads = 0
const appModules = modules({
  [path.join(root, 'appearance.ts')]: { activityPreferences: prefs },
  [path.join(root, 'services/updates.ts')]: {
    desktopUpdatesAvailable: () => true,
    async updateCommand(name) {
      assert.equal(name, 'get_update_status')
      statusReads++
      return status
    },
  },
  [path.join(root, 'api.ts')]: { async apiJson(url) {
    if (url === '/activity/resources') { resourceReads++; return normal }
    assert.equal(url, '/activity')
    reads++
    if (fail) throw new Error('offline')
    return response
  } },
})
const { createPinia } = require('pinia')
const { useSessionStore } = appModules.load('stores/session.ts')
const { elapsed, useActivity, newResults } = appModules.load('composables/useActivity.ts')
const { useActivityIndicators, resourceAlerts, updateLabel } = appModules.load('composables/useActivityIndicators.ts')

async function verify() {
  const { floatingIslandSnooze, startFloatingIslandDrag } = appModules.load('floating-island.ts')
  const calls = []
  window.__TAURI_INTERNALS__ = { async invoke(cmd, args) {
    calls.push([cmd, args])
    return args.minutes === 0 ? 0 : 1234567
  } }
  await startFloatingIslandDrag(96, 152)
  assert.equal(await floatingIslandSnooze(15), 1234567)
  assert.equal(await floatingIslandSnooze(), 1234567)
  assert.equal(await floatingIslandSnooze(0), 0)
  assert.deepEqual(calls, [
    ['floating_island_drag_start', { centerX: 96, width: 152 }],
    ['floating_island_snooze', { minutes: 15 }],
    ['floating_island_snooze', { minutes: null }],
    ['floating_island_snooze', { minutes: 0 }],
  ])
  delete window.__TAURI_INTERNALS__
  assert.equal(elapsed(86401), '24:00:01')
  assert.equal(elapsed(-2), '00:00:00')
  const spike = { ...normal, cpu_percent: 90 }
  assert.equal(resourceAlerts(normal).label, '')
  assert.equal(resourceAlerts(spike, normal).cpu, false)
  assert.equal(resourceAlerts(spike, spike).cpu, true)
  assert.equal(resourceAlerts({ ...normal, memory_percent: 90 }).memory, true)
  assert.equal(resourceAlerts({ ...normal, free_bytes: 0 }).disk, true)
  assert.equal(resourceAlerts({ ...normal, free_bytes: null }).disk, false)
  assert.equal(updateLabel({ ...status, phase: 'error' }), '更新失败，查看详情')
  assert.equal(updateLabel({ ...status, phase: 'downloading', incremental: true, totalBytes: 0 }), '正在比对更新文件')
  assert.equal(updateLabel({ ...status, phase: 'downloading', incremental: true, planReady: true, totalBytes: 0 }), '正在校验更新文件')
  assert.equal(updateLabel(status), '发现新版本')
  assert.equal(updateLabel({ ...status, phase: 'ready' }), '更新已就绪')
  assert.equal(updateLabel({ ...status, phase: 'downloading', downloadedBytes: 1, totalBytes: 4 }), '下载更新 · 25%')
  assert.equal(updateLabel({ ...status, hasUpdate: false }), '')
  assert.deepEqual(newResults(initial, { ...initial, recent: [{ ...result, id: 'older' }] }), [])
  let activity, session
  const renderer = vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {} })
  const app = renderer.createApp({ setup() {
    session = useSessionStore()
    activity = useActivity()
    return () => null
  } })
  app.use(createPinia())
  app.mount({})
  assert.equal(reads, 0)
  session.connected = true
  await vue.nextTick()
  await run(80)
  assert.deepEqual(activity.notice.value, [], 'opening the app never announces history')
  response = { ...initial, time: 110, jobs: [{ id: 'b', progress: 0.7 }], recordings: [{ id: 'live' }] }
  session.activityRevision++
  await vue.nextTick()
  await run(80)
  assert.equal(activity.snapshot.value.jobs[0].progress, 0.7)
  const failed = { id: 'b', state: 'failed', updated: 111 }
  response = { ...initial, time: 112, recent: [failed, result] }
  await run(5000)
  assert.deepEqual(activity.notice.value, [failed])
  await run(7000)
  await run(5000)
  assert.deepEqual(activity.notice.value, [], 'identical refresh does not replay a result')
  const retried = { ...failed, state: 'succeeded', updated: 115 }
  response = { ...initial, time: 116, recent: [retried, result] }
  await run(5000)
  assert.deepEqual(activity.notice.value, [retried])
  await run(4500)
  assert.deepEqual(activity.notice.value, [])
  fail = true
  await run(5000)
  assert.ok(activity.unavailable.value)
  document.hidden = true
  listeners.get('visibilitychange')()
  assert.equal(timers.size, 0, 'hidden windows do not poll')
  fail = document.hidden = false
  listeners.get('visibilitychange')()
  await run(0)
  assert.ok(!activity.unavailable.value)
  prefs.value.results = false
  prefs.value.recordings = false
  response = { ...initial, time: 120, recent: [{ ...failed, updated: 119 }], recordings: [{ id: 'live' }] }
  await run(5000)
  assert.deepEqual(activity.notice.value, [])
  assert.deepEqual(activity.snapshot.value.recent, [])
  assert.deepEqual(activity.recordings.value, [])
  prefs.value.jobs = false
  await vue.nextTick()
  session.activityRevision++
  await vue.nextTick()
  assert.equal(timers.size, 0, 'no activity reads when all activity groups are disabled')
  prefs.value.results = true
  await vue.nextTick()
  await run(0)
  assert.deepEqual(activity.notice.value, [], 're-enabling does not replay history')
  app.unmount()
  assert.equal(timers.size + listeners.size, 0)

  let indicators
  const panel = renderer.createApp({ setup() {
    session = useSessionStore()
    indicators = useActivityIndicators()
    return () => null
  } })
  panel.use(createPinia())
  panel.mount({})
  session.connected = true
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(indicators.metrics.value[0].value, '34%')
  assert.equal(indicators.updateText.value, '发现新版本')
  assert.equal(statusReads, 1)
  assert.equal(resourceReads, 1)
  await run(15000)
  assert.equal(resourceReads, 2)
  document.hidden = true
  listeners.get('visibilitychange')()
  await vue.nextTick()
  assert.equal(timers.size, 0, 'indicators stop when hidden')
  prefs.value.resources = prefs.value.updates = false
  document.hidden = false
  listeners.get('visibilitychange')()
  await vue.nextTick()
  assert.equal(statusReads, 1)
  assert.equal(resourceReads, 2)
  assert.equal(indicators.updateText.value, '')
  prefs.value.resources = prefs.value.updates = true
  await vue.nextTick()
  panel.unmount()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(timers.size + listeners.size, 0, 'late async results do not restart polling')

  // Verify floating background override keeps polling even while document.hidden is true
  // and stops immediately when the floating override becomes inactive.
  document.hidden = true
  const floatingActive = vue.ref(false)
  const floatingVisible = vue.ref(false)
  const floatingRevision = vue.ref(0)
  let floatingActivity
  const floatingApp = renderer.createApp({ setup() {
    session = useSessionStore()
    floatingActivity = useActivity({
      active: floatingActive,
      visible: floatingVisible,
      externalRevision: floatingRevision,
    })
    return () => null
  } })
  floatingApp.use(createPinia())
  floatingApp.mount({})
  session.connected = true
  prefs.value.jobs = true
  prefs.value.recordings = true
  prefs.value.results = true
  await vue.nextTick()
  assert.equal(timers.size, 0, 'inactive floating island does not poll')
  const readsBefore = reads
  const cover = { id: 'cover-job', kind: 'cover', state: 'running', progress: 0.44 }
  response = { ...initial, active: 1, jobs: [cover] }
  floatingActive.value = true
  await vue.nextTick()
  await run(0)
  assert.equal(reads, readsBefore + 1, 'active floating island polls even when hidden')
  assert.deepEqual(floatingActivity.snapshot.value.jobs[0], cover, 'a minimized workbench exposes a running cover job before the overlay is shown')
  floatingRevision.value++
  await vue.nextTick()
  await run(80)
  assert.equal(reads, readsBefore + 2, 'external refresh wakes floating island')
  floatingActive.value = false
  await vue.nextTick()
  assert.equal(timers.size, 0, 'deactivating floating island stops polling')
  floatingApp.unmount()
  document.hidden = false
  assert.equal(timers.size + listeners.size, 0)
  console.log('Activity checks passed')
}
verify().catch(error => { console.error(error); process.exitCode = 1 })
