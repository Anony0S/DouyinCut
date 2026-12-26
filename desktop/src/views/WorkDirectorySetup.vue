<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import ConfirmPopover from '../components/ConfirmPopover.vue'
import WindowTitlebar from '../components/WindowTitlebar.vue'
import { createWorkDirectoryFlow } from '../work-directory'

declare global {
  interface Window {
    __TAURI_INTERNALS__: {
      invoke(command: string, args?: Record<string, unknown>): Promise<any>
    }
  }
}
const flow = createWorkDirectoryFlow((command, args) => window.__TAURI_INTERNALS__.invoke(command, args))
flow.view = reactive(flow.view)
const view = flow.view
const showUI = ref(false)

// Check immediately before mounting to avoid flash
onMounted(async () => {
  await flow.run('inspect')
  // Only show UI if selection or repair is required
  if (view.state === 'selection_required' || view.state === 'repair_required') {
    showUI.value = true
    await window.__TAURI_INTERNALS__.invoke('plugin:window|show')
  }
  // If already configured (state is 'opened'), window will be replaced by workbench
})
</script>

<template>
  <!-- Only show setup UI if selection or repair is required -->
  <div v-if="showUI" class="app-canvas min-h-dvh pt-[var(--titlebar-height)] text-base-content">
    <WindowTitlebar title="DouyinCut · 工作目录" />
    <div class="px-6 py-16">
      <section class="ui-panel mx-auto max-w-2xl" aria-labelledby="setup-title">
        <div class="flex flex-col gap-6 p-8">
          <div>
            <p class="mb-2 text-sm text-[var(--text-muted)]">DouyinCut · 工作数据</p>
            <h1 id="setup-title" class="m-0 text-2xl font-semibold text-[var(--text)]">{{ view.state === 'repair_required' ? '恢复工作目录访问' : '选择工作数据目录' }}</h1>
          </div>
          <p class="m-0">项目、数据库、录制、分析、预览和导出统一保存在此目录，与程序文件分开。</p>
          <p class="m-0 text-sm text-[var(--text-secondary)]">请选择新的空目录，或重新关联原位置的当前格式工作数据。支持中文与空格路径。选定后固定使用原盘符和路径，本版不支持搬迁、改名或多工作区切换。</p>
          <div v-if="view.path" class="ui-surface-subtle p-4">
            <p class="mb-2 mt-0 text-sm text-[var(--text-muted)]">原工作目录</p>
            <p class="m-0 break-all font-mono text-sm">{{ view.path }}</p>
          </div>
          <div v-if="view.message" class="ui-alert" :class="{ 'ui-alert-error': view.state === 'repair_required' }" role="status">
            <span class="whitespace-pre-line break-all">{{ view.message }}</span>
          </div>
          <p v-if="view.busy" class="m-0 text-sm text-[var(--text-secondary)]" role="status">正在验证目录并准备工作台，请稍候……</p>
          <div class="flex flex-wrap items-center justify-end gap-2">
            <ConfirmPopover
              v-if="view.state === 'repair_required'"
              class="mr-auto"
              title="放弃原工作目录并选择新目录？"
              message="将替换原工作目录定位记录（不会删除磁盘已有文件或系统密钥）。确认后请选择新的空目录，或另一个当前格式的工作目录。"
              confirm-label="继续选择新目录"
              confirm-color="error"
              :confirm-action="() => flow.run('select_new')"
              :disabled="view.busy"
              v-slot="{ open, expanded, popoverId }">
              <button
                type="button"
                class="ui-btn ui-btn-secondary ui-btn-md"
                :disabled="view.busy"
                :aria-expanded="expanded"
                :aria-controls="popoverId"
                aria-haspopup="dialog"
                @click="open">
                选择新目录
              </button>
            </ConfirmPopover>
            <button v-if="view.state === 'repair_required'" type="button" class="ui-btn ui-btn-secondary ui-btn-md" :disabled="view.busy" @click="flow.run('inspect')">重试原位置</button>
            <button type="button" class="ui-btn ui-btn-primary ui-btn-md" :disabled="view.busy" @click="flow.run('select')">{{ view.path ? '定位原工作目录' : '选择目录' }}</button>
          </div>
          <p class="m-0 text-xs text-[var(--text-muted)]">取消选择将停留在此页面。目录验证通过前不会启动 API、任务或直播监控。</p>
        </div>
      </section>
    </div>
  </div>
</template>
