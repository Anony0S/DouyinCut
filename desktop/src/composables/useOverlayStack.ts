import {
  computed,
  inject,
  nextTick,
  onBeforeUnmount,
  provide,
  ref,
  watch,
  type ComputedRef,
  type InjectionKey,
  type Ref,
  type WatchSource,
} from 'vue'

export type OverlayKind = 'dialog' | 'drawer' | 'popover'

export interface OverlayEntryOptions {
  kind: OverlayKind
  lockScroll?: boolean
  restoreFocus?: boolean
  container?: () => HTMLElement | null | undefined
  onEscape?: (event: KeyboardEvent) => boolean | void
}

interface ActiveOverlay {
  id: number
  kind: OverlayKind
  lockScroll: boolean
  restoreFocus: boolean
  previousFocus: HTMLElement | null
  container?: () => HTMLElement | null | undefined
  onEscape?: (event: KeyboardEvent) => boolean | void
}

export const OVERLAY_PORTAL_KEY: InjectionKey<Ref<HTMLElement | null>> = Symbol('douyincut.overlayPortal')

const stack: ActiveOverlay[] = []
let nextOverlayId = 1
let listening = false
let scrollLockCount = 0
let savedBodyOverflow: string | null = null

export function hasOpenNativeSelect(container?: HTMLElement | null): boolean {
  if (typeof CSS === 'undefined' || typeof CSS.supports !== 'function') return false
  if (!CSS.supports('selector(select:open)')) return false
  const root = container ?? (typeof document !== 'undefined' ? document : null)
  if (!root || typeof root.querySelector !== 'function') return false
  try {
    return Boolean(root.querySelector('select:open'))
  } catch {
    return false
  }
}

function isNativeOptionTarget(event: KeyboardEvent): boolean {
  if (typeof HTMLOptionElement === 'undefined') return false
  return event.target instanceof HTMLOptionElement
}

function acquireScrollLock() {
  scrollLockCount += 1
  if (scrollLockCount !== 1 || typeof document === 'undefined' || !document.body?.style) return
  savedBodyOverflow = document.body.style.overflow ?? ''
  document.body.style.overflow = 'hidden'
}

function releaseScrollLock() {
  if (scrollLockCount <= 0) return
  scrollLockCount -= 1
  if (scrollLockCount !== 0 || typeof document === 'undefined' || !document.body?.style) return
  if (savedBodyOverflow !== null) {
    document.body.style.overflow = savedBodyOverflow
    savedBodyOverflow = null
  }
}

function handleGlobalKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape') return
  if (event.defaultPrevented || event.isComposing) return
  const top = stack[stack.length - 1]
  if (!top) return

  // Allow native <select> option menus to close on first Escape before closing the overlay.
  if (isNativeOptionTarget(event) || hasOpenNativeSelect(top.container?.())) {
    return
  }

  if (!top.onEscape) return
  const handled = top.onEscape(event)
  if (handled !== false) {
    event.preventDefault?.()
    event.stopPropagation?.()
  }
}

function ensureListener() {
  if (listening || typeof window === 'undefined' || typeof window.addEventListener !== 'function') return
  window.addEventListener('keydown', handleGlobalKeydown, true)
  listening = true
}

function teardownListenerIfEmpty() {
  if (!listening || stack.length > 0) return
  if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
    window.removeEventListener('keydown', handleGlobalKeydown, true)
  }
  listening = false
}

function captureActiveElement(): HTMLElement | null {
  if (typeof document === 'undefined') return null
  const active = document.activeElement
  return active && typeof (active as HTMLElement).focus === 'function' ? (active as HTMLElement) : null
}

function restoreElementFocus(target: HTMLElement | null) {
  if (!target || typeof target.focus !== 'function') return
  if (typeof document !== 'undefined' && 'isConnected' in target && !target.isConnected) return
  void nextTick(() => {
    try {
      target.focus()
    } catch {
      // Ignore focus failures on unmounted/inert elements.
    }
  })
}

export function registerOverlay(options: OverlayEntryOptions): {
  id: number
  order: number
  unregister: (restoreFocus?: boolean) => void
} {
  const id = nextOverlayId++
  const entry: ActiveOverlay = {
    id,
    kind: options.kind,
    lockScroll: Boolean(options.lockScroll),
    restoreFocus: options.restoreFocus !== false,
    previousFocus: captureActiveElement(),
    container: options.container,
    onEscape: options.onEscape,
  }
  stack.push(entry)
  const order = stack.length
  if (entry.lockScroll) acquireScrollLock()
  ensureListener()

  let removed = false
  const unregister = (shouldRestoreFocus?: boolean) => {
    if (removed) return
    removed = true
    const idx = stack.findIndex(item => item.id === id)
    if (idx >= 0) stack.splice(idx, 1)
    if (entry.lockScroll) releaseScrollLock()
    teardownListenerIfEmpty()
    const doRestore = shouldRestoreFocus ?? entry.restoreFocus
    if (doRestore) restoreElementFocus(entry.previousFocus)
  }

  return { id, order, unregister }
}

export function isTopOverlay(id: number): boolean {
  const top = stack[stack.length - 1]
  return Boolean(top && top.id === id)
}

export function getOverlayStackDepth(): number {
  return stack.length
}

export function getScrollLockCount(): number {
  return scrollLockCount
}

export function provideOverlayPortal(): Ref<HTMLElement | null> {
  const portalHost = ref<HTMLElement | null>(null)
  provide(OVERLAY_PORTAL_KEY, portalHost)
  return portalHost
}

export function useOverlayPortalTarget(): ComputedRef<HTMLElement | string> {
  const parentHost = inject(OVERLAY_PORTAL_KEY, null)
  return computed(() => parentHost?.value ?? 'body')
}

export function useOverlayEntry(
  isOpen: WatchSource<boolean>,
  options: OverlayEntryOptions,
): { stackOrder: Ref<number>; overlayId: Ref<number | null> } {
  const stackOrder = ref(0)
  const overlayId = ref<number | null>(null)
  let cleanup: ((restoreFocus?: boolean) => void) | null = null

  function deactivate(restoreFocus?: boolean) {
    if (!cleanup) return
    const fn = cleanup
    cleanup = null
    stackOrder.value = 0
    overlayId.value = null
    fn(restoreFocus)
  }

  watch(
    isOpen,
    (open) => {
      if (open) {
        if (!cleanup) {
          const handle = registerOverlay(options)
          stackOrder.value = handle.order
          overlayId.value = handle.id
          cleanup = handle.unregister
        }
      } else {
        deactivate()
      }
    },
    { immediate: true },
  )

  onBeforeUnmount(() => {
    deactivate(false)
  })

  return { stackOrder, overlayId }
}

export function resetOverlayStackForTest() {
  while (stack.length > 0) {
    const entry = stack.pop()
    if (entry?.lockScroll) releaseScrollLock()
  }
  teardownListenerIfEmpty()
}
