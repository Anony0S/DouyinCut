<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import type { CloudConfig } from '../../api'
import {
  formatMillis,
  libraryTrackDurationMs,
  libraryTrackLoudness,
  type Brief,
  type FinecutSettings,
  type FinecutSkill,
  type LibraryTrack,
  type SkillCategory,
} from '../../services/finecut'
import { useOverlayEntry } from '../../composables/useOverlayStack'
import LiveIcon from '../live/LiveIcon.vue'
import ModelSelectMenu from '../models/ModelSelectMenu.vue'
import {
  effectiveRoleBinding,
  resolveBindingDisplay,
  type ModelBinding,
  type ModelHubState,
} from '../../services/models'

const props = defineProps<{
  active: boolean
  brief: Brief
  busy: boolean
  cloud?: CloudConfig | null
  modelHub?: ModelHubState | null
  settingsState: FinecutSettings
  libraryTracks: LibraryTrack[]
  libraryScanning: boolean
  libraryError: string
  selectedLibraryTrack: LibraryTrack | null
  availableSkills?: FinecutSkill[]
}>()

const emit = defineEmits<{
  'open-cloud-settings': []
  'open-skills-manager': []
  'open-model-providers': []
  'select-track': [track: LibraryTrack]
  'rescan-library': []
}>()

const selectedModelOverride = computed<ModelBinding | null>({
  get() {
    if (props.brief.provider_id && props.brief.model_id) {
      return { provider_id: props.brief.provider_id, model_id: props.brief.model_id }
    }
    return null
  },
  set(val) {
    props.brief.provider_id = val?.provider_id || ''
    props.brief.model_id = val?.model_id || ''
  },
})

const defaultFinecutDisplay = computed(() => {
  const binding = effectiveRoleBinding(props.modelHub || null, 'finecut')
  return resolveBindingDisplay(props.modelHub || null, binding)
})

const defaultModelChipLabel = computed(() =>
  defaultFinecutDisplay.value
    ? defaultFinecutDisplay.value.modelLabel
    : props.cloud?.planner_model || '默认模型',
)

const defaultModelSubLabel = computed(() =>
  defaultFinecutDisplay.value
    ? `默认：${defaultFinecutDisplay.value.providerName} · ${defaultFinecutDisplay.value.modelLabel}`
    : '使用「默认模型」设置中的精剪模型',
)

type PopoverKind = 'target' | 'count' | 'music' | 'skills'
const TARGET_PRESETS = [30, 45, 60, 90, 120] as const
const MUSIC_SHORT: Record<string, string> = {
  auto: '自动配乐',
  pulse: '轻快',
  breeze: '舒缓',
  none: '无配乐',
  library: '本地曲库',
  import: '自导入',
}
const MUSIC_CHOICES = [
  { id: 'auto', label: '模型自动选择' },
  { id: 'pulse', label: '轻快节奏 (pulse)' },
  { id: 'breeze', label: '舒缓轻音 (breeze)' },
  { id: 'none', label: '纯原声（不配乐）' },
  { id: 'library', label: '本地音乐目录' },
  { id: 'import', label: '自行导入音频' },
] as const

const activePopover = ref<PopoverKind | null>(null)
const popoverUp = ref(true)
const popoverStyle = ref<Record<string, string>>({})
const chipTargetRef = ref<HTMLElement | null>(null)
const chipCountRef = ref<HTMLElement | null>(null)
const chipMusicRef = ref<HTMLElement | null>(null)
const chipSkillsRef = ref<HTMLElement | null>(null)
const popoverRef = ref<HTMLElement | null>(null)

const SKILL_CATEGORIES: readonly { id: SkillCategory; label: string }[] = [
  { id: 'editing', label: '剪辑流程' },
  { id: 'cover', label: '封面美学' },
  { id: 'copy', label: '发布文案' },
]

const skillsList = computed(() => props.availableSkills || [])
const skillPopoverCategory = ref<SkillCategory>('editing')
const skillSearchQuery = ref('')
const peekingSkillId = ref('')

const defaultSkillIds = computed(() => {
  const fromSettings = (props.settingsState.default_skills || []).filter(Boolean)
  const byId = new Map(skillsList.value.map((s) => [s.id, s]))
  const picked = new Map<SkillCategory, string>()
  const order: string[] = []
  const add = (id: string) => {
    const sk = byId.get(id)
    if (!sk || picked.has(sk.category)) return
    picked.set(sk.category, sk.id)
    order.push(sk.id)
  }
  for (const id of fromSettings) add(id)
  for (const sk of skillsList.value) {
    if (sk.default) add(sk.id)
  }
  return order
})

const selectedSkillIds = computed(() => {
  const explicit = (props.brief.skills || []).filter(Boolean)
  if (explicit.length) return explicit
  return defaultSkillIds.value
})

function shortSkillName(name: string | undefined): string {
  return String(name || '').split('·')[0].trim().slice(0, 8)
}

const activeSkillByCategory = computed<Record<SkillCategory, FinecutSkill | null>>(() => {
  const byId = new Map(skillsList.value.map((s) => [s.id, s]))
  const findFor = (cat: SkillCategory) => {
    const id = selectedSkillIds.value.find((sid) => byId.get(sid)?.category === cat)
    return (id && byId.get(id)) || skillsList.value.find((s) => s.category === cat && s.default) || null
  }
  return {
    editing: findFor('editing'),
    cover: findFor('cover'),
    copy: findFor('copy'),
  }
})

const skillsSummary = computed(() => {
  const editing = activeSkillByCategory.value.editing
  if (editing) return shortSkillName(editing.name)
  return selectedSkillIds.value.length ? `${selectedSkillIds.value.length} 项技能` : '默认技能'
})

const skillsChipTooltip = computed(() => {
  const { editing, cover, copy } = activeSkillByCategory.value
  const parts = [
    editing ? `剪辑：${editing.name}` : '',
    cover ? `封面：${cover.name}` : '',
    copy ? `文案：${copy.name}` : '',
  ].filter(Boolean)
  return parts.length ? parts.join(' ｜ ') : '选择本次精剪采用的剪辑流程、封面美学与文案风格 Skills'
})

const skillsComboSummary = computed(() => {
  const { editing, cover, copy } = activeSkillByCategory.value
  return [
    editing ? shortSkillName(editing.name) : '-',
    cover ? shortSkillName(cover.name) : '-',
    copy ? shortSkillName(copy.name) : '-',
  ].join(' / ')
})

const isSkillsCustomized = computed(() => {
  const a = [...selectedSkillIds.value].sort().join(',')
  const b = [...defaultSkillIds.value].sort().join(',')
  return Boolean(b && a !== b)
})

const skillsInPopoverCategory = computed(() =>
  skillsList.value.filter((s) => s.category === skillPopoverCategory.value),
)

const filteredPopoverSkills = computed(() => {
  const q = skillSearchQuery.value.trim().toLowerCase()
  const list = skillsInPopoverCategory.value.filter((sk) => {
    if (!q) return true
    const hay = `${sk.name} ${sk.description} ${(sk.tags || []).join(' ')}`.toLowerCase()
    return q.split(/\s+/).every((part) => hay.includes(part))
  })
  return [...list].sort(
    (a, b) => Number(selectedSkillIds.value.includes(b.id)) - Number(selectedSkillIds.value.includes(a.id)),
  )
})

function selectSkillInCategory(skill: FinecutSkill) {
  const current = new Set(selectedSkillIds.value)
  for (const s of skillsList.value) {
    if (s.category === skill.category) current.delete(s.id)
  }
  current.add(skill.id)
  props.brief.skills = Array.from(current)
}

function resetSkillsToDefault() {
  if (defaultSkillIds.value.length) {
    props.brief.skills = [...defaultSkillIds.value]
  }
}

function toggleSkillPeek(skillId: string) {
  peekingSkillId.value = peekingSkillId.value === skillId ? '' : skillId
  void nextTick(() => positionPopover())
}

function switchSkillCategory(cat: SkillCategory) {
  skillPopoverCategory.value = cat
  skillSearchQuery.value = ''
  peekingSkillId.value = ''
  void nextTick(() => positionPopover())
}

function skillPreviewLines(body: string | undefined): string[] {
  return String(body || '')
    .split(/\r?\n/)
    .map((line) => line.trim().replace(/^[-*]\s+/, '').replace(/\*\*(.+?)\*\*/g, '$1'))
    .filter(Boolean)
    .slice(0, 6)
}

const musicSummary = computed(() => {
  if (props.brief.music === 'library' && props.selectedLibraryTrack) {
    return props.selectedLibraryTrack.name
  }
  return MUSIC_SHORT[props.brief.music] || props.brief.music
})

function chipEl(kind: PopoverKind): HTMLElement | null {
  return ({
    target: chipTargetRef.value,
    count: chipCountRef.value,
    music: chipMusicRef.value,
    skills: chipSkillsRef.value,
  })[kind]
}

function positionPopover() {
  const kind = activePopover.value
  const anchor = kind ? chipEl(kind) : null
  if (!anchor || typeof window === 'undefined' || typeof anchor.getBoundingClientRect !== 'function') {
    popoverStyle.value = {}
    return
  }
  const rect = anchor.getBoundingClientRect()
  const vw = window.innerWidth || 1280
  const vh = window.innerHeight || 800
  const width = Math.min(kind === 'skills' ? 404 : kind === 'music' ? 320 : kind === 'target' ? 304 : 276, vw - 24)
  const left = Math.max(12, Math.min(rect.left, vw - width - 12))
  const popoverEl = popoverRef.value
  if (popoverEl?.style) {
    popoverEl.style.width = `${Math.round(width)}px`
    popoverEl.style.maxHeight = 'none'
  }
  const measuredH = popoverEl?.offsetHeight || (kind === 'skills' ? 380 : kind === 'music' || kind === 'target' ? 276 : 168)
  const spaceAbove = Math.max(0, rect.top - 20)
  const spaceBelow = Math.max(0, vh - rect.bottom - 20)
  const preferUp = spaceAbove >= measuredH || spaceAbove >= spaceBelow
  popoverUp.value = preferUp
  if (Math.max(spaceAbove, spaceBelow) < 120) {
    popoverStyle.value = {
      top: '12px',
      left: `${Math.round(left)}px`,
      width: `${Math.round(width)}px`,
      maxHeight: `${Math.max(40, Math.round(vh - 24))}px`,
    }
  } else if (preferUp) {
    popoverStyle.value = {
      bottom: `${Math.round(vh - rect.top + 8)}px`,
      left: `${Math.round(left)}px`,
      width: `${Math.round(width)}px`,
      maxHeight: `${Math.round(spaceAbove)}px`,
    }
  } else {
    popoverStyle.value = {
      top: `${Math.round(rect.bottom + 8)}px`,
      left: `${Math.round(left)}px`,
      width: `${Math.round(width)}px`,
      maxHeight: `${Math.round(spaceBelow)}px`,
    }
  }
}

function selectMusicChoice(id: string) {
  props.brief.music = id
  void nextTick(() => positionPopover())
}

function closePopover() {
  activePopover.value = null
  skillSearchQuery.value = ''
  peekingSkillId.value = ''
}

async function togglePopover(kind: PopoverKind) {
  if (activePopover.value === kind) {
    closePopover()
    return
  }
  activePopover.value = kind
  await nextTick()
  positionPopover()
}

function onGlobalPointerDown(event: PointerEvent) {
  if (!activePopover.value) return
  const target = event.target as Node | null
  if (!target) return
  if (popoverRef.value?.contains(target)) return
  for (const el of [chipTargetRef.value, chipCountRef.value, chipMusicRef.value, chipSkillsRef.value]) {
    if (el?.contains(target)) return
  }
  closePopover()
}

watch(() => props.active, (active) => {
  if (!active) closePopover()
})

useOverlayEntry(() => props.active && activePopover.value !== null, {
  kind: 'popover',
  restoreFocus: false,
  container: () => popoverRef.value,
  onEscape() {
    const trigger = activePopover.value && chipEl(activePopover.value)
    closePopover()
    trigger?.focus()
  },
})

function onViewportChange() {
  if (activePopover.value) positionPopover()
}

onMounted(() => {
  if (typeof window !== 'undefined') {
    window.addEventListener('pointerdown', onGlobalPointerDown, true)
    window.addEventListener('resize', onViewportChange)
    window.addEventListener('scroll', onViewportChange, true)
  }
})

onUnmounted(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('pointerdown', onGlobalPointerDown, true)
    window.removeEventListener('resize', onViewportChange)
    window.removeEventListener('scroll', onViewportChange, true)
  }
})
</script>

<template>
  <div class="fc-toolbar-chips" role="group" aria-label="精剪参数设置">
    <button
      ref="chipTargetRef"
      type="button"
      class="param-chip fc-chip-compact"
      :class="{ 'is-open': activePopover === 'target' }"
      :aria-expanded="activePopover === 'target'"
      aria-controls="finecut-param-popover"
      :disabled="busy"
      title="建议时长"
      @click="togglePopover('target')"
    >
      <LiveIcon name="clock" />
      <strong class="tabular-nums">约 {{ brief.target_duration }}s</strong>
      <span class="param-chip-caret" aria-hidden="true">▾</span>
    </button>

    <button
      ref="chipCountRef"
      type="button"
      class="param-chip fc-chip-compact"
      :class="{ 'is-open': activePopover === 'count', 'is-active': brief.count > 1 }"
      :aria-expanded="activePopover === 'count'"
      aria-controls="finecut-param-popover"
      :disabled="busy"
      title="生成数量"
      @click="togglePopover('count')"
    >
      <LiveIcon name="layers" />
      <strong class="tabular-nums">{{ brief.count }}条</strong>
      <span class="param-chip-caret" aria-hidden="true">▾</span>
    </button>

    <button
      ref="chipMusicRef"
      type="button"
      class="param-chip fc-chip-compact"
      :class="{ 'is-open': activePopover === 'music', 'is-active': brief.music !== 'auto' }"
      :aria-expanded="activePopover === 'music'"
      aria-controls="finecut-param-popover"
      :disabled="busy"
      title="成片配乐"
      @click="togglePopover('music')"
    >
      <LiveIcon name="music" />
      <strong class="truncate max-w-[78px]">{{ musicSummary }}</strong>
      <span class="param-chip-caret" aria-hidden="true">▾</span>
    </button>

    <button
      v-if="skillsList.length"
      ref="chipSkillsRef"
      type="button"
      class="param-chip fc-chip-compact"
      :class="{ 'is-open': activePopover === 'skills', 'is-active': isSkillsCustomized }"
      aria-haspopup="dialog"
      :aria-expanded="activePopover === 'skills'"
      aria-controls="finecut-param-popover"
      :disabled="busy"
      :title="skillsChipTooltip"
      @click="togglePopover('skills')"
    >
      <LiveIcon name="sparkles" />
      <span class="fc-chip-label">技能</span>
      <strong class="truncate max-w-[84px]">{{ skillsSummary }}</strong>
      <span class="param-chip-caret" aria-hidden="true">▾</span>
    </button>

    <ModelSelectMenu
      v-model="selectedModelOverride"
      :hub="modelHub || null"
      capability="vision"
      variant="chip"
      chip-label="模型"
      allow-null
      :null-label="defaultModelChipLabel"
      :null-sub-label="defaultModelSubLabel"
      :disabled="busy"
      @manage-providers="closePopover(); emit('open-model-providers')"
    />

    <button
      type="button"
      class="param-chip fc-chip-compact"
      :disabled="busy"
      title="在设置中配置精剪默认参数、Skills 技能库、本地音乐库与导出目录"
      @click="closePopover(); emit('open-cloud-settings')"
    >
      <LiveIcon name="settings" />
      <strong>设置</strong>
    </button>

    <div
      id="finecut-param-popover"
      ref="popoverRef"
      role="dialog"
      aria-label="调整精剪参数"
      class="workspace-popover param-popover ui-panel-overlay fc-param-popover"
      :class="{ 'is-open': activePopover !== null, 'is-up': popoverUp }"
      :style="popoverStyle"
      :aria-hidden="activePopover === null"
    >
      <div class="param-popover-body" :class="{ hidden: activePopover !== 'target' }">
        <div class="flex items-center justify-between gap-2">
          <label for="fc-target-duration" class="m-0! text-xs font-semibold text-base-content">建议时长</label>
          <output for="fc-target-duration" class="text-xs font-semibold tabular-nums text-primary">
            约 {{ brief.target_duration }} 秒
          </output>
        </div>
        <div class="mt-2 flex flex-wrap gap-1">
          <button
            v-for="sec in TARGET_PRESETS"
            :key="sec"
            type="button"
            class="ui-btn ui-btn-xs"
            :aria-pressed="brief.target_duration === sec"
            :class="brief.target_duration === sec ? 'ui-btn-primary' : 'ui-btn-ghost'"
            :disabled="busy"
            @click="brief.target_duration = sec"
          >
            {{ sec }}s
          </button>
        </div>
        <input
          id="fc-target-duration"
          v-model.number="brief.target_duration"
          class="ui-range ui-range-xs mt-2.5 w-full min-w-0"
          type="range"
          min="15"
          max="120"
          step="15"
          :disabled="busy"
          :aria-valuetext="`建议时长约 ${brief.target_duration} 秒`"
        />
        <p class="mt-2 mb-0 text-[11px] leading-relaxed text-base-content/65">
          仅作节奏参考，优先保证口播与卖点完整自然（单片最长不超过 180 秒）；素材不足会自然缩短。
        </p>
      </div>

      <div class="param-popover-body" :class="{ hidden: activePopover !== 'skills' }">
        <div class="flex items-center justify-between gap-2 mb-2">
          <span class="text-xs font-semibold text-base-content">本次精剪 Skills（每类选 1 项）</span>
          <button
            type="button"
            class="ui-btn ui-btn-ghost ui-btn-xs"
            @click="closePopover(); emit('open-skills-manager')"
          >
            管理全部 →
          </button>
        </div>

        <div class="grid grid-cols-3 gap-1 p-0.5 rounded-lg bg-base-200 border border-base-300 mb-2" role="tablist" aria-label="技能分类">
          <button
            v-for="cat in SKILL_CATEGORIES"
            :key="cat.id"
            type="button"
            role="tab"
            class="ui-btn ui-btn-xs fc-skill-tab"
            :class="skillPopoverCategory === cat.id ? 'ui-btn-soft' : 'ui-btn-ghost'"
            :aria-selected="skillPopoverCategory === cat.id"
            @click="switchSkillCategory(cat.id)"
          >
            <span>{{ cat.label }}</span>
            <span class="text-[10px] opacity-65 tabular-nums">{{ skillsList.filter(s => s.category === cat.id).length }}</span>
          </button>
        </div>

        <div v-if="skillsInPopoverCategory.length >= 4" class="relative mb-2">
          <input
            v-model="skillSearchQuery"
            type="search"
            autocomplete="off"
            aria-label="筛选当前分类技能"
            placeholder="按名称、简介或标签筛选…"
            class="ui-input ui-input-sm fc-skill-filter"
          />
          <button
            v-if="skillSearchQuery"
            type="button"
            class="ui-btn ui-btn-ghost ui-btn-xs ui-btn-icon absolute right-1 top-1/2 -translate-y-1/2"
            aria-label="清空筛选"
            @click="skillSearchQuery = ''"
          >
            <LiveIcon name="close" />
          </button>
        </div>

        <div class="flex flex-col gap-1.5 max-h-[260px] overflow-y-auto pr-0.5">
          <div
            v-for="sk in filteredPopoverSkills"
            :key="sk.id"
            class="rounded-lg border transition text-xs"
            :class="selectedSkillIds.includes(sk.id)
              ? 'border-primary/50 bg-primary/8 text-base-content'
              : 'border-base-content/10 hover:border-base-content/25 text-base-content/80'"
          >
            <div class="flex items-start justify-between gap-2 px-2.5 py-2">
              <button
                type="button"
                class="min-w-0 flex-1 text-left cursor-pointer"
                :disabled="busy"
                @click="selectSkillInCategory(sk)"
              >
                <div class="flex items-center gap-1.5 flex-wrap">
                  <strong class="font-medium truncate">{{ sk.name }}</strong>
                  <span v-if="selectedSkillIds.includes(sk.id)" class="ui-badge ui-badge-accent ui-badge-xs shrink-0">启用</span>
                </div>
                <p class="m-0 mt-0.5 text-[11px] leading-snug text-base-content/60 line-clamp-2">{{ sk.description }}</p>
                <div v-if="sk.tags?.length" class="flex items-center gap-1 flex-wrap mt-1">
                  <span
                    v-for="tag in sk.tags.slice(0, 3)"
                    :key="tag"
                    class="ui-badge ui-badge-neutral ui-badge-xs"
                  >
                    {{ tag }}
                  </span>
                </div>
              </button>
              <button
                type="button"
                class="ui-btn ui-btn-xs shrink-0"
                :aria-pressed="peekingSkillId === sk.id"
                :class="peekingSkillId === sk.id ? 'ui-btn-soft' : 'ui-btn-ghost'"
                @click.stop="toggleSkillPeek(sk.id)"
              >
                {{ peekingSkillId === sk.id ? '收起' : '预览' }}
              </button>
            </div>
            <div
              v-if="peekingSkillId === sk.id"
              class="mx-2 mb-2 px-2.5 py-2 rounded-md bg-base-200/75 border border-base-300/80 text-[11px] leading-relaxed text-base-content/80"
            >
              <p v-for="(line, lIdx) in skillPreviewLines(sk.body)" :key="lIdx" class="m-0 not-first:mt-1">
                {{ line }}
              </p>
            </div>
          </div>
          <p v-if="!filteredPopoverSkills.length" class="m-0 py-6 text-center text-xs text-base-content/55">
            没有匹配的 Skill
          </p>
        </div>

        <div class="mt-2 pt-2 border-t border-base-300/70 flex items-center justify-between gap-2 text-[11px] text-base-content/65">
          <span class="truncate" :title="skillsChipTooltip">组合：{{ skillsComboSummary }}</span>
          <button
            v-if="isSkillsCustomized"
            type="button"
            class="ui-btn ui-btn-ghost ui-btn-xs shrink-0"
            :disabled="busy"
            @click="resetSkillsToDefault"
          >
            恢复默认
          </button>
        </div>
      </div>

      <div class="param-popover-body" :class="{ hidden: activePopover !== 'count' }">
        <div class="flex items-center justify-between gap-2">
          <span class="text-xs font-semibold text-base-content">生成数量</span>
          <span class="text-xs font-semibold tabular-nums text-primary">{{ brief.count }} 条</span>
        </div>
        <div class="mt-2 flex flex-wrap gap-1">
          <button
            v-for="n in 6"
            :key="n"
            type="button"
            class="ui-btn ui-btn-xs"
            :aria-pressed="brief.count === n"
            :class="brief.count === n ? 'ui-btn-primary' : 'ui-btn-ghost'"
            :disabled="busy"
            @click="brief.count = n"
          >
            {{ n }} 条
          </button>
        </div>
        <p class="mt-2 mb-0 text-[11px] leading-relaxed text-base-content/65">
          多条作品会按不同购买疑问与开场镜头做差异化剪辑，并逐条独立保存。
        </p>
      </div>

      <div class="param-popover-body" :class="{ hidden: activePopover !== 'music' }">
        <div class="flex items-center justify-between gap-2 mb-2">
          <span class="text-xs font-semibold text-base-content">成片配乐</span>
          <button
            type="button"
            class="ui-btn ui-btn-ghost ui-btn-xs"
            @click="closePopover(); emit('open-cloud-settings')"
          >
            管理曲库 →
          </button>
        </div>
        <div class="grid grid-cols-2 gap-1.5">
          <button
            v-for="opt in MUSIC_CHOICES"
            :key="opt.id"
            type="button"
            class="ui-btn ui-btn-xs fc-music-choice"
            :aria-pressed="brief.music === opt.id"
            :class="brief.music === opt.id ? 'ui-btn-primary' : 'ui-btn-ghost'"
            :disabled="busy"
            @click="selectMusicChoice(opt.id)"
          >
            {{ opt.label }}
          </button>
        </div>
        <div v-if="brief.music === 'library'" class="mt-2.5 pt-2 border-t border-base-300/70">
          <div v-if="!settingsState.music_dir" class="text-[11px] text-base-content/70 flex items-center justify-between gap-2">
            <span>尚未配置本地音乐目录</span>
            <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" @click="closePopover(); emit('open-cloud-settings')">
              前往配置 →
            </button>
          </div>
          <template v-else>
            <div class="flex items-center justify-between gap-2 mb-1.5 text-[11px] text-base-content/65">
              <span class="truncate">{{ settingsState.music_dir }}</span>
              <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" :disabled="libraryScanning" @click="emit('rescan-library')">
                {{ libraryScanning ? '扫描中…' : '刷新' }}
              </button>
            </div>
            <div v-if="libraryError" class="text-[11px] text-error mb-1">{{ libraryError }}</div>
            <div v-if="libraryTracks.length" class="fc-track-list">
              <button
                v-for="track in libraryTracks"
                :key="track.id"
                type="button"
                class="fc-track-item"
                :class="{ 'is-selected': brief.track === track.id }"
                @click="emit('select-track', track)"
              >
                <span class="truncate font-medium">{{ track.name || track.filename || track.id }}</span>
                <span class="fc-muted shrink-0">
                  {{ libraryTrackDurationMs(track) != null ? formatMillis(libraryTrackDurationMs(track)!) : '-' }}
                  <template v-if="libraryTrackLoudness(track) != null">
                    · {{ libraryTrackLoudness(track)!.toFixed(1) }} dB
                  </template>
                </span>
              </button>
            </div>
            <p v-else class="m-0 text-[11px] text-base-content/60">未扫描到可用曲目，请检查目录或点击刷新。</p>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>
