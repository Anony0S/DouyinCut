<script setup lang="ts">
import { computed } from 'vue'

export type BadgeTone = 'neutral' | 'info' | 'success' | 'warning' | 'error' | 'accent'
export type BadgeSize = 'sm' | 'xs'

const props = withDefaults(defineProps<{
  tone?: BadgeTone
  size?: BadgeSize
  pill?: boolean
}>(), {
  tone: 'neutral',
  size: 'sm',
  pill: false,
})

const classes = computed(() => [
  'ui-badge',
  `ui-badge-${props.tone}`,
  {
    'ui-badge-xs': props.size === 'xs',
    'ui-badge-pill': props.pill,
  },
])
</script>

<template>
  <span :class="classes">
    <slot />
  </span>
</template>
