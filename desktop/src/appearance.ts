import { readonly, ref } from 'vue'
import { accentTones, DEFAULT_ACCENT, normalizeAccent } from './accent'

export type Appearance = 'system' | 'light' | 'dark'
const storageKey = 'douyincut.appearance'
const accentKey = 'douyincut.accent'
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

function loadPreference(value: unknown) {
  const pair = value as { appearance?: unknown; accent?: unknown } | null
  preference.value = parse(pair?.appearance)
  accentPreference.value = normalizeAccent(pair?.accent) ?? DEFAULT_ACCENT
  apply()
}

function readLocalPreference() {
  try {
    loadPreference({ appearance: localStorage.getItem(storageKey), accent: localStorage.getItem(accentKey) })
  } catch { loadPreference(null) }
}

let pendingWrite: Promise<void> | undefined

function savePreference() {
  preferenceVersion += 1
  apply()
  const settings = { appearance: preference.value, accent: accentPreference.value }
  const saveLocal = () => {
    try {
      localStorage.setItem(storageKey, settings.appearance)
      localStorage.setItem(accentKey, settings.accent)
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
