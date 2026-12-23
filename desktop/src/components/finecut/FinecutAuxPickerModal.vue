<script setup lang="ts">
import type { VideoProject } from '../../api'
import { formatMillis } from '../../services/finecut'
import LiveIcon from '../live/LiveIcon.vue'

defineProps<{
  open: boolean
  search: string
  catalog: VideoProject[]
  selectedIds: string[]
  sourceCount: number
  page: number
  pages: number
}>()

defineEmits<{
  close: []
  'update:search': [value: string]
  search: []
  add: [project: VideoProject]
  page: [page: number]
}>()
</script>

<template>
  <Transition name="app-modal">
    <div v-if="open" class="modal modal-open" role="presentation">
      <section class="modal-box fc-modal-box" role="dialog" aria-modal="true" aria-labelledby="fc-aux-title">
        <div class="flex items-center justify-between gap-2">
          <h2 id="fc-aux-title" class="dialog-title">
            <LiveIcon name="plus" />已有素材（已选 {{ sourceCount }}/8）
          </h2>
          <button type="button" class="btn btn-xs btn-ghost btn-square dialog-close" aria-label="关闭" @click="$emit('close')">
            <LiveIcon name="close" />
          </button>
        </div>
        <p class="text-xs fc-muted m-0">
          请仅添加同一商品的其他场次或细节实拍视频（如无声近景、不同尺码上身），Agent 不会跨项目自动检索未添加的视频。
        </p>
        <div class="flex items-center gap-2">
          <input
            :value="search"
            type="search"
            autocomplete="off"
            class="input input-sm input-bordered flex-1"
            placeholder="搜索项目名或商品名…"
            @input="$emit('update:search', ($event.target as HTMLInputElement).value)"
            @keydown.enter.prevent="$emit('search')"
          />
          <button type="button" class="btn btn-sm btn-soft" @click="$emit('search')">搜索</button>
        </div>
        <div class="fc-modal-scroll">
          <div
            v-for="proj in catalog"
            :key="proj.id"
            class="fc-project-row"
            :class="{ 'is-chosen': selectedIds.includes(proj.id) }"
          >
            <div class="fc-project-info">
              <div class="fc-project-title">{{ proj.name }}</div>
              <div class="fc-project-meta">
                <span>{{ proj.product_name || '未填商品名' }}</span>
                <span>{{ formatMillis(Math.floor(proj.duration_us / 1000)) }}</span>
              </div>
            </div>
            <button
              v-if="!selectedIds.includes(proj.id)"
              type="button"
              class="btn btn-xs btn-primary btn-soft"
              :disabled="sourceCount >= 8"
              @click="$emit('add', proj)"
            >
              添加
            </button>
            <span v-else class="badge badge-xs badge-ghost">已在范围中</span>
          </div>
        </div>
        <div v-if="pages > 1" class="flex items-center justify-between text-xs">
          <button type="button" class="btn btn-xs btn-ghost" :disabled="page <= 1" @click="$emit('page', page - 1)">
            上一页
          </button>
          <span class="fc-muted">第 {{ page }} / {{ pages }} 页</span>
          <button type="button" class="btn btn-xs btn-ghost" :disabled="page >= pages" @click="$emit('page', page + 1)">
            下一页
          </button>
        </div>
        <div class="modal-action mt-0">
          <button type="button" class="btn btn-sm btn-primary" @click="$emit('close')">完成</button>
        </div>
      </section>
      <div class="modal-backdrop" @click="$emit('close')"></div>
    </div>
  </Transition>
</template>
