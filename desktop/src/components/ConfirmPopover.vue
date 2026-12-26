<script lang="ts">
let activeClose: ((restoreFocus?: boolean) => void) | null = null
let nextId = 0
</script>

<script setup lang="ts">
import { nextTick, onDeactivated, onUnmounted, ref } from "vue"
import { registerOverlay, useOverlayPortalTarget } from "../composables/useOverlayStack"

type ConfirmAction = () => void | Promise<void>

const props = withDefaults(defineProps<{
  title: string
  message: string
  confirmAction: ConfirmAction
  confirmLabel?: string
  cancelLabel?: string
  disabled?: boolean
  confirmColor?: "error" | "neutral"
}>(), {
  confirmLabel: "确定删除",
  cancelLabel: "取消",
  disabled: false,
  confirmColor: "error",
})

const opened = ref(false)
const pending = ref(false)
const trigger = ref<HTMLElement | null>(null)
const popover = ref<HTMLElement | null>(null)
const position = ref<Record<string, string>>({})
const popoverId = `confirm-popover-${++nextId}`
const cancelButton = ref<HTMLButtonElement | null>(null)
const portalTarget = useOverlayPortalTarget()
let unregisterOverlay: ((restoreFocus?: boolean) => void) | null = null

function clamp(value: number, min: number, max: number) {
  return Math.min(Math.max(value, min), Math.max(min, max))
}

function updatePosition() {
  const anchor = trigger.value
  if (!anchor) return
  const rect = anchor.getBoundingClientRect()
  const viewportWidth = window.innerWidth
  const viewportHeight = window.innerHeight
  const width = Math.min(360, Math.max(0, viewportWidth - 24))
  const horizontal = clamp(rect.left, 12, viewportWidth - width - 12)
  const spaceBelow = viewportHeight - rect.bottom - 20
  const spaceAbove = rect.top - 20
  const below = spaceBelow >= 180 || spaceBelow >= spaceAbove
  const maxHeight = Math.max(0, Math.min(420, below ? spaceBelow : spaceAbove))
  position.value = {
    width: `${width}px`,
    left: `${horizontal}px`,
    ...(below ? { top: `${Math.max(12, rect.bottom + 8)}px` }
      : { bottom: `${Math.max(12, viewportHeight - rect.top + 8)}px` }),
    maxHeight: `${maxHeight}px`,
  }
}

function removeListeners() {
  window.removeEventListener("pointerdown", onOutside, true)
  window.removeEventListener("resize", updatePosition)
  window.removeEventListener("scroll", updatePosition, true)
  if (unregisterOverlay) {
    const fn = unregisterOverlay
    unregisterOverlay = null
    fn(false)
  }
}

function close(restoreFocus = true) {
  if (!opened.value) return
  opened.value = false
  removeListeners()
  if (activeClose === close) activeClose = null
  const target = trigger.value
  if (restoreFocus) void nextTick(() => target?.focus())
}

async function open(event?: { currentTarget?: EventTarget | null; target?: EventTarget | null }) {
  if (props.disabled || pending.value) return
  activeClose?.(false)
  const current = event?.currentTarget
  const currentElement = current && typeof current === "object" && "getBoundingClientRect" in current
    ? current as HTMLElement
    : null
  const target = event?.target
  const targetElement = target && typeof target === "object" && "closest" in target
    ? target as HTMLElement
    : null
  trigger.value = currentElement ?? targetElement?.closest("button") ?? null
  if (!trigger.value) return
  activeClose = close
  updatePosition()
  opened.value = true
  window.addEventListener("pointerdown", onOutside, true)
  window.addEventListener("resize", updatePosition)
  window.addEventListener("scroll", updatePosition, true)
  unregisterOverlay = registerOverlay({
    kind: "popover",
    lockScroll: false,
    restoreFocus: false,
    container: () => popover.value,
    onEscape: () => {
      close(true)
      return true
    },
  }).unregister
  await nextTick()
  updatePosition()
  cancelButton.value?.focus()
}

function onOutside(event: PointerEvent) {
  const target = event.target as Node | null
  if (target && (popover.value?.contains(target) || trigger.value?.contains(target))) return
  close()
}

async function confirm() {
  if (pending.value || props.disabled) return
  pending.value = true
  try {
    await props.confirmAction()
    close()
  } catch {
    // Callers report action failures through the existing Toast flow.
  } finally {
    pending.value = false
  }
}

onDeactivated(() => close(false))
onUnmounted(() => {
  if (activeClose === close) activeClose = null
  removeListeners()
})
</script>

<template>
  <span class="confirm-popover-anchor">
    <slot :open="open" :expanded="opened" :popover-id="popoverId" />
  </span>
  <Teleport :to="portalTarget">
    <Transition name="app-popover">
      <div
        v-if="opened"
        :id="popoverId"
        ref="popover"
        class="confirm-popover"
        :style="position"
        role="dialog"
        aria-modal="false"
        :aria-labelledby="`${popoverId}-title`"
        :aria-describedby="`${popoverId}-message`">
        <strong :id="`${popoverId}-title`" class="confirm-popover-title">{{ title }}</strong>
        <p :id="`${popoverId}-message`" class="confirm-popover-message">{{ message }}</p>
        <div class="confirm-popover-actions">
          <button ref="cancelButton" type="button" class="ui-btn ui-btn-ghost ui-btn-sm" :disabled="pending" :aria-label="cancelLabel" @click="close()">
            {{ cancelLabel }}
          </button>
          <button type="button" class="ui-btn ui-btn-sm" :class="confirmColor === 'error' ? 'ui-btn-danger' : 'ui-btn-primary'" :disabled="pending || disabled" :aria-label="confirmLabel" @click="confirm">
            {{ pending ? "处理中…" : confirmLabel }}
          </button>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>
