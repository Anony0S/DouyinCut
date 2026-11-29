<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { isXingdongliAuthError, productPlatformApi, type XingdongliStatus } from '../../services/productPlatform'

const status = ref<XingdongliStatus>()
const token = ref('')
const busy = ref(false)
const error = ref('')

async function run(action: () => Promise<XingdongliStatus>, refresh = false) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    status.value = await action()
    token.value = ''
  } catch (cause) {
    if (refresh && isXingdongliAuthError(cause)) status.value = undefined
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
  <div class="card-body w-full max-w-4xl gap-4 px-4 py-5 sm:px-[22px]">
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 class="m-0 text-[15px]! font-semibold">星动力</h2>
        <p class="mt-1 mb-0 text-[13px] text-[var(--text-muted)]">验证小程序 member-token 后，可在直播间绑定签约达人并在线查询商品。</p>
      </div>
      <span v-if="status" class="badge badge-soft badge-sm" :class="status.logged_in ? 'badge-success' : 'badge-ghost'">
        {{ status.logged_in ? '已登录' : '未登录' }}
      </span>
    </div>
    <form class="grid gap-1.5 rounded-lg border border-[var(--app-border)] bg-[var(--surface-soft)] px-4 py-3" @submit.prevent="connect">
      <label for="xingdongli-member-token" class="m-0 text-[13px] font-medium text-base-content">member-token</label>
      <div class="flex flex-col gap-2 sm:flex-row sm:items-center">
        <input id="xingdongli-member-token" v-model="token" type="password" autocomplete="off"
          spellcheck="false" maxlength="4096" class="input input-sm w-full min-w-0 sm:flex-1"
          :placeholder="status?.logged_in ? '粘贴新 token 以更换账号' : '粘贴小程序 token'"
          :disabled="busy" />
        <button class="btn btn-sm btn-primary shrink-0" type="submit" :disabled="busy || !token.trim()">验证并保存</button>
      </div>
    </form>
    <div v-if="error" class="alert alert-soft alert-error py-2.5 text-[13px]" role="alert">{{ error }}</div>
    <p v-if="busy" class="m-0 text-[13px] text-[var(--text-muted)]" role="status">正在处理星动力账号信息…</p>
    <div v-if="status?.logged_in" class="grid gap-4">
      <dl class="m-0 grid gap-3 rounded-lg border border-[var(--app-border)] bg-[var(--surface-soft)] px-4 py-3 sm:grid-cols-2">
        <div><dt class="text-xs text-[var(--text-muted)]">账号</dt><dd class="mt-1 text-[13.5px] font-medium">{{ status.member_name || '星动力会员' }}</dd></div>
        <div v-if="status.mobile"><dt class="text-xs text-[var(--text-muted)]">手机号</dt><dd class="mt-1 text-[13.5px] font-medium">{{ status.mobile }}</dd></div>
      </dl>
      <div>
        <h3 class="m-0 text-[13px] font-medium text-base-content">签约达人</h3>
        <ul v-if="status.scopes.length" class="mt-2 divide-y divide-[var(--app-border)] rounded-lg border border-[var(--app-border)] text-[13px]">
          <li v-for="scope in status.scopes" :key="scope.id" class="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5">
            <strong class="break-all font-medium">{{ scope.name }}</strong>
            <span class="break-all font-mono text-xs text-[var(--text-muted)]">ipId {{ scope.id }}</span>
          </li>
        </ul>
        <p v-else class="mt-2 mb-0 text-[13px] text-[var(--text-muted)]">当前账号暂无签约达人。</p>
      </div>
      <div class="flex flex-wrap justify-end gap-2 border-t border-[var(--app-border)] pt-4">
        <button type="button" class="btn btn-sm btn-ghost" :disabled="busy"
          @click="run(productPlatformApi.logoutXingdongli)">退出本机登录</button>
        <button type="button" class="btn btn-sm btn-outline" :disabled="busy"
          @click="run(productPlatformApi.refreshXingdongli, true)">刷新账号和达人</button>
      </div>
    </div>
  </div>
</template>
