export type HitRegion = {
  x: number
  y: number
  width: number
  height: number
}

export type FloatingClientState = {
  mainInBackground: boolean
  visible: boolean
  layout: { anchorX: number; anchorY: number; upward: boolean; room: number } | null
}

export type FloatingWorkbenchAction =
  | { kind: 'restore' }
  | { kind: 'live-monitoring'; roomId?: string; sessionId?: string }
  | { kind: 'finecut'; sessionId?: string }
  | { kind: 'projects'; assetId?: string; title?: string; scope?: string }
  | { kind: 'publish' }
  | { kind: 'settings'; section: 'storage' | 'about' | 'update' }

type TauriInvoke = (command: string, args?: Record<string, unknown>) => Promise<unknown>

function tauriInvoke(): TauriInvoke | undefined {
  return (window as Window & { __TAURI_INTERNALS__?: { invoke?: TauriInvoke } })
    .__TAURI_INTERNALS__?.invoke
}

export function hasDesktopFloatingBridge(): boolean {
  return Boolean(tauriInvoke())
}

export async function floatingIslandReady(): Promise<FloatingClientState | undefined> {
  const invoke = tauriInvoke()
  if (!invoke) return undefined
  return (await invoke('floating_island_ready')) as FloatingClientState
}

export async function setFloatingIslandState(hasActivity: boolean, keepOpen: boolean): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  await invoke('floating_island_set_state', { hasActivity, keepOpen })
}

export async function setFloatingIslandHitRegions(regions: HitRegion[]): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  await invoke('floating_island_set_hit_regions', { regions })
}

export async function startFloatingIslandDrag(centerX: number, width: number): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  await invoke('floating_island_drag_start', { centerX, width })
}

export async function floatingIslandSnooze(minutes?: 0 | 15 | 60): Promise<number> {
  const invoke = tauriInvoke()
  if (!invoke) return 0
  return Number(await invoke('floating_island_snooze', { minutes: minutes ?? null }))
}

export async function moveFloatingIslandDrag(): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  await invoke('floating_island_drag_move')
}

export async function endFloatingIslandDrag(): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  await invoke('floating_island_drag_end')
}

export async function openWorkbenchFromFloating(action: FloatingWorkbenchAction): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  await invoke('floating_island_open_workbench', { action })
}

export async function resetFloatingIslandPositionFromFloating(): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  await invoke('floating_island_reset_position')
}

export async function updateFloatingIslandOptions(options: {
  floating?: boolean
  floatingOnlyActive?: boolean
}): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  await invoke('floating_island_update_options', options)
}

export async function resetFloatingIslandPosition(): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  await invoke('reset_floating_island_position')
}

export async function notifyFloatingIslandRefresh(): Promise<void> {
  const invoke = tauriInvoke()
  if (!invoke) return
  await invoke('notify_floating_island_refresh')
}

export async function takePendingNotificationNavigation(): Promise<FloatingWorkbenchAction | null> {
  const invoke = tauriInvoke()
  if (!invoke) return null
  return (await invoke('take_pending_notification_navigation')) as FloatingWorkbenchAction | null
}
