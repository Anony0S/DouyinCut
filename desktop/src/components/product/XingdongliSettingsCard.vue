<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { isXingdongliAuthError, productPlatformApi, type XingdongliStatus } from '../../services/productPlatform'
import LiveIcon from '../live/LiveIcon.vue'

const emit = defineEmits<{ statusChange: [hint: { label: string; ok: boolean }] }>()
const status = ref<XingdongliStatus>()
const token = ref('')
const busy = ref(false)
const error = ref('')

function publishHint(value?: XingdongliStatus) {
  emit('statusChange', { label: value?.logged_in ? '已登录' : '未登录', ok: Boolean(value?.logged_in) })
}

async function run(action: () => Promise<XingdongliStatus>, refresh = false) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    status.value = await action()
    token.value = ''
    publishHint(status.value)
  } catch (cause) {
    if (refresh && isXingdongliAuthError(cause)) {
      status.value = undefined
      publishHint(undefined)
    }
    error.value = cause instanceof Error ? cause.message : '读取星动力状态失败'
  } finally {
    busy.value = false
  }
}

function connect() {
  const value = token.value.trim()
  if (value) void run(() => productPlatformApi.connectXingdongli(value))
}

onMounted(() => { void run(productPlatformApi.xingdongliStatus) })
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
          <p>验证小程序 member-token 后，可在直播间绑定签约达人并在线查询商品。</p>
        </div>
      </div>
      <span v-if="status" class="badge badge-soft badge-sm shrink-0" :class="status.logged_in ? 'badge-success' : 'badge-ghost'">
        {{ status.logged_in ? '已登录' : '未登录' }}
      </span>
    </div>

    <div class="settings-card-body">
      <div class="settings-form">
        <form class="grid gap-1.5 rounded-[9px] border border-[var(--app-border)] bg-[var(--surface-soft)] px-4 py-3" @submit.prevent="connect">
          <label for="xingdongli-member-token" class="m-0 flex items-center justify-between gap-2 text-[12.5px] font-medium text-base-content">
            <span>member-token</span>
            <span class="settings-field-meta">{{ status?.logged_in ? '验证通过后替换原令牌' : '验证后保存至凭据管理器' }}</span>
          </label>
          <div class="flex flex-col gap-2 sm:flex-row sm:items-center">
            <input
              id="xingdongli-member-token"
              v-model="token"
              type="password"
              autocomplete="off"
              spellcheck="false"
              maxlength="4096"
              class="settings-input-mono w-full min-w-0 sm:flex-1"
              :placeholder="status?.logged_in ? '粘贴新 token 以更换账号' : '粘贴小程序 token'"
              :disabled="busy" />
            <button class="btn btn-sm btn-primary shrink-0" type="submit" :disabled="busy || !token.trim()">验证并保存</button>
          </div>
        </form>

        <div v-if="error" class="settings-test-result is-err" role="alert">
          <div class="settings-test-result-main">
            <LiveIcon name="alert" />
            <span>{{ error }}</span>
          </div>
        </div>
        <p v-if="busy" class="settings-callout m-0" role="status">
          <span class="loading loading-spinner loading-xs text-primary shrink-0 mt-0.5" aria-hidden="true"></span>
          <span>正在处理星动力账号信息…</span>
        </p>

        <template v-if="status?.logged_in">
          <dl class="m-0 grid gap-3 rounded-[9px] border border-[var(--app-border)] bg-[var(--surface-soft)] px-4 py-3 sm:grid-cols-2">
            <div><dt class="text-[11.5px] text-[var(--text-muted)]">账号</dt><dd class="mt-1 text-[13px] font-medium">{{ status.member_name || '星动力会员' }}</dd></div>
            <div v-if="status.mobile"><dt class="text-[11.5px] text-[var(--text-muted)]">手机号</dt><dd class="mt-1 text-[13px] font-medium tabular-nums">{{ status.mobile }}</dd></div>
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
            <p class="settings-footer-note">点击刷新可同步最新的账号状态与签约达人列表。</p>
            <div class="settings-actions">
              <button type="button" class="btn btn-sm btn-ghost" :disabled="busy"
                @click="run(productPlatformApi.logoutXingdongli)">退出本机登录</button>
              <button type="button" class="btn btn-sm btn-outline settings-btn-outline" :disabled="busy"
                @click="run(productPlatformApi.refreshXingdongli, true)">刷新账号和达人</button>
            </div>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>
