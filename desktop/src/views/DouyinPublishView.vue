<script setup lang="ts">
import { computed, defineComponent, h, onActivated, onDeactivated, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { useSessionStore } from '../stores/session'
import { useWorkspace } from '../workspace'
import { writeClipboard } from '../clipboard'
import { provideOverlayPortal } from '../composables/useOverlayStack'
import LiveIcon from '../components/live/LiveIcon.vue'
import ConfirmPopover from '../components/ConfirmPopover.vue'
import PublishSettings from '../components/PublishSettings.vue'
import AppModal from '../components/ui/AppModal.vue'
import {
  formatPublishDuration,
  formatTitleSuggestionFullText,
  hasNativePublishBridge,
  openDouyinCreatorWindow,
  publishApi,
  type PublishAccount,
  type PublishAccountMatchSource,
  type PublishFolder,
  type PublishMonitorOption,
  type PublishVideo,
  type PublishVideoStatus,
  type FinecutIssue,
} from '../services/publish'

const session = useSessionStore()
const workspace = useWorkspace()
const nativeSupported = hasNativePublishBridge()

const loading = ref(false)
const busyVideoKey = ref('')
const openingAccountId = ref('')
const loadError = ref('')

const accounts = ref<PublishAccount[]>([])
const folders = ref<PublishFolder[]>([])
const finecutIssues = ref<FinecutIssue[]>([])
const hasFinecuts = computed(() => videos.value.some(v => v.folder_id === 'finecut'))
const monitors = ref<PublishMonitorOption[]>([])
const videos = ref<PublishVideo[]>([])
const scannedAt = ref<number | null>(null)

const statusFilter = ref<'pending' | 'published' | 'all' | 'discarded'>('pending')
const accountFilter = ref<string>('all')
const folderFilter = ref<string>('all')
const search = ref('')

// Per-video selected account override (file_key -> account_id)
const selectedAccounts = reactive<Record<string, string>>({})

const settings = ref<'accounts' | 'folders' | null>(null)
const videoMenu = ref<{ video: PublishVideo; left: number; top: number } | null>(null)
const menuPanel = ref<HTMLElement | null>(null)
watch(videoMenu, () => menuPanel.value?.focus(), { flush: 'post' })
function showVideoMenu(video: PublishVideo, event: MouseEvent) {
  const anchor = (event.currentTarget as HTMLElement).getBoundingClientRect()
  videoMenu.value = {
    video,
    left: Math.max(8, Math.min(anchor.left, window.innerWidth - 268)),
    top: Math.max(8, Math.min(anchor.bottom + 4, window.innerHeight - 320)),
  }
}

// Pending account switch confirmation
const pendingAccountSwitch = ref<{
  video: PublishVideo
  fromAccount: PublishAccount
  toAccount: PublishAccount | null
} | null>(null)

// Cover preview modal state
const previewCover = ref<{ url: string; title: string; path: string | null } | null>(null)

const accountsById = computed(() => new Map(accounts.value.map(item => [item.id, item])))
const missingFolders = computed(() => folders.value.filter(folder => !folder.exists))
const pendingCount = computed(() => videos.value.filter(v => v.status === 'pending').length)
const publishedCount = computed(() => videos.value.filter(v => v.status === 'published').length)
const discardedCount = computed(() => videos.value.filter(v => v.status === 'discarded').length)
const activeCount = computed(() => pendingCount.value + publishedCount.value)

const statuses = computed(() => [
  { id: 'pending', label: '待发布', count: pendingCount.value },
  { id: 'published', label: '已发布', count: publishedCount.value },
  { id: 'all', label: '全部', count: activeCount.value },
  { id: 'discarded', label: '已弃用', count: discardedCount.value },
] as const)

const matchingVideos = computed(() => {
  const q = search.value.trim().toLowerCase()
  return videos.value.filter(video => {
    if (statusFilter.value === 'all' && video.status === 'discarded') return false
    if (statusFilter.value !== 'all' && video.status !== statusFilter.value) return false
    if (folderFilter.value !== 'all' && video.folder_id !== folderFilter.value) return false
    if (!q) return true
    const haystack = [
      video.product_name || '',
      video.product_cart?.product_id || '',
      video.filename,
      video.relative_path,
      video.monitor_name || '',
      video.folder_name,
      video.draft_name || '',
      video.finecut_angle || '',
      video.matched_account_name || '',
      video.published_account_name || '',
    ].join(' ').toLowerCase()
    return haystack.includes(q)
  })
})

function matchesAccount(video: PublishVideo, accountId: string) {
  const selected = selectedAccountFor(video)
  if (accountId === 'unmatched') return !selected
  return accountId === 'all' || accountId === selected || accountId === video.published_account_id
}

const accountFilters = computed(() => [
  { id: 'all', name: '全部账号', account: null },
  ...accounts.value.map(account => ({ id: account.id, name: account.name, account })),
  { id: 'unmatched', name: '未匹配账号', account: null },
].map(item => ({
  ...item,
  count: matchingVideos.value.filter(video => matchesAccount(video, item.id)).length,
})))

const filteredVideos = computed(() => matchingVideos.value.filter(video => matchesAccount(video, accountFilter.value)))
const showToolbar = computed(() =>
  Boolean(folders.value.length || videos.value.length) || (loading.value && scannedAt.value === null),
)

function clearFilters() {
  statusFilter.value = 'all'
  accountFilter.value = folderFilter.value = 'all'
  search.value = ''
}

function selectedAccountFor(video: PublishVideo): string {
  const override = selectedAccounts[video.file_key]
  if (override !== undefined && (!override || accountsById.value.has(override))) return override
  if (video.matched_account_id && accountsById.value.has(video.matched_account_id)) return video.matched_account_id
  if (video.published_account_id && accountsById.value.has(video.published_account_id)) return video.published_account_id
  return accounts.value.length === 1 ? accounts.value[0].id : ''
}

function selectedAccountObject(video: PublishVideo): PublishAccount | null {
  const id = selectedAccountFor(video)
  return id ? (accountsById.value.get(id) ?? null) : null
}

function accountColorStyle(color: string | null | undefined): Record<string, string> {
  return color ? { '--account-color': color } : {}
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
  return video.status === 'pending' ? '确认标记为已发布？' : '确认恢复为待发布？'
}

function statusConfirmMessage(video: PublishVideo): string {
  const label = video.product_name || video.filename
  if (video.status === 'published') {
    return `将取消「${label}」的已发布状态，并重新放回待发布列表。`
  }
  if (video.status === 'discarded') {
    return `将把「${label}」从「已弃用」恢复到待发布列表。`
  }
  const account = selectedAccountObject(video)
  return account
    ? `将把「${label}」标记为已发布（发布抖音号：${account.name}）。`
    : `将把「${label}」标记为已发布（当前未选择具体抖音号）。`
}

function discardConfirmMessage(video: PublishVideo): string {
  const label = video.product_name || video.filename
  return `将把「${label}」移入「已弃用」，不再显示在待发布列表与发布助手中；不会删除本地视频文件，可随时恢复。`
}

function matchSourceLabel(source: PublishAccountMatchSource): string {
  if (source === 'monitor') return '按来源主播匹配'
  if (source === 'folder_monitor') return '按目录主播匹配'
  if (source === 'folder') return '按目录默认匹配'
  return '未自动匹配'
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

let loadSeq = 0
async function loadOverview(silent = false) {
  const seq = ++loadSeq
  loading.value = true
  loadError.value = ''
  try {
    const data = await publishApi.overview()
    if (seq !== loadSeq) return
    accounts.value = data.accounts
    for (const [key, id] of Object.entries(selectedAccounts)) {
      if (id && !accountsById.value.has(id)) delete selectedAccounts[key]
    }
    folders.value = data.folders
    finecutIssues.value = data.finecut_issues ?? []
    monitors.value = data.monitors
    videos.value = data.videos
    scannedAt.value = data.scanned_at
    if (!accountFilters.value.some(item => item.id === accountFilter.value)) accountFilter.value = 'all'
    if (!(folderFilter.value === 'finecut' && hasFinecuts.value) && !data.folders.some(item => item.id === folderFilter.value)) folderFilter.value = 'all'
    videoMenu.value = null
    if (!silent) {
      session.message = `扫描完成，共发现 ${data.videos.length} 个视频`
    }
  } catch (cause) {
    if (seq !== loadSeq) return
    loadError.value = cause instanceof Error ? cause.message : '加载抖音发布数据失败'
    session.report(cause)
  } finally {
    if (seq === loadSeq) loading.value = false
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
    session.report(new Error(accounts.value.length ? '请先为该视频选择要发布的抖音账号' : '请先在「发布设置 → 管理账号」中添加抖音账号'))
    return
  }
  await openCreatorForAccount(account, video.file_key)
}

async function setVideoStatus(video: PublishVideo, nextStatus: PublishVideoStatus) {
  if (busyVideoKey.value) return
  busyVideoKey.value = video.file_key
  const accountId = nextStatus === 'published' ? (selectedAccountFor(video) || null) : null
  try {
    await publishApi.setVideoStatus(video.path, nextStatus, accountId)
    await loadOverview(true)
    session.message = nextStatus === 'published'
      ? '已标记为已发布'
      : nextStatus === 'discarded'
        ? '已移入已弃用（未删除本地文件）'
        : '已恢复为待发布'
  } catch (cause) {
    session.report(cause)
  } finally {
    busyVideoKey.value = ''
  }
}

async function toggleVideoStatus(video: PublishVideo) {
  const nextStatus: PublishVideoStatus = video.status === 'pending' ? 'published' : 'pending'
  await setVideoStatus(video, nextStatus)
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

function onAssistantUpdated() {
  void loadOverview(true)
}

const board = ref<HTMLElement | null>(null)
watch([statusFilter, folderFilter, accountFilter, search], () => {
  videoMenu.value = null
  if (board.value) board.value.scrollTop = 0
})

onMounted(() => {
  window.addEventListener('douyincut-publish-updated', onAssistantUpdated)
  void loadOverview(true)
})
onActivated(() => {
  if (!loading.value) void loadOverview(true)
})
onDeactivated(() => {
  videoMenu.value = null
})
onUnmounted(() => {
  window.removeEventListener('douyincut-publish-updated', onAssistantUpdated)
})

const LocalModalHost = defineComponent({
  name: 'LocalModalHost',
  setup(_, { slots }) {
    const portalHost = provideOverlayPortal()
    return () => [
      h('div', { ref: portalHost, class: 'ui-overlay-portal-host' }),
      portalHost.value ? slots.default?.() : null,
    ]
  },
})
</script>

<template>
  <div class="publish-page">
    <header class="publish-header">
      <div class="flex items-center gap-4">
        <h1 class="page-title">抖音发布</h1>
        <span v-if="scannedAt" class="subtle" :title="formatTime(scannedAt)">上次扫描 {{ formatTime(scannedAt).slice(-5) }}</span>
      </div>
      <div class="flex gap-2">
        <button type="button" class="ui-btn ui-btn-secondary ui-btn-md" @click="settings = 'accounts'">
          <LiveIcon name="settings" />发布设置
        </button>
        <button type="button" class="ui-btn ui-btn-primary ui-btn-md" :disabled="loading" @click="loadOverview(false)">
          <LiveIcon name="refresh" :class="{ 'animate-spin': loading }" />
          {{ loading ? '扫描中…' : '刷新扫描' }}
        </button>
      </div>
    </header>

    <template v-if="showToolbar">
      <div class="toolbar">
        <div class="publish-tabs" role="group" aria-label="发布状态筛选">
          <button v-for="item in statuses" :key="item.id" :aria-pressed="statusFilter === item.id" @click="statusFilter = item.id">
            {{ item.label }} <span>{{ item.count }}</span>
          </button>
        </div>
        <div class="flex gap-2">
          <select v-model="folderFilter" class="ui-select ui-select-sm w-36" aria-label="按导出目录筛选">
            <option value="all">全部目录</option>
            <option v-if="hasFinecuts" value="finecut">智能精剪</option>
            <option v-for="folder in folders" :key="folder.id" :value="folder.id">{{ folder.name }}</option>
          </select>
          <label class="publish-search w-64">
            <LiveIcon name="search" class="publish-search-icon" />
            <input v-model="search" class="ui-input publish-search-input" type="search" autocomplete="off" aria-label="搜索成片" placeholder="搜索商品、ID、主播或文件名" />
          </label>
        </div>
      </div>
      <div v-if="accounts.length || (loading && scannedAt === null)" class="account-bar" role="group" aria-label="按抖音账号筛选">
        <div v-for="item in accountFilters" :key="item.id" class="account-chip" :class="{ active: accountFilter === item.id }">
          <button :aria-pressed="accountFilter === item.id" :title="item.account?.monitor_names.join('、')" @click="accountFilter = item.id">
            <i v-if="item.account" class="publish-account-dot" :style="accountColorStyle(item.account.color)"></i>
            <span class="truncate max-w-44">{{ item.name }}</span>
            <small>{{ item.count }}</small>
          </button>
          <button v-if="item.account" class="quick-open" :disabled="!nativeSupported || !!openingAccountId"
            :aria-label="`打开${item.name}的发布页`" :title="nativeSupported ? `打开${item.name}的发布页` : '请在 Windows 桌面端打开发布页'"
            @click="openCreatorForAccount(item.account)">
            <LiveIcon name="external" />
          </button>
        </div>
      </div>
      <div v-else class="ui-alert ui-alert-info text-sm">
        <span>添加抖音账号后即可选择发布账号。</span>
        <button type="button" class="ui-btn ui-btn-secondary ui-btn-xs" @click="settings = 'accounts'">添加账号</button>
      </div>
      <div v-if="missingFolders.length" class="ui-alert ui-alert-warning text-sm py-2" role="alert">
        <span class="flex items-center gap-2 min-w-0">
          <LiveIcon name="alert" class="shrink-0" />
          <span class="truncate" :title="missingFolders.map(f => f.path).join('；')">
            无法访问「{{ missingFolders.map(f => f.name).join('、') }}」，对应成片暂未显示
          </span>
        </span>
        <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" @click="settings = 'folders'">检查目录</button>
      </div>
    </template>

    <div ref="board" class="board" :aria-busy="loading">
      <div v-for="item in finecutIssues" :key="item.version" class="ui-alert ui-alert-warning mb-2" role="alert">
        <span>精剪「{{item.product}} · {{item.angle}} V{{item.revision}}」未通过核验。请检查视频或封面缺失、内容不符等问题，恢复文件后刷新。若缺少审片或本机核验记录，请回到精剪重新制作。</span>
        <RouterLink class="ui-btn ui-btn-secondary ui-btn-xs" :to="{name:'finecut',query:{session:item.session,version:item.version}}">查看原版本</RouterLink>
      </div>
      <div v-if="loadError" class="publish-empty">
        <p class="text-error">{{ loadError }}</p>
        <button type="button" class="ui-btn ui-btn-primary ui-btn-sm" :disabled="loading" @click="loadOverview(false)">重试扫描</button>
      </div>
      <div v-else-if="loading && !filteredVideos.length" class="publish-empty" role="status" aria-live="polite">
        <span class="ui-spinner ui-spinner-md" aria-hidden="true"></span>
        <p>正在扫描成片…</p>
      </div>
      <div v-else-if="!folders.length && !videos.length && !finecutIssues.length" class="publish-empty">
        <h2 class="text-xl font-semibold">准备好第一条成片</h2>
        <p>添加抖音账号和剪映导出目录，扫描后就能在这里挑选视频。</p>
        <div class="setup-grid">
          <section>
            <LiveIcon name="person" />
            <h3>抖音账号</h3>
            <p>绑定主播，自动匹配发布账号。</p>
            <button type="button" class="ui-btn ui-btn-primary ui-btn-sm" @click="settings = 'accounts'">
              {{ accounts.length ? '管理账号' : '添加账号' }}
            </button>
          </section>
          <section>
            <LiveIcon name="folder" />
            <h3>导出目录</h3>
            <p>选择剪映导出成片的文件夹。</p>
            <button type="button" class="ui-btn ui-btn-secondary ui-btn-sm" @click="settings = 'folders'">添加目录</button>
          </section>
        </div>
      </div>
      <div v-else-if="!filteredVideos.length && (!finecutIssues.length || videos.length)" class="publish-empty">
        <p>{{ videos.length ? (statusFilter === 'discarded' && !discardedCount ? '暂无已弃用的成片' : '没有符合条件的成片') : '暂未扫描到视频文件（支持 MP4 / MOV / MKV / M4V）' }}</p>
        <button v-if="videos.length" type="button" class="ui-btn ui-btn-secondary ui-btn-sm" @click="clearFilters">清空筛选</button>
        <button v-else type="button" class="ui-btn ui-btn-secondary ui-btn-sm" @click="settings = 'folders'">检查目录</button>
      </div>
      <ul v-else class="video-grid">
        <li v-for="video in filteredVideos" :key="video.file_key" class="video-card" :class="{ 'is-discarded': video.status === 'discarded' }">
          <div class="summary">
            <button class="cover" :disabled="!video.cover_url" :title="video.cover_url ? '点击预览 3:4 封面' : '暂无封面'"
              @click="openCoverPreview(video)">
              <img v-if="video.cover_url" :src="video.cover_url" :alt="video.product_name || video.filename" loading="lazy" />
              <span v-else class="cover-fallback">
                <LiveIcon name="video" />
                {{ video.filename.split('.').pop()?.toUpperCase() }}
              </span>
              <span v-if="video.draft_duration_us">{{ formatPublishDuration(video.draft_duration_us) }}</span>
            </button>
            <div class="video-info">
              <h3 :title="video.product_name || video.filename">{{ video.product_name || video.filename }}</h3>
              <div class="meta subtle" :title="video.path">
                <LiveIcon :name="video.monitor_name ? 'person' : 'folder'" />
                <span class="truncate">{{ video.monitor_name || video.folder_name }}</span>
                <span>·</span>
                <span>{{ formatTime(video.modified_at).slice(5) }}</span>
              </div>
              <div v-if="video.status === 'published' || video.status === 'discarded' || video.reexported_after_publish || !video.matched_draft || statusFilter === 'all'" class="meta">
                <span v-if="video.status === 'published'" class="published truncate" :title="formatTime(video.published_at)">
                  已发布 {{ video.published_account_name }}
                </span>
                <span v-else-if="video.status === 'discarded'" class="discarded truncate" :title="formatTime(video.discarded_at ?? null)">
                  已弃用
                </span>
                <span v-else-if="statusFilter === 'all'" class="subtle">待发布</span>
                <span v-if="video.reexported_after_publish" class="ui-badge ui-badge-warning ui-badge-xs">已重新导出</span>
                <span v-if="video.finecut_version" class="truncate" :title="video.recommended_title || video.title_suggestions[0]?.title">精剪 V{{ video.revision }} · {{ video.finecut_angle }}</span>
                <span v-else-if="!video.matched_draft" class="subtle">未匹配草稿</span>
              </div>
              <button
                v-if="video.finecut_version && (video.recommended_title || video.title_suggestions[0])"
                type="button"
                class="cart subtle"
                aria-label="复制精剪推荐文案"
                :title="formatTitleSuggestionFullText(video.title_suggestions[0] || { title: video.recommended_title || '', body: video.recommended_body || '', hashtags: video.recommended_hashtags || [] })"
                @click="copyText(formatTitleSuggestionFullText(video.title_suggestions[0] || { title: video.recommended_title || '', body: video.recommended_body || '', hashtags: video.recommended_hashtags || [] }), '推荐标题与文案')">
                文案：<span class="truncate">{{ video.recommended_title || video.title_suggestions[0]?.title }}</span><LiveIcon name="copy" />
              </button>
              <button v-if="video.product_cart?.promotion_url" class="cart subtle" aria-label="复制商品链接"
                :title="video.product_cart.promotion_url" @click="copyText(video.product_cart.promotion_url, '商品链接')">
                商品链接：<span class="truncate">{{ video.product_cart.promotion_url }}</span><LiveIcon name="copy" />
              </button>
              <button v-else-if="video.product_cart?.product_id" class="cart subtle" aria-label="复制商品 ID"
                :title="video.product_cart.product_id" @click="copyText(video.product_cart.product_id, '商品 ID')">
                商品 ID：<span class="truncate">{{ video.product_cart.product_id }}</span><LiveIcon name="copy" />
              </button>
              <span v-else class="subtle truncate" :title="video.relative_path">{{ formatSize(video.size_bytes) }}</span>
              <div class="account-picker" :style="accountColorStyle(selectedAccountObject(video)?.color)">
                <i v-if="selectedAccountFor(video)" class="publish-account-dot"></i>
                <LiveIcon v-else name="alert" />
                <select :value="selectedAccountFor(video)" :disabled="!accounts.length" aria-label="选择发布抖音账号"
                  :title="selectedAccounts[video.file_key] !== undefined ? '手动选择' : matchSourceLabel(video.account_match_source)"
                  @change="onVideoAccountChange(video, $event)">
                  <option value="">{{ accounts.length ? '选择发布账号' : '请先添加账号' }}</option>
                  <option v-for="account in accounts" :key="account.id" :value="account.id"
                    class="account-option" :style="accountColorStyle(account.color)">{{ account.name }}</option>
                </select>
              </div>
            </div>
          </div>
          <div class="actions">
            <button type="button" class="ui-btn ui-btn-ghost ui-btn-sm ui-btn-icon more-btn" aria-label="更多操作" title="更多操作" @click="showVideoMenu(video, $event)">
              <LiveIcon name="more" />
            </button>
            <ConfirmPopover
              v-if="video.status !== 'discarded'"
              v-slot="{ open }"
              title="确认弃用这条成片？"
              :message="discardConfirmMessage(video)"
              confirm-label="确认弃用"
              confirm-color="error"
              :disabled="!!busyVideoKey"
              :confirm-action="() => setVideoStatus(video, 'discarded')">
              <button
                type="button"
                class="ui-btn ui-btn-ghost-danger ui-btn-sm ui-btn-icon discard-btn"
                aria-label="弃用"
                title="弃用（不删除本地文件）"
                :disabled="!!busyVideoKey"
                @click="open">
                <LiveIcon name="trash" />
              </button>
            </ConfirmPopover>
            <span class="actions-spacer" aria-hidden="true"></span>
            <ConfirmPopover v-slot="{ open }" :title="statusConfirmTitle(video)" :message="statusConfirmMessage(video)"
              :confirm-label="video.status === 'pending' ? '确认已发布' : '确认恢复'" confirm-color="neutral"
              :disabled="!!busyVideoKey" :confirm-action="() => toggleVideoStatus(video)">
              <button
                type="button"
                class="ui-btn ui-btn-sm"
                :class="video.status === 'discarded' ? 'ui-btn-soft' : 'ui-btn-ghost'"
                :disabled="!!busyVideoKey"
                @click="open">
                <LiveIcon :name="video.status === 'pending' ? 'check' : 'refresh'" />
                {{ video.status === 'pending' ? '标记已发布' : '恢复待发布' }}
              </button>
            </ConfirmPopover>
            <button
              v-if="video.status !== 'discarded'"
              type="button"
              class="ui-btn ui-btn-soft ui-btn-sm"
              :disabled="!nativeSupported || !selectedAccountFor(video) || !!openingAccountId"
              :title="nativeSupported ? '打开所选账号的创作者上传页' : '请在 Windows 桌面端打开发布页'"
              @click="publishVideoWithSelectedAccount(video)">
              <LiveIcon name="external" />打开发布页
            </button>
          </div>
        </li>
      </ul>
    </div>
    <p v-if="!nativeSupported" class="subtle">浏览器模式下可管理成片，请在 Windows 桌面端打开抖音发布页。</p>

    <Transition name="app-popover">
      <div v-if="videoMenu" class="menu-shade" @click="videoMenu = null" @keydown.esc="videoMenu = null">
        <section ref="menuPanel" tabindex="-1" class="file-menu" :style="{ left: videoMenu.left + 'px', top: videoMenu.top + 'px' }">
          <div class="subtle" @click.stop>
            <p class="truncate" :title="videoMenu.video.path">{{ videoMenu.video.relative_path }}</p>
            <p class="truncate">{{ videoMenu.video.folder_name }} · {{ formatSize(videoMenu.video.size_bytes) }}</p>
            <p>导出于 {{ formatTime(videoMenu.video.modified_at) }}</p>
            <p v-if="videoMenu.video.published_at">发布于 {{ formatTime(videoMenu.video.published_at) }}</p>
            <p v-if="videoMenu.video.discarded_at">弃用于 {{ formatTime(videoMenu.video.discarded_at) }}</p>
          </div>
          <button v-if="videoMenu.video.product_name" @click="copyText(videoMenu.video.product_name, '商品名称')">
            <LiveIcon name="copy" />复制商品名称
          </button>
          <button @click="copyText(videoMenu.video.path, '视频路径')"><LiveIcon name="copy" />复制视频路径</button>
          <button v-if="videoMenu.video.cover_path" @click="copyText(videoMenu.video.cover_path, '封面路径')">
            <LiveIcon name="copy" />复制封面路径
          </button>
          <button @click="revealVideo(videoMenu.video)"><LiveIcon name="folder" />定位文件</button>
          <RouterLink v-if="videoMenu.video.finecut_version && videoMenu.video.finecut_session"
            :to="{ name: 'finecut', query: { session: videoMenu.video.finecut_session, version: videoMenu.video.finecut_version } }"
            @click="videoMenu = null">
            <LiveIcon name="sparkles" />查看精剪版本
          </RouterLink>
          <button v-if="videoMenu.video.asset_id" @click="workspace.openProject(videoMenu.video.asset_id)">
            <LiveIcon name="external" />查看项目
          </button>
        </section>
      </div>
    </Transition>

    <Transition name="publish-drawer">
      <PublishSettings v-if="settings" :initial-tab="settings" :accounts="accounts" :folders="folders" :monitors="monitors"
        :videos="videos" :selected-account="selectedAccountFor" :reload="loadOverview"
        @open="openCreatorForAccount" @close="settings = null" />
    </Transition>

    <LocalModalHost>
      <!-- 切换抖音号二次确认弹窗 -->
      <AppModal
        :open="Boolean(pendingAccountSwitch)"
        title="确认切换发布抖音号？"
        size="sm"
        :show-close="false"
        aria-labelledby="publish-switch-account-title"
        @close="cancelAccountSwitch">
        <template #icon>
          <LiveIcon name="person" />
        </template>
        <template v-if="pendingAccountSwitch">
          <p class="m-0 text-sm">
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
            <span v-else class="ui-badge ui-badge-neutral">取消选择</span>
          </div>
          <p class="mt-3 mb-0 text-xs opacity-70">请核对确认后切换，避免将视频错发到其他抖音账号。</p>
        </template>
        <template #footer>
          <button type="button" class="ui-btn ui-btn-secondary ui-btn-sm" @click="cancelAccountSwitch">取消</button>
          <button type="button" class="ui-btn ui-btn-primary ui-btn-sm" @click="confirmAccountSwitch">确认切换</button>
        </template>
      </AppModal>

      <!-- 封面预览弹窗 -->
      <AppModal
        :open="Boolean(previewCover)"
        :title="previewCover?.title"
        size="sm"
        aria-labelledby="publish-cover-preview-title"
        @close="closeCoverPreview">
        <template #icon>
          <LiveIcon name="image" />
        </template>
        <div v-if="previewCover" class="flex justify-center rounded-xl bg-[var(--video)] p-3">
          <img :src="previewCover.url" :alt="previewCover.title" class="max-h-[65vh] w-auto rounded-lg object-contain" />
        </div>
        <template #footer>
          <button
            v-if="previewCover?.path"
            type="button"
            class="ui-btn ui-btn-secondary ui-btn-sm"
            @click="copyText(previewCover.path, '3:4 封面路径')">
            复制封面路径
          </button>
          <button type="button" class="ui-btn ui-btn-secondary ui-btn-sm" @click="closeCoverPreview">关闭</button>
        </template>
      </AppModal>
    </LocalModalHost>
  </div>
</template>

<style scoped>
.publish-page {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
  container-type: inline-size;
}
.publish-header, .toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin: 0;
}
.publish-header h1 { font-size: 24px; font-weight: 700; margin: 0; }
.subtle { color: var(--text-muted); font-size: 12px; margin: 0; }
.toolbar { border-bottom: 1px solid var(--app-border); padding: 4px 0 11px; }
.toolbar label { margin: 0; }
.toolbar .ui-select { height: 35px; border-radius: 8px; }
.publish-search {
  position: relative;
  display: flex;
  align-items: center;
}
.publish-search-icon {
  position: absolute;
  left: 10px;
  color: var(--text-muted);
  pointer-events: none;
}
.publish-search-input {
  height: 35px;
  padding-left: 32px;
  font-size: 13px;
}
.account-bar { display: flex; gap: 8px; overflow-x: auto; flex: none; scrollbar-width: thin; }
.account-chip {
  display: flex;
  flex: none;
  border: 1px solid var(--app-border);
  border-radius: 8px;
  background: var(--color-base-100);
  color: var(--text-secondary);
}
.account-chip button {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  padding: 0 10px;
  height: 31px;
}
.account-chip .quick-open { padding: 0 8px 0 0; }
.quick-open::before { content: ""; height: 14px; border-left: 1px solid var(--app-border); }
.quick-open:disabled { opacity: 0.45; }
.file-menu svg, .account-picker svg, .ui-alert svg, .toolbar svg { width: 16px; height: 16px; flex: none; }
.quick-open svg, .meta svg, .cart svg { width: 14px; height: 14px; }
.account-chip small { font-size: 12px; opacity: .8; }
.account-chip button:enabled:hover, .cart:hover { color: var(--accent-ink); }
.account-chip.active {
  border-color: color-mix(in srgb, var(--color-primary) 38%, var(--color-base-100));
  background: color-mix(in srgb, var(--color-primary) 9%, var(--color-base-100));
  color: var(--accent-ink);
  font-weight: 600;
}

.board { flex: 1; overflow: auto; margin: -6px -12px 0; padding: 6px 12px 16px; scrollbar-width: thin; }
.publish-empty { display: grid; justify-items: center; gap: 12px; padding: 9vh 0; text-align: center; }
.publish-empty p { font-size: 13px; color: var(--text-muted); }
.setup-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 16px; margin-top: 16px; }
.setup-grid section, .video-card {
  min-width: 0;
  border: 1px solid var(--app-border);
  border-radius: 15px;
  background: var(--card-bg);
  box-shadow: var(--panel-shadow);
}
.setup-grid section { display: grid; justify-items: center; gap: 12px; padding: 28px; }
.setup-grid svg { width: 50px; height: 50px; padding: 12px; border-radius: 14px; background: var(--surface-soft); color: var(--accent-ink); }
.video-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 320px), 1fr));
  gap: 15px;
  padding: 0;
  margin: 0;
  list-style: none;
}
.video-card { padding: 15px 15px 10px; display: flex; flex-direction: column; }
.video-card:hover { border-color: color-mix(in srgb, var(--color-primary) 24%, var(--app-border)); }
.video-card.is-discarded .cover { opacity: 0.72; }
.summary { display: flex; gap: 15px; flex: 1; }
.cover {
  width: 111px;
  align-self: start;
  aspect-ratio: 3 / 4;
  position: relative;
  overflow: hidden;
  border-radius: 9px;
  background: var(--surface-secondary);
  display: grid;
  place-items: center;
  flex: none;
}
.cover img { position: absolute; width: 100%; height: 100%; object-fit: cover; }
.cover:disabled { opacity: 1; cursor: default; }
.cover-fallback {
  display: grid;
  place-items: center;
  gap: 5px;
  color: var(--text-muted);
  font-size: 11px;
  letter-spacing: 1px;
}
.cover-fallback svg { width: 24px; height: 24px; }
.cover span:not(.cover-fallback) {
  position: absolute;
  bottom: 6px;
  right: 6px;
  background: #10151fc2;
  border-radius: 5px;
  font-size: 11px;
  color: white;
  padding: 1px 5px;
}
.video-info { flex: 1; min-width: 0; display: flex; flex-direction: column; justify-content: space-between; gap: 5px; }
.setup-grid h3 { margin: 0; font-size: 16px; font-weight: 600; }
.video-info h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  overflow: hidden;
  overflow-wrap: anywhere;
  line-height: 1.35;
}
.meta, .cart { display: flex; gap: 6px; align-items: center; white-space: nowrap; min-width: 0; }
.meta svg, .cart svg { flex: none; }
.published { color: var(--accent-ink); font-size: 12px; }
.discarded { color: var(--text-muted); font-size: 12px; }
.account-picker { position: relative; --account-color: var(--color-warning); }
.account-picker i, .account-picker svg {
  position: absolute;
  z-index: 1;
  top: 50%;
  left: 11px;
  color: var(--account-color);
  transform: translateY(-50%);
  pointer-events: none;
}
.account-picker select {
  width: 100%;
  height: 34px;
  border: 1px solid color-mix(in srgb, var(--account-color) 24%, var(--color-base-100));
  --select-surface: color-mix(in srgb, var(--account-color) 7%, var(--color-base-100));
  background-color: var(--select-surface);
  border-radius: 8px;
  padding: 0 30px 0 32px;
  font-size: 13px;
  cursor: pointer;
  text-overflow: ellipsis;
}
.account-picker select:enabled:hover { border-color: var(--account-color); }
.actions { display: flex; align-items: center; gap: 6px; border-top: 1px solid var(--app-border); margin-top: 13px; padding-top: 9px; }
.actions-spacer { flex: 1; }
.actions .ui-btn { font-size: 13px; padding-inline: 9px; height: 32px; min-height: 32px; }
.actions .ui-btn-icon { width: 32px; padding: 0; }
.actions .ui-btn-ghost { color: var(--text-muted); }
.actions .more-btn svg { width: 19px; height: 19px; stroke-width: 3.5px; }
.menu-shade { position: fixed; inset: 0; z-index: 45; }
.file-menu {
  position: fixed;
  width: 260px;
  max-height: min(320px, 94vh);
  overflow: auto;
  padding: 6px;
}
.file-menu > div { padding: 6px 10px; margin-bottom: 4px; border-bottom: 1px solid var(--app-border); }
.file-menu button,
.file-menu a {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 13px;
  padding: 7px 10px;
  border-radius: 7px;
  width: 100%;
  box-sizing: border-box;
  color: inherit;
  text-decoration: none;
  text-align: left;
  cursor: pointer;
}
.file-menu button:hover,
.file-menu a:hover { background: var(--surface-soft); color: var(--accent-ink); }
@container (max-width: 1080px) {
  .video-grid { gap: 12px; grid-template-columns: repeat(auto-fill, minmax(min(100%, 302px), 1fr)); }
  .video-card { padding: 12px 12px 9px; }
  .cover { width: 99px; }
  .summary { gap: 11px; }
  .actions .ui-btn:not(.ui-btn-icon) { padding-inline: 6px; }
}
@container (max-width: 730px) {
  .toolbar { flex-direction: column-reverse; align-items: start; }
  .publish-header .subtle { display: none; }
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

</style>
