<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import {
  closeWindow,
  isDesktopWindow,
  isWindowMaximized,
  minimizeWindow,
  setCustomTitlebarActive,
  toggleMaximizeWindow,
} from '../titlebar'

withDefaults(defineProps<{
  title: string
  showIcon?: boolean
}>(), {
  showIcon: true,
})

const desktop = isDesktopWindow()
const maximized = ref(false)
const focused = ref(typeof document !== 'undefined' ? document.hasFocus() : true)
let resizeFrame = 0

if (desktop) {
  setCustomTitlebarActive(true)
}

async function refreshMaximized() {
  maximized.value = await isWindowMaximized()
}

function onResize() {
  if (resizeFrame) return
  resizeFrame = window.requestAnimationFrame(() => {
    resizeFrame = 0
    void refreshMaximized()
  })
}

function onFocus() {
  focused.value = true
}

function onBlur() {
  focused.value = false
}

async function handleMinimize() {
  await minimizeWindow()
}

async function handleToggleMaximize() {
  maximized.value = await toggleMaximizeWindow()
}

async function handleClose() {
  await closeWindow()
}

onMounted(() => {
  if (!desktop) return
  setCustomTitlebarActive(true)
  void refreshMaximized()
  window.addEventListener('resize', onResize)
  window.addEventListener('focus', onFocus)
  window.addEventListener('blur', onBlur)
})

onUnmounted(() => {
  if (!desktop) return
  if (resizeFrame) {
    window.cancelAnimationFrame(resizeFrame)
    resizeFrame = 0
  }
  window.removeEventListener('resize', onResize)
  window.removeEventListener('focus', onFocus)
  window.removeEventListener('blur', onBlur)
  setCustomTitlebarActive(false)
})
</script>

<template>
  <header
    v-if="desktop"
    class="app-titlebar"
    :class="{ 'is-unfocused': !focused }"
    @contextmenu.prevent>
    <div class="app-titlebar-drag" data-tauri-drag-region>
      <span v-if="showIcon" class="app-titlebar-mark" aria-hidden="true">D</span>
      <span v-if="!$slots.center" class="app-titlebar-title">{{ title }}</span>
    </div>
    <slot name="center" />
    <div class="app-titlebar-controls" role="group" aria-label="窗口控制">
      <slot name="controls" />
      <button
        type="button"
        class="app-titlebar-btn"
        aria-label="最小化"
        title="最小化"
        @click="handleMinimize">
        <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.2" aria-hidden="true">
          <line x1="1.5" y1="6" x2="10.5" y2="6" />
        </svg>
      </button>
      <button
        type="button"
        class="app-titlebar-btn"
        :aria-label="maximized ? '还原窗口' : '最大化'"
        :title="maximized ? '还原窗口' : '最大化'"
        @click="handleToggleMaximize">
        <svg v-if="maximized" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.15" aria-hidden="true">
          <rect x="1.75" y="3.75" width="6.5" height="6.5" rx="0.75" />
          <path d="M3.75 3.75V2.5a.75.75 0 0 1 .75-.75h5a.75.75 0 0 1 .75.75v5a.75.75 0 0 1-.75.75H8.25" />
        </svg>
        <svg v-else viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.15" aria-hidden="true">
          <rect x="2" y="2" width="8" height="8" rx="0.75" />
        </svg>
      </button>
      <button
        type="button"
        class="app-titlebar-btn app-titlebar-btn-close"
        aria-label="关闭窗口"
        title="关闭窗口"
        @click="handleClose">
        <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" aria-hidden="true">
          <path d="M2.25 2.25l7.5 7.5M9.75 2.25l-7.5 7.5" />
        </svg>
      </button>
    </div>
  </header>
</template>
