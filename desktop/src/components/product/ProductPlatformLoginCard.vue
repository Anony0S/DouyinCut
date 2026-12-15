<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { productPlatformApi, type ProductPlatformStatus } from '../../services/productPlatform'
import { useSessionStore } from '../../stores/session'
import LiveIcon from '../live/LiveIcon.vue'
import ProductLoginDialog from './ProductLoginDialog.vue'

const emit = defineEmits<{ statusChange: [hint: { label: string; ok: boolean }] }>()
const session = useSessionStore()
const status = ref<ProductPlatformStatus>()
const error = ref(''), loading = ref(false), showLogin = ref(false), cooldownUntil = ref(0)
let disposed = false
function publishHint(value: ProductPlatformStatus) {
  emit('statusChange', { label: value.logged_in ? '已登录' : '未登录', ok: value.logged_in })
}
async function run(action: () => Promise<ProductPlatformStatus>) {
  if (loading.value) return
  loading.value = true; error.value = ''
  try {
    const result = await action()
    if (!disposed) {
      status.value = result
      publishHint(result)
    }
  } catch (cause) {
    if (!disposed) error.value = cause instanceof Error ? cause.message : '读取星斗登录状态失败'
  } finally { if (!disposed) loading.value = false }
}
function loggedIn(value: ProductPlatformStatus) {
  status.value = value; showLogin.value = false
  publishHint(value)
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
  <div class="w-full min-w-0">
    <div class="settings-card-header">
      <div class="settings-card-title-group">
        <div class="settings-service-icon is-platform" aria-hidden="true">
          <LiveIcon name="store" />
        </div>
        <div class="min-w-0">
          <h2>星斗</h2>
          <p>使用手机号登录，选择合作范围后查询商品与参考图。</p>
        </div>
      </div>
      <span v-if="status" class="badge badge-soft badge-sm shrink-0" :class="status.logged_in ? 'badge-success' : 'badge-ghost'">
        {{ status.logged_in ? '已登录' : '未登录' }}
      </span>
    </div>

    <div class="settings-card-body">
      <div class="settings-form">
        <p v-if="loading && !status" role="status" class="m-0 text-[13px] text-[var(--text-muted)]">正在读取登录状态…</p>
        <div v-if="error" role="alert" class="settings-test-result is-err">
          <div class="settings-test-result-main">
            <LiveIcon name="alert" />
            <span>{{ error }}</span>
          </div>
          <button type="button" class="btn btn-sm btn-outline settings-btn-outline" :disabled="loading" @click="run(productPlatformApi.status)">重试</button>
        </div>

        <template v-if="status?.logged_in">
          <dl class="m-0 grid gap-3 rounded-[9px] border border-[var(--app-border)] bg-[var(--surface-soft)] px-4 py-3 sm:grid-cols-3">
            <div><dt class="text-[11.5px] text-[var(--text-muted)]">账号</dt><dd class="mt-1 text-[13px] font-medium">{{ status.member_name || '星斗用户' }}</dd></div>
            <div><dt class="text-[11.5px] text-[var(--text-muted)]">手机号</dt><dd class="mt-1 text-[13px] font-medium tabular-nums">{{ status.mobile || '—' }}</dd></div>
            <div><dt class="text-[11.5px] text-[var(--text-muted)]">最近验证</dt><dd class="mt-1 text-[12.5px] tabular-nums">{{ status.last_validated_at ? new Date(status.last_validated_at * 1000).toLocaleString() : '—' }}</dd></div>
          </dl>

          <div v-if="status.scopes.length" class="settings-field">
            <label for="product-platform-scope">
              <span>商品查询范围</span>
              <span class="settings-field-meta">切换后自动持久化</span>
            </label>
            <select
              id="product-platform-scope"
              class="select select-sm w-full sm:max-w-md"
              :value="status.main_ip_id"
              :disabled="loading"
              @change="selectScope">
              <option v-for="scope in status.scopes" :key="scope.id" :value="scope.id">{{ scope.name }}</option>
            </select>
          </div>
          <p v-else class="alert alert-soft alert-warning m-0 py-2.5 text-[13px]" role="status">当前账号没有关联的商品查询范围，请先在星斗平台确认合作权限后重新登录。</p>

          <div class="settings-card-footer">
            <p class="settings-footer-note">登录令牌仅保存于 Windows 凭据管理器，不进入任务载荷。</p>
            <div class="settings-actions">
              <button type="button" class="btn btn-sm btn-ghost" :disabled="loading" @click="logout">退出登录</button>
              <button type="button" class="btn btn-sm btn-outline settings-btn-outline" :disabled="loading" @click="showLogin = true">重新登录</button>
            </div>
          </div>
        </template>

        <div v-else-if="status" class="flex flex-wrap items-center justify-between gap-3 rounded-[9px] border border-[var(--app-border)] bg-[var(--surface-soft)] px-4 py-3.5">
          <p class="m-0 text-[13px] text-[var(--text-muted)]">登录后即可在直播监控和封面弹窗中查询星斗商品。</p>
          <button type="button" class="btn btn-sm btn-primary shrink-0" :disabled="loading" @click="showLogin = true">点击登录</button>
        </div>
      </div>
    </div>

    <Teleport to="body">
      <Transition name="app-modal">
        <ProductLoginDialog v-if="showLogin" :cooldown-until="cooldownUntil" @close="showLogin = false"
          @code-sent="cooldownUntil = $event" @logged-in="loggedIn" />
      </Transition>
    </Teleport>
  </div>
</template>
