<script setup lang="ts">
import { computed } from 'vue'

export type ButtonVariant = 'primary' | 'soft' | 'secondary' | 'ghost' | 'danger' | 'ghost-danger'
export type ButtonSize = 'md' | 'sm' | 'xs'

const props = withDefaults(defineProps<{
  variant?: ButtonVariant
  size?: ButtonSize
  icon?: boolean
  active?: boolean
  type?: 'button' | 'submit' | 'reset'
  disabled?: boolean
}>(), {
  variant: 'secondary',
  size: 'md',
  icon: false,
  active: false,
  type: 'button',
  disabled: false,
})

const classes = computed(() => [
  'ui-btn',
  `ui-btn-${props.variant}`,
  `ui-btn-${props.size}`,
  {
    'ui-btn-icon': props.icon,
    'is-active': props.active,
  },
])
</script>

<template>
  <button :type="type" :disabled="disabled" :class="classes">
    <slot />
  </button>
</template>
