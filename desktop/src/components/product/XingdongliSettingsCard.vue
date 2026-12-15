<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { isXingdongliAuthError, productPlatformApi, type XingdongliStatus } from '../../services/productPlatform'
import { useSessionStore } from '../../stores/session'
import LiveIcon from '../live/LiveIcon.vue'
import XingdongliLoginDialog from './XingdongliLoginDialog.vue'

const emit = defineEmits<{ statusChange: [hint: { label: string; ok: boolean }] }>()
const session = useSessionStore()
const status = ref<XingdongliStatus>()
const busy = ref(false)
const error = ref('')
const showLogin = ref(false)
const cooldownUntil = ref(0)
let disposed = false

function publishHint(value?: XingdongliStatus) {
  emit('statusChange', { label: value?.logged_in ? '已登录' : '未登录', ok: Boolean(value?.logged_in) })
}

async function run(action: () => Promise<XingdongliStatus>, refresh = false) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const result = await action()
    if (!disposed) {
      status.value = result
      publishHint(result)
    }
  } catch (cause) {
    if (disposed) return
    if (refresh && isXingdongliAuthError(cause)) {
      status.value = { logged_in: false, member_name: '', mobile: '', scopes: [], last_validated_at: null }
      publishHint(status.value)
    }
    error.value = cause instanceof Error ? cause.message : '读取星动力状态失败'
  } finally {
    if (!disposed) busy.value = false
  }
}

function loggedIn(value: XingdongliStatus) {
  status.value = value
  showLogin.value = false
  error.value = ''
  publishHint(value)
  session.message = '星动力登录成功'
}

async function logout() {
  await run(productPlatformApi.logoutXingdongli)
  if (!disposed && !error.value) session.message = '已退出星动力的本机登录'
}

onMounted(() => { void run(productPlatformApi.xingdongliStatus) })
onUnmounted(() => { disposed = true })
</script>

<template>
  <div class="w-full min-w-0">
    <div class="settings-card-header">
      <div class="settings-card-title-group">
        <div class="settings-service-icon is-platform" aria-hidden="true">
          <LiveIcon name="bolt" />
        </div>
        <div class="min-w-0">
          <h2>星动力</h2>
          <p>使用手机号登录，可在直播间绑定签约达人并在线查询商品。</p>
        </div>
      </div>
      <span v-if="status" class="badge badge-soft badge-sm shrink-0" :class="status.logged_in ? 'badge-success' : 'badge-ghost'">
        {{ status.logged_in ? '已登录' : '未登录' }}
      </span>
    </div>

    <div class="settings-card-body">
      <div class="settings-form">
        <p v-if="busy && !status" role="status" class="m-0 text-[13px] text-[var(--text-muted)]">正在读取登录状态…</p>

        <div v-if="error" class="settings-test-result is-err" role="alert">
          <div class="settings-test-result-main">
            <LiveIcon name="alert" />
            <span>{{ error }}</span>
          </div>
          <button v-if="!status" type="button" class="btn btn-sm btn-outline settings-btn-outline" :disabled="busy"
            @click="run(productPlatformApi.xingdongliStatus)">重试</button>
        </div>

        <p v-if="busy && status" class="settings-callout m-0" role="status">
          <span class="loading loading-spinner loading-xs text-primary shrink-0 mt-0.5" aria-hidden="true"></span>
          <span>正在同步星动力账号信息…</span>
        </p>

        <template v-if="status?.logged_in">
          <dl class="m-0 grid gap-3 rounded-[9px] border border-[var(--app-border)] bg-[var(--surface-soft)] px-4 py-3 sm:grid-cols-3">
            <div><dt class="text-[11.5px] text-[var(--text-muted)]">账号</dt><dd class="mt-1 text-[13px] font-medium">{{ status.member_name || '星动力会员' }}</dd></div>
            <div><dt class="text-[11.5px] text-[var(--text-muted)]">手机号</dt><dd class="mt-1 text-[13px] font-medium tabular-nums">{{ status.mobile || '—' }}</dd></div>
            <div><dt class="text-[11.5px] text-[var(--text-muted)]">最近验证</dt><dd class="mt-1 text-[12.5px] tabular-nums">{{ status.last_validated_at ? new Date(status.last_validated_at * 1000).toLocaleString() : '—' }}</dd></div>
          </dl>

          <div>
            <div class="flex items-center justify-between gap-2">
              <h3 class="m-0 text-[12.5px] font-medium text-base-content">签约达人</h3>
              <span v-if="status.scopes.length" class="settings-field-meta">共 {{ status.scopes.length }} 位</span>
            </div>
            <ul v-if="status.scopes.length" class="mt-2 divide-y divide-[var(--app-border)] rounded-[9px] border border-[var(--app-border)] text-[13px]">
              <li v-for="scope in status.scopes" :key="scope.id" class="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5">
                <strong class="break-all font-medium">{{ scope.name }}</strong>
                <span class="settings-test-pill break-all">ipId {{ scope.id }}</span>
              </li>
            </ul>
            <p v-else class="mt-2 mb-0 text-[13px] text-[var(--text-muted)]">当前账号暂无签约达人。</p>
          </div>

          <div class="settings-card-footer">
            <p class="settings-footer-note">登录令牌仅保存于 Windows 凭据管理器，点击刷新可同步最新签约达人。</p>
            <div class="settings-actions">
              <button type="button" class="btn btn-sm btn-ghost" :disabled="busy" @click="logout">退出登录</button>
              <button type="button" class="btn btn-sm btn-outline settings-btn-outline" :disabled="busy"
                @click="showLogin = true">重新登录</button>
              <button type="button" class="btn btn-sm btn-outline settings-btn-outline" :disabled="busy"
                @click="run(productPlatformApi.refreshXingdongli, true)">刷新账号和达人</button>
            </div>
          </div>
        </template>

        <div v-else-if="status" class="flex flex-wrap items-center justify-between gap-3 rounded-[9px] border border-[var(--app-border)] bg-[var(--surface-soft)] px-4 py-3.5">
          <p class="m-0 text-[13px] text-[var(--text-muted)]">登录后即可在直播间绑定签约达人、在线查询商品并获取封面参考图。</p>
          <button type="button" class="btn btn-sm btn-primary shrink-0" :disabled="busy" @click="showLogin = true">点击登录</button>
        </div>
      </div>
    </div>

    <Teleport to="body">
      <Transition name="app-modal">
        <XingdongliLoginDialog v-if="showLogin" :cooldown-until="cooldownUntil" @close="showLogin = false"
          @code-sent="cooldownUntil = $event" @logged-in="loggedIn" />
      </Transition>
    </Teleport>
  </div>
</template>
