<script lang="ts">
let nextDrawerId = 0
</script>

<script setup lang="ts">
import { computed, nextTick, ref, useSlots, watch } from 'vue'
import {
  provideOverlayPortal,
  useOverlayEntry,
  useOverlayPortalTarget,
} from '../../composables/useOverlayStack'
import LiveIcon from '../live/LiveIcon.vue'
import AppButton from './AppButton.vue'

const props = withDefaults(defineProps<{
  open: boolean
  title?: string
  side?: 'right' | 'left'
  width?: string
  closable?: boolean
  closeOnBackdrop?: boolean
  closeOnEsc?: boolean
  showClose?: boolean
  lockScroll?: boolean
  gradientSurface?: boolean
  flushBody?: boolean
  ariaLabel?: string
  panelClass?: string
  zIndex?: number
}>(), {
  side: 'right',
  width: '495px',
  closable: true,
  closeOnBackdrop: true,
  closeOnEsc: true,
  showClose: true,
  lockScroll: true,
  gradientSurface: false,
  flushBody: false,
  panelClass: '',
})

const emit = defineEmits<{
  'update:open': [value: boolean]
  close: []
}>()

const slots = useSlots()
const panelRef = ref<HTMLElement | null>(null)
const titleId = `ui-drawer-title-${++nextDrawerId}`
const teleportTarget = useOverlayPortalTarget()
const portalHost = provideOverlayPortal()

function requestClose() {
  if (!props.closable) return
  emit('update:open', false)
  emit('close')
}

const { stackOrder } = useOverlayEntry(() => props.open, {
  kind: 'drawer',
  lockScroll: props.lockScroll,
  restoreFocus: true,
  container: () => panelRef.value,
  onEscape: () => {
    if (!props.closeOnEsc) return false
    if (!props.closable) return true
    requestClose()
    return true
  },
})

const computedZIndex = computed(() => props.zIndex ?? (70 + Math.max(0, stackOrder.value) * 2))
const hasDefaultHeader = computed(() => Boolean(props.title || props.showClose))

watch(
  () => props.open,
  async (opened) => {
    if (!opened) return
    await nextTick()
    const panel = panelRef.value
    if (!panel) return
    const active = typeof document !== 'undefined' ? document.activeElement : null
    if (!active || !panel.contains?.(active)) {
      panel.focus?.()
    }
  },
)
</script>

<template>
  <Teleport :to="teleportTarget">
    <Transition name="ui-drawer">
      <div
        v-if="open"
        class="ui-drawer-root"
        :class="{ 'is-left': side === 'left' }"
        :style="{ zIndex: computedZIndex, '--ui-drawer-width': width }"
        role="presentation"
      >
        <div
          class="ui-drawer-scrim"
          aria-hidden="true"
          @click="closeOnBackdrop ? requestClose() : undefined"
        ></div>

        <section
          ref="panelRef"
          class="ui-drawer-panel"
          :class="[{ 'is-gradient': gradientSurface }, panelClass]"
          role="dialog"
          aria-modal="true"
          :aria-label="ariaLabel || (!title ? '侧边抽屉' : undefined)"
          :aria-labelledby="title && !ariaLabel ? titleId : undefined"
          tabindex="-1"
        >
          <slot name="header" :title-id="titleId" :close="requestClose">
            <header v-if="hasDefaultHeader" class="ui-drawer-header">
              <h2 v-if="title" :id="titleId" class="ui-drawer-title">{{ title }}</h2>
              <AppButton
                v-if="showClose"
                variant="ghost"
                size="xs"
                icon
                aria-label="关闭抽屉"
                :disabled="!closable"
                @click="requestClose"
              >
                <LiveIcon name="close" />
              </AppButton>
            </header>
          </slot>

          <div v-if="!flushBody" class="ui-drawer-body">
            <slot :close="requestClose" />
          </div>
          <slot v-else :close="requestClose" />

          <footer v-if="slots.footer" class="ui-drawer-footer">
            <slot name="footer" :close="requestClose" />
          </footer>
        </section>

        <div ref="portalHost" class="ui-overlay-portal-host"></div>
      </div>
    </Transition>
  </Teleport>
</template>
