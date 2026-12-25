<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useSessionStore } from '../../stores/session'
import LiveIcon from '../live/LiveIcon.vue'
import {
  finecut,
  type FinecutSkill,
  type SkillCategory,
} from '../../services/finecut'

const CATEGORIES: readonly { id: SkillCategory; label: string }[] = [
  { id: 'editing', label: '剪辑流程' },
  { id: 'cover', label: '封面美学' },
  { id: 'copy', label: '发布文案' },
]

const session = useSessionStore()
const { busy, connected, skillsManagerOpen, skillsManagerRequest } = storeToRefs(session)

const searchInput = ref<HTMLInputElement | null>(null)
const importFileInput = ref<HTMLInputElement | null>(null)
const nameInput = ref<HTMLInputElement | null>(null)

const loading = ref(false)
const saving = ref(false)
const savingDefault = ref(false)
const skillsCatalog = ref<FinecutSkill[]>([])
const defaultSkillIds = ref<string[]>([])
const activeCategory = ref<SkillCategory>('editing')
const searchQuery = ref('')
const activeTagFilter = ref('')

const selectedSkillId = ref<string | null>(null)
const isCreating = ref(false)
const showCustomId = ref(false)
const previewMode = ref(false)
const confirmDelete = ref(false)
const newTagInput = ref('')

type SkillDraft = {
  id: string
  name: string
  category: SkillCategory
  description: string
  body: string
  default: boolean
  ai_cover_prompt: string
  tags: string[]
  is_builtin: boolean
  is_override: boolean
}

const draft = ref<SkillDraft | null>(null)
const draftSnapshot = ref('')

type PendingAction =
  | { type: 'close' }
  | { type: 'select'; skill: FinecutSkill }
  | { type: 'create'; category: SkillCategory }
  | { type: 'category'; category: SkillCategory }
  | { type: 'clone'; skill: FinecutSkill }
  | { type: 'cancel-create'; category: SkillCategory }
  | { type: 'import'; draft: SkillDraft }
  | null

const pendingAction = ref<PendingAction>(null)
let disposed = false

const returnToSettings = computed(() => Boolean(skillsManagerRequest.value?.returnToSettings))

function serializeDraft(d: SkillDraft | null): string {
  if (!d) return ''
  return JSON.stringify({
    id: d.id.trim().toLowerCase(),
    name: d.name,
    category: d.category,
    description: d.description,
    body: d.body,
    ai_cover_prompt: d.ai_cover_prompt,
    tags: d.tags,
  })
}

const draftDirty = computed(() => {
  if (!draft.value) return false
  if (isCreating.value) {
    return Boolean(
      draft.value.name.trim()
      || draft.value.description.trim()
      || draft.value.body.trim()
      || draft.value.ai_cover_prompt.trim()
      || draft.value.tags.length,
    )
  }
  return serializeDraft(draft.value) !== draftSnapshot.value
})

function slugifySkillId(name: string): string {
  const ascii = String(name || '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
  if (ascii.length >= 2) return ascii.slice(0, 40)
  return `skill-${Math.random().toString(36).slice(2, 8)}`
}

function categoryLabel(cat: SkillCategory): string {
  return CATEGORIES.find((c) => c.id === cat)?.label || cat
}

function resolveDefaultIds(rawIds: string[] | undefined, catalog: FinecutSkill[]): string[] {
  const byId = new Map(catalog.map((s) => [s.id, s]))
  const picked = new Map<SkillCategory, string>()
  const order: string[] = []
  const add = (id: string) => {
    const sk = byId.get(id)
    if (!sk || picked.has(sk.category)) return
    picked.set(sk.category, sk.id)
    order.push(sk.id)
  }
  for (const id of rawIds || []) add(String(id || '').trim())
  for (const sk of catalog) {
    if (sk.default) add(sk.id)
  }
  return order
}

function isDefaultSkill(skillId: string): boolean {
  return defaultSkillIds.value.includes(skillId)
}

function defaultIdForCategory(cat: SkillCategory): string | undefined {
  return defaultSkillIds.value.find((id) => skillsCatalog.value.some((s) => s.id === id && s.category === cat))
}

const categoryCounts = computed<Record<SkillCategory, number>>(() => ({
  editing: skillsCatalog.value.filter((s) => s.category === 'editing').length,
  cover: skillsCatalog.value.filter((s) => s.category === 'cover').length,
  copy: skillsCatalog.value.filter((s) => s.category === 'copy').length,
}))

const categoryTags = computed(() => {
  const seen = new Set<string>()
  for (const sk of skillsCatalog.value) {
    if (sk.category !== activeCategory.value) continue
    for (const t of sk.tags || []) {
      const clean = String(t || '').trim()
      if (clean) seen.add(clean)
    }
  }
  return Array.from(seen)
})

const filteredSkills = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  const tag = activeTagFilter.value
  const list = skillsCatalog.value.filter((sk) => {
    if (sk.category !== activeCategory.value) return false
    if (tag && !(sk.tags || []).includes(tag)) return false
    if (q) {
      const hay = `${sk.name} ${sk.id} ${sk.description} ${(sk.tags || []).join(' ')}`.toLowerCase()
      if (!q.split(/\s+/).every((part) => hay.includes(part))) return false
    }
    return true
  })
  return [...list].sort((a, b) => Number(isDefaultSkill(b.id)) - Number(isDefaultSkill(a.id)))
})

function applySkillToDraft(sk: FinecutSkill) {
  isCreating.value = false
  showCustomId.value = false
  confirmDelete.value = false
  previewMode.value = false
  newTagInput.value = ''
  selectedSkillId.value = sk.id
  const next: SkillDraft = {
    id: sk.id,
    name: sk.name,
    category: sk.category,
    description: sk.description || '',
    body: sk.body || '',
    default: Boolean(sk.default),
    ai_cover_prompt: sk.ai_cover_prompt || '',
    tags: [...(sk.tags || [])],
    is_builtin: Boolean(sk.is_builtin),
    is_override: Boolean(sk.is_override),
  }
  draft.value = next
  draftSnapshot.value = serializeDraft(next)
}

function beginCreateDraft(cat: SkillCategory) {
  activeCategory.value = cat
  activeTagFilter.value = ''
  isCreating.value = true
  showCustomId.value = false
  confirmDelete.value = false
  previewMode.value = false
  newTagInput.value = ''
  selectedSkillId.value = null
  const next: SkillDraft = {
    id: '',
    name: '',
    category: cat,
    description: '',
    body: '',
    default: false,
    ai_cover_prompt: '',
    tags: [],
    is_builtin: false,
    is_override: false,
  }
  draft.value = next
  draftSnapshot.value = serializeDraft(next)
  void nextTick(() => nameInput.value?.focus())
}

function beginCloneDraft(sk: FinecutSkill) {
  activeCategory.value = sk.category
  activeTagFilter.value = ''
  isCreating.value = true
  showCustomId.value = false
  confirmDelete.value = false
  previewMode.value = false
  newTagInput.value = ''
  selectedSkillId.value = null
  const baseSlug = `${sk.id}-copy`.slice(0, 48)
  const uniqueId = skillsCatalog.value.some((s) => s.id === baseSlug)
    ? `${sk.id.slice(0, 36)}-${Math.random().toString(36).slice(2, 6)}`
    : baseSlug
  const next: SkillDraft = {
    id: uniqueId,
    name: `${sk.name}（副本）`.slice(0, 80),
    category: sk.category,
    description: sk.description || '',
    body: sk.body || '',
    default: false,
    ai_cover_prompt: sk.ai_cover_prompt || '',
    tags: [...(sk.tags || [])],
    is_builtin: false,
    is_override: false,
  }
  draft.value = next
  draftSnapshot.value = ''
  session.message = `已基于「${sk.name}」创建副本，修改后点击保存即可`
  void nextTick(() => nameInput.value?.focus())
}

function pickInitialSkill(preferredCat?: SkillCategory, preferredId?: string) {
  if (preferredId) {
    const exact = skillsCatalog.value.find((s) => s.id === preferredId)
    if (exact) {
      activeCategory.value = exact.category
      applySkillToDraft(exact)
      return
    }
  }
  const cat = preferredCat || activeCategory.value || 'editing'
  activeCategory.value = cat
  const defId = defaultIdForCategory(cat)
  const target = (defId && skillsCatalog.value.find((s) => s.id === defId))
    || skillsCatalog.value.find((s) => s.category === cat)
    || skillsCatalog.value[0]
  if (target) {
    activeCategory.value = target.category
    applySkillToDraft(target)
  } else {
    beginCreateDraft(cat)
  }
}

async function loadCatalog(opts?: { preferredCat?: SkillCategory; preferredId?: string; create?: boolean }) {
  loading.value = true
  try {
    const res = await finecut.listSkills()
    if (disposed) return
    const list = Array.isArray(res?.skills) ? res.skills : []
    skillsCatalog.value = list
    defaultSkillIds.value = resolveDefaultIds(res?.active_default_ids, list)
    if (opts?.create) {
      beginCreateDraft(opts.preferredCat || activeCategory.value)
    } else {
      pickInitialSkill(opts?.preferredCat, opts?.preferredId)
    }
  } catch (cause) {
    if (!disposed) session.report(cause)
  } finally {
    if (!disposed) loading.value = false
  }
}

function runOrConfirm(action: NonNullable<PendingAction>) {
  if (draftDirty.value) {
    pendingAction.value = action
    return
  }
  executeAction(action)
}

function executeAction(action: NonNullable<PendingAction>) {
  pendingAction.value = null
  if (action.type === 'close') {
    session.closeSkillsManager()
    return
  }
  if (action.type === 'select') {
    applySkillToDraft(action.skill)
    return
  }
  if (action.type === 'create') {
    beginCreateDraft(action.category)
    return
  }
  if (action.type === 'clone') {
    beginCloneDraft(action.skill)
    return
  }
  if (action.type === 'cancel-create') {
    pickInitialSkill(action.category)
    return
  }
  if (action.type === 'import') {
    applyImportedDraft(action.draft)
    return
  }
  if (action.type === 'category') {
    activeCategory.value = action.category
    activeTagFilter.value = ''
    const defId = defaultIdForCategory(action.category)
    const next = (defId && skillsCatalog.value.find((s) => s.id === defId))
      || skillsCatalog.value.find((s) => s.category === action.category)
    if (next) applySkillToDraft(next)
    else beginCreateDraft(action.category)
  }
}

function confirmDiscardPending() {
  const act = pendingAction.value
  if (act) executeAction(act)
}

function cancelDiscardPending() {
  pendingAction.value = null
}

function requestClose() {
  if (saving.value || savingDefault.value) return
  runOrConfirm({ type: 'close' })
}

function onNameInput() {
  if (!draft.value || !isCreating.value || showCustomId.value) return
  draft.value.id = slugifySkillId(draft.value.name)
}

function addTag() {
  if (!draft.value) return
  const raw = newTagInput.value.replace(/[,，]+/g, ' ').trim()
  if (!raw) return
  const parts = raw.split(/\s+/).filter(Boolean)
  for (const part of parts) {
    if (draft.value.tags.length >= 8) {
      session.report('最多添加 8 个标签')
      break
    }
    if (!draft.value.tags.includes(part)) {
      draft.value.tags.push(part.slice(0, 20))
    }
  }
  newTagInput.value = ''
}

function removeTag(index: number) {
  if (!draft.value) return
  draft.value.tags.splice(index, 1)
}

async function setAsDefault(skill: FinecutSkill | SkillDraft) {
  if (savingDefault.value || isCreating.value || !connected.value) return
  if (isDefaultSkill(skill.id)) return
  savingDefault.value = true
  try {
    const next = new Set(defaultSkillIds.value)
    for (const s of skillsCatalog.value) {
      if (s.category === skill.category) next.delete(s.id)
    }
    next.add(skill.id)
    const nextList = Array.from(next)
    await finecut.saveSettings({ default_skills: nextList })
    if (disposed) return
    defaultSkillIds.value = resolveDefaultIds(nextList, skillsCatalog.value)
    session.notifySkillsUpdated()
    session.message = `已将「${skill.name}」设为${categoryLabel(skill.category)}默认`
  } catch (cause) {
    if (!disposed) session.report(cause)
  } finally {
    if (!disposed) savingDefault.value = false
  }
}

async function saveDraft() {
  if (saving.value || !draft.value || !connected.value) return
  const d = draft.value
  const name = d.name.trim()
  const body = d.body.trim()
  if (!name) return session.report('请填写 Skill 显示名称')
  if (!body) return session.report('请填写 Skill 指导正文')

  let sid = d.id.trim().toLowerCase()
  if (!sid && isCreating.value) {
    sid = slugifySkillId(name)
  }
  if (!/^[a-z0-9][a-z0-9_-]{1,63}$/.test(sid)) {
    showCustomId.value = true
    return session.report('Skill ID 须为 2–64 位小写字母、数字、下划线或短横线，且以字母或数字开头')
  }
  if (isCreating.value && skillsCatalog.value.some((s) => s.id === sid)) {
    showCustomId.value = true
    return session.report(`Skill ID「${sid}」已存在，请修改自定义 ID`)
  }

  saving.value = true
  try {
    const saved = await finecut.saveSkill(sid, {
      name,
      category: d.category,
      description: d.description.trim() || name,
      body,
      default: d.default,
      ai_cover_prompt: d.category === 'cover' ? d.ai_cover_prompt.trim() : '',
      tags: [...d.tags],
    })
    if (disposed) return
    await loadCatalog({ preferredCat: saved.category, preferredId: saved.id })
    session.notifySkillsUpdated()
    session.message = 'Skill 已保存'
  } catch (cause) {
    if (!disposed) session.report(cause)
  } finally {
    if (!disposed) saving.value = false
  }
}

async function confirmDeleteOrReset() {
  if (saving.value || !draft.value || isCreating.value || !connected.value) return
  const target = draft.value
  saving.value = true
  try {
    const res = await finecut.deleteSkill(target.id)
    if (disposed) return
    confirmDelete.value = false
    await loadCatalog({
      preferredCat: target.category,
      preferredId: res.reset_to_builtin ? target.id : undefined,
    })
    session.notifySkillsUpdated()
    session.message = res.reset_to_builtin ? '已恢复内置默认 Skill' : '自定义 Skill 已删除'
  } catch (cause) {
    if (!disposed) session.report(cause)
  } finally {
    if (!disposed) saving.value = false
  }
}

function serializeToMarkdown(d: SkillDraft): string {
  const quote = (v: string) => `"${String(v || '').replace(/[\r\n]+/g, ' ').replace(/"/g, '\\"').trim()}"`
  const lines = [
    '---',
    `id: ${d.id || slugifySkillId(d.name)}`,
    `name: ${quote(d.name)}`,
    `category: ${d.category}`,
    `description: ${quote(d.description || d.name)}`,
    `default: ${d.default ? 'true' : 'false'}`,
  ]
  if (d.tags.length) lines.push(`tags: ${d.tags.join(', ')}`)
  if (d.category === 'cover' && d.ai_cover_prompt.trim()) {
    lines.push('ai_cover_prompt: |')
    for (const line of d.ai_cover_prompt.trim().split(/\r?\n/)) {
      lines.push(`  ${line}`)
    }
  }
  lines.push('---', '', d.body.trim(), '')
  return lines.join('\n')
}

function exportCurrentSkill() {
  if (!draft.value || typeof document === 'undefined' || typeof Blob === 'undefined') return
  const content = serializeToMarkdown(draft.value)
  const blob = new Blob([content], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${draft.value.id || slugifySkillId(draft.value.name)}.md`
  a.click()
  URL.revokeObjectURL(url)
  session.message = '已导出 Skill Markdown 文件'
}

function triggerImportFile() {
  importFileInput.value?.click()
}

function parseImportedMarkdown(raw: string, filename: string): SkillDraft {
  const text = raw.replace(/^\ufeff/, '')
  if (!text.trim()) {
    throw new Error('导入的 Markdown 文件内容为空')
  }
  const meta: Record<string, string> = {}
  let body = text.trim()
  if (text.startsWith('---')) {
    const lines = text.split(/\r?\n/)
    let endIdx = -1
    for (let i = 1; i < lines.length; i++) {
      if (lines[i].trim() === '---') {
        endIdx = i
        break
      }
    }
    if (endIdx > 0) {
      let i = 1
      while (i < endIdx) {
        const line = lines[i]
        const trimmed = line.trim()
        if (!trimmed || trimmed.startsWith('#') || !line.includes(':')) {
          i++
          continue
        }
        const idx = line.indexOf(':')
        const key = line.slice(0, idx).trim().toLowerCase()
        let val = line.slice(idx + 1).trim()
        if (['|', '|-', '>', '>-'].includes(val)) {
          const block: string[] = []
          i++
          while (i < endIdx && (lines[i].startsWith(' ') || lines[i].startsWith('\t') || !lines[i].trim())) {
            block.push(lines[i].startsWith('  ') ? lines[i].slice(2) : lines[i].replace(/^\t/, ''))
            i++
          }
          meta[key] = block.join('\n').trim()
          continue
        }
        if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
          val = val.slice(1, -1).replace(/\\"/g, '"')
        }
        meta[key] = val
        i++
      }
      body = lines.slice(endIdx + 1).join('\n').trim()
    }
  }
  const catRaw = (meta.category || activeCategory.value).toLowerCase()
  const category: SkillCategory = (catRaw === 'editing' || catRaw === 'cover' || catRaw === 'copy')
    ? catRaw
    : activeCategory.value
  const stem = filename.replace(/\.md$/i, '').toLowerCase().replace(/[^a-z0-9_-]+/g, '-')
  const id = (meta.id || stem || slugifySkillId(meta.name || 'imported')).toLowerCase()
  const tags = (meta.tags || '').split(/[,，]/).map((t) => t.trim()).filter(Boolean).slice(0, 8)
  return {
    id,
    name: (meta.name || stem || '导入的 Skill').slice(0, 80),
    category,
    description: (meta.description || '').slice(0, 240),
    body: body.slice(0, 8000),
    default: false,
    ai_cover_prompt: (meta.ai_cover_prompt || '').slice(0, 3000),
    tags,
    is_builtin: false,
    is_override: false,
  }
}

function applyImportedDraft(parsed: SkillDraft) {
  activeCategory.value = parsed.category
  activeTagFilter.value = ''
  isCreating.value = true
  showCustomId.value = true
  confirmDelete.value = false
  previewMode.value = false
  newTagInput.value = ''
  selectedSkillId.value = null
  draft.value = parsed
  draftSnapshot.value = ''
  session.message = '已导入草稿，确认内容后点击「保存修改」生效'
}

async function onImportFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || saving.value || busy.value) return
  try {
    const text = await file.text()
    if (disposed || !skillsManagerOpen.value) return
    const parsed = parseImportedMarkdown(text, file.name)
    runOrConfirm({ type: 'import', draft: parsed })
  } catch (cause) {
    if (!disposed) session.report(cause)
  }
}

type PreviewBlock =
  | { type: 'p'; runs: Array<{ text: string; bold?: boolean; code?: boolean }> }
  | { type: 'list'; items: Array<Array<{ text: string; bold?: boolean; code?: boolean }>> }

function parseInlineRuns(line: string): Array<{ text: string; bold?: boolean; code?: boolean }> {
  const runs: Array<{ text: string; bold?: boolean; code?: boolean }> = []
  const re = /(\*\*[^*]+\*\*|`[^`]+`)/g
  let last = 0
  let m: RegExpExecArray | null
  while ((m = re.exec(line)) !== null) {
    if (m.index > last) runs.push({ text: line.slice(last, m.index) })
    const tok = m[0]
    if (tok.startsWith('**')) runs.push({ text: tok.slice(2, -2), bold: true })
    else runs.push({ text: tok.slice(1, -1), code: true })
    last = m.index + tok.length
  }
  if (last < line.length) runs.push({ text: line.slice(last) })
  return runs.length ? runs : [{ text: line }]
}

const previewBlocks = computed<PreviewBlock[]>(() => {
  const lines = String(draft.value?.body || '').split(/\r?\n/)
  const blocks: PreviewBlock[] = []
  let currentList: Array<Array<{ text: string; bold?: boolean; code?: boolean }>> | null = null
  for (const raw of lines) {
    const trimmed = raw.trim()
    if (!trimmed) {
      currentList = null
      continue
    }
    const listMatch = trimmed.match(/^(?:[-*]|\d+\.)\s+(.*)$/)
    if (listMatch) {
      if (!currentList) {
        currentList = []
        blocks.push({ type: 'list', items: currentList })
      }
      currentList.push(parseInlineRuns(listMatch[1]))
    } else {
      currentList = null
      blocks.push({ type: 'p', runs: parseInlineRuns(trimmed) })
    }
  }
  return blocks
})

watch(
  skillsManagerOpen,
  (open) => {
    if (!open) {
      pendingAction.value = null
      confirmDelete.value = false
      searchQuery.value = ''
      activeTagFilter.value = ''
      return
    }
    const req = skillsManagerRequest.value
    void loadCatalog({
      preferredCat: req?.category,
      preferredId: req?.skillId,
      create: Boolean(req?.create),
    })
  },
  { immediate: true },
)

function onModalKeydown(event: KeyboardEvent) {
  if (!skillsManagerOpen.value) return
  if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'f') {
    event.preventDefault()
    searchInput.value?.focus()
    searchInput.value?.select()
    return
  }
  if (event.key !== 'Escape' || event.defaultPrevented) return
  if (pendingAction.value) {
    event.preventDefault()
    pendingAction.value = null
    return
  }
  if (confirmDelete.value) {
    event.preventDefault()
    confirmDelete.value = false
    return
  }
  if (document.activeElement === searchInput.value && searchQuery.value) {
    event.preventDefault()
    searchQuery.value = ''
    return
  }
  event.preventDefault()
  requestClose()
}

onMounted(() => {
  if (typeof window !== 'undefined') {
    window.addEventListener('keydown', onModalKeydown)
  }
})

onUnmounted(() => {
  disposed = true
  if (typeof window !== 'undefined') {
    window.removeEventListener('keydown', onModalKeydown)
  }
})

defineExpose({ requestClose })
</script>

<template>
  <Transition name="app-modal">
    <div
      v-if="skillsManagerOpen"
      class="modal modal-open skills-manager-modal"
      :class="{ 'is-from-settings': returnToSettings }"
      role="presentation"
    >
      <section
        class="modal-box skills-manager-box"
        role="dialog"
        aria-modal="true"
        aria-labelledby="skills-manager-title"
      >
        <input
          ref="importFileInput"
          type="file"
          accept=".md,.markdown,text/markdown,text/plain"
          class="hidden"
          @change="onImportFileChange"
        />

        <!-- Top Header -->
        <header class="fsm-header">
          <div class="fsm-header-left">
            <div class="fsm-header-icon" aria-hidden="true">
              <LiveIcon name="sparkles" />
            </div>
            <div class="min-w-0">
              <div class="flex items-center gap-2 flex-wrap">
                <h2 id="skills-manager-title" class="fsm-title">技能库管理器</h2>
                <span class="badge badge-soft badge-primary badge-xs">{{ skillsCatalog.length }} 个技能</span>
              </div>
              <p class="fsm-subtitle">左侧按分类与标签快速筛选，右侧编写 Markdown 提示词；「设为该分类默认」即时生效。</p>
            </div>
          </div>

          <div class="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              class="btn btn-xs btn-outline settings-btn-outline"
              :disabled="busy || saving"
              @click="triggerImportFile"
            >
              <LiveIcon name="upload" />导入 .md
            </button>
            <button
              type="button"
              class="btn btn-xs btn-ghost"
              :title="returnToSettings ? '关闭并返回设置 (Esc)' : '关闭 (Esc)'"
              :disabled="saving || savingDefault"
              @click="requestClose"
            >
              <LiveIcon name="close" />{{ returnToSettings ? '返回设置' : '关闭' }}
            </button>
          </div>
        </header>

        <!-- Master-Detail Body -->
        <div class="fsm-body">
          <!-- Left Master List -->
          <aside class="fsm-left" aria-label="技能分类与列表">
            <div class="fsm-left-controls">
              <div class="fsm-cat-tabs" role="tablist" aria-label="技能分类">
                <button
                  v-for="cat in CATEGORIES"
                  :key="cat.id"
                  type="button"
                  role="tab"
                  class="fsm-cat-tab"
                  :class="{ active: activeCategory === cat.id }"
                  :aria-selected="activeCategory === cat.id"
                  @click="runOrConfirm({ type: 'category', category: cat.id })"
                >
                  <span>{{ cat.label }}</span>
                  <span class="fsm-cat-count">{{ categoryCounts[cat.id] }}</span>
                </button>
              </div>

              <div class="flex items-center gap-1.5">
                <div class="fsm-search flex-1">
                  <LiveIcon name="search" />
                  <input
                    ref="searchInput"
                    v-model="searchQuery"
                    type="search"
                    autocomplete="off"
                    placeholder="搜索名称、简介或标签"
                    aria-label="搜索技能"
                  />
                  <button
                    v-if="searchQuery"
                    type="button"
                    class="fsm-search-clear"
                    aria-label="清空搜索"
                    @click="searchQuery = ''"
                  >
                    <LiveIcon name="close" />
                  </button>
                </div>
                <button
                  type="button"
                  class="btn btn-xs btn-primary shrink-0"
                  :disabled="busy || saving"
                  @click="runOrConfirm({ type: 'create', category: activeCategory })"
                >
                  <LiveIcon name="plus" />新建
                </button>
              </div>

              <div v-if="categoryTags.length" class="fsm-tag-filters" role="group" aria-label="按标签筛选">
                <button
                  type="button"
                  class="fsm-tag-chip"
                  :class="{ active: !activeTagFilter }"
                  @click="activeTagFilter = ''"
                >
                  全部
                </button>
                <button
                  v-for="tag in categoryTags"
                  :key="tag"
                  type="button"
                  class="fsm-tag-chip"
                  :class="{ active: activeTagFilter === tag }"
                  @click="activeTagFilter = activeTagFilter === tag ? '' : tag"
                >
                  #{{ tag }}
                </button>
              </div>
            </div>

            <div class="fsm-list">
              <div v-if="loading && !skillsCatalog.length" class="fsm-list-empty">
                <span class="loading loading-spinner loading-xs" aria-hidden="true"></span>
                <span>加载技能库…</span>
              </div>
              <template v-else-if="filteredSkills.length">
                <button
                  v-for="sk in filteredSkills"
                  :key="sk.id"
                  type="button"
                  class="fsm-skill-item"
                  :class="{
                    selected: !isCreating && selectedSkillId === sk.id,
                    'is-default': isDefaultSkill(sk.id),
                  }"
                  @click="runOrConfirm({ type: 'select', skill: sk })"
                >
                  <div class="fsm-skill-top">
                    <span class="fsm-skill-name">{{ sk.name }}</span>
                    <span v-if="isDefaultSkill(sk.id)" class="badge badge-xs badge-primary shrink-0">默认</span>
                  </div>
                  <p class="fsm-skill-desc">{{ sk.description }}</p>
                  <div class="fsm-skill-meta">
                    <span v-if="sk.is_override" class="badge badge-xs badge-warning badge-soft">已覆盖</span>
                    <span v-else-if="sk.is_builtin" class="badge badge-xs badge-ghost">内置</span>
                    <span v-else class="badge badge-xs badge-info badge-soft">自定义</span>
                    <span
                      v-for="t in (sk.tags || []).slice(0, 2)"
                      :key="t"
                      class="fsm-mini-tag"
                    >
                      {{ t }}
                    </span>
                  </div>
                </button>
              </template>
              <div v-else class="fsm-list-empty">
                没有匹配的 Skill
              </div>
            </div>
          </aside>

          <!-- Right Detail Editor -->
          <div class="fsm-right">
            <template v-if="draft">
              <div class="fsm-editor-toolbar">
                <div class="flex items-center gap-2 min-w-0">
                  <strong class="text-sm font-semibold truncate">
                    {{ isCreating ? (draft.name.trim() ? `新建：${draft.name.trim()}` : '新建自定义 Skill') : draft.name }}
                  </strong>
                  <span v-if="isCreating" class="badge badge-xs badge-info badge-soft shrink-0">新建中</span>
                  <span v-else-if="draft.is_override" class="badge badge-xs badge-warning badge-soft shrink-0">已覆盖内置</span>
                  <span v-else-if="draft.is_builtin" class="badge badge-xs badge-ghost shrink-0">内置</span>
                  <span v-else class="badge badge-xs badge-info badge-soft shrink-0">自定义</span>
                  <span v-if="draftDirty" class="badge badge-xs badge-primary badge-soft shrink-0">未保存</span>
                </div>

                <div class="flex items-center gap-1.5 shrink-0 flex-wrap">
                  <template v-if="!isCreating">
                    <button
                      type="button"
                      class="btn btn-xs"
                      :class="isDefaultSkill(draft.id) ? 'btn-soft btn-primary' : 'btn-outline settings-btn-outline'"
                      :disabled="busy || saving || savingDefault || isDefaultSkill(draft.id) || !connected"
                      @click="setAsDefault(draft)"
                    >
                      {{ isDefaultSkill(draft.id) ? '当前分类默认' : (savingDefault ? '设置中…' : '设为该分类默认') }}
                    </button>
                    <button
                      type="button"
                      class="btn btn-xs btn-outline settings-btn-outline"
                      :disabled="busy || saving"
                      @click="runOrConfirm({ type: 'clone', skill: skillsCatalog.find((s) => s.id === draft!.id) || (draft as unknown as FinecutSkill) })"
                    >
                      <LiveIcon name="copy" />复制衍生
                    </button>
                    <template v-if="!draft.is_builtin || draft.is_override">
                      <span v-if="confirmDelete" class="fsm-confirm-inline">
                        <span>确认{{ draft.is_override ? '还原内置' : '删除' }}？</span>
                        <button
                          type="button"
                          class="btn btn-xs btn-error h-5 min-h-0 px-2"
                          :disabled="saving"
                          @click="confirmDeleteOrReset"
                        >
                          确定
                        </button>
                        <button
                          type="button"
                          class="btn btn-xs btn-ghost h-5 min-h-0 px-1.5"
                          @click="confirmDelete = false"
                        >
                          取消
                        </button>
                      </span>
                      <button
                        v-else
                        type="button"
                        class="btn btn-xs btn-ghost text-error"
                        :disabled="busy || saving"
                        @click="confirmDelete = true"
                      >
                        <LiveIcon name="trash" />{{ draft.is_override ? '还原默认' : '删除' }}
                      </button>
                    </template>
                  </template>
                  <button
                    v-else
                    type="button"
                    class="btn btn-xs btn-ghost"
                    @click="runOrConfirm({ type: 'cancel-create', category: activeCategory })"
                  >
                    取消新建
                  </button>
                </div>
              </div>

              <form
                class="fsm-editor-form"
                autocomplete="off"
                novalidate
                @submit.prevent="saveDraft"
              >
                <div class="fsm-editor-scroll">
                  <div class="grid grid-cols-1 sm:grid-cols-[minmax(0,1fr)_184px] gap-2.5">
                    <div class="fsm-field">
                      <label for="fsm-skill-name">显示名称</label>
                      <input
                        id="fsm-skill-name"
                        ref="nameInput"
                        v-model="draft.name"
                        type="text"
                        autocomplete="off"
                        maxlength="80"
                        class="input input-sm input-bordered w-full"
                        placeholder="例如：商品种草 · 购买逻辑五段式"
                        @input="onNameInput"
                      />
                    </div>
                    <div class="fsm-field">
                      <label for="fsm-skill-cat">技能分类</label>
                      <select
                        id="fsm-skill-cat"
                        v-model="draft.category"
                        class="select select-sm select-bordered w-full"
                        :disabled="!isCreating && draft.is_builtin"
                      >
                        <option value="editing">剪辑流程 (editing)</option>
                        <option value="cover">封面美学 (cover)</option>
                        <option value="copy">发布文案 (copy)</option>
                      </select>
                    </div>
                  </div>

                  <div class="fsm-slug-row">
                    <span class="text-xs opacity-70">Skill ID：</span>
                    <code class="fsm-slug-code">{{ draft.id || '(保存时自动生成)' }}</code>
                    <button
                      v-if="isCreating"
                      type="button"
                      class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 text-[11px]"
                      @click="showCustomId = !showCustomId"
                    >
                      {{ showCustomId ? '收起' : '自定义 ID' }}
                    </button>
                    <input
                      v-if="isCreating && showCustomId"
                      v-model.trim="draft.id"
                      type="text"
                      autocomplete="off"
                      maxlength="64"
                      aria-label="自定义 Skill ID"
                      class="input input-xs input-bordered font-mono w-48"
                      placeholder="小写字母、数字或短横线"
                    />
                  </div>

                  <div class="fsm-field">
                    <label for="fsm-skill-desc">
                      <span>一句话简介</span>
                      <span class="fsm-field-meta">展示在速选菜单，供 Agent 按需检索</span>
                    </label>
                    <input
                      id="fsm-skill-desc"
                      v-model="draft.description"
                      type="text"
                      autocomplete="off"
                      maxlength="240"
                      class="input input-sm input-bordered w-full"
                      placeholder="简洁说明适用商品、节奏特点或核心过滤要求"
                    />
                  </div>

                  <div class="fsm-field">
                    <label for="fsm-skill-tag-input">
                      <span>标签（最多 8 个）</span>
                      <span class="fsm-field-meta">输入后按回车添加</span>
                    </label>
                    <div class="fsm-tags-box">
                      <span
                        v-for="(tag, idx) in draft.tags"
                        :key="`${tag}-${idx}`"
                        class="fsm-tag-chip active"
                      >
                        {{ tag }}
                        <button
                          type="button"
                          class="fsm-tag-x"
                          :aria-label="`移除标签 ${tag}`"
                          @click="removeTag(idx)"
                        >
                          ×
                        </button>
                      </span>
                      <input
                        id="fsm-skill-tag-input"
                        v-model="newTagInput"
                        type="text"
                        autocomplete="off"
                        class="fsm-tags-input"
                        placeholder="添加标签（如 种草、去直播感）…"
                        @keydown.enter.prevent="addTag"
                        @keydown.,.prevent="addTag"
                      />
                    </div>
                  </div>

                  <div class="fsm-field fsm-field-grow">
                    <div class="flex items-center justify-between gap-2">
                      <label for="fsm-skill-body" class="m-0!">指导正文（Markdown）</label>
                      <div class="fsm-mode-tabs" role="tablist" aria-label="正文视图模式">
                        <button
                          type="button"
                          role="tab"
                          class="fsm-mode-tab"
                          :class="{ active: !previewMode }"
                          :aria-selected="!previewMode"
                          @click="previewMode = false"
                        >
                          编辑
                        </button>
                        <button
                          type="button"
                          role="tab"
                          class="fsm-mode-tab"
                          :class="{ active: previewMode }"
                          :aria-selected="previewMode"
                          @click="previewMode = true"
                        >
                          预览
                        </button>
                      </div>
                    </div>
                    <textarea
                      v-if="!previewMode"
                      id="fsm-skill-body"
                      v-model="draft.body"
                      autocomplete="off"
                      rows="10"
                      class="textarea textarea-bordered w-full text-xs leading-relaxed fsm-body-textarea"
                      placeholder="描述你期望的剪辑逻辑、画面结构、过滤红线、封面风格或文案口吻…"
                    ></textarea>
                    <div v-else class="fsm-md-preview">
                      <template v-if="previewBlocks.length">
                        <template v-for="(block, bIdx) in previewBlocks" :key="bIdx">
                          <ul v-if="block.type === 'list'">
                            <li v-for="(item, iIdx) in block.items" :key="iIdx">
                              <template v-for="(run, rIdx) in item" :key="rIdx">
                                <strong v-if="run.bold">{{ run.text }}</strong>
                                <code v-else-if="run.code">{{ run.text }}</code>
                                <template v-else>{{ run.text }}</template>
                              </template>
                            </li>
                          </ul>
                          <p v-else>
                            <template v-for="(run, rIdx) in block.runs" :key="rIdx">
                              <strong v-if="run.bold">{{ run.text }}</strong>
                              <code v-else-if="run.code">{{ run.text }}</code>
                              <template v-else>{{ run.text }}</template>
                            </template>
                          </p>
                        </template>
                      </template>
                      <span v-else class="opacity-55">暂无正文内容</span>
                    </div>
                  </div>

                  <div v-if="draft.category === 'cover'" class="fsm-field">
                    <label for="fsm-skill-cover-prompt">
                      <span>AI 封面底图重绘提示词（可选）</span>
                      <span class="fsm-field-meta">留空沿用默认棚拍底图规则</span>
                    </label>
                    <textarea
                      id="fsm-skill-cover-prompt"
                      v-model="draft.ai_cover_prompt"
                      autocomplete="off"
                      rows="4"
                      class="textarea textarea-bordered w-full text-xs leading-relaxed"
                      placeholder="描述背景墙色调、顶部留白比例、人物位置与绝对禁字要求…"
                    ></textarea>
                  </div>
                </div>

                <footer class="fsm-editor-footer">
                  <span class="text-xs opacity-65 truncate">
                    {{ draft.is_builtin && !isCreating ? '编辑内置 Skill 会保存为用户覆盖，随时可「还原默认」。' : '保存后立即同步到设置与精剪页参数栏。' }}
                  </span>
                  <div class="flex items-center gap-2 shrink-0">
                    <button
                      type="button"
                      class="btn btn-sm btn-outline settings-btn-outline"
                      :disabled="saving"
                      @click="exportCurrentSkill"
                    >
                      <LiveIcon name="download" />导出 .md
                    </button>
                    <button
                      type="submit"
                      class="btn btn-sm btn-primary"
                      :disabled="busy || saving || !connected"
                    >
                      {{ saving ? '保存中…' : '保存修改' }}
                    </button>
                  </div>
                </footer>
              </form>
            </template>

            <!-- Unsaved Discard Guard Overlay -->
            <Transition name="app-popover">
              <div
                v-if="pendingAction"
                class="fsm-discard-overlay"
                role="alertdialog"
                aria-modal="true"
                aria-labelledby="fsm-discard-title"
              >
                <div class="fsm-discard-card">
                  <h4 id="fsm-discard-title"><LiveIcon name="alert" />有未保存的 Skill 修改</h4>
                  <p>当前编辑区的内容尚未保存，继续操作将放弃这些修改。</p>
                  <div class="fsm-discard-actions">
                    <button type="button" class="btn btn-sm btn-primary" @click="cancelDiscardPending">继续编辑</button>
                    <button type="button" class="btn btn-sm btn-ghost text-error" @click="confirmDiscardPending">放弃修改</button>
                  </div>
                </div>
              </div>
            </Transition>
          </div>
        </div>
      </section>
      <button class="modal-backdrop" type="button" aria-label="关闭技能库管理器" @click="requestClose"></button>
    </div>
  </Transition>
</template>

<style scoped>
.skills-manager-modal {
  z-index: 95;
}

.skills-manager-modal > .modal-box.skills-manager-box {
  width: min(1080px, calc(100vw - 48px));
  max-width: 1080px;
  height: min(clamp(600px, 86dvh, 960px), calc(100dvh - var(--titlebar-height) - 48px));
  max-height: calc(100dvh - var(--titlebar-height) - 40px);
  padding: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

@media (prefers-reduced-motion: no-preference) {
  .skills-manager-modal.is-from-settings:is([open], .modal-open) > .modal-box.skills-manager-box {
    animation: app-modal-box-enter 190ms var(--overlay-ease) 45ms both;
  }
  .skills-manager-modal.app-modal-leave-active {
    transition: opacity 130ms ease-in;
    opacity: 0;
  }
  .skills-manager-modal.app-modal-leave-active > .modal-box.skills-manager-box {
    animation: none;
    opacity: 0;
    transform: translate3d(0, 6px, 0) scale(.984);
    will-change: transform, opacity;
    transition: opacity 130ms ease-in, transform 130ms var(--overlay-ease);
  }
}

.fsm-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 13px 18px;
  border-bottom: 1px solid var(--app-border);
  flex: none;
}

.fsm-header-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.fsm-header-icon {
  width: 34px;
  height: 34px;
  border-radius: 10px;
  display: grid;
  place-items: center;
  flex: none;
  color: var(--accent-ink);
  background: var(--accent-tint);
}

.fsm-header-icon > .live-icon {
  width: 16px;
  height: 16px;
}

.fsm-title {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
  color: var(--text);
}

.fsm-subtitle {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--text-muted);
}

.fsm-body {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 316px minmax(0, 1fr);
}

.fsm-left {
  border-right: 1px solid var(--app-border);
  background: color-mix(in oklab, var(--surface-secondary) 46%, var(--color-base-100));
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.fsm-left-controls {
  padding: 11px 12px 9px;
  border-bottom: 1px solid var(--app-border);
  display: flex;
  flex-direction: column;
  gap: 8px;
  flex: none;
}

.fsm-cat-tabs {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 2px;
  padding: 3px;
  border-radius: 10px;
  background: var(--surface-secondary);
  border: 1px solid var(--app-border);
}

.fsm-cat-tab {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  height: 26px;
  padding: 0 4px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-muted);
  font-size: 11.5px;
  font-weight: 550;
  cursor: pointer;
  transition: background-color 120ms ease, color 120ms ease;
}

.fsm-cat-tab:hover {
  color: var(--text);
}

.fsm-cat-tab.active {
  background: var(--color-base-100);
  color: var(--accent-ink);
  font-weight: 650;
  box-shadow: 0 1px 3px rgb(0 0 0 / 8%);
}

.fsm-cat-count {
  font-size: 10.5px;
  padding: 0 5px;
  height: 15px;
  border-radius: 99px;
  display: inline-grid;
  place-items: center;
  background: color-mix(in oklab, var(--text) 8%, transparent);
  color: var(--text-muted);
}

.fsm-cat-tab.active .fsm-cat-count {
  background: var(--accent-tint);
  color: var(--accent-ink);
}

.fsm-search {
  display: flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 8px;
  border-radius: 8px;
  border: 1px solid var(--app-border);
  background: var(--color-base-100);
  color: var(--text-muted);
}

.fsm-search:focus-within {
  border-color: var(--color-primary);
}

.fsm-search > .live-icon {
  width: 13px;
  height: 13px;
  flex: none;
}

.fsm-search input {
  flex: 1;
  min-width: 0;
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--text);
  font-size: 12px;
  outline: none;
}

.fsm-search input::-webkit-search-cancel-button {
  display: none;
}

.fsm-search-clear {
  border: 0;
  background: transparent;
  color: var(--text-muted);
  padding: 2px;
  display: grid;
  place-items: center;
  cursor: pointer;
}

.fsm-search-clear > .live-icon {
  width: 12px;
  height: 12px;
}

.fsm-tag-filters {
  display: flex;
  align-items: center;
  gap: 4px;
  overflow-x: auto;
  padding-bottom: 2px;
}

.fsm-tag-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 21px;
  padding: 0 7px;
  border-radius: 99px;
  border: 1px solid var(--app-border);
  background: var(--color-base-100);
  color: var(--text-secondary);
  font-size: 11px;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color 120ms ease, background-color 120ms ease, color 120ms ease;
}

.fsm-tag-chip:hover {
  border-color: var(--accent-border);
  color: var(--accent-ink);
}

.fsm-tag-chip.active {
  border-color: var(--accent-border);
  background: var(--accent-tint);
  color: var(--accent-ink);
}

.fsm-tag-x {
  border: 0;
  background: transparent;
  color: inherit;
  padding: 0;
  cursor: pointer;
  font-size: 12px;
  line-height: 1;
  opacity: 0.7;
}

.fsm-tag-x:hover {
  opacity: 1;
}

.fsm-list {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.fsm-list-empty {
  padding: 32px 12px;
  text-align: center;
  font-size: 12px;
  color: var(--text-muted);
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
}

.fsm-skill-item {
  width: 100%;
  text-align: left;
  padding: 9px 10px;
  border-radius: 10px;
  border: 1px solid transparent;
  background: var(--color-base-100);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 4px;
  transition: border-color 120ms ease, background-color 120ms ease;
}

.fsm-skill-item:hover {
  border-color: var(--app-border);
  background: color-mix(in oklab, var(--accent-tint) 45%, var(--color-base-100));
}

.fsm-skill-item.selected {
  border-color: var(--accent-border);
  background: var(--accent-tint);
}

.fsm-skill-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.fsm-skill-name {
  font-size: 12.5px;
  font-weight: 650;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fsm-skill-desc {
  margin: 0;
  font-size: 11px;
  line-height: 1.45;
  color: var(--text-muted);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.fsm-skill-meta {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}

.fsm-mini-tag {
  font-size: 10px;
  padding: 0 5px;
  height: 17px;
  border-radius: 99px;
  display: inline-flex;
  align-items: center;
  background: var(--surface-secondary);
  color: var(--text-muted);
}

.fsm-right {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--color-base-100);
}

.fsm-editor-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 18px;
  border-bottom: 1px solid var(--app-border);
  background: var(--surface-soft);
  flex: none;
}

.fsm-confirm-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 7px;
  border-radius: 8px;
  font-size: 11.5px;
  color: var(--color-error);
  background: color-mix(in srgb, var(--color-error) 10%, var(--color-base-100));
}

.fsm-editor-form {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.fsm-editor-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 15px 18px 18px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.fsm-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.fsm-field-grow {
  flex: 1;
}

.fsm-field label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
}

.fsm-field-meta {
  font-size: 11px;
  font-weight: 400;
  color: var(--text-muted);
}

.fsm-slug-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.fsm-slug-code {
  font-family: Consolas, monospace;
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 6px;
  background: var(--surface-secondary);
  color: var(--text-secondary);
}

.fsm-tags-box {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  min-height: 34px;
  padding: 4px 8px;
  border-radius: 9px;
  border: 1px solid var(--app-border);
  background: var(--color-base-100);
}

.fsm-tags-box:focus-within {
  border-color: var(--color-primary);
}

.fsm-tags-input {
  flex: 1;
  min-width: 110px;
  border: 0;
  background: transparent;
  color: var(--text);
  font-size: 12px;
  outline: none;
}

.fsm-mode-tabs {
  display: inline-flex;
  padding: 2px;
  border-radius: 8px;
  background: var(--surface-secondary);
  border: 1px solid var(--app-border);
  gap: 2px;
}

.fsm-mode-tab {
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-muted);
  font-size: 11px;
  font-weight: 550;
  height: 22px;
  padding: 0 9px;
  cursor: pointer;
}

.fsm-mode-tab.active {
  background: var(--color-base-100);
  color: var(--accent-ink);
  font-weight: 650;
}

.fsm-body-textarea {
  min-height: 200px;
  font-family: inherit;
}

.fsm-md-preview {
  min-height: 200px;
  padding: 10px 12px;
  border-radius: 9px;
  border: 1px solid var(--app-border);
  background: var(--surface-soft);
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--text);
}

.fsm-md-preview ul {
  margin: 4px 0;
  padding-left: 18px;
  list-style: disc;
}

.fsm-md-preview li {
  margin: 3px 0;
}

.fsm-md-preview p {
  margin: 4px 0;
}

.fsm-md-preview code {
  font-family: Consolas, monospace;
  font-size: 11.5px;
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--surface-secondary);
  color: var(--accent-ink);
}

.fsm-editor-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 11px 18px;
  border-top: 1px solid var(--app-border);
  background: var(--surface-soft);
  flex: none;
}

.fsm-discard-overlay {
  position: absolute;
  inset: 0;
  z-index: 10;
  display: grid;
  place-items: center;
  padding: 20px;
  background: color-mix(in srgb, var(--color-base-100) 86%, transparent);
}

.fsm-discard-card {
  width: min(360px, 100%);
  padding: 18px;
  border-radius: 14px;
  border: 1px solid var(--app-border);
  background: var(--overlay-surface);
  box-shadow: var(--overlay-shadow);
}

.fsm-discard-card h4 {
  margin: 0;
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 14px;
  font-weight: 650;
  color: var(--text);
}

.fsm-discard-card h4 > .live-icon {
  width: 16px;
  height: 16px;
  color: var(--color-warning);
}

.fsm-discard-card p {
  margin: 8px 0 0;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--text-secondary);
}

.fsm-discard-actions {
  margin-top: 14px;
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

@media (max-width: 820px) {
  .fsm-body {
    grid-template-columns: 240px minmax(0, 1fr);
  }
}
</style>
