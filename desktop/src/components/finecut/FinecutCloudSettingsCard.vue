<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useSessionStore } from '../../stores/session'
import LiveIcon from '../live/LiveIcon.vue'
import {
  finecut,
  formatMillis,
  libraryTrackDurationMs,
  libraryTrackLoudness,
  type DefaultFinecutMusic,
  type FinecutSettings,
  type FinecutSkill,
  type LibraryTrack,
  type SkillCategory,
} from '../../services/finecut'

type SectionStatus = 'ready' | 'partial' | 'empty'

const SKILL_CATEGORIES: readonly { id: SkillCategory; label: string }[] = [
  { id: 'editing', label: '剪辑流程' },
  { id: 'cover', label: '封面美学' },
  { id: 'copy', label: '发布文案' },
]

const emit = defineEmits<{
  'meta-change': [meta: { status: SectionStatus; dirty: boolean }]
}>()

const session = useSessionStore()
const { busy, connected, skillsRevision } = storeToRefs(session)

const saved = ref<FinecutSettings>({
  music_dir: '',
  export_dir: '',
  default_target_duration: 60,
  default_duration_tolerance: 15,
  default_count: 1,
  default_music: 'auto',
  default_instructions: '',
  ai_cover_enabled: true,
  ai_cover_prompt: '',
  default_skills: [],
  image_model_ready: false,
  image_model_name: '',
})
const form = ref<{
  music_dir: string
  default_target_duration: number
  default_duration_tolerance: number
  default_count: number
  default_music: DefaultFinecutMusic
  ai_cover_enabled: boolean
  default_skills: string[]
}>({
  music_dir: '',
  default_target_duration: 60,
  default_duration_tolerance: 15,
  default_count: 1,
  default_music: 'auto',
  ai_cover_enabled: true,
  default_skills: [],
})
const skillsCatalog = ref<FinecutSkill[]>([])
const activeDefaultSkillIds = ref<string[]>([])
const DURATION_PRESETS = [30, 45, 60, 90] as const
const saving = ref(false)
const scanning = ref(false)
const scanError = ref('')
const tracks = ref<LibraryTrack[]>([])
const scannedDir = ref('')
let disposed = false

function filled(v: string | undefined) {
  return Boolean((v || '').trim())
}

const dirty = computed(() =>
  form.value.music_dir.trim() !== saved.value.music_dir.trim()
  || Number(form.value.default_target_duration) !== Number(saved.value.default_target_duration ?? 60)
  || Number(form.value.default_duration_tolerance) !== Number(saved.value.default_duration_tolerance ?? 15)
  || Number(form.value.default_count) !== Number(saved.value.default_count ?? 1)
  || form.value.default_music !== (saved.value.default_music ?? 'auto')
  || form.value.ai_cover_enabled !== (saved.value.ai_cover_enabled ?? true)
  || [...form.value.default_skills].sort().join(',') !== [...(saved.value.default_skills || [])].sort().join(','),
)

const status = computed<SectionStatus>(() => {
  if (filled(saved.value.music_dir)) return 'ready'
  return 'empty'
})

const statusLabel = computed(() =>
  status.value === 'ready' ? '已配置' : '默认',
)

const statusBadgeClass = computed(() =>
  status.value === 'ready' ? 'ui-badge-success' : 'ui-badge-neutral',
)

watch([status, dirty], ([s, d]) => {
  emit('meta-change', { status: s, dirty: d })
}, { immediate: true })

function resolveDefaultSkillIds(rawIds: string[] | undefined): string[] {
  const cleaned = Array.isArray(rawIds)
    ? rawIds.map(id => String(id || '').trim()).filter(Boolean)
    : []
  const catalog = skillsCatalog.value
  const defaults = activeDefaultSkillIds.value
  if (!catalog.length) {
    return cleaned.length ? [...cleaned] : [...defaults]
  }
  const byId = new Map(catalog.map(skill => [skill.id, skill]))
  const pickedByCategory = new Map<string, string>()
  const pickedOrder: string[] = []
  const addId = (id: string) => {
    const skill = byId.get(id)
    if (!skill || pickedByCategory.has(skill.category)) return
    pickedByCategory.set(skill.category, skill.id)
    pickedOrder.push(skill.id)
  }
  for (const id of cleaned) addId(id)
  for (const id of defaults) addId(id)
  for (const skill of catalog) {
    if (skill.default) addId(skill.id)
  }
  return pickedOrder
}

const defaultSkillSlots = computed(() => {
  const byId = new Map(skillsCatalog.value.map(s => [s.id, s]))
  return SKILL_CATEGORIES.map((cat) => {
    const activeId = form.value.default_skills.find(id => byId.get(id)?.category === cat.id)
    const skill = (activeId && byId.get(activeId))
      || skillsCatalog.value.find(s => s.category === cat.id && s.default)
      || null
    const count = skillsCatalog.value.filter(s => s.category === cat.id).length
    return {
      category: cat.id,
      label: cat.label,
      count,
      skill,
    }
  })
})

function applyLoaded(data: FinecutSettings) {
  const resolvedSkills = resolveDefaultSkillIds(data.default_skills)
  saved.value = {
    ...data,
    export_dir: data.export_dir || '',
    default_target_duration: data.default_target_duration ?? 60,
    default_duration_tolerance: data.default_duration_tolerance ?? 15,
    default_count: data.default_count ?? 1,
    default_music: data.default_music ?? 'auto',
    default_instructions: data.default_instructions ?? '',
    ai_cover_enabled: data.ai_cover_enabled ?? true,
    ai_cover_prompt: data.ai_cover_prompt ?? '',
    default_skills: [...resolvedSkills],
    image_model_ready: Boolean(data.image_model_ready),
    image_model_name: data.image_model_name || '',
  }
  form.value = {
    music_dir: data.music_dir || '',
    default_target_duration: data.default_target_duration ?? 60,
    default_duration_tolerance: data.default_duration_tolerance ?? 15,
    default_count: data.default_count ?? 1,
    default_music: data.default_music ?? 'auto',
    ai_cover_enabled: data.ai_cover_enabled ?? true,
    default_skills: [...resolvedSkills],
  }
}

async function loadFinecutSettings() {
  try {
    const data = await finecut.getSettings()
    if (disposed) return
    applyLoaded(data)
    if (data.music_dir && !tracks.value.length) {
      void scanMusicLibrary(true)
    }
  } catch {
    // Allow settings page to render even if finecut settings fail to fetch.
  }
}

async function loadSkillsCatalog(syncDefaultsFromServer = false) {
  try {
    const res = await finecut.listSkills()
    if (disposed) return
    skillsCatalog.value = Array.isArray(res?.skills) ? res.skills : []
    activeDefaultSkillIds.value = Array.isArray(res?.active_default_ids)
      ? [...res.active_default_ids]
      : skillsCatalog.value.filter(s => s.default).map(s => s.id)
    const nextDefaults = syncDefaultsFromServer
      ? resolveDefaultSkillIds(activeDefaultSkillIds.value)
      : resolveDefaultSkillIds(saved.value.default_skills)
    saved.value.default_skills = [...nextDefaults]
    form.value.default_skills = [...nextDefaults]
  } catch {
    // Keep silent if skills endpoint is absent in lightweight contexts.
  }
}

function openSkillsManager(category?: SkillCategory, skillId?: string, create = false) {
  session.openSkillsManager({
    category,
    skillId,
    create,
    returnToSettings: session.settingsModalOpen,
  })
}

async function saveFinecutSettings() {
  if (saving.value || busy.value || !connected.value) return
  saving.value = true
  try {
    const updated = await finecut.saveSettings({
      music_dir: form.value.music_dir.trim(),
      default_target_duration: Math.max(15, Math.min(150, Math.round(Number(form.value.default_target_duration) || 60))),
      default_duration_tolerance: Math.max(0, Math.min(30, Math.round(Number(form.value.default_duration_tolerance ?? 15)))),
      default_count: Math.max(1, Math.min(6, Math.round(Number(form.value.default_count) || 1))),
      default_music: form.value.default_music,
      ai_cover_enabled: form.value.ai_cover_enabled,
      default_skills: [...form.value.default_skills],
    })
    if (disposed) return
    applyLoaded(updated)
    session.notifySkillsUpdated()
    session.message = '智能精剪设置已保存'
    if (updated.music_dir && updated.music_dir !== scannedDir.value) {
      void scanMusicLibrary(true)
    }
  } catch (cause) {
    if (!disposed) session.report(cause)
  } finally {
    if (!disposed) saving.value = false
  }
}

async function scanMusicLibrary(silent = false) {
  const dir = form.value.music_dir.trim()
  if (!dir) {
    if (!silent) scanError.value = '请先输入本地音乐文件夹路径'
    tracks.value = []
    scannedDir.value = ''
    return
  }
  scanning.value = true
  scanError.value = ''
  try {
    const res = await finecut.scanMusicLibrary(dir)
    if (disposed) return
    tracks.value = res.tracks || []
    scannedDir.value = res.directory || dir
    if (!silent && !tracks.value.length) {
      scanError.value = '该目录下未发现支持的音频文件（MP3 / WAV / FLAC / M4A / OGG）'
    }
  } catch (cause) {
    if (!disposed && !silent) {
      scanError.value = cause instanceof Error ? cause.message : '扫描目录失败，请检查路径是否存在'
    }
    tracks.value = []
  } finally {
    if (!disposed) scanning.value = false
  }
}

watch(connected, (ok) => {
  if (!ok || disposed) return
  if (!skillsCatalog.value.length) void loadSkillsCatalog()
})

watch(skillsRevision, () => {
  if (disposed) return
  void loadSkillsCatalog(true)
})

onMounted(() => {
  void loadFinecutSettings()
  void loadSkillsCatalog()
})
onUnmounted(() => {
  disposed = true
})
</script>

<template>
  <section
    id="settings-panel-finecut"
    role="tabpanel"
    aria-labelledby="settings-tab-finecut"
    class="ui-panel settings-card"
  >
    <div class="settings-card-header">
      <div class="settings-card-title-group">
        <div class="settings-service-icon" aria-hidden="true">
          <LiveIcon name="sparkles" />
        </div>
        <div class="min-w-0">
          <h2>智能精剪</h2>
          <p>配置后台直剪默认参数、AI 封面开关、默认技能组合与本地音乐素材目录。</p>
        </div>
      </div>
      <div class="flex shrink-0 items-center gap-1.5">
        <span v-if="dirty" class="ui-badge ui-badge-accent">未保存</span>
        <span class="ui-badge" :class="statusBadgeClass">
          {{ statusLabel }}
        </span>
      </div>
    </div>

    <div class="settings-card-body">
      <form class="settings-form" autocomplete="off" novalidate @submit.prevent="saveFinecutSettings()">
        <div class="settings-field">
          <label>
            <span>后台直剪默认参数</span>
            <span class="settings-field-meta">从直播监控点击「直接去智能精剪」时自动套用</span>
          </label>
          <div class="ui-surface-subtle finecut-defaults-grid">
            <div class="finecut-default-item">
              <span class="finecut-default-label">建议时长（秒）</span>
              <div class="flex items-center gap-1.5">
                <div class="ui-btn-group">
                  <button
                    v-for="sec in DURATION_PRESETS"
                    :key="sec"
                    type="button"
                    class="ui-btn ui-btn-xs"
                    :aria-pressed="Number(form.default_target_duration) === sec"
                    :class="Number(form.default_target_duration) === sec ? 'ui-btn-primary' : 'ui-btn-ghost'"
                    @click="form.default_target_duration = sec"
                  >{{ sec }}s</button>
                </div>
                <input
                  v-model.number="form.default_target_duration"
                  type="number"
                  min="15"
                  max="150"
                  step="5"
                  aria-label="默认建议时长（秒）"
                  class="ui-input ui-input-sm fc-default-duration tabular-nums"
                />
              </div>
            </div>
            <div class="finecut-default-item">
              <span class="finecut-default-label">生成条数</span>
              <select v-model.number="form.default_count" aria-label="默认生成条数" class="ui-select ui-select-xs w-24">
                <option v-for="n in [1, 2, 3]" :key="n" :value="n">{{ n }} 条</option>
              </select>
            </div>
            <div class="finecut-default-item">
              <span class="finecut-default-label">默认配乐</span>
              <select v-model="form.default_music" aria-label="默认配乐方式" class="ui-select ui-select-xs w-32">
                <option value="auto">自动配乐</option>
                <option value="pulse">轻快节奏</option>
                <option value="breeze">舒缓轻音</option>
                <option value="none">关闭配乐</option>
              </select>
            </div>
          </div>
        </div>

        <div class="finecut-settings-divider"></div>

        <div class="settings-field">
          <label for="finecut-ai-cover-enabled">
            <span>AI 净化重绘封面背景</span>
            <span class="settings-field-meta">
              {{ saved.image_model_ready ? `复用封面生图模型 · ${saved.image_model_name}` : '未配置封面生图时自动回退本地实拍' }}
            </span>
          </label>
          <label class="flex items-center gap-2.5 cursor-pointer select-none py-1">
            <input
              id="finecut-ai-cover-enabled"
              v-model="form.ai_cover_enabled"
              type="checkbox"
              class="ui-toggle ui-toggle-sm"
              :disabled="busy || saving"
            />
            <span class="text-xs text-base-content/85">
              自动挑最清晰实拍帧送 AI 去除杂乱背景并重构棚拍光影，再由本地精准叠加四层中文标题（底图风格与提示词在「封面美学 Skill」中统一管理）
            </span>
          </label>
        </div>

        <div class="finecut-settings-divider"></div>

        <!-- Plan A: Slim Default Skills Combo Overview + Dedicated Skills Manager Modal Trigger -->
        <div class="settings-field">
          <div class="flex items-center justify-between gap-2 flex-wrap">
            <label class="m-0!">
              <span>默认技能组合（Skills）</span>
              <span class="settings-field-meta">
                {{ skillsCatalog.length ? `共 ${skillsCatalog.length} 个可用技能 · 点击任一项快速管理` : 'Markdown 可扩展' }}
              </span>
            </label>
            <div class="flex items-center gap-1.5 shrink-0">
              <button
                type="button"
                class="ui-btn ui-btn-secondary ui-btn-xs"
                :disabled="busy"
                @click="openSkillsManager(undefined, undefined, true)"
              >
                + 新建 Skill
              </button>
              <button
                type="button"
                class="ui-btn ui-btn-primary ui-btn-xs"
                :disabled="busy"
                @click="openSkillsManager()"
              >
                管理技能库
              </button>
            </div>
          </div>

          <div v-if="skillsCatalog.length" class="finecut-skill-combo-grid">
            <button
              v-for="slot in defaultSkillSlots"
              :key="slot.category"
              type="button"
              class="finecut-skill-slot"
              :disabled="busy"
              @click="openSkillsManager(slot.category, slot.skill?.id)"
            >
              <span class="finecut-skill-slot-top">
                <span class="finecut-skill-slot-cat">{{ slot.label }}</span>
                <span v-if="slot.skill" class="ui-badge ui-badge-accent ui-badge-xs">默认启用</span>
              </span>
              <strong class="finecut-skill-slot-name">
                {{ slot.skill ? slot.skill.name : '未选择' }}
              </strong>
              <span class="finecut-skill-slot-desc">
                {{ slot.skill ? slot.skill.description : '点击进入技能库选择或新建' }}
              </span>
            </button>
          </div>

          <p class="hint">
            剪辑流程、封面美学与发布文案独立存为 Markdown Skill；点击「管理技能库」在宽屏分栏管理器中搜索、对比、复制与编辑提示词，设为默认即时生效。
          </p>
        </div>

        <div class="finecut-settings-divider"></div>

        <div class="settings-field">
          <label for="finecut-music-dir">
            <span>本地音乐资源目录</span>
            <span class="settings-field-meta">MP3 / WAV / FLAC / M4A / OGG</span>
          </label>
          <div class="flex items-center gap-2">
            <input
              id="finecut-music-dir"
              v-model.trim="form.music_dir"
              autocomplete="off"
              class="ui-input settings-input-mono flex-1 min-w-0"
              maxlength="500"
              placeholder="输入本地背景音乐文件夹路径，例如 D:\Music\BGM"
            />
            <button
              type="button"
              class="ui-btn ui-btn-secondary ui-btn-sm shrink-0"
              :disabled="scanning || busy"
              @click="scanMusicLibrary(false)"
            >
              <span v-if="scanning" class="ui-spinner ui-spinner-xs" aria-hidden="true"></span>
              {{ scanning ? '扫描中…' : '扫描曲库' }}
            </button>
          </div>
          <p class="hint">
            配置后可在智能精剪的「配乐」参数中直接挑选本地曲目；也随时支持内置温暖和弦伴奏（轻快节奏 / 舒缓轻音）。
          </p>
          <p v-if="scanError" class="text-xs text-error m-0">{{ scanError }}</p>
          <div v-if="tracks.length" class="finecut-track-preview">
            <div class="finecut-track-preview-head">
              <span>已扫描到 {{ tracks.length }} 首可用曲目</span>
              <span class="truncate">{{ scannedDir }}</span>
            </div>
            <ul class="finecut-track-preview-list">
              <li v-for="track in tracks.slice(0, 8)" :key="track.id">
                <span class="truncate">{{ track.name || track.filename || track.id }}</span>
                <span class="shrink-0 tabular-nums opacity-70">
                  {{ libraryTrackDurationMs(track) != null ? formatMillis(libraryTrackDurationMs(track)!) : '-' }}
                  <template v-if="libraryTrackLoudness(track) != null">
                    · {{ libraryTrackLoudness(track)!.toFixed(1) }} dB
                  </template>
                </span>
              </li>
              <li v-if="tracks.length > 8" class="opacity-65">其余 {{ tracks.length - 8 }} 首可在精剪页配乐菜单中查看…</li>
            </ul>
          </div>
        </div>

        <div class="settings-card-footer">
          <p class="settings-footer-note">
            新发起的智能精剪与导出操作将立即生效。
          </p>
          <div class="settings-actions">
            <button
              class="ui-btn ui-btn-primary ui-btn-sm"
              :disabled="busy || saving || !connected"
            >
              {{ saving ? '保存中…' : '保存精剪设置' }}
            </button>
          </div>
        </div>
      </form>
    </div>
  </section>
</template>

<style scoped>
.finecut-settings-divider {
  height: 1px;
  background: var(--app-border);
  margin: 4px 0;
}

.finecut-defaults-grid {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 12px 18px;
  padding: 10px 12px;
}

.fc-default-duration {
  width: 5rem;
}

.finecut-default-item {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
}

.finecut-default-label {
  font-size: 11.5px;
  font-weight: 500;
  color: var(--text-muted);
}

.finecut-skill-combo-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  margin-top: 6px;
}

.finecut-skill-slot {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 9px 11px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--surface-soft);
  text-align: left;
  cursor: pointer;
  min-width: 0;
  transition: border-color 140ms ease, background-color 140ms ease;
}

.finecut-skill-slot:hover:not(:disabled) {
  border-color: var(--accent-border);
  background: var(--accent-tint);
}

.finecut-skill-slot-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.finecut-skill-slot-cat {
  font-size: 11px;
  font-weight: 500;
  color: var(--text-muted);
}

.finecut-skill-slot-name {
  font-size: 12.5px;
  font-weight: 650;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.finecut-skill-slot-desc {
  font-size: 11px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.finecut-track-preview {
  margin-top: 6px;
  padding: 10px 12px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--surface-soft);
  font-size: 12px;
}

.finecut-track-preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 6px;
  color: var(--text-muted);
  font-size: 11.5px;
}

.finecut-track-preview-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.finecut-track-preview-list li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

@media (max-width: 680px) {
  .finecut-skill-combo-grid {
    grid-template-columns: 1fr;
  }
}
</style>
