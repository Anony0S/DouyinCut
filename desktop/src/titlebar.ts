type TauriInvoke = (command: string, args?: Record<string, unknown>) => Promise<unknown>

function tauriInvoke(): TauriInvoke | undefined {
  return (window as Window & { __TAURI_INTERNALS__?: { invoke?: TauriInvoke } })
    .__TAURI_INTERNALS__?.invoke
}

export function isDesktopWindow(): boolean {
  return typeof tauriInvoke() === 'function'
}

export function setCustomTitlebarActive(active: boolean) {
  document.documentElement?.classList?.toggle('has-custom-titlebar', active)
}

export async function isWindowMaximized(): Promise<boolean> {
  const invoke = tauriInvoke()
  if (!invoke) return false
  try {
    return Boolean(await invoke('plugin:window|is_maximized'))
  } catch {
    return false
  }
}

export async function minimizeWindow(): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  try {
    await invoke('plugin:window|minimize')
  } catch { /* Ignore native window action failure when closing. */ }
}

export async function toggleMaximizeWindow(): Promise<boolean> {
  const invoke = tauriInvoke()
  if (!invoke) return false
  try {
    await invoke('plugin:window|toggle_maximize')
  } catch { /* Ignore native window action failure when closing. */ }
  return isWindowMaximized()
}

export async function closeWindow(): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  try {
    await invoke('plugin:window|close')
  } catch { /* Ignore native window action failure when closing. */ }
}
