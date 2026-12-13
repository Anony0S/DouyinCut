<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { activityPreferences } from '../appearance'
import ActivityIsland from '../components/ActivityIsland.vue'
import LiveIcon from '../components/live/LiveIcon.vue'
import {
  endFloatingIslandDrag,
  floatingIslandReady,
  floatingIslandSnooze,
  hasDesktopFloatingBridge,
  moveFloatingIslandDrag,
  openWorkbenchFromFloating,
  resetFloatingIslandPositionFromFloating,
  setFloatingIslandHitRegions,
  setFloatingIslandState,
  startFloatingIslandDrag,
  updateFloatingIslandOptions,
  type FloatingClientState,
  type FloatingWorkbenchAction,
  type HitRegion,
} from '../floating-island'
import { useSessionStore } from '../stores/session'

type IslandApi = {
  close: () => void
  leave: () => void
  measureHitRegions: () => HitRegion[]
}

const session = useSessionStore()
const desktop = hasDesktopFloatingBridge()
const mainInBackground = ref(!desktop)
const visible = ref(!desktop)
const layout = ref<FloatingClientState['layout']>(null)
const externalRevision = ref(0)
const island = ref<IslandApi>()
const stage = ref<HTMLElement>()
const menuRef = ref<HTMLElement>()
const menu = ref<{ x: number; y: number } | null>(null)
const lastHasActivity = ref(false)
const lastKeepOpen = ref(false)
let resizeObserver: ResizeObserver | undefined
const settleTimers: number[] = []
let hitFrame = 0
let dragging = false

function clearSettleTimers() {
  while (settleTimers.length) {
    const id = settleTimers.pop()
    if (id !== undefined) window.clearTimeout(id)
  }
}

function pushNativeState() {
  if (!desktop) return
  void setFloatingIslandState(lastHasActivity.value, lastKeepOpen.value || Boolean(menu.value)).catch(() => {})
}

function collectHitRegions(): HitRegion[] {
  const regions = island.value?.measureHitRegions() ?? []
  if (menu.value && menuRef.value) {
    const rect = menuRef.value.getBoundingClientRect()
    if (rect.width > 1 && rect.height > 1) {
      regions.push({ x: rect.left, y: rect.top, width: rect.width, height: rect.height })
    }
  }
  return regions
}

function syncHitRegionsNow() {
  if (!desktop) return
  void setFloatingIslandHitRegions(collectHitRegions()).catch(() => {})
}

function scheduleHitRegionSync(withSettle = false) {
  if (!desktop || dragging) return
  if (!hitFrame) {
    hitFrame = window.requestAnimationFrame(() => {
      hitFrame = 0
      syncHitRegionsNow()
    })
  }
  if (withSettle) {
    clearSettleTimers()
    settleTimers.push(window.setTimeout(syncHitRegionsNow, 150))
    settleTimers.push(window.setTimeout(syncHitRegionsNow, 330))
  }
}

function onStateChange(payload: {
  hasActivity: boolean
  keepOpen: boolean
  expanded: boolean
  pinned: boolean
  split: boolean
  mode: string
  dragging: boolean
}) {
  lastHasActivity.value = payload.hasActivity
  lastKeepOpen.value = payload.keepOpen
  dragging = payload.dragging
  if (dragging) clearSettleTimers()
  pushNativeState()
  void nextTick(() => scheduleHitRegionSync(true))
}

function closeMenu() {
  if (!menu.value) return
  menu.value = null
  pushNativeState()
  void nextTick(() => scheduleHitRegionSync(false))
}

function onContextMenu(pos: { x: number; y: number }) {
  menu.value = pos
  void nextTick(() => {
    const element = menuRef.value
    if (!element || !menu.value) return
    const { width, height } = element.getBoundingClientRect()
    const upward = layout.value?.upward
    const room = Math.min(layout.value?.room ?? window.innerHeight, window.innerHeight - 16)
    const anchor = layout.value?.anchorY ?? 8
    const top = upward ? anchor + 28 - room : anchor
    const y = upward ? pos.y - height - 6 : pos.y + 6
    menu.value = {
      x: Math.max(8, Math.min(pos.x, window.innerWidth - width - 8)),
      y: Math.max(top, Math.min(y, top + room - height)),
    }
  })
}

function onPointerDownDocument(event: PointerEvent) {
  if (!menu.value) return
  if (menuRef.value?.contains(event.target as Node)) return
  closeMenu()
}

function onKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape' && menu.value) {
    event.stopPropagation()
    closeMenu()
  }
}

function onFloatingState(event: Event) {
  const detail = (event as CustomEvent<FloatingClientState>).detail
  if (!detail) return
  applyFloatingState(detail)
}

function applyFloatingState(detail: FloatingClientState) {
  layout.value = detail.layout
  mainInBackground.value = Boolean(detail.mainInBackground)
  visible.value = Boolean(detail.visible)
  if (mainInBackground.value && !session.connected) {
    void session.connect().catch(() => {})
  }
  if (!visible.value) {
    closeMenu()
    island.value?.close()
  } else if (!dragging) {
    void nextTick(() => scheduleHitRegionSync(true))
  }
}

function onFloatingRefresh() {
  externalRevision.value += 1
}

function onExternalPointerLeave() {
  if (!menu.value) island.value?.leave()
}

async function handleOpenWorkbench(action: FloatingWorkbenchAction) {
  closeMenu()
  island.value?.close()
  await openWorkbenchFromFloating(action).catch(() => {})
}

async function handleResetPosition() {
  closeMenu()
  await resetFloatingIslandPositionFromFloating().catch(() => {})
}

async function handleToggleOnlyActive() {
  closeMenu()
  await updateFloatingIslandOptions({
    floatingOnlyActive: !activityPreferences.value.floatingOnlyActive,
  }).catch(() => {})
}

async function handleDisableFloating() {
  closeMenu()
  island.value?.close()
  await updateFloatingIslandOptions({ floating: false }).catch(() => {})
}

async function handleSnooze(minutes: 15 | 60) {
  closeMenu()
  island.value?.close()
  await floatingIslandSnooze(minutes).catch(() => {})
}

function handleDragStart(centerX: number, width: number) {
  closeMenu()
  void startFloatingIslandDrag(centerX, width).catch(() => {})
}

function handleDragMove() {
  void moveFloatingIslandDrag().catch(() => {})
}

function handleDragEnd() {
  void endFloatingIslandDrag().catch(() => {})
  scheduleHitRegionSync(false)
}

watch(menu, () => {
  pushNativeState()
  void nextTick(() => scheduleHitRegionSync(false))
})

onMounted(async () => {
  document.documentElement.classList.add('floating-island-page')
  document.body.classList.add('floating-island-page')
  window.addEventListener('douyincut-floating-state', onFloatingState)
  window.addEventListener('douyincut-floating-refresh', onFloatingRefresh)
  window.addEventListener('douyincut-floating-pointer-leave', onExternalPointerLeave)
  document.addEventListener('pointerdown', onPointerDownDocument, true)
  document.addEventListener('keydown', onKeyDown, true)

  if (typeof ResizeObserver !== 'undefined' && stage.value) {
    resizeObserver = new ResizeObserver(() => scheduleHitRegionSync(false))
    resizeObserver.observe(stage.value)
  }

  await session.connect().catch(() => {})
  if (desktop) {
    await nextTick()
    syncHitRegionsNow()
    const initial = await floatingIslandReady().catch(() => undefined)
    if (initial) applyFloatingState(initial)
    pushNativeState()
    scheduleHitRegionSync(true)
  }
})

onUnmounted(() => {
  clearSettleTimers()
  if (hitFrame) window.cancelAnimationFrame(hitFrame)
  resizeObserver?.disconnect()
  window.removeEventListener('douyincut-floating-state', onFloatingState)
  window.removeEventListener('douyincut-floating-refresh', onFloatingRefresh)
  window.removeEventListener('douyincut-floating-pointer-leave', onExternalPointerLeave)
  document.removeEventListener('pointerdown', onPointerDownDocument, true)
  document.removeEventListener('keydown', onKeyDown, true)
  document.documentElement.classList.remove('floating-island-page')
  document.body.classList.remove('floating-island-page')
})
</script>

<template>
  <div ref="stage" class="floating-stage" :class="{ upward: layout?.upward, 'menu-open': menu }"
    :style="{
      '--island-anchor': layout ? layout.anchorX + 'px' : '50vw',
      '--island-y': layout ? layout.anchorY + 'px' : '8px',
      '--island-room': layout ? layout.room + 'px' : '100dvh',
      '--island-opacity': activityPreferences.floatingOpacity / 100,
    }">
    <ActivityIsland
      ref="island"
      floating
      :active="mainInBackground"
      :visible="visible"
      :external-revision="externalRevision"
      @state-change="onStateChange"
      @drag-start="handleDragStart"
      @drag-move="handleDragMove"
      @drag-end="handleDragEnd"
      @open-workbench="handleOpenWorkbench"
      @context-menu="onContextMenu" />

    <div
      v-if="menu"
      ref="menuRef"
      class="floating-menu"
      role="menu"
      aria-label="桌面悬浮菜单"
      :style="{ left: `${menu.x}px`, top: `${menu.y}px` }"
      @contextmenu.prevent>
      <button type="button" class="floating-menu-item" role="menuitem" @click="handleOpenWorkbench({ kind: 'restore' })">
        <LiveIcon name="external" />
        <span>打开主窗口</span>
      </button>
      <button type="button" class="floating-menu-item" role="menuitem" @click="handleResetPosition">
        <LiveIcon name="layers" />
        <span>重置悬浮位置</span>
      </button>
      <button type="button" class="floating-menu-item" role="menuitemcheckbox"
        :aria-checked="activityPreferences.floatingOnlyActive"
        @click="handleToggleOnlyActive">
        <LiveIcon :name="activityPreferences.floatingOnlyActive ? 'check' : 'radio'" />
        <span>仅在有活动时显示</span>
      </button>
      <div class="floating-menu-divider" role="separator"></div>
      <button type="button" class="floating-menu-item" role="menuitem" @click="handleSnooze(15)">
        <LiveIcon name="clock" />
        <span>隐藏 15 分钟</span>
      </button>
      <button type="button" class="floating-menu-item" role="menuitem" @click="handleSnooze(60)">
        <LiveIcon name="clock" />
        <span>隐藏 1 小时</span>
      </button>
      <div class="floating-menu-divider" role="separator"></div>
      <button type="button" class="floating-menu-item danger" role="menuitem" @click="handleDisableFloating">
        <LiveIcon name="close" />
        <span>关闭桌面悬浮</span>
      </button>
    </div>
  </div>
</template>

<style>
html.floating-island-page,
body.floating-island-page,
body.floating-island-page #app {
  width: 100%;
  height: 100%;
  margin: 0;
  padding: 0;
  background: transparent !important;
  overflow: hidden;
}

body.floating-island-page #__vue-devtools-container__,
body.floating-island-page .vue-devtools__anchor {
  display: none !important;
}
</style>

<style scoped>
.floating-stage {
  position: relative;
  width: 100%;
  height: 100%;
  background: transparent;
  overflow: visible;
}

.floating-menu {
  position: fixed;
  z-index: 40;
  min-width: 176px;
  max-height: min(var(--island-room), 100dvh - 16px);
  overflow-y: auto;
  padding: 5px;
  border-radius: 12px;
  background: #f9fbff;
  color: var(--text);
  box-shadow: inset 0 0 0 1px rgb(30 58 115 / 18%), 0 12px 32px rgb(8 22 48 / 24%), 0 2px 8px rgb(8 22 48 / 12%);
  font-size: 12px;
}

:root[data-theme="dark"] .floating-menu {
  background: #14192a;
  box-shadow: inset 0 0 0 1px rgb(183 202 255 / 22%), 0 14px 36px rgb(0 0 0 / 50%), 0 2px 8px rgb(0 0 0 / 32%);
}

.floating-menu-item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  border-radius: 8px;
  color: var(--text);
  text-align: left;
  cursor: pointer;
}

.floating-menu-item:hover {
  background: var(--navigation-hover);
}

.floating-menu-item .live-icon {
  width: 14px;
  height: 14px;
  color: var(--accent-ink);
  flex: none;
}

.floating-menu-item.danger {
  color: var(--color-error, #be324e);
}

.floating-menu-item.danger .live-icon {
  color: currentColor;
}

.floating-menu-divider {
  height: 1px;
  margin: 4px 6px;
  background: var(--app-border);
}
</style>
