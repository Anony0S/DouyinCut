<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { writeClipboard } from '../clipboard'
import LiveIcon from '../components/live/LiveIcon.vue'
import ConfirmPopover from '../components/ConfirmPopover.vue'
import {
  formatPublishDuration,
  formatTitleSuggestionFullText,
  injectCreatorVideo,
  notifyPublishUpdated,
  publishApi,
  setCreatorAssistantCollapsed,
  type PublishAccount,
  type PublishProductCartPlatform,
  type PublishTitleSuggestion,
  type PublishVideo,
} from '../services/publish'

const props = defineProps<{
  accountId: string
  initialVideoKey: string
}>()

const collapsed = ref(false)
const loading = ref(false)
const actionBusy = ref('')
const generatingVideoKey = ref('')
const loadError = ref('')
const feedback = ref<{ kind: 'success' | 'warning' | 'error'; text: string } | null>(null)

const accounts = ref<PublishAccount[]>([])
const videos = ref<PublishVideo[]>([])
const selectedVideoKey = ref(props.initialVideoKey || '')
const coverPreviewOpen = ref(false)

const currentAccount = computed(() => accounts.value.find(item => item.id === props.accountId) ?? null)

const activeVideos = computed(() => videos.value.filter(v => v.status !== 'discarded'))
const accountPendingVideos = computed(() =>
  activeVideos.value.filter(v => v.status === 'pending' && v.matched_account_id === props.accountId),
)
const otherPendingVideos = computed(() =>
  activeVideos.value.filter(v => v.status === 'pending' && v.matched_account_id !== props.accountId),
)
const publishedVideos = computed(() => activeVideos.value.filter(v => v.status === 'published'))

const currentVideo = computed(() => activeVideos.value.find(v => v.file_key === selectedVideoKey.value) ?? null)
const currentTitleSuggestions = computed<PublishTitleSuggestion[]>(() => currentVideo.value?.title_suggestions ?? [])
const generatingCurrentTitles = computed(() =>
  Boolean(currentVideo.value && generatingVideoKey.value === currentVideo.value.file_key),
)
const attemptedProductLinkKeys = new Set<string>()
const resolvingProductLinkKey = ref('')

async function ensureProductLink(video: PublishVideo | null) {
  if (!video?.product_cart) return
  if (video.product_cart.promotion_url) return
  if (video.product_cart.platform === 'daduoduo') return
  const targetKey = video.file_key
  if (attemptedProductLinkKeys.has(targetKey)) return
  attemptedProductLinkKeys.add(targetKey)
  resolvingProductLinkKey.value = targetKey
  try {
    const result = await publishApi.resolveProductLink(video.path)
    const target = videos.value.find(item => item.file_key === targetKey)
    if (target && result.product_cart) {
      target.product_cart = result.product_cart
    }
  } catch {
    // Keep product ID display silently when link lookup is unavailable.
  } finally {
    if (resolvingProductLinkKey.value === targetKey) {
      resolvingProductLinkKey.value = ''
    }
  }
}

async function refreshProductLink() {
  const video = currentVideo.value
  if (!video?.product_cart || video.product_cart.platform === 'daduoduo') return
  const targetKey = video.file_key
  if (resolvingProductLinkKey.value === targetKey) return
  attemptedProductLinkKeys.add(targetKey)
  resolvingProductLinkKey.value = targetKey
  try {
    const result = await publishApi.resolveProductLink(video.path, true)
    const target = videos.value.find(item => item.file_key === targetKey)
    if (target && result.product_cart) {
      target.product_cart = result.product_cart
    }
    if (result.product_cart?.promotion_url) {
      setFeedback('success', '已刷新商品链接')
    } else {
      setFeedback('warning', '未获取到商品链接，继续显示商品 ID')
    }
  } catch (cause) {
    setFeedback('error', cause instanceof Error ? cause.message : '刷新商品链接失败')
  } finally {
    if (resolvingProductLinkKey.value === targetKey) {
      resolvingProductLinkKey.value = ''
    }
  }
}

watch(currentVideo, video => {
  void ensureProductLink(video)
}, { immediate: true })

function platformBadgeClass(platform: PublishProductCartPlatform | null): string {
  if (platform === 'xingdongli') return 'badge-primary'
  if (platform === 'xingdou') return 'badge-secondary'
  if (platform === 'daduoduo') return 'badge-accent'
  if (platform === 'douyin_live') return 'badge-info'
  return 'badge-neutral'
}

function setFeedback(kind: 'success' | 'warning' | 'error', text: string) {
  feedback.value = { kind, text }
}

function formatSize(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}


function chooseDefaultVideo(preferredKey?: string) {
  const key = (preferredKey ?? selectedVideoKey.value).trim()
  if (key && activeVideos.value.some(v => v.file_key === key)) {
    selectedVideoKey.value = key
    return
  }
  const next =
    accountPendingVideos.value[0]
    || otherPendingVideos.value[0]
    || activeVideos.value[0]
    || null
  selectedVideoKey.value = next?.file_key || ''
}

async function loadOverview(preferredKey?: string) {
  loading.value = true
  loadError.value = ''
  attemptedProductLinkKeys.clear()
  try {
    const data = await publishApi.overview()
    accounts.value = data.accounts
    videos.value = data.videos
    chooseDefaultVideo(preferredKey)
  } catch (cause) {
    loadError.value = cause instanceof Error ? cause.message : '无法加载发布列表'
  } finally {
    loading.value = false
  }
}

async function toggleCollapse() {
  const next = !collapsed.value
  collapsed.value = await setCreatorAssistantCollapsed(next)
}

async function handleInjectVideo() {
  const video = currentVideo.value
  if (!video || actionBusy.value) return
  actionBusy.value = 'video'
  try {
    const result = await injectCreatorVideo(video.path)
    if (result.ok) {
      setFeedback('success', result.message || '已自动选入视频文件，右侧页面正在开始上传。')
    } else {
      await writeClipboard(video.path).catch(() => {})
      setFeedback('warning', result.reason || '未找到视频上传框，已复制视频路径到剪贴板。')
    }
  } catch (cause) {
    await writeClipboard(video.path).catch(() => {})
    setFeedback('error', cause instanceof Error ? `${cause.message}（已复制视频路径）` : '选入视频失败，已复制视频路径')
  } finally {
    actionBusy.value = ''
  }
}

async function copyValue(value: string, label: string) {
  try {
    await writeClipboard(value)
    setFeedback('success', `已复制${label}`)
  } catch {
    setFeedback('error', `复制${label}失败`)
  }
}

async function handleGenerateTitleSuggestions(refresh = false) {
  const video = currentVideo.value
  if (!video || generatingVideoKey.value) return
  const targetKey = video.file_key
  const targetPath = video.path
  generatingVideoKey.value = targetKey
  try {
    const result = await publishApi.generateTitleSuggestions(targetPath, refresh)
    const targetVideo = videos.value.find(item => item.file_key === targetKey)
    if (targetVideo) {
      targetVideo.title_suggestions = result.suggestions
      targetVideo.title_suggestions_updated = result.updated
    }
    setFeedback(
      'success',
      result.cached ? '已加载缓存的推荐标题与话题' : (refresh ? '已重新生成推荐标题与话题' : '已生成推荐标题与话题'),
    )
  } catch (cause) {
    setFeedback('error', cause instanceof Error ? cause.message : '生成推荐标题失败')
  } finally {
    if (generatingVideoKey.value === targetKey) {
      generatingVideoKey.value = ''
    }
  }
}

async function revealCurrentVideo() {
  const video = currentVideo.value
  if (!video) return
  try {
    await publishApi.openVideo(video.path, true)
  } catch (cause) {
    setFeedback('error', cause instanceof Error ? cause.message : '打开文件位置失败')
  }
}

async function togglePublishedStatus() {
  const video = currentVideo.value
  if (!video || actionBusy.value) return
  actionBusy.value = 'status'
  const nextStatus = video.status === 'published' ? 'pending' : 'published'
  try {
    await publishApi.setVideoStatus(video.path, nextStatus, nextStatus === 'published' ? props.accountId : null)
    await notifyPublishUpdated()
    const currentKey = video.file_key
    await loadOverview(nextStatus === 'published' ? '' : currentKey)
    setFeedback(
      'success',
      nextStatus === 'published'
        ? (currentVideo.value ? '已标记发布，已自动切换至下一条待发布视频' : '已标记为已发布')
        : '已恢复为待发布',
    )
  } catch (cause) {
    setFeedback('error', cause instanceof Error ? cause.message : '更新发布状态失败')
  } finally {
    actionBusy.value = ''
  }
}

function onSelectEvent(event: Event) {
  const detail = (event as CustomEvent<{ videoKey?: string }>).detail
  const key = detail?.videoKey?.trim()
  collapsed.value = false
  if (key) {
    void loadOverview(key)
  } else {
    void loadOverview()
  }
}

onMounted(() => {
  window.addEventListener('douyincut-publish-select', onSelectEvent)
  void loadOverview(props.initialVideoKey)
})

onUnmounted(() => {
  window.removeEventListener('douyincut-publish-select', onSelectEvent)
})
const previewDialog = ref<HTMLDialogElement>()
watch(previewDialog, dialog => dialog?.showModal(), { flush: 'post' })
</script>

<template>
  <div class="assistant-shell" :class="{ 'is-collapsed': collapsed }">
    <!-- 折叠态窄轨 -->
    <div v-if="collapsed" class="assistant-rail">
      <button type="button" class="btn btn-ghost btn-square btn-sm" title="展开抖音发布助手" aria-label="展开抖音发布助手" @click="toggleCollapse">
        <LiveIcon name="sidebar-expand" class="size-4" />
      </button>
      <span
        v-if="currentAccount"
        class="assistant-rail-dot"
        :style="{ background: currentAccount.color }"
        :title="`当前账号：${currentAccount.name}`">
      </span>
      <span class="badge badge-xs badge-primary tabular-nums" :title="`当前账号待发布 ${accountPendingVideos.length} 条`">
        {{ accountPendingVideos.length }}
      </span>
    </div>

    <!-- 展开态助手面板 -->
    <template v-else>
      <header class="assistant-header">
        <div class="assistant-account-chip" :style="currentAccount?.color ? { '--account-color': currentAccount.color } : {}">
          <LiveIcon name="person" />
          <div class="min-w-0">
            <strong class="block truncate text-sm">{{ currentAccount?.name || '抖音发布助手' }}</strong>
            <p class="text-xs opacity-70">发布助手 · {{ accountPendingVideos.length }} 条待发布</p>
          </div>
        </div>
        <div class="flex items-center gap-1 shrink-0">
          <button type="button" class="btn btn-ghost btn-square btn-xs" title="刷新扫描视频" aria-label="刷新扫描视频" :disabled="loading" @click="loadOverview()">
            <LiveIcon name="refresh" class="size-3.5" :class="{ 'animate-spin': loading }" />
          </button>
          <button type="button" class="btn btn-ghost btn-square btn-xs" title="收起助手栏" aria-label="收起助手栏" @click="toggleCollapse">
            <LiveIcon name="sidebar-collapse" class="size-3.5" />
          </button>
        </div>
      </header>

      <div class="assistant-body">
        <div v-if="feedback" class="alert alert-soft text-xs py-2 px-3" :class="feedback.kind === 'error' ? 'alert-error' : feedback.kind === 'warning' ? 'alert-warning' : 'alert-success'" role="status">
          <span class="leading-relaxed">{{ feedback.text }}</span>
          <button type="button" class="btn btn-ghost btn-xs btn-square shrink-0" aria-label="关闭提示" @click="feedback = null">
            <LiveIcon name="close" class="size-3.5" />
          </button>
        </div>

        <div v-if="loadError" class="alert alert-soft alert-error text-xs py-2 px-3" role="alert">
          <span>{{ loadError }}</span>
          <button type="button" class="btn btn-xs" @click="loadOverview()">重试</button>
        </div>

        <!-- 选择发布视频 -->
        <select
          v-model="selectedVideoKey"
          class="select select-sm w-full"
          :disabled="!activeVideos.length"
          :title="currentVideo ? (currentVideo.product_name || currentVideo.filename) : undefined"
          aria-label="切换当前发布视频">
          <option v-if="!activeVideos.length" value="">暂无可发布视频</option>
          <optgroup v-if="accountPendingVideos.length" label="当前账号 · 待发布">
            <option v-for="video in accountPendingVideos" :key="video.file_key" :value="video.file_key">
              {{ video.product_name || video.filename }}
            </option>
          </optgroup>
          <optgroup v-if="otherPendingVideos.length" label="其他待发布视频">
            <option v-for="video in otherPendingVideos" :key="video.file_key" :value="video.file_key">
              {{ video.product_name || video.filename }}{{ video.matched_account_name ? `（${video.matched_account_name}）` : '' }}
            </option>
          </optgroup>
          <optgroup v-if="publishedVideos.length" label="已发布视频">
            <option v-for="video in publishedVideos" :key="video.file_key" :value="video.file_key">
              [已发] {{ video.product_name || video.filename }}
            </option>
          </optgroup>
        </select>

        <section v-if="currentVideo" class="assistant-section">
          <div class="assistant-video-card">
            <button
              type="button"
              class="assistant-cover"
              :disabled="!currentVideo.cover_url"
              :title="currentVideo.cover_url ? '点击预览 3:4 封面' : '暂无封面'"
              @click="coverPreviewOpen = true">
              <img v-if="currentVideo.cover_url" :src="currentVideo.cover_url" :alt="currentVideo.product_name || currentVideo.filename" />
              <LiveIcon v-else name="video" class="size-5 opacity-45" />
              <span v-if="currentVideo.draft_duration_us">{{ formatPublishDuration(currentVideo.draft_duration_us) }}</span>
            </button>
            <div class="min-w-0 flex-1 space-y-1">
              <div class="flex items-center gap-1.5 min-w-0">
                <strong class="text-sm font-semibold truncate" :title="currentVideo.product_name || currentVideo.filename">
                  {{ currentVideo.product_name || currentVideo.filename }}
                </strong>
                <span class="badge badge-xs badge-soft shrink-0" :class="currentVideo.status === 'published' ? 'badge-success' : 'badge-info'">
                  {{ currentVideo.status === 'published' ? '已发布' : '待发布' }}
                </span>
              </div>
              <div v-if="currentVideo.finecut_version" class="text-xs">精剪 V{{currentVideo.revision}} · {{currentVideo.finecut_angle}}</div>
              <div class="text-[11px] opacity-65 truncate font-mono" :title="currentVideo.path">{{ currentVideo.filename }}</div>
              <div class="text-[11px] opacity-65 flex flex-wrap gap-x-2">
                <span v-if="currentVideo.monitor_name">{{ currentVideo.monitor_name }}</span>
                <span>{{ formatSize(currentVideo.size_bytes) }}</span>
              </div>
              <div class="assistant-quick">
                <button type="button" class="btn btn-xs btn-ghost px-1.5 h-6 min-h-0" @click="revealCurrentVideo">定位</button>
                <button type="button" class="btn btn-xs btn-ghost px-1.5 h-6 min-h-0" @click="copyValue(currentVideo.path, '视频路径')">复制路径</button>
                <button v-if="currentVideo.cover_path" type="button" class="btn btn-xs btn-ghost px-1.5 h-6 min-h-0" @click="copyValue(currentVideo.cover_path, '封面路径')">复制封面</button>
                <button type="button" class="btn btn-xs btn-ghost px-1.5 h-6 min-h-0" @click="copyValue(currentVideo.product_name || currentVideo.filename, '标题')">复制标题</button>
              </div>
            </div>
          </div>
          <button
            type="button"
            class="btn btn-sm btn-primary w-full"
            :disabled="Boolean(actionBusy)"
            @click="handleInjectVideo">
            <LiveIcon name="upload" class="size-4" />
            {{ actionBusy === 'video' ? '选入中…' : '一键选入视频' }}
          </button>
        </section>

        <p v-else class="text-xs opacity-65 m-0">请先在主窗口「抖音发布 → 发布设置 → 导出目录」中添加成片目录并刷新扫描。</p>

        <!-- 挂车商品信息 -->
        <section v-if="currentVideo && currentVideo.product_cart" class="assistant-section" aria-label="挂车商品信息">
          <div class="assistant-section-head">
            <span><LiveIcon name="bag" />挂车商品</span>
            <div class="flex items-center gap-1.5">
              <span
                v-if="currentVideo.product_cart.platform_label"
                class="badge badge-xs badge-soft"
                :class="platformBadgeClass(currentVideo.product_cart.platform)">
                {{ currentVideo.product_cart.platform_label }}
              </span>
              <button
                v-if="currentVideo.product_cart.platform !== 'daduoduo'"
                type="button"
                class="btn btn-ghost btn-xs btn-square h-5 w-5 min-h-0"
                :disabled="resolvingProductLinkKey === currentVideo.file_key"
                title="重新获取最新商品链接"
                aria-label="刷新商品链接"
                @click="refreshProductLink">
                <LiveIcon
                  name="refresh"
                  class="size-3"
                  :class="{ 'animate-spin': resolvingProductLinkKey === currentVideo.file_key }" />
              </button>
            </div>
          </div>
          <div class="assistant-cart-card">
            <div
              v-if="currentVideo.product_cart.matched_title && currentVideo.product_cart.matched_title !== currentVideo.product_name"
              class="text-[11px] opacity-75 truncate"
              :title="currentVideo.product_cart.matched_title">
              {{ currentVideo.product_cart.matched_title }}
            </div>
            <template v-if="currentVideo.product_cart.promotion_url">
              <div class="assistant-cart-id-row">
                <span class="text-[11px] opacity-65 shrink-0">商品链接</span>
                <code
                  class="font-mono text-xs truncate flex-1 min-w-0 select-all"
                  :title="currentVideo.product_cart.promotion_url">
                  {{ currentVideo.product_cart.promotion_url }}
                </code>
              </div>
              <div class="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  class="btn btn-xs btn-soft btn-primary"
                  @click="copyValue(currentVideo.product_cart.promotion_url, '商品链接')">
                  <LiveIcon name="copy" class="size-3" />
                  复制商品链接
                </button>
              </div>
            </template>
            <template v-else-if="currentVideo.product_cart.product_id">
              <div class="assistant-cart-id-row">
                <span class="text-[11px] opacity-65 shrink-0">商品 ID</span>
                <code
                  class="font-mono text-xs truncate flex-1 min-w-0 select-all"
                  :title="currentVideo.product_cart.product_id">
                  {{ currentVideo.product_cart.product_id }}
                </code>
              </div>
              <div class="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  class="btn btn-xs btn-outline border-[var(--app-border)]"
                  @click="copyValue(currentVideo.product_cart.product_id, '商品 ID')">
                  <LiveIcon name="copy" class="size-3" />
                  复制商品 ID
                </button>
              </div>
            </template>
          </div>
        </section>

        <!-- AI 推荐标题与话题 -->
        <section v-if="currentVideo" class="assistant-section" aria-label="推荐标题与话题">
          <div class="assistant-section-head">
            <span><LiveIcon name="sparkles" />推荐标题与话题</span>
            <button
              type="button"
              class="btn btn-xs"
              :class="currentTitleSuggestions.length ? 'btn-ghost' : 'btn-soft btn-primary'"
              :disabled="Boolean(generatingVideoKey)"
              @click="handleGenerateTitleSuggestions(currentTitleSuggestions.length > 0)">
              <span v-if="generatingCurrentTitles" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
              {{ generatingCurrentTitles ? '生成中…' : (currentTitleSuggestions.length ? '重新生成' : 'AI 生成') }}
            </button>
          </div>

          <div v-if="currentTitleSuggestions.length" class="assistant-suggestion-list">
            <article
              v-for="(item, idx) in currentTitleSuggestions"
              :key="`${currentVideo.file_key}-${idx}`"
              class="assistant-suggestion-card">
              <p class="assistant-suggestion-title">{{ item.title }}</p>
              <p v-if="item.body" class="text-xs opacity-75 m-0 leading-relaxed whitespace-pre-wrap">{{ item.body }}</p>
              <div v-if="item.hashtags.length" class="flex flex-wrap gap-1">
                <span
                  v-for="tag in item.hashtags"
                  :key="tag"
                  class="text-xs text-[var(--accent-ink)] break-all">
                  {{ tag }}
                </span>
              </div>
              <div class="flex items-center justify-end gap-1 pt-0.5">
                <button
                  type="button"
                  class="btn btn-xs btn-ghost px-1.5 h-6 min-h-0"
                  @click="copyValue(item.title, '推荐标题')">
                  复制标题
                </button>
                <button
                  type="button"
                  class="btn btn-xs btn-soft btn-primary px-2 h-6 min-h-0"
                  @click="copyValue(formatTitleSuggestionFullText(item), item.body ? '标题、正文与话题' : '标题与话题')">
                  复制全文
                </button>
              </div>
            </article>
          </div>
          <p v-else class="text-[11px] opacity-65 m-0 leading-relaxed">
            点击「AI 生成」，根据商品与口播卖点生成 3 条抖音带货标题与话题。
          </p>
        </section>
      </div>

      <footer v-if="currentVideo" class="assistant-footer">
        <p v-if="currentVideo.status !== 'published'" class="text-xs opacity-70 text-center mb-2">在抖音完成发布后，再更新这条成片的状态。</p>
        <span class="assistant-status-wrap">
          <ConfirmPopover
            v-slot="{ open }"
            :title="currentVideo.status === 'published' ? '确认恢复为待发布？' : '确认标记为已发布？'"
            :message="currentVideo.status === 'published'
              ? `将取消「${currentVideo.product_name || currentVideo.filename}」的已发布状态。`
              : `确认已在右侧完成发布，将「${currentVideo.product_name || currentVideo.filename}」标记为已发布（账号：${currentAccount?.name || '当前账号'}）？`"
            :confirm-label="currentVideo.status === 'published' ? '确认恢复' : '确认已发布'"
            confirm-color="neutral"
            :disabled="actionBusy === 'status'"
            :confirm-action="togglePublishedStatus">
            <button
              type="button"
              class="btn btn-sm btn-outline border-[var(--app-border)] w-full"
              :disabled="actionBusy === 'status'"
              @click="open">
              <LiveIcon name="check" class="size-4" />
              {{ currentVideo.status === 'published' ? '已发布（点击恢复待发）' : '标记已发布' }}
            </button>
          </ConfirmPopover>
        </span>
      </footer>
    </template>

    <!-- 封面预览 -->
    <Transition name="app-modal">
      <dialog v-if="coverPreviewOpen && currentVideo?.cover_url" ref="previewDialog" class="modal" aria-label="3:4 封面预览" @cancel.prevent="coverPreviewOpen = false">
        <section class="modal-box p-4 max-w-[300px]">
          <h2 class="dialog-title"><LiveIcon name="image" />封面预览</h2>
          <img :src="currentVideo.cover_url" :alt="currentVideo.product_name || currentVideo.filename" class="max-h-[62dvh] w-full rounded-lg object-contain" />
          <div class="modal-action mt-3">
            <button v-if="currentVideo.cover_path" type="button" class="btn btn-xs btn-outline border-[var(--app-border)]" @click="copyValue(currentVideo.cover_path, '封面路径')">
              复制封面
            </button>
            <button type="button" class="btn btn-xs" @click="coverPreviewOpen = false">关闭</button>
          </div>
        </section>
        <button type="button" class="modal-backdrop" aria-label="关闭封面预览" @click="coverPreviewOpen = false"></button>
      </dialog>
    </Transition>
  </div>
</template>

<style scoped>
.assistant-shell {
  display: flex;
  flex-direction: column;
  height: 100dvh;
  background: var(--canvas);
  color: var(--text);
  border-right: 1px solid var(--sidebar-border);
  overflow: hidden;
}

.assistant-rail {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  padding: 10px 4px;
}

.assistant-rail-dot {
  width: 10px;
  height: 10px;
  border-radius: 9999px;
}

.assistant-header, .assistant-footer {
  flex: none;
  margin: 0;
  padding: 13px 15px;
  background: var(--card-bg);
}
.assistant-header { border-bottom: 1px solid var(--app-border); }
.assistant-footer { border-top: 1px solid var(--app-border); }
.assistant-account-chip, .assistant-video-card {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 10px;
}
.assistant-account-chip > svg {
  color: var(--account-color, var(--accent-ink));
  width: 32px;
  height: 32px;
  flex: none;
  padding: 7px;
  border-radius: 10px;
  background: color-mix(in srgb, currentColor 12%, transparent);
}
.assistant-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.assistant-body > * { flex: none; }
.assistant-section {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 11px;
  padding: 13px;
  border: 1px solid var(--app-border);
  box-shadow: var(--panel-shadow);
  background: var(--card-bg);
  border-radius: 13px;
}
.assistant-section-head > span { white-space: nowrap; }
.assistant-section-head > span svg { width: 16px; height: 16px; flex: none; }
.assistant-section-head, .assistant-section-head > span {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 5px;
  font-size: 14px;
  font-weight: 600;
}
.assistant-cover {
  position: relative;
  width: min(84px, 28vw);
  aspect-ratio: 3 / 4;
  flex: none;
  overflow: hidden;
  border-radius: 9px;
  background: var(--color-base-200);
  display: grid;
  place-items: center;
}
.assistant-cover img { position: absolute; width: 100%; height: 100%; object-fit: cover; }
.assistant-cover:disabled { opacity: 1; cursor: default; }
.assistant-cover span {
  position: absolute;
  bottom: 5px;
  right: 5px;
  border-radius: 4px;
  padding: 1px 5px;
  font-size: 11px;
  background: #10151fc2;
  color: white;
}
.assistant-quick { display: grid; grid-template-columns: repeat(2, 1fr); gap: 5px; }
.assistant-quick button { background: var(--surface-soft); font-size: 12px; }
.assistant-quick button:hover { color: var(--accent-ink); }
.assistant-cart-card { display: grid; gap: 7px; grid-template-columns: minmax(0, 1fr); }

.assistant-cart-id-row {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.assistant-suggestion-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.assistant-suggestion-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--app-border);
  background: var(--surface-soft);
}

.assistant-suggestion-title {
  margin: 0;
  font-size: 13px;
  font-weight: 500;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.assistant-status-wrap {
  display: flex;
  width: 100%;
}

.assistant-status-wrap :deep(.confirm-popover-anchor) {
  width: 100%;
}
</style>
