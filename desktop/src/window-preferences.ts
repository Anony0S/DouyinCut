export type StartupWindowMode = 'restore' | 'maximized' | 'default'
export type CloseWindowBehavior = 'tray' | 'exit'
export type UiZoomLevel = 85 | 90 | 100 | 110 | 125

export const UI_ZOOM_LEVELS: readonly UiZoomLevel[] = [85, 90, 100, 110, 125]

export type WindowPreferences = {
  startupMode: StartupWindowMode
  closeBehavior: CloseWindowBehavior
  uiZoom: UiZoomLevel
  launchAtLogin: boolean
  startMinimizedToTray: boolean
}

export type WindowPreferencesState = WindowPreferences & {
  autostartSupported: boolean
  closeBehaviorSupported: boolean
}

type TauriInternals = {
  invoke: (command: string, args?: Record<string, unknown>) => Promise<unknown>
}

const storageKey = 'douyincut.window-preferences'

export const defaultWindowPreferences: WindowPreferences = {
  startupMode: 'restore',
  closeBehavior: 'tray',
  uiZoom: 100,
  launchAtLogin: false,
  startMinimizedToTray: false,
}

export const defaultWindowPreferencesState: WindowPreferencesState = {
  ...defaultWindowPreferences,
  autostartSupported: false,
  closeBehaviorSupported: false,
}

function tauriInvoke() {
  return (window as Window & { __TAURI_INTERNALS__?: TauriInternals }).__TAURI_INTERNALS__?.invoke
}

export async function matchesMainWindowSize(): Promise<boolean> {
  const invoke = tauriInvoke()
  if (!invoke) return true
  try {
    const size = await invoke('main_window_content_size')
    if (!Array.isArray(size)) return false
    // WebView client dimensions are rounded to whole CSS pixels, including UI zoom.
    const scale = window.devicePixelRatio
    return Math.abs(size[0] / scale - window.innerWidth) <= 1
      && Math.abs(size[1] / scale - window.innerHeight) <= 1
  } catch {
    return false
  }
}

export function isDesktopWindowPreferencesSupported(): boolean {
  return Boolean(tauriInvoke())
}

function parseStartupMode(value: unknown): StartupWindowMode {
  return value === 'restore' || value === 'maximized' || value === 'default'
    ? value
    : defaultWindowPreferences.startupMode
}

function parseCloseBehavior(value: unknown): CloseWindowBehavior {
  return value === 'tray' || value === 'exit'
    ? value
    : defaultWindowPreferences.closeBehavior
}

function parseUiZoom(value: unknown): UiZoomLevel {
  return typeof value === 'number' && (UI_ZOOM_LEVELS as readonly number[]).includes(value)
    ? (value as UiZoomLevel)
    : defaultWindowPreferences.uiZoom
}

function parsePreferences(value: unknown): WindowPreferences {
  if (!value || typeof value !== 'object') return { ...defaultWindowPreferences }
  const candidate = value as Partial<WindowPreferences>
  return {
    startupMode: parseStartupMode(candidate.startupMode),
    closeBehavior: parseCloseBehavior(candidate.closeBehavior),
    uiZoom: parseUiZoom(candidate.uiZoom),
    launchAtLogin: typeof candidate.launchAtLogin === 'boolean'
      ? candidate.launchAtLogin
      : defaultWindowPreferences.launchAtLogin,
    startMinimizedToTray: typeof candidate.startMinimizedToTray === 'boolean'
      ? candidate.startMinimizedToTray
      : defaultWindowPreferences.startMinimizedToTray,
  }
}

function parseState(value: unknown): WindowPreferencesState {
  const base = parsePreferences(value)
  if (!value || typeof value !== 'object') {
    return { ...base, autostartSupported: false, closeBehaviorSupported: false }
  }
  const candidate = value as Partial<WindowPreferencesState>
  return {
    ...base,
    autostartSupported: typeof candidate.autostartSupported === 'boolean'
      ? candidate.autostartSupported
      : false,
    closeBehaviorSupported: typeof candidate.closeBehaviorSupported === 'boolean'
      ? candidate.closeBehaviorSupported
      : false,
  }
}

function applyBrowserZoom(zoom: UiZoomLevel) {
  if (typeof document === 'undefined' || tauriInvoke()) return
  const root = document.documentElement
  if (root && root.style) {
    root.style.zoom = zoom === 100 ? '' : `${zoom}%`
  }
}

export function initBrowserWindowZoom() {
  if (tauriInvoke()) return
  try {
    const parsed = parsePreferences(JSON.parse(localStorage.getItem(storageKey) || 'null'))
    applyBrowserZoom(parsed.uiZoom)
  } catch {
    applyBrowserZoom(100)
  }
}

export async function loadWindowPreferences(): Promise<WindowPreferencesState> {
  const invoke = tauriInvoke()
  if (invoke) return parseState(await invoke('get_window_preferences'))
  try {
    const prefs = parsePreferences(JSON.parse(localStorage.getItem(storageKey) || 'null'))
    applyBrowserZoom(prefs.uiZoom)
    return { ...prefs, autostartSupported: false, closeBehaviorSupported: false }
  } catch {
    return { ...defaultWindowPreferencesState }
  }
}

export async function saveWindowPreferences(value: WindowPreferences): Promise<WindowPreferencesState> {
  const preferences = parsePreferences(value)
  const invoke = tauriInvoke()
  if (invoke) {
    return parseState(await invoke('set_window_preferences', preferences))
  }
  try {
    localStorage.setItem(storageKey, JSON.stringify(preferences))
  } catch {
    throw new Error('无法保存窗口设置。')
  }
  applyBrowserZoom(preferences.uiZoom)
  return { ...preferences, autostartSupported: false, closeBehaviorSupported: false }
}

export async function resetMainWindow(): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) {
    throw new Error('重置窗口仅支持在桌面应用中使用。')
  }
  await invoke('reset_main_window')
}
