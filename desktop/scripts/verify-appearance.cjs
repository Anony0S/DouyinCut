const assert = require('node:assert/strict')
// Initialize Vue before providing the minimal document used by this non-DOM test.
require('vue')
const { modules } = require('./test-modules.cjs')

const saved = new Map()
const mediaListeners = new Set()
const windowListeners = new Map()
const media = {
  matches: false,
  addEventListener: (_, listener) => mediaListeners.add(listener),
  removeEventListener: (_, listener) => mediaListeners.delete(listener),
}
const colors = new Map()
global.document = { documentElement: { dataset: {}, style: {
  setProperty: (name, value) => colors.set(name, value),
  removeProperty: name => colors.delete(name),
} } }
global.window = {
  matchMedia: () => media,
  addEventListener: (event, listener) => {
    if (!windowListeners.has(event)) windowListeners.set(event, new Set())
    windowListeners.get(event).add(listener)
  },
  removeEventListener: (event, listener) => {
    windowListeners.get(event)?.delete(listener)
  },
}
const emitWindowEvent = (event, payload) => {
  for (const listener of windowListeners.get(event) ?? []) listener(payload)
}
global.localStorage = {
  getItem: key => saved.get(key) ?? null,
  setItem: (key, value) => saved.set(key, value),
}
const theme = () => document.documentElement.dataset.theme
const changeSystem = dark => {
  media.matches = dark
  for (const listener of mediaListeners) listener()
}
const { accent, appearance, setAccent, setAppearance, startAppearance, activityPreferences, setActivityOption, setFloatingOpacity,
  surfacePreferences, setSurface, previewTransparency, defaultSurface } = modules().load('appearance.ts')
const defaults = {
  enabled: true, jobs: true, recordings: true, results: true, resources: true, updates: true,
  floating: false, floatingOnlyActive: true,
  floatingSnap: true, floatingFollow: true, floatingHideFullscreen: true, floatingOpacity: 100,
}
const { DEFAULT_ACCENT, accentTones } = modules().load('accent.ts')
for (const hex of ['#000000', '#ffffff', '#ffff00', '#00ff00', '#1111ff', '#db2777']) {
  const tones = accentTones(hex)
  const luminance = color => [1, 3, 5].map(i => parseInt(color.slice(i, i + 2), 16) / 255)
    .map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
    .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0)
  assert.ok(1.05 / (luminance(tones['--chosen-fill']) + 0.05) >= 4.5)
  assert.ok(luminance(tones['--chosen-ink']) <= 0.115)
  assert.ok(luminance(tones['--chosen-light']) >= 0.55)
}
assert.equal(DEFAULT_ACCENT, '#2563eb')
let stop = startAppearance()
assert.equal(accent.value, DEFAULT_ACCENT)
assert.deepEqual(surfacePreferences.value, { gradient: 'classic', transparency: 28 })
previewTransparency(52)
assert.equal(colors.get('--card-transparency'), '52%')
assert.equal(saved.has('douyincut.surface'), false)
setSurface({ gradient: 'lilac', transparency: 0 })
assert.equal(colors.get('--card-transparency'), '0%')
assert.equal(document.documentElement.dataset.gradient, 'lilac')
assert.deepEqual(JSON.parse(saved.get('douyincut.surface')), { gradient: 'lilac', transparency: 0 })
stop()
stop = startAppearance()
assert.deepEqual(surfacePreferences.value, { gradient: 'lilac', transparency: 0 })
emitWindowEvent('storage', { key: 'douyincut.surface', newValue: '{"gradient":"plain","transparency":96}' })
assert.equal(colors.get('--card-transparency'), '60%')
assert.equal(document.documentElement.dataset.gradient, 'plain')
emitWindowEvent('storage', { key: 'douyincut.surface', newValue: 'not json' })
assert.deepEqual(surfacePreferences.value, defaultSurface)
setSurface(defaultSurface)
assert.equal(colors.has('--card-transparency'), false)
assert.deepEqual(activityPreferences.value, defaults)
setActivityOption('resources', false)
setActivityOption('floating', true)
setActivityOption('floatingOnlyActive', false)
setActivityOption('enabled', false)
assert.deepEqual(
  JSON.parse(saved.get('douyincut.activity')),
  { ...defaults, enabled: false, resources: false, floating: true, floatingOnlyActive: false },
)
emitWindowEvent('storage', { key: 'douyincut.activity', newValue: '{"enabled":true,"resources":false,"floating":true}' })
assert.deepEqual(activityPreferences.value, { ...defaults, resources: false, floating: true })
setActivityOption('floatingSnap', false)
setActivityOption('floatingFollow', false)
setActivityOption('floatingHideFullscreen', false)
setFloatingOpacity(65)
assert.deepEqual(JSON.parse(saved.get('douyincut.activity')), {
  ...defaults, resources: false, floating: true, floatingSnap: false, floatingFollow: false,
  floatingHideFullscreen: false, floatingOpacity: 65,
})
setFloatingOpacity(0)
assert.equal(activityPreferences.value.floatingOpacity, 40)
emitWindowEvent('storage', { key: 'douyincut.activity', newValue: '{"floatingOpacity":180}' })
assert.equal(activityPreferences.value.floatingOpacity, 100)
setAccent('#6545e7')
stop()
stop = startAppearance()
assert.equal(accent.value, '#6545e7')
setAccent('#21AB45')
assert.equal(saved.get('douyincut.accent'), '#21ab45')
assert.equal(colors.get('--chosen-color'), '#21ab45')
setAccent('#xyz123')
assert.equal(accent.value, '#21ab45')
assert.equal(appearance.value, 'system')
assert.equal(theme(), 'light')
changeSystem(true)
assert.equal(theme(), 'dark')
setAppearance('light')
changeSystem(false)
changeSystem(true)
assert.equal(theme(), 'light')
stop()
stop = startAppearance()
assert.equal(appearance.value, 'light')
assert.equal(accent.value, '#21ab45')
emitWindowEvent('storage', { key: 'douyincut.accent', newValue: '#112233' })
assert.equal(accent.value, '#112233')
setAccent(DEFAULT_ACCENT)
assert.equal(colors.size, 0)
assert.equal(document.documentElement.dataset.customAccent, undefined)
assert.equal(theme(), 'light')
setAppearance('dark')
changeSystem(false)
assert.equal(theme(), 'dark')
setAppearance('system')
assert.equal(theme(), 'light')
emitWindowEvent('storage', { key: 'douyincut.appearance', newValue: 'dark' })
assert.equal(theme(), 'dark')
emitWindowEvent('storage', { key: null, newValue: null })
assert.equal(appearance.value, 'system')
assert.equal(theme(), 'light')
emitWindowEvent('douyincut-appearance-change', { detail: { appearance: 'dark', accent: '#2563eb' } })
assert.equal(appearance.value, 'dark')
assert.equal(theme(), 'dark')
assert.equal(accent.value, '#2563eb')
stop()
assert.equal(mediaListeners.size, 0)
assert.equal(windowListeners.get('storage')?.size ?? 0, 0)
assert.equal(windowListeners.get('douyincut-appearance-change')?.size ?? 0, 0)
localStorage.getItem = () => { throw new Error('Storage unavailable') }
localStorage.setItem = () => { throw new Error('Storage unavailable') }
stop = startAppearance()
assert.equal(appearance.value, 'system')
setAppearance('dark')
assert.equal(theme(), 'dark')
stop()

// The packaged workbench is served from a random localhost port on every launch.
// Its theme must therefore use the native app configuration store rather than
// port-scoped WebView localStorage.
;(async () => {
  let nativeValue = { appearance: 'dark', accent: '#ff1111' }
  const nativeCalls = []
  global.window.__TAURI_INTERNALS__ = {
    invoke: async (command, args) => {
      nativeCalls.push({ command, args })
      if (command === 'get_appearance_preference') return nativeValue
      if (command === 'set_appearance_preference') {
        nativeValue = args
        return
      }
      throw new Error(`Unexpected native command: ${command}`)
    },
  }
  stop = startAppearance()
  await Promise.resolve()
  assert.equal(appearance.value, 'dark')
  setAppearance('light')
  await Promise.resolve()
  assert.deepEqual(nativeValue, { appearance: 'light', accent: '#ff1111', activity: defaults, surface: defaultSurface })
  setSurface({ gradient: 'peach', transparency: 38 })
  setActivityOption('updates', false)
  setActivityOption('enabled', false)
  setAccent('#123456')
  setAccent('#ABCDEF')
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(nativeValue, { appearance: 'light', accent: '#abcdef', activity: { ...defaults, enabled: false, updates: false },
    surface: { gradient: 'peach', transparency: 38 } })
  stop()
  stop = startAppearance()
  await Promise.resolve()
  assert.equal(activityPreferences.value.enabled, false)
  assert.deepEqual(surfacePreferences.value, { gradient: 'peach', transparency: 38 })
  emitWindowEvent('douyincut-appearance-change', { detail: { ...nativeValue, surface: { gradient: 'meadow', transparency: 14 } } })
  assert.equal(document.documentElement.dataset.gradient, 'meadow')
  assert.equal(colors.get('--card-transparency'), '14%')
  setActivityOption('enabled', true)
  assert.equal(activityPreferences.value.updates, false)
  assert.ok(nativeCalls.some(call => call.command === 'get_appearance_preference'))
  assert.ok(nativeCalls.some(call => call.command === 'set_appearance_preference'))
  stop()
  console.log('Appearance: accent contrast, validation, reset, system changes, explicit overrides, persistence, native packaged persistence, storage sync, unavailable storage and cleanup passed.')
})().catch(error => {
  console.error(error)
  process.exitCode = 1
})
