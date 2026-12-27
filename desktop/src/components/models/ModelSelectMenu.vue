<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import LiveIcon from '../live/LiveIcon.vue'
import { useOverlayEntry, useOverlayPortalTarget } from '../../composables/useOverlayStack'
import {
  buildGroupedModelOptions,
  CAPABILITY_BADGE_CLASS,
  CAPABILITY_LABELS,
  isLoopbackUrl,
  resolveBindingDisplay,
  type ModelBinding,
  type ModelCapability,
  type ModelHubState,
} from '../../services/models'

const props = withDefaults(
  defineProps<{
    hub: ModelHubState | null
    modelValue: ModelBinding | null
    capability?: ModelCapability
    variant?: 'select' | 'chip'
    chipLabel?: string
    placeholder?: string
    nullLabel?: string
    nullSubLabel?: string
    allowNull?: boolean
    disabled?: boolean
    align?: 'left' | 'right'
  }>(),
  {
    variant: 'select',
    chipLabel: '模型',
    placeholder: '选择模型…',
    nullLabel: '未指定',
    nullSubLabel: '',
    allowNull: false,
    disabled: false,
    align: 'left',
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: ModelBinding | null]
  'manage-providers': []
}>()

const open = ref(false)
const showAll = ref(false)
const query = ref('')
const triggerRef = ref<HTMLButtonElement | null>(null)
const menuRef = ref<HTMLElement | null>(null)
const searchInputRef = ref<HTMLInputElement | null>(null)
const menuStyle = ref<Record<string, string>>({})
const portalTarget = useOverlayPortalTarget()

const resolvedCurrent = computed(() => resolveBindingDisplay(props.hub, props.modelValue))

const allGroups = computed(() => buildGroupedModelOptions(props.hub, props.capability, showAll.value))
const unfilteredCount = computed(() =>
  buildGroupedModelOptions(props.hub, undefined, true).reduce((sum, g) => sum + g.models.length, 0),
)

const filteredGroups = computed(() => {
  const q = query.value.trim().toLowerCase()
  if (!q) return allGroups.value
  const tokens = q.split(/\s+/).filter(Boolean)
  return allGroups.value
    .map((group) => ({
      provider: group.provider,
      models: group.models.filter((m) => {
        const hay = `${group.provider.name} ${m.display_name} ${m.id}`.toLowerCase()
        return tokens.every((tok) => hay.includes(tok))
      }),
    }))
    .filter((group) => group.models.length > 0)
})

function isSelected(providerId: string, modelId: string) {
  return props.modelValue?.provider_id === providerId && props.modelValue?.model_id === modelId
}

function selectModel(binding: ModelBinding | null) {
  emit('update:modelValue', binding)
  closeMenu()
}

function closeMenu() {
  open.value = false
  query.value = ''
}

function positionMenu() {
  const anchor = triggerRef.value
  if (!anchor || typeof window === 'undefined') return
  const rect = anchor.getBoundingClientRect()
  const vw = window.innerWidth || 1280
  const vh = window.innerHeight || 800
  const width = Math.min(Math.max(rect.width, 320), vw - 24)
  const preferredLeft = props.align === 'right' ? rect.right - width : rect.left
  const left = Math.max(12, Math.min(preferredLeft, vw - width - 12))
  const menuEl = menuRef.value
  if (menuEl?.style) {
    menuEl.style.width = `${Math.round(width)}px`
    menuEl.style.maxHeight = 'none'
  }
  const menuHeight = Math.min(menuEl?.offsetHeight || 340, 380)
  const spaceBelow = Math.max(0, vh - rect.bottom - 18)
  const spaceAbove = Math.max(0, rect.top - 18)
  const placeAbove = spaceBelow < Math.min(menuHeight, 240) && spaceAbove > spaceBelow
  if (Math.max(spaceAbove, spaceBelow) < 120) {
    menuStyle.value = {
      top: '12px',
      left: `${Math.round(left)}px`,
      width: `${Math.round(width)}px`,
      maxHeight: `${Math.min(380, Math.max(40, Math.round(vh - 24)))}px`,
    }
  } else if (placeAbove) {
    menuStyle.value = {
      bottom: `${Math.round(vh - rect.top + 6)}px`,
      left: `${Math.round(left)}px`,
      width: `${Math.round(width)}px`,
      maxHeight: `${Math.min(380, Math.round(spaceAbove))}px`,
    }
  } else {
    menuStyle.value = {
      top: `${Math.round(rect.bottom + 6)}px`,
      left: `${Math.round(left)}px`,
      width: `${Math.round(width)}px`,
      maxHeight: `${Math.min(380, Math.round(spaceBelow))}px`,
    }
  }
}

async function toggleMenu() {
  if (props.disabled) return
  if (open.value) {
    closeMenu()
    return
  }
  open.value = true
  await nextTick()
  positionMenu()
  await nextTick()
  positionMenu()
  searchInputRef.value?.focus()
}

function onPointerDown(event: PointerEvent) {
  if (!open.value) return
  const target = event.target as Node | null
  if (!target) return
  if (triggerRef.value?.contains(target) || menuRef.value?.contains(target)) return
  closeMenu()
}

useOverlayEntry(() => open.value, {
  kind: 'popover',
  lockScroll: false,
  restoreFocus: false,
  container: () => menuRef.value,
  onEscape: () => {
    closeMenu()
    triggerRef.value?.focus()
    return true
  },
})

function onViewportChange() {
  if (open.value) positionMenu()
}

onMounted(() => {
  window.addEventListener('pointerdown', onPointerDown, true)
  window.addEventListener('resize', onViewportChange)
  window.addEventListener('scroll', onViewportChange, true)
})

onUnmounted(() => {
  window.removeEventListener('pointerdown', onPointerDown, true)
  window.removeEventListener('resize', onViewportChange)
  window.removeEventListener('scroll', onViewportChange, true)
})
</script>

<template>
  <div class="model-picker-root" :class="`is-${variant}`">
    <button
      ref="triggerRef"
      type="button"
      :class="
        variant === 'chip'
          ? ['param-chip', 'model-picker-chip', { 'is-open': open, 'is-active': Boolean(modelValue) }]
          : ['model-picker-trigger', { 'is-open': open, 'is-empty': !modelValue && !allowNull }]
      "
      :aria-expanded="open"
      aria-haspopup="listbox"
      :disabled="disabled"
      @click="toggleMenu"
    >
      <template v-if="variant === 'chip'">
        <span class="param-chip-label">{{ chipLabel }}</span>
        <strong class="model-picker-chip-value">
          <template v-if="resolvedCurrent">{{ resolvedCurrent.modelLabel }}</template>
          <template v-else>{{ nullLabel }}</template>
        </strong>
        <span class="param-chip-caret" aria-hidden="true">▾</span>
      </template>
      <template v-else>
        <div class="model-picker-trigger-main">
          <template v-if="resolvedCurrent">
            <span class="model-picker-trigger-title">{{ resolvedCurrent.modelLabel }}</span>
            <span class="model-picker-trigger-provider" :class="{ 'text-warning': resolvedCurrent.missing }">
              {{ resolvedCurrent.providerName }}{{ resolvedCurrent.missing ? '（已停用/缺失）' : '' }}
            </span>
          </template>
          <template v-else-if="allowNull">
            <span class="model-picker-trigger-title">{{ nullLabel }}</span>
            <span v-if="nullSubLabel" class="model-picker-trigger-provider">{{ nullSubLabel }}</span>
          </template>
          <template v-else>
            <span class="model-picker-trigger-placeholder">{{ placeholder }}</span>
          </template>
        </div>
        <LiveIcon name="chevron-down" class="model-picker-chevron" />
      </template>
    </button>

    <Teleport :to="portalTarget">
      <div
        v-if="open"
        ref="menuRef"
        role="listbox"
        class="model-picker-popover"
        :style="menuStyle"
      >
        <div class="model-picker-search-bar">
          <LiveIcon name="search" class="model-picker-search-icon" />
          <input
            ref="searchInputRef"
            v-model="query"
            type="text"
            class="model-picker-search-input"
            autocomplete="off"
            placeholder="搜索模型或服务商…"
          />
          <button
            v-if="query"
            type="button"
            class="model-picker-clear"
            aria-label="清空搜索"
            @click="query = ''"
          >
            <LiveIcon name="close" />
          </button>
        </div>

        <div class="model-picker-list">
          <button
            v-if="allowNull"
            type="button"
            role="option"
            class="model-picker-option"
            :class="{ 'is-selected': !modelValue }"
            :aria-selected="!modelValue"
            @click="selectModel(null)"
          >
            <div class="min-w-0 flex-1">
              <div class="model-picker-option-name">{{ nullLabel }}</div>
              <div v-if="nullSubLabel" class="model-picker-option-id">{{ nullSubLabel }}</div>
            </div>
            <LiveIcon v-if="!modelValue" name="check" class="model-picker-check" />
          </button>

          <template v-if="filteredGroups.length">
            <div v-for="group in filteredGroups" :key="group.provider.id" class="model-picker-group">
              <div class="model-picker-group-head">
                <span class="truncate">{{ group.provider.name }}</span>
                <span
                  v-if="!group.provider.has_api_key && !isLoopbackUrl(group.provider.base_url || group.provider.asr_base_url || group.provider.image_base_url)"
                  class="ui-badge ui-badge-xs ui-badge-warning shrink-0"
                >
                  未填密钥
                </span>
              </div>
              <button
                v-for="model in group.models"
                :key="`${group.provider.id}:${model.id}`"
                type="button"
                role="option"
                class="model-picker-option"
                :class="{ 'is-selected': isSelected(group.provider.id, model.id) }"
                :aria-selected="isSelected(group.provider.id, model.id)"
                @click="selectModel({ provider_id: group.provider.id, model_id: model.id })"
              >
                <div class="min-w-0 flex-1">
                  <div class="flex items-center gap-1.5 min-w-0">
                    <span class="model-picker-option-name truncate">{{ model.display_name || model.id }}</span>
                    <span
                      v-for="cap in model.capabilities"
                      :key="cap"
                      class="ui-badge ui-badge-xs shrink-0"
                      :class="CAPABILITY_BADGE_CLASS[cap]"
                    >
                      {{ CAPABILITY_LABELS[cap] }}
                    </span>
                  </div>
                  <div v-if="model.display_name && model.display_name !== model.id" class="model-picker-option-id truncate">
                    {{ model.id }}
                  </div>
                </div>
                <LiveIcon
                  v-if="isSelected(group.provider.id, model.id)"
                  name="check"
                  class="model-picker-check"
                />
              </button>
            </div>
          </template>
          <div v-else class="model-picker-empty">
            <p class="m-0">
              {{
                query
                  ? '没有匹配的模型'
                  : capability && !showAll && unfilteredCount > 0
                    ? `暂无标记为「${CAPABILITY_LABELS[capability]}」的已启用模型`
                    : '尚未配置可用模型服务商'
              }}
            </p>
            <button
              v-if="capability && !showAll && unfilteredCount > 0"
              type="button"
              class="ui-btn ui-btn-ghost ui-btn-xs text-[var(--accent-ink)] mt-1"
              @click="showAll = true"
            >
              显示全部已启用模型（{{ unfilteredCount }}）
            </button>
          </div>
        </div>

        <div class="model-picker-footer">
          <label v-if="capability" class="model-picker-show-all">
            <input v-model="showAll" type="checkbox" class="ui-checkbox ui-checkbox-xs" />
            <span>显示全部能力</span>
          </label>
          <span v-else></span>
          <button
            type="button"
            class="model-picker-manage-btn"
            @click="closeMenu(); emit('manage-providers')"
          >
            <LiveIcon name="settings" />
            <span>管理服务商</span>
          </button>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.model-picker-root.is-select {
  width: 100%;
  min-width: 0;
}

.model-picker-root.is-chip {
  display: inline-flex;
}

.model-picker-chip-value {
  max-width: 148px;
  line-height: 1.4;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.model-picker-trigger {
  width: 100%;
  min-height: 36px;
  padding: 6px 10px 6px 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  border: 1px solid var(--app-border);
  border-radius: 8px;
  background: var(--color-base-100);
  color: var(--color-base-content);
  text-align: left;
  transition: border-color 140ms ease, box-shadow 140ms ease, background 140ms ease;
}

.model-picker-trigger:hover:not(:disabled) {
  border-color: var(--accent-border);
}

.model-picker-trigger.is-open {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 2px var(--accent-soft);
}

.model-picker-trigger:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.model-picker-trigger-main {
  min-width: 0;
  flex: 1;
  display: flex;
  align-items: center;
  gap: 8px;
  overflow: hidden;
}

.model-picker-trigger-title {
  font-size: 13px;
  font-weight: 550;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.model-picker-trigger-provider {
  font-size: 11.5px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex-shrink: 1;
}

.model-picker-trigger-placeholder {
  font-size: 13px;
  color: var(--text-muted);
}

.model-picker-chevron {
  width: 15px;
  height: 15px;
  flex: none;
  opacity: 0.65;
  transition: transform 140ms ease;
}

.model-picker-trigger.is-open .model-picker-chevron {
  transform: rotate(180deg);
}

.model-picker-popover {
  position: fixed;
  z-index: 9999;
  display: flex;
  flex-direction: column;
  max-height: 380px;
  border: 1px solid var(--app-border);
  border-radius: 12px;
  background: var(--color-base-100);
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.22);
  overflow: hidden;
}

.model-picker-search-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 10px;
  border-bottom: 1px solid var(--app-border);
  background: var(--surface-soft);
}

.model-picker-search-icon {
  width: 14px;
  height: 14px;
  opacity: 0.55;
  flex: none;
}

.model-picker-search-input {
  flex: 1;
  min-width: 0;
  border: none;
  background: transparent;
  color: var(--color-base-content);
  font-size: 12.5px;
  outline: none;
}

.model-picker-clear {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border: none;
  border-radius: 4px;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
}

.model-picker-clear:hover {
  background: var(--surface-hover, rgba(127, 127, 127, 0.14));
  color: var(--color-base-content);
}

.model-picker-clear .live-icon {
  width: 12px;
  height: 12px;
}

.model-picker-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.model-picker-group {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.model-picker-group + .model-picker-group {
  margin-top: 4px;
  padding-top: 4px;
  border-top: 1px solid var(--app-border);
}

.model-picker-group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 3px 8px;
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
}

.model-picker-option {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 8px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--color-base-content);
  text-align: left;
  cursor: pointer;
  transition: background 120ms ease, border-color 120ms ease;
}

.model-picker-option:hover {
  background: var(--surface-soft);
}

.model-picker-option.is-selected {
  background: var(--accent-soft);
  border-color: var(--accent-border);
}

.model-picker-option-name {
  font-size: 12.5px;
  font-weight: 550;
  line-height: 1.3;
}

.model-picker-option-id {
  font-size: 11px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  color: var(--text-muted);
  margin-top: 1px;
}

.model-picker-check {
  width: 14px;
  height: 14px;
  color: var(--color-primary);
  flex: none;
}

.model-picker-empty {
  padding: 20px 12px;
  text-align: center;
  font-size: 12px;
  color: var(--text-muted);
}

.model-picker-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 10px;
  border-top: 1px solid var(--app-border);
  background: var(--surface-soft);
}

.model-picker-show-all {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  color: var(--text-muted);
  cursor: pointer;
  user-select: none;
  margin: 0 !important;
}

.model-picker-manage-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: none;
  background: transparent;
  color: var(--color-primary);
  font-size: 11.5px;
  font-weight: 550;
  cursor: pointer;
  padding: 2px 4px;
  border-radius: 6px;
}

.model-picker-manage-btn:hover {
  background: var(--accent-soft);
}

.model-picker-manage-btn .live-icon {
  width: 13px;
  height: 13px;
}
</style>
