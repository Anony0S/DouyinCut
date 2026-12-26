<script lang="ts">
let nextModalId = 0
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

export type ModalSize = 'sm' | 'md' | 'lg' | 'xl' | 'custom'

const props = withDefaults(defineProps<{
  open: boolean
  title?: string
  description?: string
  size?: ModalSize
  danger?: boolean
  closable?: boolean
  closeOnBackdrop?: boolean
  closeOnEsc?: boolean
  showClose?: boolean
  lockScroll?: boolean
  flushBody?: boolean
  role?: 'dialog' | 'alertdialog'
  ariaLabel?: string
  ariaLabelledby?: string
  boxClass?: string
  bodyClass?: string
  zIndex?: number
}>(), {
  size: 'md',
  danger: false,
  closable: true,
  closeOnBackdrop: true,
  closeOnEsc: true,
  showClose: true,
  lockScroll: true,
  flushBody: false,
  role: 'dialog',
  boxClass: '',
  bodyClass: '',
})

const emit = defineEmits<{
  'update:open': [value: boolean]
  close: []
}>()

const slots = useSlots()
const boxRef = ref<HTMLElement | null>(null)
const fallbackTitleId = `ui-modal-title-${++nextModalId}`
const titleId = computed(() => props.ariaLabelledby || (props.title || slots.header ? fallbackTitleId : undefined))
const teleportTarget = useOverlayPortalTarget()
const portalHost = provideOverlayPortal()

function requestClose() {
  if (!props.closable) return
  emit('update:open', false)
  emit('close')
}

const { stackOrder } = useOverlayEntry(() => props.open, {
  kind: 'dialog',
  lockScroll: props.lockScroll,
  restoreFocus: true,
  container: () => boxRef.value,
  onEscape: () => {
    if (!props.closeOnEsc) return false
    if (!props.closable) return true
    requestClose()
    return true
  },
})

const computedZIndex = computed(() => props.zIndex ?? (80 + Math.max(0, stackOrder.value) * 2))
const hasHeader = computed(() => Boolean(props.title || props.description || slots.header || slots.icon || props.showClose))

watch(
  () => props.open,
  async (opened) => {
    if (!opened) return
    await nextTick()
    const box = boxRef.value
    if (!box) return
    const active = typeof document !== 'undefined' ? document.activeElement : null
    if (!active || !box.contains?.(active)) {
      box.focus?.()
    }
  },
)
</script>

<template>
  <Teleport :to="teleportTarget">
    <Transition name="ui-modal">
      <div
        v-if="open"
        class="ui-modal-root"
        :style="{ zIndex: computedZIndex }"
        role="presentation"
      >
        <div
          class="ui-modal-scrim"
          aria-hidden="true"
          @click="closeOnBackdrop ? requestClose() : undefined"
        ></div>

        <section
          ref="boxRef"
          class="ui-modal-box"
          :class="[size !== 'custom' ? `ui-modal-size-${size}` : '', boxClass]"
          :role="role"
          aria-modal="true"
          :aria-label="!titleId ? ariaLabel : undefined"
          :aria-labelledby="titleId"
          tabindex="-1"
        >
          <header v-if="hasHeader" class="ui-modal-header">
            <slot name="header" :title-id="titleId" :close="requestClose">
              <div class="ui-modal-header-main">
                <div class="ui-modal-title-row">
                  <h2 v-if="title" :id="titleId" class="ui-modal-title" :class="{ 'is-danger': danger }">
                    <span v-if="slots.icon" class="ui-modal-title-icon" aria-hidden="true">
                      <slot name="icon" />
                    </span>
                    <span>{{ title }}</span>
                  </h2>
                  <slot name="header-extra" />
                </div>
                <p v-if="description" class="ui-modal-description">{{ description }}</p>
              </div>
            </slot>

            <div v-if="showClose" class="ui-modal-header-actions">
              <AppButton
                variant="ghost"
                size="xs"
                icon
                aria-label="关闭窗口"
                :disabled="!closable"
                @click="requestClose"
              >
                <LiveIcon name="close" />
              </AppButton>
            </div>
          </header>

          <div class="ui-modal-body" :class="[{ 'is-flush': flushBody || !hasHeader }, bodyClass]">
            <slot :close="requestClose" />
          </div>

          <footer v-if="slots.footer" class="ui-modal-footer">
            <slot name="footer" :close="requestClose" />
          </footer>
        </section>

        <!-- Sibling of .ui-modal-box (no CSS transform ancestor) so child fixed popovers align to viewport -->
        <div ref="portalHost" class="ui-overlay-portal-host"></div>
      </div>
    </Transition>
  </Teleport>
</template>
