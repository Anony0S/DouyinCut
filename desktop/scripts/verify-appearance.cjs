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
global.document = { documentElement: { dataset: {} } }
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
const { appearance, setAppearance, startAppearance } = modules().load('appearance.ts')
let stop = startAppearance()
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
emitWindowEvent('douyincut-appearance-change', { detail: 'dark' })
assert.equal(appearance.value, 'dark')
assert.equal(theme(), 'dark')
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
  let nativeValue = 'dark'
  const nativeCalls = []
  global.window.__TAURI_INTERNALS__ = {
    invoke: async (command, args) => {
      nativeCalls.push({ command, args })
      if (command === 'get_appearance_preference') return nativeValue
      if (command === 'set_appearance_preference') {
        nativeValue = args.appearance
        return nativeValue
      }
      throw new Error(`Unexpected native command: ${command}`)
    },
  }
  stop = startAppearance()
  await Promise.resolve()
  assert.equal(appearance.value, 'dark')
  setAppearance('light')
  await Promise.resolve()
  assert.equal(nativeValue, 'light')
  assert.ok(nativeCalls.some(call => call.command === 'get_appearance_preference'))
  assert.ok(nativeCalls.some(call => call.command === 'set_appearance_preference'))
  stop()
  console.log('Appearance: system changes, explicit overrides, persistence, native packaged persistence, storage sync, unavailable storage and cleanup passed.')
})().catch(error => {
  console.error(error)
  process.exitCode = 1
})
