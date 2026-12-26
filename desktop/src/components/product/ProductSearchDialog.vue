<script setup lang="ts">
import LiveIcon from "../live/LiveIcon.vue"
import AppModal from '../ui/AppModal.vue'
import { onDeactivated, onMounted, onUnmounted, ref, useId } from 'vue'
import { useRouter } from 'vue-router'
import { isProductPlatformAuthError, isXingdongliAuthError, productPlatformApi, type PlatformProduct } from '../../services/productPlatform'
import { useSessionStore } from '../../stores/session'
import ProductSearchCard from './ProductSearchCard.vue'

type AuthPrompt = {
  platform: 'xingdou' | 'xingdongli'
  title: string
  description: string
}

const props = defineProps<{ keyword: string; monitorId: string }>()
const emit = defineEmits<{ close: []; searched: [] }>()
const id = useId(), router = useRouter(), session = useSessionStore()
const query = ref(props.keyword.trim())
const loading = ref(false), adding = ref(false), added = ref(false)
const error = ref(''), addError = ref(''), scopeName = ref('')
const product = ref<PlatformProduct | null>(null)
const canAddToShowcase = ref(false)
const authPrompt = ref<AuthPrompt | null>(null)
let submittedKeyword = query.value
let disposed = false
function close() { disposed = true; emit('close') }
function openAuthPrompt(platform: 'xingdou' | 'xingdongli', action: 'search' | 'showcase') {
  const label = platform === 'xingdongli' ? '星动力' : '星斗商品平台'
  const verb = action === 'showcase' ? '添加橱窗' : '查询商品'
  authPrompt.value = {
    platform,
    title: `${label}未登录或登录已失效`,
    description: `需要前往「设置 → 商品平台」手动完成${label}登录后，再继续${verb}。是否立即前往？`,
  }
}
async function confirmGoLogin() {
  const target = authPrompt.value
  if (!target) return
  close()
  if (typeof session.openSettings === 'function') {
    session.openSettings('product-platform', target.platform)
    return
  }
  await router.push({
    path: '/settings',
    query: target.platform === 'xingdongli'
      ? { cloudTab: 'product-platform', platform: 'xingdongli' }
      : { cloudTab: 'product-platform' },
  })
}
async function addToShowcase() {
  const platformProductId = product.value?.platform_product_id
  if (!platformProductId || !canAddToShowcase.value || adding.value || added.value) return
  adding.value = true; addError.value = ''; authPrompt.value = null
  try {
    await productPlatformApi.addToShowcase(platformProductId, props.monitorId)
    if (!disposed) added.value = true
  } catch (cause) {
    if (disposed) return
    if (isProductPlatformAuthError(cause)) {
      openAuthPrompt('xingdou', 'showcase')
    } else addError.value = cause instanceof Error ? cause.message : '添加橱窗失败，请重试'
  } finally { if (!disposed) adding.value = false }
}
async function search(keyword = query.value.trim()) {
  if (loading.value || adding.value) return
  if (!keyword) { error.value = '请输入查询词'; return }
  submittedKeyword = keyword
  loading.value = true; error.value = ''; addError.value = ''; added.value = false
  authPrompt.value = null
  product.value = null; canAddToShowcase.value = false
  try {
    const result = await productPlatformApi.search(keyword, { monitor_id: props.monitorId })
    if (disposed) return
    product.value = result.product; scopeName.value = result.scope_name
    canAddToShowcase.value = result.can_add_to_showcase
    emit('searched')
  } catch (cause) {
    if (disposed) return
    if (isXingdongliAuthError(cause)) {
      openAuthPrompt('xingdongli', 'search')
    } else if (isProductPlatformAuthError(cause)) {
      openAuthPrompt('xingdou', 'search')
    } else error.value = cause instanceof Error ? cause.message : '商品查询失败，请重试'
  } finally { if (!disposed) loading.value = false }
}
onMounted(() => { void search() })
onDeactivated(close)
onUnmounted(() => { disposed = true })
</script>

<template>
  <AppModal
    :open="true"
    :size="authPrompt ? 'sm' : 'lg'"
    :danger="Boolean(authPrompt)"
    :show-close="false"
    :flush-body="Boolean(authPrompt)"
    :aria-labelledby="`${id}-title`"
    @close="close"
  >
    <template #header>
      <div class="ui-modal-header-main">
        <div class="ui-modal-title-row">
          <h2 :id="`${id}-title`" class="ui-modal-title" :class="{ 'is-danger': Boolean(authPrompt) }">
            <span class="ui-modal-title-icon" aria-hidden="true">
              <LiveIcon :name="authPrompt ? 'alert' : 'search'" />
            </span>
            <span>{{ authPrompt ? authPrompt.title : '商品查询' }}</span>
          </h2>
        </div>
        <p v-if="authPrompt" class="ui-modal-description">{{ authPrompt.description }}</p>
      </div>
      <div class="ui-modal-header-actions">
        <button
          type="button"
          class="ui-btn ui-btn-ghost ui-btn-xs ui-btn-icon"
          aria-label="关闭商品查询"
          @click="close"
        >
          <LiveIcon name="close" />
        </button>
      </div>
    </template>

    <template v-if="!authPrompt">
      <form class="flex shrink-0 items-center gap-2" autocomplete="off" @submit.prevent="search()">
        <span class="shrink-0 whitespace-nowrap text-xs text-[var(--text-muted)]">查询词</span>
        <input v-model="query" class="ui-input ui-input-sm min-w-0 flex-1" maxlength="200"
          :disabled="loading || adding" aria-label="商品查询词" />
        <button type="submit" class="ui-btn ui-btn-primary ui-btn-sm shrink-0" :disabled="loading || adding || !query.trim()">
          <span v-if="loading" class="ui-spinner ui-spinner-xs text-current" aria-hidden="true"></span>
          {{ loading ? '查询中…' : '搜索' }}
        </button>
      </form>
      <div v-if="loading" role="status" class="py-16 text-center text-sm text-[var(--text-muted)]">
        <span class="ui-spinner ui-spinner-md mb-3" aria-hidden="true"></span>
        <p>正在查询商品…</p>
      </div>
      <div v-else-if="error" role="alert" class="ui-alert ui-alert-error mt-5 text-sm">
        <span>{{ error }}</span>
        <button type="button" class="ui-btn ui-btn-secondary ui-btn-sm shrink-0" @click="search(submittedKeyword)">重试</button>
      </div>
      <template v-else-if="product">
        <ProductSearchCard :product="product" :can-add-to-showcase="canAddToShowcase"
          :paginated="false" class="mt-5" />
        <div v-if="canAddToShowcase" class="mt-4 flex flex-wrap items-center justify-between gap-3">
          <p class="m-0 text-xs text-[var(--text-muted)]">仅展示平台返回的第一条商品，请核对名称与规格。查询范围：{{ scopeName || '当前合作范围' }}。</p>
          <button type="button" class="ui-btn ui-btn-primary ui-btn-sm" :disabled="adding || added || !product.platform_product_id" @click="addToShowcase">
            <span v-if="adding" class="ui-spinner ui-spinner-xs text-current" aria-hidden="true"></span>
            {{ added ? '已添加橱窗' : adding ? '添加中…' : '添加橱窗' }}
          </button>
        </div>
        <p v-if="added" role="status" class="ui-alert mt-3 border-[var(--ui-status-success-border)] bg-[var(--ui-status-success-bg)] text-[var(--ui-status-success-text)] text-sm">已添加到当前合作范围的橱窗。</p>
        <p v-if="addError" role="alert" class="ui-alert ui-alert-error mt-3 text-sm">{{ addError }}</p>
      </template>
      <div v-else role="status" class="py-16 text-center">
        <p class="font-medium">未查询到商品</p>
        <p v-if="scopeName" class="mt-2 text-sm text-[var(--text-muted)]">当前范围“{{ scopeName }}”内暂无匹配结果</p>
      </div>
    </template>

    <template #footer>
      <template v-if="authPrompt">
        <button type="button" class="ui-btn ui-btn-ghost ui-btn-md" @click="close">暂不前往</button>
        <button type="button" class="ui-btn ui-btn-primary ui-btn-md" autofocus @click="confirmGoLogin">前往登录</button>
      </template>
      <button v-else type="button" class="ui-btn ui-btn-secondary ui-btn-md" @click="close">关闭</button>
    </template>
  </AppModal>
</template>
