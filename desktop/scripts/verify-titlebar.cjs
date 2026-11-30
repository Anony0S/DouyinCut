const assert = require('node:assert/strict')
const { modules } = require('./test-modules.cjs')

const classes = new Set()
global.document = {
  documentElement: {
    classList: {
      toggle(name, force) {
        if (force === undefined) {
          if (classes.has(name)) classes.delete(name)
          else classes.add(name)
          return classes.has(name)
        }
        if (force) classes.add(name)
        else classes.delete(name)
        return Boolean(force)
      },
    },
  },
}
global.window = {}

const {
  closeWindow,
  isDesktopWindow,
  isWindowMaximized,
  minimizeWindow,
  setCustomTitlebarActive,
  toggleMaximizeWindow,
} = modules().load('titlebar.ts')

;(async () => {
  assert.equal(isDesktopWindow(), false)
  assert.equal(await isWindowMaximized(), false)
  assert.equal(await toggleMaximizeWindow(), false)
  await minimizeWindow()
  await closeWindow()

  setCustomTitlebarActive(true)
  assert.equal(classes.has('has-custom-titlebar'), true)
  setCustomTitlebarActive(false)
  assert.equal(classes.has('has-custom-titlebar'), false)

  let maximized = false
  const calls = []
  global.window.__TAURI_INTERNALS__ = {
    invoke: async command => {
      calls.push(command)
      if (command === 'plugin:window|is_maximized') return maximized
      if (command === 'plugin:window|toggle_maximize') {
        maximized = !maximized
        return undefined
      }
      if (command === 'plugin:window|minimize' || command === 'plugin:window|close') {
        return undefined
      }
      throw new Error(`Unexpected command: ${command}`)
    },
  }

  assert.equal(isDesktopWindow(), true)
  assert.equal(await isWindowMaximized(), false)
  assert.equal(await toggleMaximizeWindow(), true)
  assert.equal(await toggleMaximizeWindow(), false)
  await minimizeWindow()
  await closeWindow()
  assert.deepEqual(calls, [
    'plugin:window|is_maximized',
    'plugin:window|toggle_maximize',
    'plugin:window|is_maximized',
    'plugin:window|toggle_maximize',
    'plugin:window|is_maximized',
    'plugin:window|minimize',
    'plugin:window|close',
  ])

  global.window.__TAURI_INTERNALS__ = {
    invoke: async () => {
      throw new Error('window closed')
    },
  }
  assert.equal(await isWindowMaximized(), false)
  assert.equal(await toggleMaximizeWindow(), false)
  await minimizeWindow()
  await closeWindow()

  console.log('Titlebar: desktop detection, class toggle, window actions, maximized state sync and error fallback passed.')
})().catch(error => {
  console.error(error)
  process.exitCode = 1
})
