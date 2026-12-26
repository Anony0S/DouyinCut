<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { writeClipboard } from '../../clipboard'
import LiveIcon from '../live/LiveIcon.vue'
import type { PlatformProduct } from '../../services/productPlatform'

const props = defineProps<{ product: PlatformProduct; canAddToShowcase: boolean; paginated: boolean }>()
const imageFailed = ref(false)
const cover = computed(() => {
  if (imageFailed.value || !props.product.cover) return ''
  try {
    const url = new URL(props.product.cover)
    return url.protocol === 'https:' ? url.href : ''
  } catch { return '' }
})
const price = computed(() => typeof props.product.price === 'number' ? `¥${props.product.price.toFixed(2)}` : '价格暂无')
const facts = computed(() => {
  const { product, canAddToShowcase } = props
  return [
    { label: '佣金比例', value: product.commission_ratio == null ? '—' : `${product.commission_ratio}%` },
    { label: '库存', value: product.stock ?? '—' },
    canAddToShowcase
      ? { label: '实时销量', value: product.real_time_sales ?? '—' }
      : { label: '近 1 日销量', value: product.yesterday_sales ?? '—' },
    ...(!canAddToShowcase && product.real_time_sales != null ? [{ label: '今日销量', value: product.real_time_sales }] : []),
    { label: '近 30 日销量', value: product.month_sales ?? '—' },
    { label: '累计销量', value: product.total_sales ?? '—' },
    { label: '直播', value: product.has_live == null ? '—' : product.has_live ? '有直播' : '暂无直播' },
    { label: 'AI 直播', value: product.has_ai_live == null ? '—' : product.has_ai_live ? '有' : '无' },
  ].filter(fact => canAddToShowcase || fact.value !== '—')
})
const countFormat = new Intl.NumberFormat('zh-CN')
const catalogFacts = computed(() => [
  { label: '今日销量', value: props.product.real_time_sales },
  { label: '近 1 日', value: props.product.yesterday_sales },
  { label: '近 30 日', value: props.product.month_sales },
  { label: '库存', value: props.product.stock },
])
function displayCount(value: string | number | null | undefined) {
  return typeof value === 'number' ? countFormat.format(value) : typeof value === 'string' && /^\d{1,15}$/.test(value)
    ? countFormat.format(Number(value)) : value || '—'
}
const copyStatus = ref('')
let clearStatus: ReturnType<typeof setTimeout> | undefined
async function copyProductLink() {
  const url = props.product.promotion_url
  if (!url) return
  clearTimeout(clearStatus)
  try {
    await writeClipboard(url)
    copyStatus.value = '已复制商品链接'
  } catch {
    copyStatus.value = '复制失败，请重试'
  }
  clearStatus = setTimeout(() => { copyStatus.value = '' }, 2200)
}
watch(() => props.product.cover, () => { imageFailed.value = false })
onUnmounted(() => clearTimeout(clearStatus))
</script>

<template>
  <article v-if="paginated" class="group ui-card shrink-0 focus-within:border-[var(--accent-border)]">
    <div class="flex flex-col p-3.5 sm:p-4 lg:p-5">
      <div class="flex items-start gap-3 sm:gap-4">
        <div class="grid aspect-square w-16 shrink-0 place-items-center overflow-hidden rounded-xl border border-[var(--app-border)] bg-[var(--surface-secondary)] sm:w-24 lg:w-28">
          <img v-if="cover" :src="cover" :alt="product.title || '商品封面'" class="h-full w-full object-contain"
            loading="lazy" referrerpolicy="no-referrer" @error="imageFailed = true" />
          <div v-else class="flex flex-col items-center gap-1 text-xs text-[var(--text-muted)]">
            <LiveIcon name="bag" class="size-5" />暂无图片
          </div>
        </div>
        <div class="min-w-0 flex-1">
          <h3 class="product-card-title break-words font-bold group-hover:text-[var(--accent-ink)] group-focus-within:text-[var(--accent-ink)]">{{ product.title || '未提供商品名称' }}</h3>
          <div class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-sm text-[var(--text-secondary)]">
            <span v-if="product.shop_name" class="flex items-center gap-1.5 break-words">
              <LiveIcon name="store" class="size-4 shrink-0 text-[var(--text-muted)]" />{{ product.shop_name }}
            </span>
            <span v-if="product.platform_product_id" class="rounded-lg bg-[var(--surface-secondary)] px-2 py-1 font-mono text-xs font-medium tracking-tight text-[var(--text-secondary)]">ID: {{ product.platform_product_id }}</span>
          </div>
          <p class="mt-2 flex flex-wrap items-center gap-x-1.5 text-xs text-[var(--text-muted)] sm:text-sm">
            <LiveIcon name="clock" class="size-4 shrink-0" /><span>上架时间</span><span class="tabular-nums">{{ product.listing_time || '平台未提供' }}</span>
          </p>
        </div>
      </div>
      <div class="mt-3.5 grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-3 border-t border-[var(--app-border)] pt-3.5 sm:mt-4 sm:grid-cols-[auto_minmax(0,1fr)_auto] sm:pt-4 lg:gap-x-6">
        <div class="flex flex-col items-start gap-1.5 sm:min-w-20">
          <span class="text-lg font-bold text-[var(--ui-status-error-text)] tabular-nums sm:text-2xl">{{ price }}</span>
          <span v-if="product.commission_ratio != null" class="ui-badge ui-badge-warning">佣金 {{ product.commission_ratio }}%</span>
        </div>
        <dl class="col-span-2 row-start-2 grid min-w-0 grid-cols-4 gap-1 text-center sm:col-span-1 sm:row-start-auto sm:gap-2">
          <div v-for="fact in catalogFacts" :key="fact.label" class="min-w-0">
            <dt class="text-xs text-[var(--text-muted)]">{{ fact.label }}</dt>
            <dd class="mt-1 break-words text-sm font-semibold tabular-nums sm:text-base" :class="{ 'text-[var(--text-muted)]': fact.value === 0 || fact.value === '0' || fact.value == null }">{{ displayCount(fact.value) }}</dd>
          </div>
        </dl>
        <button type="button" class="ui-btn ui-btn-soft ui-btn-sm col-start-2 row-start-1 justify-self-end sm:col-start-auto sm:row-start-auto"
          :disabled="!product.promotion_url" @click="copyProductLink">
          <LiveIcon :name="copyStatus === '已复制商品链接' ? 'check' : 'copy'" class="size-4" />
          {{ product.promotion_url ? (copyStatus || '复制商品链接') : '暂无商品链接' }}
        </button>
        <span class="sr-only" role="status">{{ copyStatus }}</span>
      </div>
    </div>
  </article>
  <article v-else class="ui-card">
    <div class="flex flex-col gap-5 p-5">
      <div class="flex flex-col gap-5 sm:flex-row">
        <div class="grid aspect-square w-40 shrink-0 place-items-center self-center overflow-hidden rounded-[12px] bg-[var(--surface-secondary)] sm:self-start">
          <img v-if="cover" :src="cover" :alt="product.title || '商品封面'" class="h-full w-full object-contain"
            referrerpolicy="no-referrer" @error="imageFailed = true" />
          <span v-else class="text-sm text-[var(--text-muted)]">暂无图片</span>
        </div>
        <div class="min-w-0 flex-1">
          <h3 class="product-card-detail-title break-words font-semibold">{{ product.title || '未提供商品名称' }}</h3>
          <p class="mt-2 text-sm text-[var(--text-muted)]">{{ product.shop_name || '店铺名称暂无' }}</p>
          <p class="mt-4 text-2xl font-semibold text-[var(--accent-ink)]">{{ price }}</p>
          <p class="mt-3 break-all text-xs text-[var(--text-muted)]">商品 ID：{{ product.platform_product_id || '—' }}</p>
          <button v-if="product.promotion_url !== undefined" type="button" class="ui-btn ui-btn-soft ui-btn-sm mt-3"
            :disabled="!product.promotion_url" @click="copyProductLink">
            <LiveIcon :name="copyStatus === '已复制商品链接' ? 'check' : 'copy'" class="size-4" />
            {{ product.promotion_url ? (copyStatus || '复制商品链接') : '暂无商品链接' }}
          </button>
          <span class="sr-only" role="status">{{ copyStatus }}</span>
        </div>
      </div>
      <dl v-if="facts.length" class="grid grid-cols-2 gap-x-5 gap-y-4 border-t border-[var(--app-border)] pt-5 sm:grid-cols-3 lg:grid-cols-4">
        <div v-for="fact in facts" :key="fact.label">
          <dt class="text-xs text-[var(--text-muted)]">{{ fact.label }}</dt>
          <dd class="mt-1 break-words text-sm font-medium">{{ fact.value }}</dd>
        </div>
      </dl>
      <dl v-if="canAddToShowcase || product.listing_time || product.last_explained_at !== undefined"
        class="grid grid-cols-2 gap-x-5 border-t border-[var(--app-border)] pt-4 text-sm">
        <div>
          <dt class="text-xs text-[var(--text-muted)]">上架时间</dt>
          <dd class="mt-1">{{ product.listing_time || '—' }}</dd>
        </div>
        <div v-if="product.last_explained_at !== undefined">
          <dt class="text-xs text-[var(--text-muted)]">最近讲解</dt>
          <dd class="mt-1">{{ product.last_explained_at || '—' }}</dd>
        </div>
      </dl>
    </div>
  </article>
</template>

<style scoped>
.product-card-title {
  margin: 0;
  font-size: 1rem;
  line-height: 1.375;
}

@media (min-width: 1024px) {
  .product-card-title {
    font-size: 1.25rem;
  }
}

.product-card-detail-title {
  margin: 0;
  font-size: 1.125rem;
  line-height: 1.625;
}
</style>
