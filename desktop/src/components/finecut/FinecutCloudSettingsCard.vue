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

const emit = defineEmits<{
  'meta-change': [meta: { status: SectionStatus; dirty: boolean }]
}>()

const session = useSessionStore()
const { busy, connected } = storeToRefs(session)

const saved = ref<FinecutSettings>({
  music_dir: '',
  export_dir: '',
  review_base_url: '',
  review_model_id: '',
  review_api_key_slot: '',
  has_review_api_key: false,
  review_api_key_preview: '',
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
  review_base_url: string
  review_model_id: string
  review_api_key_slot: string
  default_target_duration: number
  default_duration_tolerance: number
  default_count: number
  default_music: DefaultFinecutMusic
  ai_cover_enabled: boolean
  default_skills: string[]
}>({
  music_dir: '',
  review_base_url: '',
  review_model_id: '',
  review_api_key_slot: '',
  default_target_duration: 60,
  default_duration_tolerance: 15,
  default_count: 1,
  default_music: 'auto',
  ai_cover_enabled: true,
  default_skills: [],
})
const skillsCatalog = ref<FinecutSkill[]>([])
const activeDefaultSkillIds = ref<string[]>([])
const editingSkillId = ref<string | null>(null)
const creatingSkill = ref(false)
const skillSaving = ref(false)
const skillDraft = ref<{
  id: string
  name: string
  category: SkillCategory
  description: string
  body: string
  ai_cover_prompt: string
}>({
  id: '',
  name: '',
  category: 'editing',
  description: '',
  body: '',
  ai_cover_prompt: '',
})
const DURATION_PRESETS = [30, 45, 60, 90] as const
const TOLERANCE_PRESETS = [5, 10, 15, 20] as const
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
  status.value === 'ready' ? 'badge-success' : 'badge-ghost',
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
    review_base_url: data.review_base_url || '',
    review_model_id: data.review_model_id || '',
    review_api_key_slot: data.review_api_key_slot || '',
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

async function loadSkillsCatalog() {
  try {
    const res = await finecut.listSkills()
    if (disposed) return
    skillsCatalog.value = Array.isArray(res?.skills) ? res.skills : []
    activeDefaultSkillIds.value = Array.isArray(res?.active_default_ids) && res.active_default_ids.length
      ? [...res.active_default_ids]
      : skillsCatalog.value.filter(s => s.default).map(s => s.id)
    saved.value.default_skills = resolveDefaultSkillIds(saved.value.default_skills)
    form.value.default_skills = resolveDefaultSkillIds(form.value.default_skills)
  } catch {
    // Keep silent if skills endpoint is absent in lightweight contexts.
  }
}

function toggleDefaultSkill(skill: FinecutSkill) {
  const next = new Set(form.value.default_skills)
  for (const s of skillsCatalog.value) {
    if (s.category === skill.category) next.delete(s.id)
  }
  next.add(skill.id)
  form.value.default_skills = Array.from(next)
}

function startEditSkill(skill: FinecutSkill) {
  creatingSkill.value = false
  editingSkillId.value = skill.id
  skillDraft.value = {
    id: skill.id,
    name: skill.name,
    category: skill.category,
    description: skill.description,
    body: skill.body,
    ai_cover_prompt: skill.ai_cover_prompt || '',
  }
}

function startCreateSkill() {
  creatingSkill.value = true
  editingSkillId.value = '__new__'
  skillDraft.value = {
    id: '',
    name: '',
    category: 'editing',
    description: '',
    body: '',
    ai_cover_prompt: '',
  }
}

function cancelSkillEditor() {
  creatingSkill.value = false
  editingSkillId.value = null
}

async function saveSkillDraft() {
  if (skillSaving.value) return
  const sid = skillDraft.value.id.trim().toLowerCase()
  if (!sid) return session.report('请填写 Skill ID（如 my-store-style）')
  if (!skillDraft.value.name.trim() || !skillDraft.value.body.trim()) {
    return session.report('请填写 Skill 名称和详细规范内容')
  }
  skillSaving.value = true
  try {
    await finecut.saveSkill(sid, {
      name: skillDraft.value.name.trim(),
      category: skillDraft.value.category,
      description: skillDraft.value.description.trim() || skillDraft.value.name.trim(),
      body: skillDraft.value.body.trim(),
      ai_cover_prompt: skillDraft.value.category === 'cover' ? skillDraft.value.ai_cover_prompt.trim() : '',
    })
    if (disposed) return
    await loadSkillsCatalog()
    cancelSkillEditor()
    session.message = 'Skill 已保存'
  } catch (cause) {
    if (!disposed) session.report(cause)
  } finally {
    if (!disposed) skillSaving.value = false
  }
}

async function removeOrResetSkill(skill: FinecutSkill) {
  if (skillSaving.value) return
  skillSaving.value = true
  try {
    const res = await finecut.deleteSkill(skill.id)
    if (disposed) return
    await loadSkillsCatalog()
    if (editingSkillId.value === skill.id) cancelSkillEditor()
    session.message = res.reset_to_builtin ? '已恢复内置默认 Skill' : '自定义 Skill 已删除'
  } catch (cause) {
    if (!disposed) session.report(cause)
  } finally {
    if (!disposed) skillSaving.value = false
  }
}

async function saveFinecutSettings() {
  if (saving.value || busy.value || !connected.value) return
  saving.value = true
  try {
    const updated = await finecut.saveSettings({
      music_dir: form.value.music_dir.trim(),
      review_base_url: saved.value.review_base_url || '',
      review_model_id: saved.value.review_model_id || '',
      review_api_key_slot: saved.value.review_api_key_slot || '',
      default_target_duration: Math.max(15, Math.min(150, Math.round(Number(form.value.default_target_duration) || 60))),
      default_duration_tolerance: Math.max(0, Math.min(30, Math.round(Number(form.value.default_duration_tolerance ?? 15)))),
      default_count: Math.max(1, Math.min(6, Math.round(Number(form.value.default_count) || 1))),
      default_music: form.value.default_music,
      ai_cover_enabled: form.value.ai_cover_enabled,
      default_skills: [...form.value.default_skills],
    })
    if (disposed) return
    applyLoaded(updated)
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
    class="settings-card"
  >
    <div class="settings-card-header">
      <div class="settings-card-title-group">
        <div class="settings-service-icon" aria-hidden="true">
          <LiveIcon name="sparkles" />
        </div>
        <div class="min-w-0">
          <h2>智能精剪</h2>
          <p>配置后台直剪默认参数、AI 封面开关、Skills 偏好与本地音乐素材目录。</p>
        </div>
      </div>
      <div class="flex shrink-0 items-center gap-1.5">
        <span v-if="dirty" class="badge badge-soft badge-primary badge-sm">未保存</span>
        <span class="badge badge-soft badge-sm" :class="statusBadgeClass">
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
          <div class="finecut-defaults-grid">
            <div class="finecut-default-item">
              <span class="finecut-default-label">目标时长（秒）</span>
              <div class="flex items-center gap-1.5">
                <div class="join">
                  <button
                    v-for="sec in DURATION_PRESETS"
                    :key="sec"
                    type="button"
                    class="btn btn-xs join-item"
                    :class="Number(form.default_target_duration) === sec ? 'btn-primary' : 'btn-ghost'"
                    @click="form.default_target_duration = sec"
                  >{{ sec }}s</button>
                </div>
                <input
                  v-model.number="form.default_target_duration"
                  type="number"
                  min="15"
                  max="150"
                  step="5"
                  aria-label="默认目标时长（秒）"
                  class="input input-xs w-16 tabular-nums"
                />
              </div>
            </div>
            <div class="finecut-default-item">
              <span class="finecut-default-label">允许偏差（秒）</span>
              <div class="flex items-center gap-1.5">
                <div class="join">
                  <button
                    v-for="sec in TOLERANCE_PRESETS"
                    :key="sec"
                    type="button"
                    class="btn btn-xs join-item"
                    :class="Number(form.default_duration_tolerance) === sec ? 'btn-primary' : 'btn-ghost'"
                    @click="form.default_duration_tolerance = sec"
                  >±{{ sec }}s</button>
                </div>
                <input
                  v-model.number="form.default_duration_tolerance"
                  type="number"
                  min="0"
                  max="30"
                  step="1"
                  aria-label="默认允许偏差（秒）"
                  class="input input-xs w-16 tabular-nums"
                />
              </div>
            </div>
            <div class="finecut-default-item">
              <span class="finecut-default-label">生成条数</span>
              <select v-model.number="form.default_count" aria-label="默认生成条数" class="select select-xs w-24">
                <option v-for="n in [1, 2, 3]" :key="n" :value="n">{{ n }} 条</option>
              </select>
            </div>
            <div class="finecut-default-item">
              <span class="finecut-default-label">默认配乐</span>
              <select v-model="form.default_music" aria-label="默认配乐方式" class="select select-xs w-32">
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
              class="toggle toggle-sm toggle-primary"
              :disabled="busy || saving"
            />
            <span class="text-xs text-base-content/85">
              自动挑最清晰实拍帧送 AI 去除杂乱背景并重构棚拍光影，再由本地精准叠加四层中文标题（底图风格与提示词在下方「封面美学 Skill」中统一管理）
            </span>
          </label>
        </div>

        <div class="finecut-settings-divider"></div>

        <div class="settings-field">
          <div class="flex items-center justify-between gap-2">
            <label class="m-0!">
              <span>剪辑与封面 Skills（Agent 风格与流程偏好）</span>
              <span class="settings-field-meta">Markdown 可扩展</span>
            </label>
            <button
              type="button"
              class="btn btn-xs btn-outline settings-btn-outline"
              :disabled="busy || skillSaving"
              @click="startCreateSkill"
            >
              + 新建 Skill
            </button>
          </div>
          <p class="hint">
            剪辑流程、封面美学与文案风格独立存为 Skill；每个分类选中一项作为默认启用（点击下方「保存精剪设置」生效），也可随时编辑或新增自定义 Skill。
          </p>

          <div v-if="skillsCatalog.length" class="finecut-skills-list">
            <div
              v-for="sk in skillsCatalog"
              :key="sk.id"
              class="finecut-skill-row"
              :class="{ 'is-active': form.default_skills.includes(sk.id) }"
            >
              <div class="min-w-0 flex-1">
                <div class="flex items-center gap-1.5 flex-wrap">
                  <strong class="text-xs font-semibold">{{ sk.name }}</strong>
                  <span class="badge badge-xs badge-ghost">{{ sk.category_label || sk.category }}</span>
                  <span v-if="sk.is_override" class="badge badge-xs badge-warning badge-soft">已自定义</span>
                  <span v-else-if="!sk.is_builtin" class="badge badge-xs badge-info badge-soft">自定义</span>
                </div>
                <p class="m-0 mt-0.5 text-[11.5px] opacity-70 truncate">{{ sk.description }}</p>
              </div>
              <div class="flex items-center gap-1 shrink-0">
                <button
                  type="button"
                  class="btn btn-xs h-6 min-h-0 px-2"
                  :class="form.default_skills.includes(sk.id) ? 'btn-primary' : 'btn-ghost'"
                  :disabled="busy"
                  @click="toggleDefaultSkill(sk)"
                >
                  {{ form.default_skills.includes(sk.id) ? '默认启用' : '设为默认' }}
                </button>
                <button
                  type="button"
                  class="btn btn-xs btn-ghost h-6 min-h-0 px-2"
                  :disabled="busy || skillSaving"
                  @click="startEditSkill(sk)"
                >
                  编辑
                </button>
                <button
                  v-if="!sk.is_builtin || sk.is_override"
                  type="button"
                  class="btn btn-xs btn-ghost text-error h-6 min-h-0 px-2"
                  :disabled="busy || skillSaving"
                  @click="removeOrResetSkill(sk)"
                >
                  {{ sk.is_override ? '还原' : '删除' }}
                </button>
              </div>
            </div>
          </div>

          <div v-if="editingSkillId" class="finecut-skill-editor">
            <div class="grid grid-cols-1 sm:grid-cols-3 gap-2">
              <input
                v-model.trim="skillDraft.id"
                class="input input-xs input-bordered w-full font-mono"
                :disabled="!creatingSkill"
                placeholder="Skill ID（如 store-knit-style）"
              />
              <input
                v-model.trim="skillDraft.name"
                class="input input-xs input-bordered w-full"
                placeholder="显示名称（如 针织衫温柔种草）"
              />
              <select v-model="skillDraft.category" class="select select-xs select-bordered w-full">
                <option value="editing">剪辑流程 (editing)</option>
                <option value="cover">封面美学 (cover)</option>
                <option value="copy">发布文案 (copy)</option>
              </select>
            </div>
            <input
              v-model.trim="skillDraft.description"
              class="input input-xs input-bordered w-full mt-2"
              placeholder="一句话简介（用于 Agent 技能目录按需检索）"
            />
            <textarea
              v-model="skillDraft.body"
              class="textarea textarea-bordered w-full text-xs leading-relaxed mt-2"
              rows="5"
              placeholder="Markdown 规范内容：描述你期望的剪辑节奏、镜头搭配、封面文案或发布风格…"
            ></textarea>
            <textarea
              v-if="skillDraft.category === 'cover'"
              v-model="skillDraft.ai_cover_prompt"
              class="textarea textarea-bordered w-full text-xs leading-relaxed mt-2"
              rows="3"
              placeholder="可选：该封面 Skill 专属的 AI 底图重绘提示词（留空沿用默认棚拍底图规则）"
            ></textarea>
            <div class="flex items-center justify-end gap-2 mt-2">
              <button type="button" class="btn btn-xs btn-ghost" @click="cancelSkillEditor">取消</button>
              <button
                type="button"
                class="btn btn-xs btn-primary"
                :disabled="skillSaving"
                @click="saveSkillDraft"
              >
                {{ skillSaving ? '保存中…' : '保存 Skill' }}
              </button>
            </div>
          </div>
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
              class="settings-input-mono flex-1 min-w-0"
              maxlength="500"
              placeholder="输入本地背景音乐文件夹路径，例如 D:\Music\BGM"
            />
            <button
              type="button"
              class="btn btn-sm btn-outline settings-btn-outline shrink-0"
              :disabled="scanning || busy"
              @click="scanMusicLibrary(false)"
            >
              <span v-if="scanning" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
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
              class="btn btn-sm btn-primary"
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
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--surface-soft);
}

.finecut-default-item {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
}

.finecut-default-notes {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  margin-top: 8px;
}

.finecut-default-label {
  font-size: 11.5px;
  font-weight: 500;
  color: var(--text-muted);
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

.finecut-skills-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 6px;
}

.finecut-skill-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--surface-soft);
}

.finecut-skill-row.is-active {
  border-color: color-mix(in srgb, var(--color-primary, #4f46e5) 45%, transparent);
}

.finecut-skill-editor {
  margin-top: 8px;
  padding: 10px 12px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: var(--surface-soft);
}
</style>
