import { ref } from 'vue'
import { defineStore } from 'pinia'
import { api, type JobSummary } from '../api'
import { jobsApi } from '../services/jobs'
import { errorMessage } from '../error-message'

export type SettingsSectionId =
  | 'appearance'
  | 'window'
  | 'jianying'
  | 'storage'
  | 'model-providers'
  | 'model-assignments'
  | 'finecut'
  | 'oss'
  | 'douyin'
  | 'product-platform'
  | 'update'
  | 'about'

export function normalizeSettingsSection(section?: SettingsSectionId | string | null): SettingsSectionId {
  if (!section) return 'appearance'
  if (section === 'update') return 'about'
  return section as SettingsSectionId
}

export type SettingsPlatformId = 'xingdou' | 'daduoduo' | 'xingdongli'
export type SkillsManagerRequest = {
  category?: 'editing' | 'cover' | 'copy'
  skillId?: string
  create?: boolean
  returnToSettings?: boolean
}

export const useSessionStore = defineStore('session', () => {
  const connected = ref(false), busy = ref(false), navigating = ref(false)
  const activeJobs = ref(0), attentionJobs = ref(0), liveClipsActive = ref(0), liveClipsAttention = ref(0)
  const activityRevision = ref(0)
  const recordingTarget = ref<{ id: string; sessionId: string } | null>(null)
  const finecutHandoff = ref<{ assetId?: string; importJobId?: string; productName?: string } | null>(null)
  const settingsTarget = ref<'storage' | 'about' | 'update' | null>(null)
  const settingsModalOpen = ref(false)
  const settingsSection = ref<SettingsSectionId>('appearance')
  const settingsPlatform = ref<SettingsPlatformId | null>(null)
  const skillsManagerOpen = ref(false)
  const skillsManagerRequest = ref<SkillsManagerRequest | null>(null)
  const skillsRevision = ref(0)
  const hasUpdateAvailable = ref(false)
  const error = ref(''), errorRevision = ref(0), message = ref(''), pendingImportId = ref('')
  let connecting: Promise<void> | undefined
  async function connect() {
    if (connected.value) return
    if (!connecting) connecting = api('/auth', 'POST').then(() => { connected.value = true }).finally(() => { connecting = undefined })
    await connecting
  }
  function openSettings(section?: SettingsSectionId, platform?: SettingsPlatformId | null) {
    if (section) settingsSection.value = normalizeSettingsSection(section)
    if (platform !== undefined) settingsPlatform.value = platform
    skillsManagerOpen.value = false
    settingsModalOpen.value = true
  }
  function closeSettings() {
    settingsModalOpen.value = false
  }
  function openSkillsManager(request?: SkillsManagerRequest) {
    skillsManagerRequest.value = {
      ...(request || {}),
      returnToSettings: request?.returnToSettings ?? settingsModalOpen.value,
    }
    skillsManagerOpen.value = true
  }
  function closeSkillsManager() {
    skillsManagerOpen.value = false
  }
  function notifySkillsUpdated() {
    skillsRevision.value++
  }
  function report(cause: unknown) { error.value = errorMessage(cause); errorRevision.value++ }
  async function act(action: () => Promise<unknown>) {
    if (busy.value) return
    busy.value = true; error.value = ''; message.value = ''
    try { await action() } catch (cause) { report(cause) } finally { busy.value = false }
  }
  let summaryRevision = 0
  function applySummary(summary: JobSummary) {
    summaryRevision++
    activityRevision.value++
    activeJobs.value = summary.active
    attentionJobs.value = summary.attention ?? 0
    liveClipsActive.value = summary.live_clips_active ?? 0
    liveClipsAttention.value = summary.live_clips_attention ?? 0
  }
  async function refreshSummary() {
    const current = ++summaryRevision
    const summary = await jobsApi.summary()
    if (current === summaryRevision) applySummary(summary)
  }
  return {
    connected, busy, navigating, activeJobs, attentionJobs, liveClipsActive, liveClipsAttention,
    activityRevision, recordingTarget, finecutHandoff, settingsTarget,
    settingsModalOpen, settingsSection, settingsPlatform, hasUpdateAvailable,
    skillsManagerOpen, skillsManagerRequest, skillsRevision,
    openSettings, closeSettings, openSkillsManager, closeSkillsManager, notifySkillsUpdated,
    error, errorRevision, message, pendingImportId, connect, report, act, refreshSummary, applySummary,
  }
})
