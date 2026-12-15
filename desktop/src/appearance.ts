import { readonly, ref } from 'vue'
import { accentTones, DEFAULT_ACCENT, normalizeAccent } from './accent'

export type Appearance = 'system' | 'light' | 'dark'
const storageKey = 'douyincut.appearance'
const accentKey = 'douyincut.accent'
const activityKey = 'douyincut.activity'
const surfaceKey = 'douyincut.surface'
export const gradients = [
  { value: 'classic', label: '随主题' },
  { value: 'lagoon', label: '浅海' },
  { value: 'lilac', label: '藤紫' },
  { value: 'peach', label: '暖杏' },
  { value: 'meadow', label: '青林' },
  { value: 'plain', label: '纯色' },
] as const
type Surface = { gradient: typeof gradients[number]['value']; transparency: number }
export const defaultSurface: Readonly<Surface> = { gradient: 'classic', transparency: 28 }
export const maxTransparency = 60
const surface = ref<Surface>({ ...defaultSurface })
export const surfacePreferences = readonly(surface)

function parseSurface(value: unknown): Surface {
  if (typeof value === 'string') {
    try { value = JSON.parse(value) } catch { value = null }
  }
  const saved = value as Partial<Surface> | null
  const transparency = saved?.transparency
  return {
    gradient: gradients.find(item => item.value === saved?.gradient)?.value ?? defaultSurface.gradient,
    transparency: typeof transparency === 'number' && Number.isFinite(transparency)
      ? Math.max(0, Math.min(maxTransparency, Math.round(transparency))) : defaultSurface.transparency,
  }
}

export function setSurface(options: Partial<Surface>) {
  surface.value = parseSurface({ ...surface.value, ...options })
  savePreference()
}

// Preview locally while dragging. Commit once on change to avoid a disk write per pixel.
export function previewTransparency(value: number) {
  const style = document.documentElement.style
  if (value === defaultSurface.transparency) style.removeProperty('--card-transparency')
  else style.setProperty('--card-transparency', value + '%')
}
const activityFlags = {
  enabled: true, jobs: true, recordings: true, results: true, resources: true, updates: true,
  floating: false, floatingOnlyActive: true, floatingSnap: true, floatingHideFullscreen: true, floatingFollow: true,
}
const activityDefaults = { ...activityFlags, floatingOpacity: 100 }
export type ActivityPreferences = typeof activityDefaults
const activity = ref({ ...activityDefaults })
export const activityPreferences = readonly(activity)
const ready = ref(false)
export const appearanceReady = readonly(ready)
const accentPreference = ref(DEFAULT_ACCENT)
export const accent = readonly(accentPreference)
const preference = ref<Appearance>('system')
export const appearance = readonly(preference)
let systemTheme: MediaQueryList | undefined
let preferenceVersion = 0

type TauriInvoke = (command: string, args?: Record<string, unknown>) => Promise<unknown>

function tauriInvoke(): TauriInvoke | undefined {
  return (window as Window & { __TAURI_INTERNALS__?: { invoke?: TauriInvoke } })
    .__TAURI_INTERNALS__?.invoke
}

function parse(value: unknown): Appearance {
  return value === 'light' || value === 'dark' ? value : 'system'
}

function apply() {
  const root = document.documentElement
  root.dataset.theme = preference.value === 'system'
    ? systemTheme?.matches ? 'dark' : 'light'
    : preference.value
  root.dataset.gradient = surface.value.gradient
  previewTransparency(surface.value.transparency)
  if (root.dataset.customAccent === accentPreference.value) return
  if (accentPreference.value === DEFAULT_ACCENT) {
    if (root.dataset.customAccent) {
      delete root.dataset.customAccent
      for (const name of Object.keys(accentTones(DEFAULT_ACCENT))) root.style.removeProperty(name)
    }
  } else {
    root.dataset.customAccent = accentPreference.value
    for (const [name, color] of Object.entries(accentTones(accentPreference.value))) {
      root.style.setProperty(name, color)
    }
  }
}

function parseActivity(value: unknown): ActivityPreferences {
  if (typeof value === 'string') {
    try { value = JSON.parse(value) } catch { value = null }
  }
  const next = { ...activityDefaults }
  const saved = value as Partial<ActivityPreferences> | null
  for (const key of Object.keys(activityFlags) as (keyof typeof activityFlags)[]) {
    const selected = saved?.[key]
    if (typeof selected === 'boolean') next[key] = selected
  }
  next.floatingOpacity = normalizeOpacity(saved?.floatingOpacity)
  return next
}

function normalizeOpacity(value: unknown) {
  return typeof value === 'number' && Number.isFinite(value)
    ? Math.max(40, Math.min(100, Math.round(value))) : activityDefaults.floatingOpacity
}

function loadPreference(value: unknown) {
  const pair = value as { appearance?: unknown; accent?: unknown; activity?: unknown; surface?: unknown } | null
  preference.value = parse(pair?.appearance)
  accentPreference.value = normalizeAccent(pair?.accent) ?? DEFAULT_ACCENT
  activity.value = parseActivity(pair?.activity)
  surface.value = parseSurface(pair?.surface)
  ready.value = true
  apply()
}

function readLocalPreference() {
  try {
    loadPreference({
      appearance: localStorage.getItem(storageKey), accent: localStorage.getItem(accentKey),
      activity: localStorage.getItem(activityKey),
      surface: localStorage.getItem(surfaceKey),
    })
  } catch { loadPreference(null) }
}

let pendingWrite: Promise<void> | undefined

function savePreference() {
  preferenceVersion += 1
  apply()
  ready.value = true
  const settings = {
    appearance: preference.value, accent: accentPreference.value,
    activity: { ...activity.value }, surface: { ...surface.value },
  }
  const saveLocal = () => {
    try {
      localStorage.setItem(storageKey, settings.appearance)
      localStorage.setItem(accentKey, settings.accent)
      localStorage.setItem(activityKey, JSON.stringify(settings.activity))
      localStorage.setItem(surfaceKey, JSON.stringify(settings.surface))
    } catch { /* The applied theme remains available in this window. */ }
  }
  const invoke = tauriInvoke()
  if (!invoke) return saveLocal()
  // Persist changes in the same order they were selected across windows.
  const write = async () => {
    try { await invoke('set_appearance_preference', settings) } catch { saveLocal() }
  }
  const current = pendingWrite ? pendingWrite.then(write) : write()
  pendingWrite = current
  void current.then(() => { if (pendingWrite === current) pendingWrite = undefined })
}

export function setActivityOption(key: keyof typeof activityFlags, enabled: boolean) {
  activity.value = { ...activity.value, [key]: enabled }
  savePreference()
}

export function setFloatingOpacity(value: number) {
  const floatingOpacity = normalizeOpacity(value)
  if (floatingOpacity === activity.value.floatingOpacity) return
  activity.value = { ...activity.value, floatingOpacity }
  savePreference()
}

export function setAppearance(value: Appearance) {
  preference.value = parse(value)
  savePreference()
}

export function setAccent(value: string) {
  const color = normalizeAccent(value)
  if (!color || color === accentPreference.value) return
  accentPreference.value = color
  savePreference()
}

export function startAppearance() {
  systemTheme = window.matchMedia('(prefers-color-scheme: dark)')
  const invoke = tauriInvoke()
  const initialVersion = preferenceVersion
  let stopped = false
  if (invoke) {
    apply()
    void invoke('get_appearance_preference').then(value => {
      if (!stopped && preferenceVersion === initialVersion) {
        loadPreference(value)
      }
    }).catch(() => {
      if (!stopped && preferenceVersion === initialVersion) {
        readLocalPreference()
      }
    })
  } else {
    readLocalPreference()
  }
  const sync = (event: StorageEvent) => {
    if (event.key === null) return loadPreference(null)
    if (event.key === storageKey) preference.value = parse(event.newValue)
    else if (event.key === accentKey) accentPreference.value = normalizeAccent(event.newValue) ?? DEFAULT_ACCENT
    else if (event.key === activityKey) activity.value = parseActivity(event.newValue)
    else if (event.key === surfaceKey) surface.value = parseSurface(event.newValue)
    else return
    apply()
  }
  const syncNative = (event: Event) => {
    const detail = (event as CustomEvent<unknown>).detail
    preferenceVersion += 1
    loadPreference(detail)
  }
  systemTheme.addEventListener('change', apply)
  window.addEventListener('storage', sync)
  window.addEventListener('douyincut-appearance-change', syncNative)
  return () => {
    stopped = true
    systemTheme?.removeEventListener('change', apply)
    window.removeEventListener('storage', sync)
    window.removeEventListener('douyincut-appearance-change', syncNative)
  }
}
