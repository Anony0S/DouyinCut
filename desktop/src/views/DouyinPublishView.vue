<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useSessionStore } from '../stores/session'
import { useWorkspace } from '../workspace'
import { writeClipboard } from '../clipboard'
import LiveIcon from '../components/live/LiveIcon.vue'
import ConfirmPopover from '../components/ConfirmPopover.vue'
import {
  ACCOUNT_COLOR_PALETTE,
  hasNativePublishBridge,
  openDouyinCreatorWindow,
  pickPublishFolder,
  publishApi,
  resetDouyinCreatorProfile,
  type PublishAccount,
  type PublishAccountMatchSource,
  type PublishFolder,
  type PublishMonitorOption,
  type PublishVideo,
} from '../services/publish'

const session = useSessionStore()
const workspace = useWorkspace()
const nativeSupported = hasNativePublishBridge()

const loading = ref(false)
const savingAccount = ref(false)
const savingFolder = ref(false)
const busyVideoKey = ref('')
const openingAccountId = ref('')
const loadError = ref('')

const accounts = ref<PublishAccount[]>([])
const folders = ref<PublishFolder[]>([])
const monitors = ref<PublishMonitorOption[]>([])
const videos = ref<PublishVideo[]>([])
const scannedAt = ref<number | null>(null)

const statusFilter = ref<'pending' | 'published' | 'all'>('pending')
const accountFilter = ref<string>('all')
const folderFilter = ref<string>('all')
const search = ref('')

// Per-video selected account override (file_key -> account_id)
const selectedAccounts = reactive<Record<string, string>>({})

// Account modal state
const accountModalOpen = ref(false)
const editingAccountId = ref<string | null>(null)
const accountForm = reactive<{ name: string; monitor_ids: string[]; color: string }>({
  name: '',
  monitor_ids: [],
  color: ACCOUNT_COLOR_PALETTE[0].value,
})
const accountFormError = ref('')

// Pending account switch confirmation
const pendingAccountSwitch = ref<{
  video: PublishVideo
  fromAccount: PublishAccount
  toAccount: PublishAccount | null
} | null>(null)

// Folder modal state
const folderModalOpen = ref(false)
const editingFolderId = ref<string | null>(null)
const folderForm = reactive<{
  path: string
  name: string
  default_monitor_id: string
  default_account_id: string
}>({
  path: '',
  name: '',
  default_monitor_id: '',
  default_account_id: '',
})
const folderFormError = ref('')

// Cover preview modal state
const previewCover = ref<{ url: string; title: string; path: string | null } | null>(null)

const accountsById = computed(() => new Map(accounts.value.map(item => [item.id, item])))
const missingFolders = computed(() => folders.value.filter(folder => !folder.exists))
const pendingCount = computed(() => videos.value.filter(v => v.status === 'pending').length)
const publishedCount = computed(() => videos.value.filter(v => v.status === 'published').length)

const filteredVideos = computed(() => {
  const q = search.value.trim().toLowerCase()
  return videos.value.filter(video => {
    if (statusFilter.value !== 'all' && video.status !== statusFilter.value) return false
    if (folderFilter.value !== 'all' && video.folder_id !== folderFilter.value) return false
    const effectiveAccount = selectedAccountFor(video)
    if (accountFilter.value === 'unmatched') {
      if (effectiveAccount) return false
    } else if (accountFilter.value !== 'all') {
      if (effectiveAccount !== accountFilter.value && video.published_account_id !== accountFilter.value) {
        return false
      }
    }
    if (!q) return true
    const haystack = [
      video.product_name || '',
      video.product_cart?.product_id || '',
      video.filename,
      video.relative_path,
      video.monitor_name || '',
      video.folder_name,
      video.draft_name || '',
      video.matched_account_name || '',
      video.published_account_name || '',
    ].join(' ').toLowerCase()
    return haystack.includes(q)
  })
})

function syncSelectedAccounts(items: PublishVideo[]) {
  const validAccountIds = new Set(accounts.value.map(item => item.id))
  for (const video of items) {
    const current = selectedAccounts[video.file_key]
    if (current && validAccountIds.has(current)) continue
    if (video.matched_account_id && validAccountIds.has(video.matched_account_id)) {
      selectedAccounts[video.file_key] = video.matched_account_id
    } else if (video.published_account_id && validAccountIds.has(video.published_account_id)) {
      selectedAccounts[video.file_key] = video.published_account_id
    } else if (accounts.value.length === 1) {
      selectedAccounts[video.file_key] = accounts.value[0].id
    } else {
      selectedAccounts[video.file_key] = ''
    }
  }
}

function selectedAccountFor(video: PublishVideo): string {
  const value = selectedAccounts[video.file_key]
  if (value && accountsById.value.has(value)) return value
  if (video.matched_account_id && accountsById.value.has(video.matched_account_id)) return video.matched_account_id
  return ''
}

function selectedAccountObject(video: PublishVideo): PublishAccount | null {
  const id = selectedAccountFor(video)
  return id ? (accountsById.value.get(id) ?? null) : null
}

function accountColorStyle(color: string | null | undefined): Record<string, string> {
  return color ? { '--account-color': color } : {}
}

function nextUnusedColor(): string {
  const counts = new Map<string, number>(ACCOUNT_COLOR_PALETTE.map(item => [item.value, 0]))
  for (const account of accounts.value) {
    const key = account.color?.toLowerCase()
    if (key && counts.has(key)) counts.set(key, (counts.get(key) ?? 0) + 1)
  }
  let best: string = ACCOUNT_COLOR_PALETTE[0].value
  let minCount = Number.POSITIVE_INFINITY
  for (const item of ACCOUNT_COLOR_PALETTE) {
    const count = counts.get(item.value) ?? 0
    if (count < minCount) {
      minCount = count
      best = item.value
    }
  }
  return best
}

function onVideoAccountChange(video: PublishVideo, event: Event) {
  const select = event.target as HTMLSelectElement
  const nextId = select.value
  const currentId = selectedAccountFor(video)
  if (nextId === currentId) return
  if (!currentId) {
    selectedAccounts[video.file_key] = nextId
    return
  }
  // Keep the select on the previous account until the user confirms the switch.
  select.value = currentId
  const fromAccount = accountsById.value.get(currentId)
  if (!fromAccount) {
    selectedAccounts[video.file_key] = nextId
    return
  }
  pendingAccountSwitch.value = {
    video,
    fromAccount,
    toAccount: nextId ? (accountsById.value.get(nextId) ?? null) : null,
  }
}

function confirmAccountSwitch() {
  const pending = pendingAccountSwitch.value
  if (!pending) return
  selectedAccounts[pending.video.file_key] = pending.toAccount?.id ?? ''
  pendingAccountSwitch.value = null
}

function cancelAccountSwitch() {
  pendingAccountSwitch.value = null
}

function statusConfirmTitle(video: PublishVideo): string {
  return video.status === 'published' ? '确认恢复为待发布？' : '确认标记为已发布？'
}

function statusConfirmMessage(video: PublishVideo): string {
  const label = video.product_name || video.filename
  if (video.status === 'published') {
    return `将取消「${label}」的已发布状态，并重新放回待发布列表。`
  }
  const account = selectedAccountObject(video)
  return account
    ? `将把「${label}」标记为已发布（发布抖音号：${account.name}）。`
    : `将把「${label}」标记为已发布（当前未选择具体抖音号）。`
}

function matchSourceLabel(source: PublishAccountMatchSource): string {
  if (source === 'monitor') return '按来源主播匹配'
  if (source === 'folder_monitor') return '按目录主播匹配'
  if (source === 'folder') return '按目录默认匹配'
  return '未自动匹配'
}

function formatDuration(us: number): string {
  const totalSeconds = Math.max(0, Math.round(us / 1_000_000))
  const minutes = Math.floor(totalSeconds / 60)
  const seconds = totalSeconds % 60
  return minutes > 0 ? `${minutes}分${String(seconds).padStart(2, '0')}秒` : `${seconds}秒`
}

function formatSize(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`
}

function formatTime(epochSeconds: number | null): string {
  if (!epochSeconds) return ''
  const date = new Date(epochSeconds * 1000)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

async function loadOverview(silent = false) {
  loading.value = true
  loadError.value = ''
  try {
    const data = await publishApi.overview()
    accounts.value = data.accounts
    folders.value = data.folders
    monitors.value = data.monitors
    videos.value = data.videos
    scannedAt.value = data.scanned_at
    syncSelectedAccounts(data.videos)
    if (!silent) {
      session.message = `扫描完成，共发现 ${data.videos.length} 个视频`
    }
  } catch (cause) {
    loadError.value = cause instanceof Error ? cause.message : '加载抖音发布数据失败'
    session.report(cause)
  } finally {
    loading.value = false
  }
}

async function openCreatorForAccount(account: PublishAccount, videoKey?: string) {
  if (openingAccountId.value) return
  openingAccountId.value = account.id
  try {
    await openDouyinCreatorWindow(account.id, account.name, videoKey)
  } catch (cause) {
    session.report(cause)
  } finally {
    openingAccountId.value = ''
  }
}

async function publishVideoWithSelectedAccount(video: PublishVideo) {
  const accountId = selectedAccountFor(video)
  const account = accountId ? accountsById.value.get(accountId) : undefined
  if (!account) {
    session.report(new Error(accounts.value.length ? '请先为该视频选择要发布的抖音账号' : '请先在「管理账号」中添加抖音账号'))
    return
  }
  await openCreatorForAccount(account, video.file_key)
}

async function toggleVideoStatus(video: PublishVideo) {
  if (busyVideoKey.value) return
  busyVideoKey.value = video.file_key
  const nextStatus = video.status === 'published' ? 'pending' : 'published'
  const accountId = nextStatus === 'published' ? (selectedAccountFor(video) || null) : null
  try {
    await publishApi.setVideoStatus(video.path, nextStatus, accountId)
    await loadOverview(true)
    session.message = nextStatus === 'published' ? '已标记为已发布' : '已恢复为待发布'
  } catch (cause) {
    session.report(cause)
  } finally {
    busyVideoKey.value = ''
  }
}

async function revealVideo(video: PublishVideo) {
  try {
    await publishApi.openVideo(video.path, true)
  } catch (cause) {
    session.report(cause)
  }
}

async function copyText(value: string, label: string) {
  try {
    await writeClipboard(value)
    session.message = `已复制${label}`
  } catch (cause) {
    session.report(cause)
  }
}

function openCoverPreview(video: PublishVideo) {
  if (!video.cover_url) return
  previewCover.value = {
    url: video.cover_url,
    title: video.product_name || video.filename,
    path: video.cover_path,
  }
}

function closeCoverPreview() {
  previewCover.value = null
}

// Account management modal
function resetAccountForm() {
  editingAccountId.value = null
  accountForm.name = ''
  accountForm.monitor_ids = []
  accountForm.color = nextUnusedColor()
  accountFormError.value = ''
}

function openAccountManager() {
  resetAccountForm()
  accountModalOpen.value = true
}

function closeAccountManager() {
  accountModalOpen.value = false
  resetAccountForm()
}

function startEditAccount(account: PublishAccount) {
  editingAccountId.value = account.id
  accountForm.name = account.name
  accountForm.monitor_ids = [...account.monitor_ids]
  accountForm.color = account.color || ACCOUNT_COLOR_PALETTE[0].value
  accountFormError.value = ''
}

function toggleAccountMonitor(monitorId: string) {
  if (accountForm.monitor_ids.includes(monitorId)) {
    accountForm.monitor_ids = accountForm.monitor_ids.filter(id => id !== monitorId)
  } else {
    accountForm.monitor_ids = [...accountForm.monitor_ids, monitorId]
  }
}

async function saveAccount() {
  const name = accountForm.name.trim()
  if (!name) {
    accountFormError.value = '请输入抖音账号备注名称'
    return
  }
  savingAccount.value = true
  accountFormError.value = ''
  try {
    const payload = { name, monitor_ids: [...accountForm.monitor_ids], color: accountForm.color }
    if (editingAccountId.value) {
      await publishApi.updateAccount(editingAccountId.value, payload)
      session.message = `已更新抖音账号「${name}」`
    } else {
      await publishApi.createAccount(payload)
      session.message = `已添加抖音账号「${name}」`
    }
    resetAccountForm()
    await loadOverview(true)
  } catch (cause) {
    accountFormError.value = cause instanceof Error ? cause.message : '保存账号失败'
  } finally {
    savingAccount.value = false
  }
}

async function clearAccountLogin(account: PublishAccount) {
  try {
    await resetDouyinCreatorProfile(account.id)
    session.message = `已清空「${account.name}」的登录态，下次打开需重新扫码`
  } catch (cause) {
    session.report(cause)
  }
}

async function removeAccount(account: PublishAccount) {
  try {
    await resetDouyinCreatorProfile(account.id)
    await publishApi.deleteAccount(account.id)
    if (editingAccountId.value === account.id) resetAccountForm()
    await loadOverview(true)
    session.message = `已删除抖音账号「${account.name}」`
  } catch (cause) {
    session.report(cause)
  }
}

// Folder management modal
function resetFolderForm() {
  editingFolderId.value = null
  folderForm.path = ''
  folderForm.name = ''
  folderForm.default_monitor_id = ''
  folderForm.default_account_id = ''
  folderFormError.value = ''
}

function openFolderManager() {
  resetFolderForm()
  folderModalOpen.value = true
}

function closeFolderManager() {
  folderModalOpen.value = false
  resetFolderForm()
}

function startEditFolder(folder: PublishFolder) {
  editingFolderId.value = folder.id
  folderForm.path = folder.path
  folderForm.name = folder.name
  folderForm.default_monitor_id = folder.default_monitor_id || ''
  folderForm.default_account_id = folder.default_account_id || ''
  folderFormError.value = ''
}

async function browseFolder() {
  folderFormError.value = ''
  try {
    const selected = await pickPublishFolder()
    if (selected) {
      folderForm.path = selected
      if (!folderForm.name.trim()) {
        const parts = selected.replace(/[\\/]+$/, '').split(/[\\/]/)
        folderForm.name = parts[parts.length - 1] || ''
      }
    }
  } catch (cause) {
    folderFormError.value = cause instanceof Error ? cause.message : '打开目录选择器失败'
  }
}

async function saveFolder() {
  const path = folderForm.path.trim()
  if (!path) {
    folderFormError.value = '请选择或填写导出文件夹路径'
    return
  }
  savingFolder.value = true
  folderFormError.value = ''
  try {
    const payload = {
      path,
      name: folderForm.name.trim(),
      default_monitor_id: folderForm.default_monitor_id || null,
      default_account_id: folderForm.default_account_id || null,
    }
    if (editingFolderId.value) {
      await publishApi.updateFolder(editingFolderId.value, payload)
      session.message = '已更新导出目录配置'
    } else {
      await publishApi.createFolder(payload)
      session.message = '已添加导出目录并完成扫描'
    }
    resetFolderForm()
    await loadOverview(true)
  } catch (cause) {
    folderFormError.value = cause instanceof Error ? cause.message : '保存导出目录失败'
  } finally {
    savingFolder.value = false
  }
}

async function removeFolder(folder: PublishFolder) {
  try {
    await publishApi.deleteFolder(folder.id)
    if (editingFolderId.value === folder.id) resetFolderForm()
    await loadOverview(true)
    session.message = `已移除导出目录「${folder.name}」（磁盘文件已保留）`
  } catch (cause) {
    session.report(cause)
  }
}

function onAssistantUpdated() {
  void loadOverview(true)
}

watch(accounts, () => syncSelectedAccounts(videos.value))
onMounted(() => {
  window.addEventListener('douyincut-publish-updated', onAssistantUpdated)
  void loadOverview(true)
})
onUnmounted(() => {
  window.removeEventListener('douyincut-publish-updated', onAssistantUpdated)
})
</script>

<template>
  <div class="publish-page">
    <header class="publish-header">
      <div class="publish-header-copy">
        <h1 class="page-title"><LiveIcon name="upload" />抖音发布</h1>
        <p>管理多抖音创作者账号与剪映成片导出目录，按默认草稿名自动识别商品和来源主播并独立打开发布页。</p>
      </div>
      <div class="publish-header-actions">
        <button type="button" class="btn btn-sm btn-outline border-[var(--app-border)]" @click="openAccountManager">
          管理账号（{{ accounts.length }}）
        </button>
        <button type="button" class="btn btn-sm btn-outline border-[var(--app-border)]" @click="openFolderManager">
          导出目录（{{ folders.length }}）
        </button>
        <button type="button" class="btn btn-sm btn-primary" :disabled="loading" @click="loadOverview(false)">
          <LiveIcon name="refresh" class="size-4" :class="{ 'animate-spin': loading }" />
          {{ loading ? '扫描中…' : '刷新扫描' }}
        </button>
      </div>
    </header>

    <section v-if="accounts.length" class="publish-accounts-bar" aria-label="抖音账号快捷入口">
      <div
        v-for="account in accounts"
        :key="account.id"
        class="publish-account-pill"
        :style="accountColorStyle(account.color)">
        <span class="publish-account-dot" aria-hidden="true"></span>
        <div class="publish-account-pill-info">
          <strong>{{ account.name }}</strong>
          <span v-if="account.monitor_names.length" class="publish-account-pill-monitors" :title="account.monitor_names.join('、')">
            {{ account.monitor_names.join('、') }}
          </span>
          <span v-else class="publish-account-pill-monitors">未绑定主播</span>
        </div>
        <button
          type="button"
          class="btn btn-xs btn-soft btn-primary"
          :disabled="!nativeSupported || openingAccountId === account.id"
          :title="nativeSupported ? `使用「${account.name}」打开抖音创作者上传页` : '请在 Windows 桌面应用中使用'"
          @click="openCreatorForAccount(account)">
          <LiveIcon name="external" class="size-3.5" />
          打开发布页
        </button>
      </div>
    </section>

    <div v-if="missingFolders.length" class="alert alert-warning alert-soft text-sm mb-3 py-2.5" role="alert">
      <LiveIcon name="alert" class="size-4 shrink-0" />
      <span>
        以下导出目录当前无法访问：{{ missingFolders.map(f => `${f.name}（${f.path}）`).join('；') }}
      </span>
      <button type="button" class="btn btn-xs" @click="openFolderManager">检查目录</button>
    </div>

    <section class="card card-border bg-base-100 publish-panel">
      <div class="card-body p-0 gap-0 min-h-0 flex-1">
        <div class="publish-toolbar">
          <div class="join" role="group" aria-label="发布状态筛选">
            <button
              type="button"
              class="btn btn-sm join-item"
              :class="statusFilter === 'pending' ? 'btn-primary' : 'btn-outline border-[var(--app-border)]'"
              @click="statusFilter = 'pending'">
              待发布（{{ pendingCount }}）
            </button>
            <button
              type="button"
              class="btn btn-sm join-item"
              :class="statusFilter === 'published' ? 'btn-primary' : 'btn-outline border-[var(--app-border)]'"
              @click="statusFilter = 'published'">
              已发布（{{ publishedCount }}）
            </button>
            <button
              type="button"
              class="btn btn-sm join-item"
              :class="statusFilter === 'all' ? 'btn-primary' : 'btn-outline border-[var(--app-border)]'"
              @click="statusFilter = 'all'">
              全部（{{ videos.length }}）
            </button>
          </div>

          <div class="publish-toolbar-filters">
            <select v-model="accountFilter" class="select select-sm publish-filter-select" aria-label="按抖音账号筛选">
              <option value="all">全部账号</option>
              <option v-for="account in accounts" :key="account.id" :value="account.id">{{ account.name }}</option>
              <option value="unmatched">未匹配账号</option>
            </select>
            <select v-model="folderFilter" class="select select-sm publish-filter-select" aria-label="按导出目录筛选">
              <option value="all">全部目录</option>
              <option v-for="folder in folders" :key="folder.id" :value="folder.id">{{ folder.name }}</option>
            </select>
            <label class="input input-sm publish-search-input">
              <LiveIcon name="search" class="size-4 opacity-50 shrink-0" />
              <input v-model="search" type="search" placeholder="搜索商品名、主播或文件名…" />
            </label>
          </div>
        </div>

        <div class="publish-list-scroll">
          <div v-if="loadError" class="publish-empty">
            <p class="text-error">{{ loadError }}</p>
            <button type="button" class="btn btn-sm btn-primary" @click="loadOverview(false)">重试扫描</button>
          </div>

          <div v-else-if="!folders.length" class="publish-empty">
            <span class="workspace-empty-icon"><LiveIcon name="folder" /></span>
            <strong>还没有配置剪映成片导出文件夹</strong>
            <p class="text-xs opacity-70">可添加一个统一导出目录，或按主播分别添加导出目录并绑定抖音账号。</p>
            <div class="flex flex-wrap justify-center gap-2 mt-2">
              <button type="button" class="btn btn-sm btn-primary" @click="openFolderManager">添加导出目录</button>
              <button v-if="!accounts.length" type="button" class="btn btn-sm btn-outline border-[var(--app-border)]" @click="openAccountManager">
                添加抖音账号
              </button>
            </div>
          </div>

          <div v-else-if="!filteredVideos.length" class="publish-empty">
            <span class="workspace-empty-icon"><LiveIcon :name="videos.length ? 'search' : 'video'" /></span>
            <p v-if="!videos.length">当前配置的目录中暂未扫描到视频文件（支持 MP4 / MOV / MKV / M4V）。</p>
            <p v-else>当前筛选条件下没有匹配的视频。</p>
            <div class="flex flex-wrap justify-center gap-2 mt-2">
              <button v-if="statusFilter !== 'all' || accountFilter !== 'all' || folderFilter !== 'all' || search"
                type="button" class="btn btn-sm btn-outline border-[var(--app-border)]"
                @click="statusFilter = 'all'; accountFilter = 'all'; folderFilter = 'all'; search = ''">
                查看全部视频
              </button>
              <button type="button" class="btn btn-sm btn-primary" :disabled="loading" @click="loadOverview(false)">
                刷新扫描
              </button>
            </div>
          </div>

          <ul v-else class="publish-video-list">
            <li v-for="video in filteredVideos" :key="video.file_key" class="publish-video-row">
              <button
                type="button"
                class="publish-cover-thumb"
                :class="{ 'is-clickable': Boolean(video.cover_url) }"
                :disabled="!video.cover_url"
                :title="video.cover_url ? '点击预览 3:4 封面' : '该项目暂无生成封面'"
                @click="openCoverPreview(video)">
                <img v-if="video.cover_url" :src="video.cover_url" :alt="video.product_name || video.filename" loading="lazy" />
                <LiveIcon v-else name="video" class="size-5 opacity-45" />
              </button>

              <div class="publish-video-info">
                <div class="publish-video-title-row">
                  <strong class="publish-video-title" :title="video.product_name || video.filename">
                    {{ video.product_name || video.filename }}
                  </strong>
                  <span
                    v-if="selectedAccountObject(video)"
                    class="publish-account-badge"
                    :style="accountColorStyle(selectedAccountObject(video)?.color)">
                    <i aria-hidden="true"></i>{{ selectedAccountObject(video)?.name }}
                  </span>
                  <span class="badge badge-sm badge-soft" :class="video.status === 'published' ? 'badge-success' : 'badge-info'">
                    {{ video.status === 'published' ? '已发布' : '待发布' }}
                  </span>
                  <span v-if="video.reexported_after_publish" class="badge badge-sm badge-soft badge-warning" title="文件大小或修改时间晚于上次标记已发布">
                    已重新导出
                  </span>
                  <span v-if="!video.matched_draft" class="badge badge-sm badge-ghost">
                    未匹配草稿
                  </span>
                </div>

                <div class="publish-video-meta">
                  <span v-if="video.monitor_name">主播：{{ video.monitor_name }}</span>
                  <span
                    v-if="video.product_cart?.promotion_url"
                    class="publish-cart-id-chip"
                    :title="`${video.product_cart.platform_label || '挂车'}商品链接：${video.product_cart.promotion_url}`">
                    <span>商品链接：</span>
                    <code class="font-mono publish-cart-id-code">{{ video.product_cart.promotion_url }}</code>
                    <button
                      type="button"
                      class="btn btn-ghost btn-xs btn-square h-5 w-5 min-h-0 shrink-0"
                      title="复制商品链接"
                      aria-label="复制商品链接"
                      @click="copyText(video.product_cart.promotion_url, '商品链接')">
                      <LiveIcon name="copy" class="size-3" />
                    </button>
                  </span>
                  <span
                    v-else-if="video.product_cart?.product_id"
                    class="publish-cart-id-chip"
                    :title="`${video.product_cart.platform_label || '挂车'}商品 ID：${video.product_cart.product_id}`">
                    <span>商品 ID：</span>
                    <code class="font-mono publish-cart-id-code">{{ video.product_cart.product_id }}</code>
                    <button
                      type="button"
                      class="btn btn-ghost btn-xs btn-square h-5 w-5 min-h-0 shrink-0"
                      title="复制商品 ID"
                      aria-label="复制商品 ID"
                      @click="copyText(video.product_cart.product_id, '商品 ID')">
                      <LiveIcon name="copy" class="size-3" />
                    </button>
                  </span>
                  <span>目录：{{ video.folder_name }}</span>
                  <span class="font-mono" :title="video.path">{{ video.relative_path }}</span>
                  <span>{{ formatSize(video.size_bytes) }}</span>
                  <span v-if="video.draft_duration_us">约 {{ formatDuration(video.draft_duration_us) }}</span>
                  <span>导出：{{ formatTime(video.modified_at) }}</span>
                  <span v-if="video.status === 'published' && video.published_at" class="inline-flex items-center gap-1">
                    已发于 {{ formatTime(video.published_at) }}
                    <span
                      v-if="video.published_account_name"
                      class="publish-account-badge publish-account-badge-xs"
                      :style="accountColorStyle(video.published_account_color)">
                      <i aria-hidden="true"></i>{{ video.published_account_name }}
                    </span>
                  </span>
                </div>

                <div class="publish-video-links">
                  <button v-if="video.product_name" type="button" class="btn btn-xs btn-ghost" @click="copyText(video.product_name, '商品名称')">
                    <LiveIcon name="copy" class="size-3.5" />复制商品名
                  </button>
                  <button v-if="video.product_cart?.promotion_url" type="button" class="btn btn-xs btn-ghost" @click="copyText(video.product_cart.promotion_url, '商品链接')">
                    <LiveIcon name="copy" class="size-3.5" />复制商品链接
                  </button>
                  <button type="button" class="btn btn-xs btn-ghost" @click="copyText(video.path, '视频路径')">
                    <LiveIcon name="copy" class="size-3.5" />复制视频路径
                  </button>
                  <button type="button" class="btn btn-xs btn-ghost" @click="revealVideo(video)">
                    <LiveIcon name="folder" class="size-3.5" />定位文件
                  </button>
                  <button v-if="video.cover_path" type="button" class="btn btn-xs btn-ghost" @click="copyText(video.cover_path, '3:4 封面路径')">
                    <LiveIcon name="copy" class="size-3.5" />复制封面路径
                  </button>
                  <button v-if="video.asset_id" type="button" class="btn btn-xs btn-ghost" @click="workspace.openProject(video.asset_id)">
                    <LiveIcon name="external" class="size-3.5" />查看项目
                  </button>
                </div>
              </div>

              <div class="publish-video-actions">
                <div class="publish-account-picker">
                  <div
                    class="publish-account-select-wrap"
                    :class="{ 'has-color': Boolean(selectedAccountObject(video)?.color) }"
                    :style="accountColorStyle(selectedAccountObject(video)?.color)">
                    <span v-if="selectedAccountObject(video)" class="publish-account-dot" aria-hidden="true"></span>
                    <select
                      :value="selectedAccountFor(video)"
                      class="select select-sm w-full publish-account-select"
                      :disabled="!accounts.length"
                      aria-label="选择发布抖音账号"
                      @change="onVideoAccountChange(video, $event)">
                      <option value="">{{ accounts.length ? '选择抖音账号…' : '请先添加抖音账号' }}</option>
                      <option v-for="account in accounts" :key="account.id" :value="account.id">
                        {{ account.name }}
                      </option>
                    </select>
                  </div>
                  <span class="publish-match-hint">{{ matchSourceLabel(video.account_match_source) }}</span>
                </div>
                <div class="publish-video-buttons">
                  <button
                    type="button"
                    class="btn btn-sm btn-primary"
                    :disabled="!nativeSupported || !selectedAccountFor(video) || Boolean(openingAccountId)"
                    :title="nativeSupported ? '打开所选抖音账号的创作者上传页' : '多账号创作者窗口仅在 Windows 桌面端可用'"
                    @click="publishVideoWithSelectedAccount(video)">
                    <LiveIcon name="upload" class="size-4" />
                    打开发布页
                  </button>
                  <span class="publish-status-confirm">
                    <ConfirmPopover
                      v-slot="{ open }"
                      :title="statusConfirmTitle(video)"
                      :message="statusConfirmMessage(video)"
                      :confirm-label="video.status === 'published' ? '确认恢复' : '确认已发布'"
                      confirm-color="neutral"
                      :disabled="busyVideoKey === video.file_key"
                      :confirm-action="() => toggleVideoStatus(video)">
                      <button
                        type="button"
                        class="btn btn-sm btn-outline border-[var(--app-border)] w-full"
                        :disabled="busyVideoKey === video.file_key"
                        @click="open">
                        {{ video.status === 'published' ? '标为待发布' : '标记已发布' }}
                      </button>
                    </ConfirmPopover>
                  </span>
                </div>
              </div>
            </li>
          </ul>
        </div>

        <footer class="publish-footer">
          <span>
            显示 {{ filteredVideos.length }} / {{ videos.length }} 个视频
            <template v-if="scannedAt"> · 上次扫描 {{ formatTime(scannedAt) }}</template>
          </span>
          <span v-if="!nativeSupported" class="publish-browser-note">当前在浏览器模式运行，打开多账号抖音创作者窗口请在 Windows 桌面端使用。</span>
          <span v-else>每个账号使用独立浏览器登录态，互不串号；支持同时打开多个账号窗口。</span>
        </footer>
      </div>
    </section>

    <!-- 账号管理弹窗 -->
    <div v-if="accountModalOpen" class="modal modal-open" role="presentation" @keydown.esc="closeAccountManager">
      <section class="modal-box max-w-2xl" role="dialog" aria-modal="true" aria-labelledby="publish-accounts-title">
        <h2 id="publish-accounts-title" class="text-base font-semibold">抖音发布账号管理</h2>
        <p class="mt-1 text-xs opacity-70">每个账号拥有独立浏览器数据目录，扫码一次即可保留登录态；可绑定一个或多个直播间（主播）用于自动匹配视频归属。</p>

        <form class="mt-4 rounded-box border border-base-300 bg-base-200/60 p-4 space-y-3" @submit.prevent="saveAccount">
          <div class="flex items-center justify-between gap-2">
            <strong class="text-sm">{{ editingAccountId ? '编辑抖音账号' : '添加抖音账号' }}</strong>
            <button v-if="editingAccountId" type="button" class="btn btn-xs btn-ghost" @click="resetAccountForm">取消编辑</button>
          </div>
          <div>
            <label for="publish-account-name" class="mt-0! mb-1.5">账号备注名</label>
            <input
              id="publish-account-name"
              v-model="accountForm.name"
              type="text"
              class="input input-sm w-full"
              maxlength="60"
              placeholder="例如：女装主号、特卖小号" />
          </div>
          <div>
            <span class="block text-xs opacity-75 mb-1.5">账号标识颜色</span>
            <div class="publish-color-swatches" role="radiogroup" aria-label="选择账号颜色">
              <button
                v-for="swatch in ACCOUNT_COLOR_PALETTE"
                :key="swatch.value"
                type="button"
                class="publish-color-swatch"
                :class="{ 'is-selected': accountForm.color === swatch.value }"
                :style="{ '--swatch-color': swatch.value }"
                :title="swatch.label"
                :aria-label="swatch.label"
                :aria-checked="accountForm.color === swatch.value"
                role="radio"
                @click="accountForm.color = swatch.value">
              </button>
            </div>
          </div>
          <div>
            <span class="block text-xs opacity-75 mb-1.5">关联主播 / 直播间（可选，扫描到对应主播草稿时自动匹配此账号）</span>
            <div v-if="monitors.length" class="flex flex-wrap gap-2">
              <label
                v-for="monitor in monitors"
                :key="monitor.id"
                class="m-0! inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-base-300 bg-base-100 px-2.5 py-1.5 text-xs">
                <input
                  type="checkbox"
                  class="checkbox checkbox-xs checkbox-primary"
                  :checked="accountForm.monitor_ids.includes(monitor.id)"
                  @change="toggleAccountMonitor(monitor.id)" />
                <span>{{ monitor.name }}</span>
              </label>
            </div>
            <p v-else class="text-xs opacity-60 m-0">暂无直播间，可先在「直播监控」添加直播间，或直接按导出文件夹绑定账号。</p>
          </div>
          <p v-if="accountFormError" class="text-xs text-error m-0" role="alert">{{ accountFormError }}</p>
          <div class="flex justify-end">
            <button type="submit" class="btn btn-sm btn-primary" :disabled="savingAccount">
              {{ savingAccount ? '保存中…' : editingAccountId ? '保存修改' : '添加账号' }}
            </button>
          </div>
        </form>

        <div class="mt-4 max-h-72 overflow-y-auto space-y-2">
          <p v-if="!accounts.length" class="py-6 text-center text-sm opacity-60">暂无抖音账号</p>
          <div v-for="account in accounts" :key="account.id" class="flex flex-wrap items-center justify-between gap-2 rounded-box border border-base-300 bg-base-100 p-3">
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-2 font-medium text-sm">
                <span class="publish-account-dot" :style="accountColorStyle(account.color)" aria-hidden="true"></span>
                <span class="truncate">{{ account.name }}</span>
              </div>
              <div class="text-xs opacity-65 mt-0.5 truncate">
                {{ account.monitor_names.length ? `关联主播：${account.monitor_names.join('、')}` : '未关联主播（可手动选择或绑定目录）' }}
              </div>
            </div>
            <div class="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                class="btn btn-xs btn-soft btn-primary"
                :disabled="!nativeSupported"
                @click="openCreatorForAccount(account)">
                打开发布页
              </button>
              <button type="button" class="btn btn-xs btn-ghost" @click="startEditAccount(account)">编辑</button>
              <ConfirmPopover
                v-if="nativeSupported"
                v-slot="{ open }"
                title="清空该账号登录态？"
                :message="`将关闭「${account.name}」的创作者窗口并清理本地浏览器缓存，下次打开需重新扫码登录。`"
                confirm-label="确认清空"
                confirm-color="neutral"
                :confirm-action="() => clearAccountLogin(account)">
                <button type="button" class="btn btn-xs btn-ghost" @click="open">清空登录</button>
              </ConfirmPopover>
              <ConfirmPopover
                v-slot="{ open }"
                title="删除该抖音账号？"
                :message="`将移除「${account.name}」并清理其独立浏览器登录态；不会删除已导出的视频文件。`"
                confirm-label="确认删除"
                :confirm-action="() => removeAccount(account)">
                <button type="button" class="btn btn-xs btn-ghost text-error" @click="open">删除</button>
              </ConfirmPopover>
            </div>
          </div>
        </div>

        <div class="modal-action">
          <button type="button" class="btn btn-sm" @click="closeAccountManager">关闭</button>
        </div>
      </section>
      <button type="button" class="modal-backdrop" aria-label="关闭账号管理" @click="closeAccountManager"></button>
    </div>

    <!-- 导出目录管理弹窗 -->
    <div v-if="folderModalOpen" class="modal modal-open" role="presentation" @keydown.esc="closeFolderManager">
      <section class="modal-box max-w-2xl" role="dialog" aria-modal="true" aria-labelledby="publish-folders-title">
        <h2 id="publish-folders-title" class="text-base font-semibold">剪映导出目录管理</h2>
        <p class="mt-1 text-xs opacity-70">可添加一个总目录，也可按主播分别添加导出文件夹。扫描时优先按草稿名反查来源主播并匹配抖音号，未匹配时回退到目录默认绑定。</p>

        <form class="mt-4 rounded-box border border-base-300 bg-base-200/60 p-4 space-y-3" @submit.prevent="saveFolder">
          <div class="flex items-center justify-between gap-2">
            <strong class="text-sm">{{ editingFolderId ? '编辑导出目录' : '添加导出目录' }}</strong>
            <button v-if="editingFolderId" type="button" class="btn btn-xs btn-ghost" @click="resetFolderForm">取消编辑</button>
          </div>
          <div>
            <label for="publish-folder-path" class="mt-0! mb-1.5">文件夹路径</label>
            <div class="flex gap-2">
              <input
                id="publish-folder-path"
                v-model="folderForm.path"
                type="text"
                class="input input-sm flex-1 font-mono"
                placeholder="例如：D:\剪映导出\女装主号" />
              <button type="button" class="btn btn-sm btn-outline border-[var(--app-border)] shrink-0" :disabled="!nativeSupported" @click="browseFolder">
                选择目录
              </button>
            </div>
          </div>
          <div class="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div>
              <label for="publish-folder-name" class="mt-0! mb-1.5">显示名称（可选）</label>
              <input
                id="publish-folder-name"
                v-model="folderForm.name"
                type="text"
                class="input input-sm w-full"
                maxlength="80"
                placeholder="默认取文件夹名" />
            </div>
            <div>
              <label for="publish-folder-monitor" class="mt-0! mb-1.5">默认主播 / 直播间（可选）</label>
              <select id="publish-folder-monitor" v-model="folderForm.default_monitor_id" class="select select-sm w-full">
                <option value="">不指定</option>
                <option v-for="monitor in monitors" :key="monitor.id" :value="monitor.id">{{ monitor.name }}</option>
              </select>
            </div>
            <div>
              <label for="publish-folder-account" class="mt-0! mb-1.5">默认抖音号（可选）</label>
              <select id="publish-folder-account" v-model="folderForm.default_account_id" class="select select-sm w-full">
                <option value="">不指定</option>
                <option v-for="account in accounts" :key="account.id" :value="account.id">{{ account.name }}</option>
              </select>
            </div>
          </div>
          <p v-if="folderFormError" class="text-xs text-error m-0" role="alert">{{ folderFormError }}</p>
          <div class="flex justify-end">
            <button type="submit" class="btn btn-sm btn-primary" :disabled="savingFolder">
              {{ savingFolder ? '保存中…' : editingFolderId ? '保存修改' : '添加目录' }}
            </button>
          </div>
        </form>

        <div class="mt-4 max-h-72 overflow-y-auto space-y-2">
          <p v-if="!folders.length" class="py-6 text-center text-sm opacity-60">暂无导出目录</p>
          <div v-for="folder in folders" :key="folder.id" class="flex flex-wrap items-center justify-between gap-2 rounded-box border border-base-300 bg-base-100 p-3">
            <div class="min-w-0 flex-1">
              <div class="flex flex-wrap items-center gap-2">
                <strong class="text-sm">{{ folder.name }}</strong>
                <span v-if="!folder.exists" class="badge badge-xs badge-warning badge-soft">目录不可访问</span>
                <span v-else class="badge badge-xs badge-ghost">{{ folder.video_count }} 个视频</span>
                <span v-if="folder.default_monitor_name" class="badge badge-xs badge-soft">主播：{{ folder.default_monitor_name }}</span>
                <span v-if="folder.default_account_name" class="badge badge-xs badge-soft badge-primary">默认号：{{ folder.default_account_name }}</span>
              </div>
              <div class="text-xs font-mono opacity-65 mt-1 truncate" :title="folder.path">{{ folder.path }}</div>
            </div>
            <div class="flex items-center gap-1.5">
              <button type="button" class="btn btn-xs btn-ghost" @click="startEditFolder(folder)">编辑</button>
              <ConfirmPopover
                v-slot="{ open }"
                title="移除该导出目录？"
                :message="`仅从扫描列表中移除「${folder.name}」，不会删除磁盘上的任何视频文件。`"
                confirm-label="确认移除"
                :confirm-action="() => removeFolder(folder)">
                <button type="button" class="btn btn-xs btn-ghost text-error" @click="open">移除</button>
              </ConfirmPopover>
            </div>
          </div>
        </div>

        <div class="modal-action">
          <button type="button" class="btn btn-sm" @click="closeFolderManager">关闭</button>
        </div>
      </section>
      <button type="button" class="modal-backdrop" aria-label="关闭目录管理" @click="closeFolderManager"></button>
    </div>

    <!-- 切换抖音号二次确认弹窗 -->
    <div v-if="pendingAccountSwitch" class="modal modal-open" role="presentation" @keydown.esc="cancelAccountSwitch">
      <section class="modal-box max-w-md" role="dialog" aria-modal="true" aria-labelledby="publish-switch-account-title">
        <h2 id="publish-switch-account-title" class="text-base font-semibold">确认切换发布抖音号？</h2>
        <p class="mt-2 text-sm">
          视频「<strong>{{ pendingAccountSwitch.video.product_name || pendingAccountSwitch.video.filename }}</strong>」当前对应抖音号：
        </p>
        <div class="mt-3 flex flex-wrap items-center gap-2 text-sm">
          <span class="publish-account-badge" :style="accountColorStyle(pendingAccountSwitch.fromAccount.color)">
            <i aria-hidden="true"></i>{{ pendingAccountSwitch.fromAccount.name }}
          </span>
          <span class="opacity-60">→</span>
          <span
            v-if="pendingAccountSwitch.toAccount"
            class="publish-account-badge"
            :style="accountColorStyle(pendingAccountSwitch.toAccount.color)">
            <i aria-hidden="true"></i>{{ pendingAccountSwitch.toAccount.name }}
          </span>
          <span v-else class="badge badge-sm badge-ghost">取消选择</span>
        </div>
        <p class="mt-3 text-xs opacity-70">请核对确认后切换，避免将视频错发到其他抖音账号。</p>
        <div class="modal-action">
          <button type="button" class="btn btn-sm" @click="cancelAccountSwitch">取消</button>
          <button type="button" class="btn btn-sm btn-primary" @click="confirmAccountSwitch">确认切换</button>
        </div>
      </section>
      <button type="button" class="modal-backdrop" aria-label="取消切换账号" @click="cancelAccountSwitch"></button>
    </div>

    <!-- 封面预览弹窗 -->
    <div v-if="previewCover" class="modal modal-open" role="presentation" @keydown.esc="closeCoverPreview">
      <section class="modal-box max-w-md" role="dialog" aria-modal="true" aria-labelledby="publish-cover-preview-title">
        <h2 id="publish-cover-preview-title" class="text-sm font-semibold truncate">{{ previewCover.title }}</h2>
        <div class="mt-3 flex justify-center rounded-box bg-neutral/85 p-3">
          <img :src="previewCover.url" :alt="previewCover.title" class="max-h-[65vh] w-auto rounded-lg object-contain" />
        </div>
        <div class="modal-action">
          <button v-if="previewCover.path" type="button" class="btn btn-sm btn-outline border-[var(--app-border)]"
            @click="copyText(previewCover.path, '3:4 封面路径')">
            复制封面路径
          </button>
          <button type="button" class="btn btn-sm" @click="closeCoverPreview">关闭</button>
        </div>
      </section>
      <button type="button" class="modal-backdrop" aria-label="关闭封面预览" @click="closeCoverPreview"></button>
    </div>
  </div>
</template>

<style scoped>
.publish-page {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.publish-header {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: 14px;
  margin-bottom: 16px;
}

.publish-header-copy h1 {
  margin: 0;
  font-size: 22px;
  font-weight: 650;
}

.publish-header-copy p {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--text-muted);
}

.publish-header-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.publish-accounts-bar {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 14px;
}

.publish-account-pill {
  display: flex;
  align-items: center;
  gap: 10px;
  max-width: 100%;
  padding: 7px 10px 7px 12px;
  border: 1px solid color-mix(in oklab, var(--account-color, var(--app-border)) 32%, var(--app-border));
  border-left: 3px solid var(--account-color, var(--app-border));
  border-radius: 10px;
  background: var(--color-base-100);
}

.publish-account-dot {
  width: 9px;
  height: 9px;
  border-radius: 9999px;
  flex: none;
  background: var(--account-color, var(--text-muted));
}

.publish-account-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 9px;
  border-radius: 9999px;
  border: 1px solid color-mix(in oklab, var(--account-color, var(--app-border)) 38%, transparent);
  background: color-mix(in oklab, var(--account-color, var(--color-base-300)) 14%, var(--color-base-100));
  color: color-mix(in oklab, var(--account-color, var(--text)) 72%, var(--text));
  font-size: 12px;
  font-weight: 600;
  line-height: 1.4;
  white-space: nowrap;
}

.publish-account-badge > i {
  width: 7px;
  height: 7px;
  border-radius: 9999px;
  flex: none;
  background: var(--account-color, var(--text-muted));
}

.publish-account-badge-xs {
  padding: 1px 7px;
  font-size: 11px;
  font-weight: 500;
}

.publish-account-select-wrap {
  position: relative;
  display: flex;
  align-items: center;
}

.publish-account-select-wrap > .publish-account-dot {
  position: absolute;
  left: 10px;
  z-index: 1;
  pointer-events: none;
}

.publish-account-select-wrap.has-color .publish-account-select {
  padding-left: 26px;
  border-color: color-mix(in oklab, var(--account-color) 42%, var(--app-border));
  background-color: color-mix(in oklab, var(--account-color) 8%, var(--color-base-100));
}

.publish-status-confirm {
  flex: 1;
  display: flex;
}

.publish-status-confirm :deep(.confirm-popover-anchor) {
  width: 100%;
}

.publish-color-swatches {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.publish-color-swatch {
  width: 24px;
  height: 24px;
  padding: 0;
  border-radius: 9999px;
  background: var(--swatch-color);
  border: 2px solid transparent;
  box-shadow: inset 0 0 0 1px rgb(0 0 0 / 12%);
}

.publish-color-swatch.is-selected {
  border-color: var(--color-base-100);
  outline: 2px solid var(--swatch-color);
  outline-offset: 1px;
}

.publish-account-pill-info {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.publish-account-pill-info strong {
  font-size: 13px;
  font-weight: 600;
  line-height: 1.25;
}

.publish-account-pill-monitors {
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  color: var(--text-muted);
}

.publish-panel {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

.publish-toolbar {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 20px;
  border-bottom: 1px solid var(--app-border);
}

.publish-toolbar-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  flex: 1;
  justify-content: flex-end;
  min-width: 0;
}

.publish-filter-select {
  width: 148px;
  flex: none;
}

.publish-search-input {
  width: min(260px, 100%);
  min-width: 180px;
}

.publish-list-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
}

.publish-empty {
  display: grid;
  place-content: center;
  justify-items: center;
  gap: 8px;
  min-height: min-content;
  height: 100%;
  padding: 32px 24px;
  text-align: center;
  color: var(--text-muted);
}

.publish-browser-note {
  color: color-mix(in oklab, var(--color-warning) 52%, var(--text));
}

.publish-empty strong {
  font-size: 19px;
  color: var(--text);
}
.publish-empty p {
  margin: 0;
}

.publish-video-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.publish-video-row {
  display: grid;
  grid-template-columns: 54px minmax(0, 1fr) 236px;
  align-items: center;
  gap: 16px;
  padding: 16px 20px;
  border-bottom: 1px solid var(--app-border);
}

.publish-video-row:hover {
  background: var(--surface-soft);
}

.publish-cover-thumb {
  width: 54px;
  aspect-ratio: 3 / 4;
  padding: 0;
  overflow: hidden;
  border-radius: 7px;
  border: 1px solid var(--app-border);
  background: var(--color-base-200);
  display: grid;
  place-items: center;
  cursor: default;
}

.publish-cover-thumb.is-clickable {
  cursor: zoom-in;
}

.publish-cover-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.publish-video-info {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.publish-video-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.publish-video-title {
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.publish-video-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 14px;
  font-size: 12px;
  color: var(--text-muted);
}

.publish-cart-id-chip {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  max-width: 240px;
}

.publish-cart-id-code {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
}

.publish-video-links {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-left: -8px;
}

.publish-video-actions {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.publish-account-picker {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.publish-match-hint {
  font-size: 11px;
  color: var(--text-muted);
  text-align: right;
}

.publish-video-buttons {
  display: flex;
  gap: 8px;
}

.publish-video-buttons .btn {
  flex: 1;
}

.publish-footer {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 20px;
  border-top: 1px solid var(--app-border);
  font-size: 12px;
  color: var(--text-muted);
}

@media (max-width: 960px) {
  .publish-video-row {
    grid-template-columns: 54px minmax(0, 1fr);
  }

  .publish-video-actions {
    grid-column: 1 / -1;
    flex-direction: row;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
  }

  .publish-account-picker {
    flex: 1 1 200px;
  }

  .publish-match-hint {
    text-align: left;
  }
}
</style>
