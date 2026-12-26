<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useSessionStore } from '../stores/session'
import { provideOverlayPortal, useOverlayEntry } from '../composables/useOverlayStack'
import LiveIcon from './live/LiveIcon.vue'
import ConfirmPopover from './ConfirmPopover.vue'
import {
  ACCOUNT_COLOR_PALETTE,
  hasNativePublishBridge,
  pickPublishFolder,
  publishApi,
  resetDouyinCreatorProfile,
  type PublishAccount,
  type PublishFolder,
  type PublishMonitorOption,
  type PublishVideo,
} from '../services/publish'

type Tab = 'accounts' | 'folders'
const props = defineProps<{
  initialTab: Tab
  accounts: PublishAccount[]
  monitors: PublishMonitorOption[]
  folders: PublishFolder[]
  videos: PublishVideo[]
  selectedAccount: (video: PublishVideo) => string
  reload: (silent: boolean) => Promise<void>
}>()
const emit = defineEmits<{ close: []; open: [account: PublishAccount] }>()
const session = useSessionStore()
const nativeSupported = hasNativePublishBridge()
const panel = ref<HTMLElement | null>(null)
const portalHost = provideOverlayPortal()
const tab = ref(props.initialTab)
const editing = ref(false)
const savingAccount = ref(false)
const savingFolder = ref(false)
const editingAccountId = ref<string | null>(null)
const currentAccount = computed(() => props.accounts.find(item => item.id === editingAccountId.value))
const accountForm = reactive<{ name: string; monitor_ids: string[]; color: string }>({
  name: '',
  monitor_ids: [],
  color: ACCOUNT_COLOR_PALETTE[0].value,
})
const accountFormError = ref('')

const editingFolderId = ref<string | null>(null)
const currentFolder = computed(() => props.folders.find(item => item.id === editingFolderId.value))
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

useOverlayEntry(() => true, {
  kind: 'drawer',
  lockScroll: true,
  restoreFocus: true,
  container: () => panel.value,
  onEscape: () => {
    emit('close')
    return true
  },
})

function switchTab(next: Tab) {
  tab.value = next
  resetAccountForm()
  resetFolderForm()
  editing.value = next === 'accounts' ? !props.accounts.length : !props.folders.length
}

onMounted(() => {
  switchTab(props.initialTab)
  panel.value?.focus()
})

function nextUnusedColor(): string {
  const counts = new Map<string, number>(ACCOUNT_COLOR_PALETTE.map(item => [item.value, 0]))
  for (const account of props.accounts) {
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

function resetAccountForm() {
  editingAccountId.value = null
  accountForm.name = ''
  accountForm.monitor_ids = []
  accountForm.color = nextUnusedColor()
  accountFormError.value = ''
}

function startEditAccount(account: PublishAccount) {
  editing.value = true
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
    editing.value = false
    await props.reload(true)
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
    editing.value = false
    await props.reload(true)
    session.message = `已删除抖音账号「${account.name}」`
  } catch (cause) {
    session.report(cause)
  }
}

// 导出目录
function resetFolderForm() {
  editingFolderId.value = null
  folderForm.path = ''
  folderForm.name = ''
  folderForm.default_monitor_id = ''
  folderForm.default_account_id = ''
  folderFormError.value = ''
}

function startEditFolder(folder: PublishFolder) {
  editing.value = true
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
    editing.value = false
    await props.reload(true)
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
    editing.value = false
    await props.reload(true)
    session.message = `已移除导出目录「${folder.name}」（磁盘文件已保留）`
  } catch (cause) {
    session.report(cause)
  }
}


</script>

<template>
  <div class="settings-shade" @click.self="emit('close')">
    <section ref="panel" class="settings-panel" tabindex="-1" role="dialog" aria-modal="true" aria-label="发布设置">
      <div class="drawer-head">
        <div class="flex items-center justify-between">
          <h2 class="text-lg font-semibold">发布设置</h2>
          <button type="button" class="ui-btn ui-btn-ghost ui-btn-sm ui-btn-icon" aria-label="关闭设置" @click="emit('close')"><LiveIcon name="close" /></button>
        </div>
        <div class="publish-tabs" role="group" aria-label="设置分类">
          <button :disabled="savingAccount || savingFolder" :aria-pressed="tab === 'accounts'" @click="switchTab('accounts')">
            管理账号 <span>{{ accounts.length }}</span>
          </button>
          <button :disabled="savingAccount || savingFolder" :aria-pressed="tab === 'folders'" @click="switchTab('folders')">
            导出目录 <span>{{ folders.length }}</span>
          </button>
        </div>
      </div>
      <div :key="tab + editing" class="drawer-body">
        <template v-if="!editing">
          <div class="flex items-center justify-between">
            <h3 class="font-semibold">{{ tab === 'accounts' ? '抖音发布账号' : '剪映成片目录' }}</h3>
            <button type="button" class="ui-btn ui-btn-primary ui-btn-sm" @click="editing = true">
              <LiveIcon name="plus" />{{ tab === 'accounts' ? '添加账号' : '添加目录' }}
            </button>
          </div>
          <p class="description">{{ tab === 'accounts'
            ? '绑定直播间后，优先按来源主播匹配账号。各账号的登录状态相互独立。'
            : '刷新时扫描以下文件夹及最多 3 层子目录。移除目录会保留磁盘文件。' }}</p>
          <template v-if="tab === 'accounts'">
            <article v-for="account in accounts" :key="account.id" :style="{ '--identity': account.color }">
              <div class="identity">
                <LiveIcon name="person" />
                <div class="flex-1 min-w-0">
                  <h3>{{ account.name }}</h3>
                  <p>{{ account.monitor_names.join('、') || '未绑定直播间' }}</p>
                </div>
                <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" @click="startEditAccount(account)">编辑</button>
              </div>
              <div class="manage-actions">
                <span class="mr-auto">{{ videos.filter(v => v.status === 'pending' && selectedAccount(v) === account.id).length }} 条待发布</span>
                <button type="button" class="ui-btn ui-btn-soft ui-btn-xs" :disabled="!nativeSupported" @click="emit('open', account)">
                  <LiveIcon name="external" />打开发布页
                </button>
              </div>
            </article>
          </template>
          <template v-else>
            <article v-for="folder in folders" :key="folder.id">
              <div class="identity">
                <LiveIcon name="folder" />
                <div class="flex-1 min-w-0">
                  <h3>{{ folder.name }} <span v-if="!folder.exists" class="ui-badge ui-badge-warning ui-badge-xs">无法访问</span></h3>
                  <p>{{ folder.path }}</p>
                </div>
                <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" @click="startEditFolder(folder)">编辑</button>
              </div>
              <div class="manage-actions">
                <span class="mr-auto">{{ folder.default_account_name || '无默认账号' }} · {{ folder.default_monitor_name || '无默认主播' }}</span>
                <span class="shrink-0">{{ folder.exists ? folder.video_count + ' 条成片' : '未扫描' }}</span>
              </div>
            </article>
          </template>
        </template>
        <form v-else-if="tab === 'accounts'" class="space-y-4" autocomplete="off" @submit.prevent="saveAccount">
          <div class="flex items-center justify-between gap-2">
            <strong class="text-sm">{{ editingAccountId ? '编辑抖音账号' : '添加抖音账号' }}</strong>
            <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" :disabled="savingAccount" @click="resetAccountForm(); editing = false">取消</button>
          </div>
          <div>
            <label for="publish-account-name" class="mt-0! mb-1.5">账号备注名</label>
            <input
              id="publish-account-name"
              v-model="accountForm.name"
              type="text"
              class="ui-input ui-input-sm"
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
                  class="ui-checkbox ui-checkbox-xs"
                  :checked="accountForm.monitor_ids.includes(monitor.id)"
                  @change="toggleAccountMonitor(monitor.id)" />
                <span>{{ monitor.name }}</span>
              </label>
            </div>
            <p v-else class="text-xs opacity-60 m-0">暂无直播间，可先在「直播监控」添加直播间，或直接按导出文件夹绑定账号。</p>
          </div>
          <p v-if="accountFormError" class="text-xs text-error m-0" role="alert">{{ accountFormError }}</p>
          <div class="manage-actions justify-end">
            <div v-if="currentAccount" class="flex gap-1 mr-auto">
              <ConfirmPopover
                v-if="nativeSupported"
                v-slot="{ open }"
                title="清空该账号登录态？"
                :message="`将关闭「${currentAccount.name}」的创作者窗口并清理本地浏览器缓存，下次打开需重新扫码登录。`"
                confirm-label="确认清空"
                confirm-color="neutral"
                :confirm-action="() => clearAccountLogin(currentAccount!)">
                <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" @click="open">清空登录</button>
              </ConfirmPopover>
              <ConfirmPopover
                v-slot="{ open }"
                title="删除该抖音账号？"
                :message="`将移除「${currentAccount.name}」并清理其独立浏览器登录态；不会删除已导出的视频文件。`"
                confirm-label="确认删除"
                :confirm-action="() => removeAccount(currentAccount!)">
                <button type="button" class="ui-btn ui-btn-ghost-danger ui-btn-xs" @click="open">删除</button>
              </ConfirmPopover>
            </div>
            <button type="submit" class="ui-btn ui-btn-primary ui-btn-sm" :disabled="savingAccount">
              {{ savingAccount ? '保存中…' : editingAccountId ? '保存修改' : '添加账号' }}
            </button>
          </div>
        </form>
        <form v-else class="space-y-4" autocomplete="off" @submit.prevent="saveFolder">
          <div class="flex items-center justify-between gap-2">
            <strong class="text-sm">{{ editingFolderId ? '编辑导出目录' : '添加导出目录' }}</strong>
            <button type="button" class="ui-btn ui-btn-ghost ui-btn-xs" :disabled="savingFolder" @click="resetFolderForm(); editing = false">取消</button>
          </div>
          <div>
            <label for="publish-folder-path" class="mt-0! mb-1.5">文件夹路径</label>
            <div class="flex gap-2">
              <input
                id="publish-folder-path"
                v-model="folderForm.path"
                type="text"
                class="ui-input ui-input-sm min-w-0 flex-1 font-mono"
                placeholder="例如：D:\剪映导出\女装主号" />
              <button type="button" class="ui-btn ui-btn-secondary ui-btn-sm shrink-0" :disabled="!nativeSupported" @click="browseFolder">
                选择目录
              </button>
            </div>
          </div>
          <div class="grid grid-cols-1 gap-3">
            <div>
              <label for="publish-folder-name" class="mt-0! mb-1.5">显示名称（可选）</label>
              <input
                id="publish-folder-name"
                v-model="folderForm.name"
                type="text"
                class="ui-input ui-input-sm"
                maxlength="80"
                placeholder="默认取文件夹名" />
            </div>
            <div>
              <label for="publish-folder-monitor" class="mt-0! mb-1.5">默认主播 / 直播间（可选）</label>
              <select id="publish-folder-monitor" v-model="folderForm.default_monitor_id" class="ui-select ui-select-sm w-full">
                <option value="">不指定</option>
                <option v-for="monitor in monitors" :key="monitor.id" :value="monitor.id">{{ monitor.name }}</option>
              </select>
            </div>
            <div>
              <label for="publish-folder-account" class="mt-0! mb-1.5">默认抖音号（可选）</label>
              <select id="publish-folder-account" v-model="folderForm.default_account_id" class="ui-select ui-select-sm w-full">
                <option value="">不指定</option>
                <option v-for="account in accounts" :key="account.id" :value="account.id"
                  class="account-option" :style="{ '--account-color': account.color }">{{ account.name }}</option>
              </select>
            </div>
          </div>
          <p v-if="folderFormError" class="text-xs text-error m-0" role="alert">{{ folderFormError }}</p>
          <div class="manage-actions justify-end">
            <div v-if="currentFolder" class="flex gap-1 mr-auto">
              <ConfirmPopover
                v-slot="{ open }"
                title="移除该导出目录？"
                :message="`仅从扫描列表中移除「${currentFolder.name}」，不会删除磁盘上的任何视频文件。`"
                confirm-label="确认移除"
                :confirm-action="() => removeFolder(currentFolder!)">
                <button type="button" class="ui-btn ui-btn-ghost-danger ui-btn-xs" @click="open">移除</button>
              </ConfirmPopover>
            </div>
            <button type="submit" class="ui-btn ui-btn-primary ui-btn-sm" :disabled="savingFolder">
              {{ savingFolder ? '保存中…' : editingFolderId ? '保存修改' : '添加目录' }}
            </button>
          </div>
        </form>
      </div>
    </section>
    <div ref="portalHost" class="ui-overlay-portal-host"></div>
  </div>
</template>

<style scoped>
.settings-shade {
  position: fixed;
  inset: var(--titlebar-height) 0 0;
  display: flex;
  justify-content: flex-end;
  background: transparent;
  z-index: 50;
}
.settings-shade::before {
  content: "";
  position: absolute;
  inset: 0;
  background: var(--overlay-scrim);
  pointer-events: none;
}
.settings-panel {
  position: relative;
  z-index: 1;
  width: min(495px, 100%);
  display: flex;
  flex-direction: column;
  background: var(--canvas);
  box-shadow: -8px 0 40px #11223a1c;
  outline: none;
}
@media (prefers-reduced-motion: no-preference) {
  .publish-drawer-enter-active { --drawer-time: 240ms; }
  .publish-drawer-leave-active { --drawer-time: 180ms; pointer-events: none; }
  .publish-drawer-enter-active::before, .publish-drawer-leave-active::before {
    will-change: opacity;
    transition: opacity var(--drawer-time) ease;
  }
  .publish-drawer-enter-active .settings-panel {
    will-change: transform;
    transition: transform var(--drawer-time) var(--overlay-ease);
  }
  .publish-drawer-leave-active .settings-panel {
    will-change: transform;
    transition: transform var(--drawer-time) ease-in;
  }
  .publish-drawer-enter-from::before, .publish-drawer-leave-to::before { opacity: 0; }
  .publish-drawer-enter-from .settings-panel, .publish-drawer-leave-to .settings-panel { transform: translate3d(100%, 0, 0); }
}
.drawer-head { padding: 22px 22px 11px; border-bottom: 1px solid var(--sidebar-border); }
.publish-tabs { margin-top: 16px; }
.drawer-head h2 { font-size: 19px; }
.drawer-body { padding: 22px; overflow-y: auto; display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; }
.drawer-body h3 { margin: 0; }
.drawer-body select { padding-block: 0; height: 35px; }
.drawer-body input.ui-checkbox { padding: 0; }
.description, .identity p, .manage-actions { font-size: 13px; color: var(--text-muted); overflow-wrap: anywhere; }
article, form { border-radius: 13px; border: 1px solid var(--app-border); background: var(--card-bg); box-shadow: var(--card-shadow); padding: 16px; }
.identity { display: flex; align-items: center; gap: 10px; }
.identity > svg {
  width: 40px;
  height: 40px;
  padding: 10px;
  border-radius: 10px;
  color: var(--identity, var(--text-muted));
  background: color-mix(in srgb, currentColor 12%, transparent);
}
.identity h3 { font-size: 15px; font-weight: 600; overflow-wrap: anywhere; }
.identity p { margin-top: 4px; }
.manage-actions { display: flex; gap: 8px; align-items: center; margin-top: 13px; border-top: 1px solid var(--app-border); padding-top: 12px; }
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

</style>
