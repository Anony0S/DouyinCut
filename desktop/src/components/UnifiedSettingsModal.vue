<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useSessionStore, type SettingsSectionId } from '../stores/session'
import { provideOverlayPortal, useOverlayEntry } from '../composables/useOverlayStack'
import LiveIcon from './live/LiveIcon.vue'
import LocalSettingsView from '../views/LocalSettingsView.vue'
import SettingsView from '../views/SettingsView.vue'

declare const __APP_VERSION__: string
const appVersion = typeof __APP_VERSION__ === 'string' ? __APP_VERSION__ : '0.0.0'

type LocalSectionId = 'appearance' | 'window' | 'jianying' | 'storage' | 'update'
type CloudSectionId = 'model-providers' | 'model-assignments' | 'finecut' | 'oss' | 'douyin' | 'product-platform'

type SettingsNavItem = {
  id: SettingsSectionId
  label: string
  subtitle: string
  icon: string
  group: 'local' | 'cloud' | 'account' | 'footer'
  keywords: string
}

const NAV_ITEMS: readonly SettingsNavItem[] = [
  {
    id: 'appearance',
    label: '外观与显示',
    subtitle: '更改主题、主题色、窗口背景与卡片透明度，应用内所有窗口同步更新。',
    icon: 'sun',
    group: 'local',
    keywords: '外观 显示 主题 浅色 深色 暗色 主题色 颜色 透明度 背景 图片 灵动岛 动态任务栏',
  },
  {
    id: 'window',
    label: '窗口与启动',
    subtitle: '管理关闭窗口行为、托盘驻留、任务栏图标与启动偏好。',
    icon: 'window',
    group: 'local',
    keywords: '窗口 启动 关闭 托盘 最小化 后台 动态任务栏 悬浮窗',
  },
  {
    id: 'jianying',
    label: '剪映设置',
    subtitle: '配置剪映专业版草稿写入目录，并调整新建草稿的默认文字轨样式。',
    icon: 'sliders',
    group: 'local',
    keywords: '剪映 草稿 目录 字幕 字体 颜色 样式 花字 位置 大小',
  },
  {
    id: 'storage',
    label: '存储与目录',
    subtitle: '管理工作数据目录位置，查看各类业务文件占用并按时间安全清理。',
    icon: 'folder',
    group: 'local',
    keywords: '存储 目录 工作目录 空间 清理 缓存 视频 原片 过期 数据',
  },
  {
    id: 'model-providers',
    label: '模型服务商',
    subtitle: '管理官方 API、第三方聚合与本机反代，一键拉取并启用可用模型。',
    icon: 'server',
    group: 'cloud',
    keywords: '模型 服务商 provider openai dashscope 百炼 deepseek openrouter base url api key 密钥 反代 拉取',
  },
  {
    id: 'model-assignments',
    label: '默认模型',
    subtitle: '为粗剪决策、智能精剪、语音识别、封面生图与发布标题分配默认模型及超时并发。',
    icon: 'sparkles',
    group: 'cloud',
    keywords: '默认 模型 分配 粗剪 精剪 语音 识别 asr 封面 生图 标题 超时 并发 切换',
  },
  {
    id: 'finecut',
    label: '智能精剪',
    subtitle: '配置后台直剪默认参数、AI 封面重绘开关、Skills 与本地背景音乐目录。',
    icon: 'video',
    group: 'cloud',
    keywords: '智能精剪 精剪 agent skills 音乐 曲库 目录 bgm 配乐 封面',
  },
  {
    id: 'oss',
    label: 'OSS 存储',
    subtitle: '配置阿里云 OSS Bucket 与访问凭据，供大文件音频转写与云端识别使用。',
    icon: 'database',
    group: 'cloud',
    keywords: 'oss 对象存储 阿里云 bucket endpoint accesskey 凭据',
  },
  {
    id: 'douyin',
    label: '抖音登录',
    subtitle: '管理直播监控使用的抖音登录凭据，支持扫码登录或手动更新 Cookie。',
    icon: 'qrcode',
    group: 'account',
    keywords: '抖音 登录 扫码 cookie 直播 监控 账号',
  },
  {
    id: 'product-platform',
    label: '商品平台',
    subtitle: '管理星斗、达多多与星动力商品查询及橱窗同步登录状态。',
    icon: 'store',
    group: 'account',
    keywords: '商品 平台 星斗 达多多 星动力 橱窗 选品 短信 登录 达人',
  },
  {
    id: 'update',
    label: '软件更新',
    subtitle: '检查并安装 DouyinCut 正式版更新，保留现有项目与配置。',
    icon: 'download',
    group: 'footer',
    keywords: '更新 升级 新版本 release 安装 检查更新',
  },
  {
    id: 'about',
    label: '关于与状态',
    subtitle: '查看当前版本、本地服务连接状态、数据安全与常用快捷键。',
    icon: 'info',
    group: 'footer',
    keywords: '关于 版本 状态 连接 本地服务 快捷键 凭据 安全',
  },
] as const

const LOCAL_SET = new Set<string>(['appearance', 'window', 'jianying', 'storage', 'update'])
const CLOUD_SET = new Set<string>(['model-providers', 'model-assignments', 'finecut', 'oss', 'douyin', 'product-platform'])

const GROUP_LABELS: { id: 'local' | 'cloud' | 'account'; title: string }[] = [
  { id: 'local', title: '通用与本地' },
  { id: 'cloud', title: '模型与云端' },
  { id: 'account', title: '账号与平台' },
]

const session = useSessionStore()
const { connected, busy, settingsModalOpen, settingsSection, skillsManagerOpen, hasUpdateAvailable } = storeToRefs(session)

const searchInput = ref<HTMLInputElement | null>(null)
const contentBody = ref<HTMLElement | null>(null)
const searchQuery = ref('')
const localMounted = ref(false)
const cloudMounted = ref(false)
const confirmDiscard = ref(false)
const reconnecting = ref(false)
const wasSuspendedByChild = ref(false)

type CloudMetaMap = Partial<Record<CloudSectionId, { status: 'ready' | 'partial' | 'empty'; dirty: boolean }>>
const cloudMeta = ref<CloudMetaMap>({})
const subtitleDirty = ref(false)

const localViewRef = ref<InstanceType<typeof LocalSettingsView> | null>(null)
const cloudViewRef = ref<InstanceType<typeof SettingsView> | null>(null)

const isLocalSection = computed(() => LOCAL_SET.has(settingsSection.value))
const isCloudSection = computed(() => CLOUD_SET.has(settingsSection.value))
const activeLocalSection = computed<LocalSectionId>(() =>
  isLocalSection.value ? (settingsSection.value as LocalSectionId) : 'appearance',
)
const activeCloudSection = computed<CloudSectionId>(() =>
  isCloudSection.value ? (settingsSection.value as CloudSectionId) : 'model-providers',
)

const currentItem = computed(() =>
  NAV_ITEMS.find((item) => item.id === settingsSection.value) || NAV_ITEMS[0],
)

const normalizedQuery = computed(() => searchQuery.value.trim().toLowerCase())

function matchesQuery(item: SettingsNavItem, q: string) {
  if (!q) return true
  const hay = `${item.label} ${item.subtitle} ${item.keywords}`.toLowerCase()
  return q.split(/\s+/).every((part) => hay.includes(part))
}

const filteredGroups = computed(() => {
  const q = normalizedQuery.value
  return GROUP_LABELS.map((group) => ({
    ...group,
    items: NAV_ITEMS.filter((item) => item.group === group.id && matchesQuery(item, q)),
  })).filter((group) => group.items.length > 0)
})

const filteredFooterItems = computed(() => {
  const q = normalizedQuery.value
  return NAV_ITEMS.filter((item) => item.group === 'footer' && matchesQuery(item, q))
})

const flatFilteredItems = computed(() => [
  ...filteredGroups.value.flatMap((g) => g.items),
  ...filteredFooterItems.value,
])

const hasUnsaved = computed(() => {
  const cloudDirty = Boolean(cloudViewRef.value?.hasUnsavedChanges)
  const localDirty = Boolean(localViewRef.value?.hasUnsavedChanges) || subtitleDirty.value
  return cloudDirty || localDirty
})

function syncMountedPanels(section: SettingsSectionId) {
  if (LOCAL_SET.has(section)) localMounted.value = true
  if (CLOUD_SET.has(section)) cloudMounted.value = true
}

watch(
  [settingsModalOpen, settingsSection],
  ([open, section]) => {
    if (!open) {
      confirmDiscard.value = false
      searchQuery.value = ''
      localMounted.value = false
      cloudMounted.value = false
      wasSuspendedByChild.value = false
      return
    }
    syncMountedPanels(section)
    void nextTick(() => {
      if (contentBody.value) contentBody.value.scrollTop = 0
    })
  },
  { immediate: true },
)

watch(skillsManagerOpen, (open) => {
  if (open && settingsModalOpen.value) {
    wasSuspendedByChild.value = true
  }
})

function selectSection(id: SettingsSectionId) {
  settingsSection.value = id
  syncMountedPanels(id)
}

function jumpFirstSearchMatch() {
  const first = flatFilteredItems.value[0]
  if (first) selectSection(first.id)
}

function requestClose() {
  if (busy.value) return
  if (hasUnsaved.value && !confirmDiscard.value) {
    confirmDiscard.value = true
    return
  }
  confirmDiscard.value = false
  session.closeSettings()
}

function discardAndClose() {
  confirmDiscard.value = false
  session.closeSettings()
}

async function retryConnect() {
  if (reconnecting.value) return
  reconnecting.value = true
  try {
    await session.connect()
    if (connected.value) session.message = '本地服务已重新连接'
  } catch (cause) {
    session.report(cause)
  } finally {
    reconnecting.value = false
  }
}

const activeCloudMeta = computed(() => {
  if (!isCloudSection.value || settingsSection.value === 'product-platform') return null
  return cloudMeta.value[settingsSection.value as CloudSectionId] || null
})

function cloudStatusLabel(status: 'ready' | 'partial' | 'empty') {
  if (status === 'ready') return '已配置'
  if (status === 'partial') return '未完整配置'
  return '未配置'
}

function cloudStatusBadgeClass(status: 'ready' | 'partial' | 'empty') {
  if (status === 'ready') return 'ui-badge-success'
  if (status === 'partial') return 'ui-badge-warning'
  return 'ui-badge-neutral'
}

function dotFor(id: SettingsSectionId): { cls: string; title: string } | null {
  if (id === 'jianying' && subtitleDirty.value) {
    return { cls: 'bg-warning', title: '字幕样式有未保存的更改' }
  }
  if (id === 'update' && hasUpdateAvailable.value) {
    return { cls: 'bg-primary', title: '发现新版本' }
  }
  if (id === 'about' && !connected.value) {
    return { cls: 'bg-warning', title: '本地服务未连接' }
  }
  if (CLOUD_SET.has(id)) {
    const meta = cloudMeta.value[id as CloudSectionId]
    if (!meta) return null
    if (meta.dirty) return { cls: 'bg-primary', title: '有未保存的更改' }
    if (meta.status === 'ready') return { cls: 'bg-success', title: '已配置' }
    if (meta.status === 'partial') return { cls: 'bg-warning', title: '未完整配置' }
  }
  return null
}

const modalBoxRef = ref<HTMLElement | null>(null)
const portalHost = provideOverlayPortal()

useOverlayEntry(
  () => settingsModalOpen.value && !skillsManagerOpen.value,
  {
    kind: 'dialog',
    lockScroll: true,
    restoreFocus: true,
    container: () => modalBoxRef.value,
    onEscape: () => {
      if (confirmDiscard.value) {
        confirmDiscard.value = false
        return true
      }
      if (document.activeElement === searchInput.value && searchQuery.value) {
        searchQuery.value = ''
        return true
      }
      requestClose()
      return true
    },
  },
)

function onModalKeydown(event: KeyboardEvent) {
  if (!settingsModalOpen.value || skillsManagerOpen.value) return
  if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'f') {
    event.preventDefault()
    searchInput.value?.focus()
    searchInput.value?.select()
  }
}

onMounted(() => {
  window.addEventListener('keydown', onModalKeydown)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onModalKeydown)
})

defineExpose({ requestClose })
</script>

<template>
  <Transition name="ui-modal">
    <div
      v-if="settingsModalOpen"
      class="ui-modal-root unified-settings-modal"
      :class="{
        'is-suspended': skillsManagerOpen,
        'is-resumed': !skillsManagerOpen && wasSuspendedByChild,
      }"
      :aria-hidden="skillsManagerOpen || undefined"
      role="presentation"
    >
      <button class="ui-modal-scrim" type="button" aria-label="关闭设置弹窗" @click="requestClose"></button>
      <section
        ref="modalBoxRef"
        class="ui-modal-box unified-settings-box"
        role="dialog"
        aria-modal="true"
        aria-labelledby="unified-settings-title"
      >
        <aside class="usm-sidebar" aria-label="设置分类">
          <div class="usm-sidebar-top">
            <h2 id="unified-settings-title" class="usm-title">设置</h2>
            <div class="usm-search">
              <LiveIcon name="search" />
              <input
                ref="searchInput"
                v-model="searchQuery"
                type="search"
                autocomplete="off"
                placeholder="搜索设置"
                aria-label="搜索设置"
                @keydown.enter.prevent="jumpFirstSearchMatch"
              />
              <button
                v-if="searchQuery"
                type="button"
                class="usm-search-clear"
                aria-label="清空搜索"
                @click="searchQuery = ''"
              >
                <LiveIcon name="close" />
              </button>
              <kbd v-else class="usm-kbd" aria-hidden="true">Ctrl+F</kbd>
            </div>
          </div>

          <div class="usm-nav-scroll">
            <template v-if="flatFilteredItems.length">
              <div v-for="group in filteredGroups" :key="group.id" class="usm-group">
                <div class="usm-group-label">{{ group.title }}</div>
                <button
                  v-for="item in group.items"
                  :key="item.id"
                  type="button"
                  class="usm-nav-item"
                  :class="{ active: settingsSection === item.id }"
                  :aria-current="settingsSection === item.id ? 'page' : undefined"
                  @click="selectSection(item.id)"
                >
                  <LiveIcon :name="item.icon" />
                  <span class="usm-nav-label">{{ item.label }}</span>
                  <span
                    v-if="dotFor(item.id)"
                    class="usm-nav-dot"
                    :class="dotFor(item.id)!.cls"
                    :title="dotFor(item.id)!.title"
                    aria-hidden="true"
                  ></span>
                </button>
              </div>
            </template>
            <div v-else class="usm-empty-search">
              未找到匹配的设置项
            </div>
          </div>

          <div v-if="filteredFooterItems.length" class="usm-sidebar-footer">
            <button
              v-for="item in filteredFooterItems"
              :key="item.id"
              type="button"
              class="usm-nav-item"
              :class="{ active: settingsSection === item.id }"
              :aria-current="settingsSection === item.id ? 'page' : undefined"
              @click="selectSection(item.id)"
            >
              <LiveIcon :name="item.icon" />
              <span class="usm-nav-label">{{ item.label }}</span>
              <span
                v-if="dotFor(item.id)"
                class="usm-nav-dot"
                :class="dotFor(item.id)!.cls"
                :title="dotFor(item.id)!.title"
                aria-hidden="true"
              ></span>
            </button>
          </div>
        </aside>

        <div class="usm-main">
          <header class="usm-main-header">
            <div class="min-w-0">
              <h3 class="usm-section-title">{{ currentItem.label }}</h3>
              <p class="usm-section-subtitle">{{ currentItem.subtitle }}</p>
            </div>
            <div class="flex shrink-0 items-center gap-2">
              <span v-if="activeCloudMeta?.dirty" class="ui-badge ui-badge-accent">未保存</span>
              <span
                v-if="activeCloudMeta"
                class="ui-badge"
                :class="cloudStatusBadgeClass(activeCloudMeta.status)"
              >
                {{ cloudStatusLabel(activeCloudMeta.status) }}
              </span>
              <span
                v-if="isCloudSection"
                class="usm-security-chip"
                title="模型密钥、OSS 凭据与平台令牌均保存在本机 Windows 凭据管理器"
              >
                <LiveIcon name="shield" />
                <span>本地加密</span>
              </span>
              <button
                type="button"
                class="ui-btn ui-btn-ghost ui-btn-sm ui-btn-icon"
                aria-label="关闭设置"
                title="关闭设置 (Esc)"
                :disabled="busy"
                @click="requestClose"
              >
                <LiveIcon name="close" />
              </button>
            </div>
          </header>

          <div ref="contentBody" class="usm-main-body">
            <LocalSettingsView
              v-if="localMounted"
              v-show="isLocalSection"
              ref="localViewRef"
              embedded
              :section="activeLocalSection"
              @subtitle-dirty="subtitleDirty = $event"
              @update-available="session.hasUpdateAvailable = $event"
            />
            <SettingsView
              v-if="cloudMounted"
              v-show="isCloudSection"
              ref="cloudViewRef"
              embedded
              :section="activeCloudSection"
              :platform="session.settingsPlatform"
              @meta-change="cloudMeta = $event"
              @navigate-section="selectSection($event)"
            />

            <section v-if="settingsSection === 'about'" class="usm-about-stack">
              <div class="settings-card usm-about-card">
                <div class="usm-about-brand">
                  <span class="brand-icon" aria-hidden="true">
                    <svg viewBox="0 0 32 32" fill="currentColor">
                      <path fill-rule="evenodd" d="M6 5h8a11 11 0 0 1 0 22H6v-8l4-2v6h4a7 7 0 0 0 0-14h-4v5l-4 2z" />
                      <path d="M13 12.5 19 16l-6 3.5z" />
                    </svg>
                  </span>
                  <div class="min-w-0 flex-1">
                    <div class="flex items-center gap-2 flex-wrap">
                      <h4 class="usm-about-name">DouyinCut</h4>
                      <span class="ui-badge ui-badge-accent font-mono">v{{ appVersion }}</span>
                    </div>
                    <p class="usm-about-desc">服装直播切片、ASR 粗剪、AI 精剪与剪映工程协作工作台</p>
                  </div>
                  <button
                    type="button"
                    class="ui-btn ui-btn-secondary ui-btn-sm"
                    @click="selectSection('update')"
                  >
                    <LiveIcon name="download" />检查更新
                  </button>
                </div>

                <ul class="ui-list usm-about-list">
                  <li class="usm-about-row">
                    <div>
                      <strong>本地后端服务</strong>
                      <p>管理视频导入、FFmpeg 媒体处理、任务调度与本机项目库。</p>
                    </div>
                    <div class="flex items-center gap-2">
                      <span
                        class="usm-status-pill"
                        :class="connected ? 'is-online' : 'is-offline'"
                      >
                        <span class="usm-status-dot" aria-hidden="true"></span>
                        {{ connected ? '已连接' : '未连接' }}
                      </span>
                      <button
                        v-if="!connected"
                        type="button"
                        class="ui-btn ui-btn-primary ui-btn-xs"
                        :disabled="reconnecting"
                        @click="retryConnect"
                      >
                        {{ reconnecting ? '连接中…' : '重新连接' }}
                      </button>
                    </div>
                  </li>

                  <li class="usm-about-row">
                    <div>
                      <strong>凭据与数据边界</strong>
                      <p>模型密钥、OSS 凭据与平台令牌保存在 Windows 凭据管理器，视频原件与项目库留在本机工作目录。</p>
                    </div>
                    <span class="usm-security-chip">
                      <LiveIcon name="shield" />
                      <span>本机加密</span>
                    </span>
                  </li>

                  <li class="usm-about-row">
                    <div>
                      <strong>设置快捷键</strong>
                      <p>任意页面随时打开设置，不中断当前预览、草稿或后台任务。</p>
                    </div>
                    <div class="flex items-center gap-2 text-xs text-base-content/70">
                      <kbd class="ui-kbd ui-kbd-xs">Ctrl</kbd>+<kbd class="ui-kbd ui-kbd-xs">,</kbd>
                      <span>打开 / 关闭</span>
                      <span class="opacity-40">·</span>
                      <kbd class="ui-kbd ui-kbd-xs">Ctrl</kbd>+<kbd class="ui-kbd ui-kbd-xs">F</kbd>
                      <span>搜索</span>
                    </div>
                  </li>
                </ul>
              </div>
            </section>
          </div>

          <Transition name="app-popover">
            <div v-if="confirmDiscard" class="usm-discard-overlay" role="alertdialog" aria-modal="true" aria-labelledby="usm-discard-title">
              <div class="usm-discard-card">
                <h4 id="usm-discard-title"><LiveIcon name="alert" />有未保存的设置修改</h4>
                <p>当前设置的更改尚未保存，直接关闭将放弃这些未保存内容。</p>
                <div class="usm-discard-actions">
                  <button type="button" class="ui-btn ui-btn-primary ui-btn-sm" @click="confirmDiscard = false">继续编辑</button>
                  <button type="button" class="ui-btn ui-btn-ghost-danger ui-btn-sm" @click="discardAndClose">放弃并关闭</button>
                </div>
              </div>
            </div>
          </Transition>
        </div>
      </section>
      <div ref="portalHost" class="ui-overlay-portal-host"></div>
    </div>
  </Transition>
</template>

<style scoped>
.unified-settings-modal {
  z-index: 90;
}

.unified-settings-modal.is-suspended {
  pointer-events: none;
}

.unified-settings-modal.is-suspended > .ui-modal-scrim {
  opacity: 0;
  transition: opacity 150ms var(--overlay-ease);
}

.unified-settings-modal.is-resumed > .ui-modal-scrim {
  opacity: 1;
  transition: opacity 180ms var(--overlay-ease);
}

.unified-settings-modal > .ui-modal-box.unified-settings-box {
  width: min(1080px, calc(100vw - 48px));
  max-width: 1080px;
  height: min(clamp(620px, 86dvh, 1080px), calc(100dvh - var(--titlebar-height) - 48px));
  max-height: calc(100dvh - var(--titlebar-height) - 40px);
  padding: 0;
  display: grid;
  grid-template-columns: 236px minmax(0, 1fr);
  overflow: hidden;
}

.unified-settings-modal.is-suspended > .ui-modal-box.unified-settings-box {
  animation: none;
  opacity: 0;
  transform: translate3d(0, 8px, 0) scale(.978);
  pointer-events: none;
  will-change: transform, opacity;
  transition: opacity 140ms ease-in, transform 140ms var(--overlay-ease);
}

.unified-settings-modal.is-resumed > .ui-modal-box.unified-settings-box {
  animation: none;
  opacity: 1;
  transform: none;
  transition: opacity 190ms ease-out 50ms, transform 210ms var(--overlay-ease) 50ms;
}

@media (prefers-reduced-motion: reduce) {
  .unified-settings-modal.is-suspended > .ui-modal-scrim,
  .unified-settings-modal.is-resumed > .ui-modal-scrim,
  .unified-settings-modal.is-suspended > .ui-modal-box.unified-settings-box,
  .unified-settings-modal.is-resumed > .ui-modal-box.unified-settings-box {
    transition: none;
    transform: none;
  }
}

.usm-sidebar {
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: transparent;
  border-right: 1px solid var(--app-border);
}

.usm-sidebar-top {
  padding: 16px 12px 10px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  flex: none;
}

.usm-title {
  margin: 0;
  padding: 0 6px;
  font-size: 15px;
  font-weight: 650;
  color: var(--text);
}

.usm-search {
  position: relative;
  display: flex;
  align-items: center;
  gap: 6px;
  height: 36px;
  padding: 0 8px 0 9px;
  border-radius: 9px;
  border: 1px solid var(--app-border);
  background: color-mix(in oklab, var(--color-base-100) 82%, transparent);
  color: var(--text-muted);
  transition: border-color 140ms ease, background-color 140ms ease;
}

.usm-search:focus-within {
  border-color: var(--color-primary);
  background: var(--color-base-100);
}

.usm-search > .live-icon {
  width: 14px;
  height: 14px;
  flex: none;
}

.usm-search input {
  flex: 1;
  min-width: 0;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--text);
  font-size: 12.5px;
  outline: none;
}

.usm-search input::-webkit-search-cancel-button {
  display: none;
}

.usm-search input::placeholder {
  color: var(--text-muted);
}

.usm-search-clear {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
}

.usm-search-clear:hover {
  color: var(--text);
  background: var(--surface-secondary);
}

.usm-search-clear .live-icon {
  width: 12px;
  height: 12px;
}

.usm-kbd {
  flex: none;
  font-size: 10px;
  font-family: inherit;
  color: var(--text-muted);
  opacity: 0.72;
  padding: 1px 4px;
  border-radius: 4px;
  background: var(--surface-secondary);
}

.usm-nav-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 2px 10px 10px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.usm-group {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.usm-group-label {
  padding: 6px 8px 3px;
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
  letter-spacing: 0.02em;
}

.usm-sidebar-footer {
  flex: none;
  padding: 8px 10px 10px;
  border-top: 1px solid var(--app-border);
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.usm-nav-item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 9px;
  height: 34px;
  padding: 0 9px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--text-secondary);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
  transition: background-color 140ms ease, color 140ms ease;
}

.usm-nav-item:hover:not(.active) {
  background: var(--navigation-hover);
  color: var(--text);
}

.usm-nav-item.active {
  background: var(--accent-tint);
  color: var(--accent-ink);
  font-weight: 600;
  box-shadow: inset 0 0 0 1px var(--accent-border);
}

.usm-nav-item .live-icon {
  width: 15px;
  height: 15px;
  flex: none;
  opacity: 0.85;
}

.usm-nav-item.active .live-icon {
  opacity: 1;
}

.usm-nav-label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.usm-nav-dot {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 999px;
}

.usm-empty-search {
  padding: 28px 12px;
  text-align: center;
  font-size: 12.5px;
  color: var(--text-muted);
}

.usm-main {
  position: relative;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: transparent;
}

.usm-main-header {
  flex: none;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
  padding: 16px 22px 13px;
  border-bottom: 1px solid var(--app-border);
}

.usm-section-title {
  margin: 0;
  font-size: 18px;
  font-weight: 650;
  line-height: 1.3;
  color: var(--text);
}

.usm-section-subtitle {
  margin: 3px 0 0;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--text-muted);
}

.usm-security-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 9px;
  border-radius: 999px;
  border: 1px solid var(--app-border);
  background: var(--color-base-100);
  color: var(--text-secondary);
  font-size: 11.5px;
  white-space: nowrap;
}

.usm-security-chip .live-icon {
  width: 13px;
  height: 13px;
  color: var(--color-success);
}

.usm-main-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 18px 22px 24px;
}

.usm-main-body :deep(.is-embedded .settings-card) {
  border-radius: 14px;
  box-shadow: none;
}

.usm-main-body :deep(.is-embedded .settings-card-header) {
  display: none;
}

.usm-about-stack {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.usm-about-brand {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 18px 22px;
  border-bottom: 1px solid var(--app-border);
  background: linear-gradient(110deg, color-mix(in oklab, var(--accent-tint) 42%, transparent), transparent);
}

.usm-about-name {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  color: var(--text);
}

.usm-about-desc {
  margin: 3px 0 0;
  font-size: 12.5px;
  color: var(--text-muted);
}

.usm-about-list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.usm-about-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 15px 22px;
  border-bottom: 1px solid var(--app-border);
}

.usm-about-row:last-child {
  border-bottom: 0;
}

.usm-about-row strong {
  display: block;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text);
}

.usm-about-row p {
  margin: 3px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-muted);
}

.usm-status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 550;
  white-space: nowrap;
}

.usm-status-pill.is-online {
  background: color-mix(in oklab, var(--color-success) 14%, transparent);
  color: var(--color-success);
}

.usm-status-pill.is-offline {
  background: color-mix(in oklab, var(--color-warning) 16%, transparent);
  color: var(--color-warning);
}

.usm-status-dot {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  background: currentColor;
}

.usm-discard-overlay {
  position: absolute;
  inset: 0;
  z-index: 20;
  display: grid;
  place-items: center;
  padding: 20px;
  background: color-mix(in oklab, var(--color-base-100) 86%, transparent);
}

.usm-discard-card {
  width: min(380px, 100%);
  padding: 18px 20px;
  border-radius: 14px;
  border: 1px solid var(--app-border);
  background: var(--overlay-surface);
  box-shadow: var(--overlay-shadow);
}

.usm-discard-card h4 {
  margin: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
  font-weight: 650;
  color: var(--text);
}

.usm-discard-card h4 .live-icon {
  width: 18px;
  height: 18px;
  color: var(--color-warning);
}

.usm-discard-card p {
  margin: 8px 0 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--text-secondary);
}

.usm-discard-actions {
  margin-top: 16px;
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

@media (max-width: 760px) {
  .unified-settings-box {
    grid-template-columns: 188px minmax(0, 1fr);
    width: calc(100vw - 16px);
    height: calc(100dvh - var(--titlebar-height) - 20px);
  }
  .usm-main-header,
  .usm-main-body {
    padding-inline: 14px;
  }
}
</style>
