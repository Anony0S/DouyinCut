<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import LiveIcon from '../components/live/LiveIcon.vue'
import AppBadge from '../components/ui/AppBadge.vue'
import AppButton from '../components/ui/AppButton.vue'
import WindowTitlebar from '../components/WindowTitlebar.vue'
import ProductSearchCard from '../components/product/ProductSearchCard.vue'
import { isXingdongliAuthError, productPlatformApi, type PlatformProduct, type XingdongliProductSort } from '../services/productPlatform'

const props = defineProps<{ monitorId: string }>()
const invoke = (window as Window & {
  __TAURI_INTERNALS__?: { invoke: (command: string, args?: { pinned: boolean }) => Promise<boolean> }
}).__TAURI_INTERNALS__?.invoke
const pinned = ref(false), pinBusy = ref(false), pinError = ref('')
const pinTitle = computed(() => pinned.value ? '取消窗口置顶' : '置顶窗口')
const query = ref(''), scopeName = ref(''), error = ref(''), loading = ref(false)
const page = ref<{ products: PlatformProduct[]; start: number; length: number; total: number }>()
const pageCount = computed(() => page.value ? Math.ceil(page.value.total / page.value.length) : 0)
const pageNumber = computed(() => page.value?.total ? Math.floor(page.value.start / page.value.length) + 1 : 0)
const list = ref<HTMLElement>()
const sort = ref<XingdongliProductSort>({ sort_type: 'time', sort_order: 'desc' })
const sortDirection = computed(() => sort.value.sort_order === 'desc' ? { label: '降序', arrow: '↓' } : { label: '升序', arrow: '↑' })
const sortOptions = [
  { key: 'time', label: '上架时间' },
  { key: 'todaySales', label: '实时销量' },
  { key: 'sales', label: '昨日销量' },
  { key: '7Sales', label: '7 日销量' },
  { key: '30Sales', label: '30 日销量' },
] as const
let submittedKeyword = '', requestedStart = 0

function changeSort(key: XingdongliProductSort['sort_type']) {
  if (loading.value) return
  const ascending = sort.value.sort_type === key && sort.value.sort_order === 'desc'
  sort.value = { sort_type: key, sort_order: ascending ? 'asc' : 'desc' }
  void search(0, submittedKeyword)
}

async function search(start = 0, keyword = query.value.trim()) {
  if (loading.value || !props.monitorId) return
  submittedKeyword = keyword
  requestedStart = start
  loading.value = true
  error.value = ''
  if (list.value) list.value.scrollTop = 0
  try {
    const result = await productPlatformApi.search(keyword, { monitor_id: props.monitorId }, start, sort.value)
    if (!result.products || !result.length || result.start === undefined || result.total === undefined) {
      throw new Error('该直播间未绑定星动力商品平台。')
    }
    scopeName.value = result.scope_name
    page.value = { products: result.products, start: result.start, length: result.length, total: result.total }
  } catch (cause) {
    error.value = isXingdongliAuthError(cause)
      ? '星动力登录已失效。请在主窗口的「云端设置 → 平台 → 星动力」更新登录信息，再点击重试。'
      : cause instanceof Error ? cause.message : '商品查询失败，请重试'
  } finally {
    loading.value = false
  }
}

async function updatePin(value?: boolean) {
  if (!invoke || pinBusy.value) return
  pinBusy.value = true
  pinError.value = ''
  try {
    pinned.value = await invoke('xingdongli_products_always_on_top', value === undefined ? undefined : { pinned: value })
  } catch {
    pinError.value = '无法更新窗口置顶状态，请重试。'
  } finally {
    pinBusy.value = false
  }
}

onMounted(() => { void search(); void updatePin() })
</script>

<template>
  <div class="app-canvas h-dvh pt-[var(--titlebar-height)]">
    <WindowTitlebar title="星动力商品列表 · DouyinCut" />
    <div role="main" class="mx-auto flex h-full max-w-[100rem] flex-col gap-3.5 px-3 py-3.5 sm:gap-4 sm:px-5 sm:py-5 lg:gap-5 lg:px-6 lg:py-6">
    <header class="mb-0! flex shrink-0 flex-wrap items-center justify-between gap-2.5">
      <div class="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1.5">
        <div class="grid size-9 shrink-0 place-items-center rounded-xl bg-[var(--accent-tint)] text-[var(--accent-ink)] sm:size-11">
          <LiveIcon name="bolt" class="size-5 sm:size-6" />
        </div>
        <h1 class="text-xl font-bold tracking-tight sm:text-2xl lg:text-3xl">星动力商品列表</h1>
        <AppBadge v-if="page" pill aria-live="polite">共 {{ page.total }} 件商品</AppBadge>
      </div>
      <div v-if="scopeName || invoke" class="ml-auto flex min-w-0 max-w-full items-center gap-2">
        <div v-if="scopeName" class="flex min-w-0 max-w-60 items-center gap-2 rounded-full border border-base-300 bg-base-100 px-2.5 py-1.5 sm:pr-3.5">
          <div class="grid size-7 shrink-0 place-items-center rounded-full bg-warning/30 text-xs font-bold text-base-content" aria-hidden="true">{{ scopeName.slice(0, 1) }}</div>
          <span class="truncate text-sm font-semibold" :title="scopeName">{{ scopeName }}</span>
        </div>
        <AppButton v-if="invoke" :variant="pinned ? 'soft' : 'secondary'" size="sm" icon class="shrink-0"
          aria-label="窗口置顶" :aria-pressed="pinned" :title="pinTitle" :disabled="pinBusy"
          @click="updatePin(!pinned)">
          <LiveIcon name="pin" :class="{ '-rotate-45': !pinned }" />
        </AppButton>
      </div>
    </header>
    <p v-if="pinError" role="alert" class="ui-alert ui-alert-error shrink-0 text-sm">{{ pinError }}</p>
    <p v-if="!monitorId" role="alert" class="ui-alert ui-alert-error">请在直播监控页选择直播间后打开商品列表。</p>
    <template v-else>
      <div class="ui-panel shrink-0">
        <div class="flex flex-col gap-3 p-3 sm:gap-4 sm:p-4 lg:p-5">
          <form class="flex items-center gap-2.5 sm:gap-3.5" autocomplete="off" @submit.prevent="search()">
            <label for="xingdongli-query" class="sr-only m-0 shrink-0 text-sm text-base-content/70 sm:not-sr-only">关键词</label>
            <div class="relative min-w-0 flex-1">
              <LiveIcon name="search" class="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-base-content/55" />
              <input id="xingdongli-query" v-model="query" type="search" class="ui-input pl-9" maxlength="200"
                :disabled="loading" placeholder="搜索商品，留空查看全部" />
            </div>
            <AppButton type="submit" variant="primary" size="md" class="shrink-0 lg:px-6" :disabled="loading">{{ query.trim() ? '搜索' : '查看全部' }}</AppButton>
          </form>
          <div class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-t border-base-300 pt-3 sm:pt-4">
            <div class="flex flex-wrap items-center gap-1.5 sm:gap-2" role="group" aria-label="商品排序">
              <span class="mr-0.5 hidden text-sm text-base-content/60 sm:inline">排序方式</span>
              <AppButton v-for="option in sortOptions" :key="option.key"
                :variant="sort.sort_type === option.key ? 'primary' : 'secondary'"
                size="sm"
                class="rounded-full! px-3"
                :aria-pressed="sort.sort_type === option.key"
                :aria-label="sort.sort_type === option.key ? `${option.label}，${sortDirection.label}` : option.label"
                :disabled="loading" @click="changeSort(option.key)">
                {{ option.label }}<span v-if="sort.sort_type === option.key" aria-hidden="true">{{ sortDirection.arrow }}</span>
              </AppButton>
            </div>
          </div>
        </div>
      </div>
      <div ref="list" class="flex min-h-0 flex-1 flex-col gap-2.5 overflow-y-auto overscroll-contain [scrollbar-gutter:stable] sm:gap-3"
        role="region" aria-label="商品列表" :aria-busy="loading" tabindex="0">
        <div v-if="loading" role="status" class="py-12 text-center text-sm text-base-content/70">
          <span class="ui-spinner ui-spinner-sm" aria-hidden="true"></span>
          <p class="mt-2">正在查询商品…</p>
        </div>
        <div v-else-if="error" role="alert" class="ui-alert ui-alert-error text-sm">
          <span>{{ error }}</span><AppButton variant="secondary" size="sm" @click="search(requestedStart, submittedKeyword)">重试</AppButton>
        </div>
        <template v-else-if="page?.products.length">
          <ProductSearchCard v-for="(item, index) in page.products" :key="item.id ?? index" :product="item"
            :can-add-to-showcase="false" paginated />
        </template>
        <p v-else role="status" class="py-12 text-center text-base-content/70">未查询到商品</p>
      </div>
      <nav v-if="page && page.total" aria-label="商品分页"
        class="flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-base-300 pt-3 sm:pt-4">
        <AppButton variant="secondary" size="sm" class="sm:px-4" aria-label="上一页" :disabled="loading || !!error || !page.start"
          @click="search(Math.max(0, page.start - page.length), submittedKeyword)"><LiveIcon name="sidebar-collapse" />上一页</AppButton>
        <AppBadge pill class="px-3 py-1 text-xs tabular-nums">第 {{ pageNumber }} / {{ pageCount }} 页 · 共 {{ page.total }} 件</AppBadge>
        <AppButton variant="secondary" size="sm" class="sm:px-4" aria-label="下一页" :disabled="loading || !!error || page.start + page.length >= page.total"
          @click="search(page.start + page.length, submittedKeyword)">下一页<LiveIcon name="sidebar-expand" /></AppButton>
      </nav>
    </template>
    </div>
  </div>
</template>
