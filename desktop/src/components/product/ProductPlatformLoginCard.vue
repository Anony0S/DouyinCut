<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { productPlatformApi, type ProductPlatformStatus } from '../../services/productPlatform'
import { useSessionStore } from '../../stores/session'
import ProductLoginDialog from './ProductLoginDialog.vue'

const session = useSessionStore()
const status = ref<ProductPlatformStatus>()
const error = ref(''), loading = ref(false), showLogin = ref(false), cooldownUntil = ref(0)
let disposed = false
async function run(action: () => Promise<ProductPlatformStatus>) {
  if (loading.value) return
  loading.value = true; error.value = ''
  try {
    const result = await action()
    if (!disposed) status.value = result
  } catch (cause) {
    if (!disposed) error.value = cause instanceof Error ? cause.message : '读取星斗登录状态失败'
  } finally { if (!disposed) loading.value = false }
}
function loggedIn(value: ProductPlatformStatus) {
  status.value = value; showLogin.value = false
  session.message = '星斗商品平台登录成功'
}
async function logout() {
  await run(productPlatformApi.logout)
  if (!disposed && !error.value) session.message = '已退出星斗商品平台的本机登录'
}
function selectScope(event: Event) {
  const value = (event.target as HTMLSelectElement).value
  void run(() => productPlatformApi.selectScope(value))
}
onMounted(() => { void run(productPlatformApi.status) })
onUnmounted(() => { disposed = true })
</script>

<template>
  <div class="card-body w-full max-w-4xl gap-4 px-4 py-5 sm:px-[22px]">
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 class="m-0 text-[15px]! font-semibold">星斗</h2>
        <p class="mt-1 mb-0 text-[13px] text-[var(--text-muted)]">使用手机号登录，选择合作范围后查询商品与参考图。</p>
      </div>
      <span v-if="status" class="badge badge-soft badge-sm" :class="status.logged_in ? 'badge-success' : 'badge-ghost'">
        {{ status.logged_in ? '已登录' : '未登录' }}
      </span>
    </div>
    <p v-if="loading && !status" role="status" class="m-0 text-[13px] text-[var(--text-muted)]">正在读取登录状态…</p>
    <div v-if="error" role="alert" class="alert alert-soft alert-error py-2.5 text-[13px]">
      <span>{{ error }}</span>
      <button type="button" class="btn btn-sm" :disabled="loading" @click="run(productPlatformApi.status)">重试</button>
    </div>
    <template v-if="status?.logged_in">
      <dl class="m-0 grid gap-3 rounded-lg border border-[var(--app-border)] bg-[var(--surface-soft)] px-4 py-3 sm:grid-cols-3">
        <div><dt class="text-xs text-[var(--text-muted)]">账号</dt><dd class="mt-1 text-[13.5px] font-medium">{{ status.member_name || '星斗用户' }}</dd></div>
        <div><dt class="text-xs text-[var(--text-muted)]">手机号</dt><dd class="mt-1 text-[13.5px] font-medium">{{ status.mobile || '—' }}</dd></div>
        <div><dt class="text-xs text-[var(--text-muted)]">最近验证</dt><dd class="mt-1 text-[13px]">{{ status.last_validated_at ? new Date(status.last_validated_at * 1000).toLocaleString() : '—' }}</dd></div>
      </dl>
      <label v-if="status.scopes.length" class="m-0 grid gap-1.5 text-[13px] font-medium text-base-content">
        <span>商品查询范围</span>
        <select id="product-platform-scope" class="select select-sm w-full sm:max-w-md"
          :value="status.main_ip_id" :disabled="loading" @change="selectScope">
          <option v-for="scope in status.scopes" :key="scope.id" :value="scope.id">{{ scope.name }}</option>
        </select>
      </label>
      <p v-else class="alert alert-soft alert-warning py-2.5 text-[13px]" role="status">当前账号没有关联的商品查询范围，请先在星斗平台确认合作权限后重新登录。</p>
      <div class="flex flex-wrap justify-end gap-2 border-t border-[var(--app-border)] pt-4">
        <button class="btn btn-sm btn-ghost" :disabled="loading" @click="logout">退出登录</button>
        <button class="btn btn-sm btn-outline" :disabled="loading" @click="showLogin = true">重新登录</button>
      </div>
    </template>
    <div v-else-if="status" class="flex items-center justify-between gap-3 rounded-lg border border-[var(--app-border)] bg-[var(--surface-soft)] px-4 py-3">
      <p class="m-0 text-[13px] text-[var(--text-muted)]">登录后即可在直播监控和封面弹窗中查询星斗商品。</p>
      <button class="btn btn-sm btn-primary shrink-0" :disabled="loading" @click="showLogin = true">点击登录</button>
    </div>
    <ProductLoginDialog v-if="showLogin" :cooldown-until="cooldownUntil" @close="showLogin = false"
      @code-sent="cooldownUntil = $event" @logged-in="loggedIn" />
  </div>
</template>
