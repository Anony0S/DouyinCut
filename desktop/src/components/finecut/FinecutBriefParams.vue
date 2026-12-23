<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import type { CloudConfig } from '../../api'
import {
  formatMillis,
  libraryTrackDurationMs,
  libraryTrackLoudness,
  type Brief,
  type FinecutSettings,
  type FinecutSkill,
  type LibraryTrack,
} from '../../services/finecut'
import LiveIcon from '../live/LiveIcon.vue'

const props = defineProps<{
  brief: Brief
  busy: boolean
  cloud?: CloudConfig | null
  settingsState: FinecutSettings
  libraryTracks: LibraryTrack[]
  libraryScanning: boolean
  libraryError: string
  selectedLibraryTrack: LibraryTrack | null
  availableSkills?: FinecutSkill[]
}>()

const emit = defineEmits<{
  'open-cloud-settings': []
  'select-track': [track: LibraryTrack]
  'rescan-library': []
}>()

type PopoverKind = 'target' | 'count' | 'music' | 'skills'
const TARGET_PRESETS = [30, 45, 60, 90, 120] as const
const TOLERANCE_PRESETS = [5, 10, 15, 20] as const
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

const skillsList = computed(() => props.availableSkills || [])
const selectedSkillIds = computed(() => {
  const explicit = (props.brief.skills || []).filter(Boolean)
  if (explicit.length) return explicit
  return skillsList.value.filter((s) => s.default).map((s) => s.id)
})
const skillsSummary = computed(() => {
  const active = skillsList.value.filter((s) => selectedSkillIds.value.includes(s.id))
  const editing = active.find((s) => s.category === 'editing')
  if (editing) return editing.name.split('·')[0].trim().slice(0, 8)
  return active.length ? `${active.length} 项技能` : '默认技能'
})

function selectSkillInCategory(skill: FinecutSkill) {
  const current = new Set(selectedSkillIds.value)
  for (const s of skillsList.value) {
    if (s.category === skill.category) current.delete(s.id)
  }
  current.add(skill.id)
  props.brief.skills = Array.from(current)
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
  const width = Math.min(kind === 'skills' ? 340 : kind === 'music' ? 320 : kind === 'target' ? 304 : 276, vw - 24)
  const left = Math.max(12, Math.min(rect.left, vw - width - 12))
  const measuredH = popoverRef.value?.offsetHeight || (kind === 'skills' ? 310 : kind === 'music' || kind === 'target' ? 276 : 168)
  const preferUp = rect.top - measuredH - 10 >= 12 || rect.bottom + measuredH + 10 > vh - 12
  popoverUp.value = preferUp
  const top = preferUp
    ? Math.max(12, rect.top - measuredH - 8)
    : Math.min(vh - measuredH - 12, rect.bottom + 8)
  popoverStyle.value = {
    top: `${Math.round(top)}px`,
    left: `${Math.round(left)}px`,
    width: `${Math.round(width)}px`,
  }
}

function closePopover() {
  activePopover.value = null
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

function onGlobalKeyDown(event: KeyboardEvent) {
  if (event.key === 'Escape' && activePopover.value) {
    event.preventDefault()
    closePopover()
  }
}

function onViewportChange() {
  if (activePopover.value) positionPopover()
}

onMounted(() => {
  if (typeof window !== 'undefined') {
    window.addEventListener('pointerdown', onGlobalPointerDown, true)
    window.addEventListener('keydown', onGlobalKeyDown)
    window.addEventListener('resize', onViewportChange)
    window.addEventListener('scroll', onViewportChange, true)
  }
})

onUnmounted(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('pointerdown', onGlobalPointerDown, true)
    window.removeEventListener('keydown', onGlobalKeyDown)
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
      title="目标时长与允许偏差"
      @click="togglePopover('target')"
    >
      <LiveIcon name="clock" />
      <strong class="tabular-nums">{{ brief.target_duration }}s ±{{ brief.duration_tolerance ?? 15 }}s</strong>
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
      :class="{ 'is-open': activePopover === 'skills' }"
      aria-haspopup="dialog"
      :aria-expanded="activePopover === 'skills'"
      aria-controls="finecut-param-popover"
      :disabled="busy"
      title="选择本次精剪采用的剪辑流程、封面美学与文案风格 Skills"
      @click="togglePopover('skills')"
    >
      <LiveIcon name="sparkles" />
      <span class="fc-chip-label">技能</span>
      <strong class="truncate max-w-[84px]">{{ skillsSummary }}</strong>
      <span class="param-chip-caret" aria-hidden="true">▾</span>
    </button>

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
      class="workspace-popover param-popover fc-param-popover"
      :class="{ 'is-open': activePopover !== null, 'is-up': popoverUp }"
      :style="popoverStyle"
      :aria-hidden="activePopover === null"
    >
      <div class="param-popover-body" :class="{ hidden: activePopover !== 'target' }">
        <div class="flex items-center justify-between gap-2">
          <label for="fc-target-duration" class="m-0! text-xs font-semibold text-base-content">目标时长</label>
          <output for="fc-target-duration" class="text-xs font-semibold tabular-nums text-primary">
            约 {{ brief.target_duration }} 秒
          </output>
        </div>
        <div class="mt-2 flex flex-wrap gap-1">
          <button
            v-for="sec in TARGET_PRESETS"
            :key="sec"
            type="button"
            class="btn btn-xs h-6 min-h-0 px-2 text-xs!"
            :class="brief.target_duration === sec ? 'btn-primary' : 'btn-ghost'"
            :disabled="busy"
            @click="brief.target_duration = sec"
          >
            {{ sec }}s
          </button>
        </div>
        <input
          id="fc-target-duration"
          v-model.number="brief.target_duration"
          class="range range-xs mt-2.5 w-full min-w-0 p-0! text-primary [--range-bg:var(--color-base-300)] [--range-thumb:var(--color-primary)] [--range-fill:0] [--range-fill-x:-9999px]"
          type="range"
          min="15"
          max="120"
          step="15"
          :disabled="busy"
          :aria-valuetext="`目标时长约 ${brief.target_duration} 秒`"
        />
        <div class="mt-3 border-t border-base-content/10 pt-2.5">
          <div class="flex items-center justify-between gap-2">
            <label for="fc-duration-tolerance" class="m-0! text-xs font-semibold text-base-content">允许偏差</label>
            <output for="fc-duration-tolerance" class="text-xs font-semibold tabular-nums text-primary">
              ± {{ brief.duration_tolerance ?? 15 }} 秒
            </output>
          </div>
          <div class="mt-2 flex flex-wrap gap-1">
            <button
              v-for="sec in TOLERANCE_PRESETS"
              :key="sec"
              type="button"
              class="btn btn-xs h-6 min-h-0 px-2 text-xs!"
              :class="(brief.duration_tolerance ?? 15) === sec ? 'btn-primary' : 'btn-ghost'"
              :disabled="busy"
              @click="brief.duration_tolerance = sec"
            >
              ±{{ sec }}s
            </button>
          </div>
          <input
            id="fc-duration-tolerance"
            v-model.number="brief.duration_tolerance"
            class="range range-xs mt-2.5 w-full min-w-0 p-0! text-primary [--range-bg:var(--color-base-300)] [--range-thumb:var(--color-primary)] [--range-fill:0] [--range-fill-x:-9999px]"
            type="range"
            min="0"
            max="30"
            step="1"
            :disabled="busy"
            :aria-valuetext="`允许偏差 ${brief.duration_tolerance ?? 15} 秒`"
          />
        </div>
        <p class="mt-2 mb-0 text-[11px] leading-relaxed text-base-content/65">
          优先控制在 {{ Math.max(10, brief.target_duration - (brief.duration_tolerance ?? 15)) }}～{{ Math.min(180, brief.target_duration + (brief.duration_tolerance ?? 15)) }} 秒，最长不超过 {{ Math.min(180, brief.target_duration + (brief.duration_tolerance ?? 15)) }} 秒；素材不足会自然缩短。
        </p>
      </div>

      <div class="param-popover-body" :class="{ hidden: activePopover !== 'skills' }">
        <div class="flex items-center justify-between gap-2 mb-2">
          <span class="text-xs font-semibold text-base-content">剪辑与封面 Skills</span>
          <button
            type="button"
            class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 text-[11px]!"
            @click="closePopover(); emit('open-cloud-settings')"
          >
            管理全部
          </button>
        </div>
        <div class="flex flex-col gap-2.5 max-h-[260px] overflow-y-auto pr-0.5">
          <div
            v-for="cat in ([{ id: 'editing', label: '剪辑流程' }, { id: 'cover', label: '封面美学' }, { id: 'copy', label: '发布文案' }] as const)"
            :key="cat.id"
          >
            <div class="text-[11px] font-medium text-base-content/60 mb-1">{{ cat.label }}</div>
            <div class="flex flex-col gap-1">
              <button
                v-for="sk in skillsList.filter(s => s.category === cat.id)"
                :key="sk.id"
                type="button"
                class="text-left rounded-lg border px-2 py-1.5 transition text-xs"
                :class="selectedSkillIds.includes(sk.id)
                  ? 'border-primary/50 bg-primary/8 text-base-content'
                  : 'border-base-content/10 hover:border-base-content/25 text-base-content/80'"
                :disabled="busy"
                @click="selectSkillInCategory(sk)"
              >
                <div class="flex items-center justify-between gap-1.5">
                  <strong class="font-medium truncate">{{ sk.name }}</strong>
                  <span v-if="selectedSkillIds.includes(sk.id)" class="badge badge-xs badge-primary shrink-0">启用</span>
                </div>
                <p class="m-0 mt-0.5 text-[11px] leading-snug text-base-content/60 line-clamp-2">{{ sk.description }}</p>
              </button>
            </div>
          </div>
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
            class="btn btn-xs h-6 min-h-0 px-2.5 text-xs!"
            :class="brief.count === n ? 'btn-primary' : 'btn-ghost'"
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
            class="link link-primary text-[11px]"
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
            class="btn btn-xs justify-start font-normal"
            :class="brief.music === opt.id ? 'btn-primary' : 'btn-ghost'"
            :disabled="busy"
            @click="brief.music = opt.id"
          >
            {{ opt.label }}
          </button>
        </div>
        <div v-if="brief.music === 'library'" class="mt-2.5 pt-2 border-t border-base-300/70">
          <div v-if="!settingsState.music_dir" class="text-[11px] text-base-content/70 flex items-center justify-between gap-2">
            <span>尚未配置本地音乐目录</span>
            <button type="button" class="link link-primary text-[11px]" @click="closePopover(); emit('open-cloud-settings')">
              前往配置 →
            </button>
          </div>
          <template v-else>
            <div class="flex items-center justify-between gap-2 mb-1.5 text-[11px] text-base-content/65">
              <span class="truncate">{{ settingsState.music_dir }}</span>
              <button type="button" class="btn btn-xs btn-ghost h-5 min-h-0 px-1.5" :disabled="libraryScanning" @click="emit('rescan-library')">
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
