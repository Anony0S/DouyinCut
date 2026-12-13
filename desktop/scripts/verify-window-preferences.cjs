const assert = require('node:assert/strict')
const { modules } = require('./test-modules.cjs')

const saved = new Map()
const style = { zoom: '' }
global.window = {}
global.document = { documentElement: { style } }
global.localStorage = {
  getItem: key => saved.get(key) ?? null,
  setItem: (key, value) => saved.set(key, value),
}

const preferences = modules().load('window-preferences.ts')

async function main() {
  assert.equal(preferences.isDesktopWindowPreferencesSupported(), false)
  assert.equal(await preferences.matchesMainWindowSize(), true)
  assert.deepEqual(await preferences.loadWindowPreferences(), {
    startupMode: 'restore',
    closeBehavior: 'tray',
    uiZoom: 100,
    launchAtLogin: false,
    startMinimizedToTray: false,
    autostartSupported: false,
    closeBehaviorSupported: false,
  })

  assert.deepEqual(await preferences.saveWindowPreferences({
    startupMode: 'maximized',
    closeBehavior: 'exit',
    uiZoom: 110,
    launchAtLogin: true,
    startMinimizedToTray: true,
  }), {
    startupMode: 'maximized',
    closeBehavior: 'exit',
    uiZoom: 110,
    launchAtLogin: true,
    startMinimizedToTray: true,
    autostartSupported: false,
    closeBehaviorSupported: false,
  })
  assert.equal(style.zoom, '110%')
  assert.deepEqual(JSON.parse(saved.get('douyincut.window-preferences')), {
    startupMode: 'maximized',
    closeBehavior: 'exit',
    uiZoom: 110,
    launchAtLogin: true,
    startMinimizedToTray: true,
  })

  await assert.rejects(preferences.resetMainWindow(), /桌面应用/)

  // Invalid browser values fall back cleanly to defaults.
  saved.set('douyincut.window-preferences', JSON.stringify({
    startupMode: 'unknown',
    closeBehavior: 'invalid',
    uiZoom: 999,
  }))
  assert.deepEqual(await preferences.loadWindowPreferences(), {
    startupMode: 'restore',
    closeBehavior: 'tray',
    uiZoom: 100,
    launchAtLogin: false,
    startMinimizedToTray: false,
    autostartSupported: false,
    closeBehaviorSupported: false,
  })
  assert.equal(style.zoom, '')

  const calls = []
  window.__TAURI_INTERNALS__ = {
    invoke: async (command, args) => {
      calls.push([command, args])
      if (command === 'reset_main_window') return null
      return {
        startupMode: 'default',
        closeBehavior: 'tray',
        uiZoom: 90,
        launchAtLogin: true,
        startMinimizedToTray: true,
        autostartSupported: true,
        closeBehaviorSupported: true,
      }
    },
  }

  assert.equal(preferences.isDesktopWindowPreferencesSupported(), true)
  assert.deepEqual(await preferences.loadWindowPreferences(), {
    startupMode: 'default',
    closeBehavior: 'tray',
    uiZoom: 90,
    launchAtLogin: true,
    startMinimizedToTray: true,
    autostartSupported: true,
    closeBehaviorSupported: true,
  })

  await preferences.saveWindowPreferences({
    startupMode: 'restore',
    closeBehavior: 'exit',
    uiZoom: 125,
    launchAtLogin: false,
    startMinimizedToTray: false,
  })
  await preferences.resetMainWindow()

  assert.deepEqual(calls, [
    ['get_window_preferences', undefined],
    ['set_window_preferences', {
      startupMode: 'restore',
      closeBehavior: 'exit',
      uiZoom: 125,
      launchAtLogin: false,
      startMinimizedToTray: false,
    }],
    ['reset_main_window', undefined],
  ])
  Object.assign(window, { innerWidth: 1280, innerHeight: 720, devicePixelRatio: 1.5 })
  let size = [1920, 1080]
  window.__TAURI_INTERNALS__.invoke = async command => {
    assert.equal(command, 'main_window_content_size')
    return size
  }
  assert.equal(await preferences.matchesMainWindowSize(), true)
  size = [1921, 1079]
  assert.equal(await preferences.matchesMainWindowSize(), true, 'Allow CSS rounding')
  size = [1024, 768]
  assert.equal(await preferences.matchesMainWindowSize(), false, 'Reject a transient viewport')
  size = null
  assert.equal(await preferences.matchesMainWindowSize(), false, 'Ignore hidden or minimized windows')
  console.log('Window preferences: persistence, zoom and native window size checks passed.')
}

main().catch(error => {
  console.error(error)
  process.exitCode = 1
})
