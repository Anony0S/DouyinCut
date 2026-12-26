<script setup lang="ts">
import LiveIcon from "../live/LiveIcon.vue"
import AppModal from '../ui/AppModal.vue'
import { computed, onUnmounted, ref, useId, watch } from 'vue'
import { openUrl } from '@tauri-apps/plugin-opener'
import { productPlatformApi, type ProductPlatformStatus } from '../../services/productPlatform'

const props = withDefaults(defineProps<{ open?: boolean; cooldownUntil: number }>(), { open: true })
const emit = defineEmits<{
  close: []
  loggedIn: [status: ProductPlatformStatus]
  codeSent: [until: number]
}>()
const id = useId()
const mobile = ref(''), code = ref(''), error = ref(''), notice = ref('')
const pending = ref(false), sending = ref(false), accepted = ref(false)
const now = ref(Date.now())
const secondsLeft = computed(() => Math.max(0, Math.ceil((props.cooldownUntil - now.value) / 1000)))
const validMobile = computed(() => /^1[2-9]\d{9}$/.test(mobile.value.trim()))
const working = computed(() => pending.value || sending.value)
let disposed = false
let timer: ReturnType<typeof setInterval> | undefined

function stopTimer() {
  if (timer !== undefined) {
    clearInterval(timer)
    timer = undefined
  }
}

watch(
  () => props.open,
  (isOpen) => {
    stopTimer()
    if (isOpen) {
      now.value = Date.now()
      error.value = ''
      notice.value = ''
      timer = setInterval(() => { now.value = Date.now() }, 1000)
    } else {
      mobile.value = ''
      code.value = ''
      error.value = ''
      notice.value = ''
      accepted.value = false
    }
  },
  { immediate: true },
)

async function openAgreement(event: MouseEvent, type: '9' | '10') {
  if (!('__TAURI_INTERNALS__' in window)) return
  event.preventDefault()
  try { await openUrl(`https://e.reduxingxuan.com/treaty/index?type=${type}`) }
  catch { if (!disposed) error.value = '无法打开平台协议，请稍后重试' }
}
function close() {
  if (working.value) return
  mobile.value = ''; code.value = ''
  emit('close')
}
async function sendCode() {
  if (!validMobile.value || working.value || secondsLeft.value || !accepted.value) return
  sending.value = true; error.value = ''; notice.value = ''
  try {
    const result = await productPlatformApi.sendCode(mobile.value.trim())
    if (disposed) return
    now.value = Date.now()
    emit('codeSent', now.value + result.retry_after_seconds * 1000)
    notice.value = '验证码已发送，请查看手机短信'
  } catch (cause) {
    if (!disposed) error.value = cause instanceof Error ? cause.message : '验证码发送失败，请重试'
  } finally { if (!disposed) sending.value = false }
}
async function login() {
  if (!validMobile.value || !/^\d{4,8}$/.test(code.value.trim()) || !accepted.value || working.value) return
  pending.value = true; error.value = ''; notice.value = ''
  try {
    const status = await productPlatformApi.login(mobile.value.trim(), code.value.trim())
    if (!disposed) {
      mobile.value = ''; code.value = ''
      emit('loggedIn', status)
    }
  } catch (cause) {
    if (!disposed) error.value = cause instanceof Error ? cause.message : '登录失败，请重试'
  } finally { if (!disposed) pending.value = false }
}
onUnmounted(() => {
  disposed = true
  stopTimer()
  mobile.value = ''; code.value = ''
})
</script>

<template>
  <AppModal
    :open="open"
    title="登录星斗商品平台"
    description="使用星斗账号的手机号和短信验证码登录。"
    size="sm"
    :closable="!working"
    :aria-labelledby="`${id}-title`"
    @close="close"
  >
    <template #icon><LiveIcon name="shield" /></template>

    <form :id="`${id}-form`" class="mt-1" autocomplete="off" novalidate @submit.prevent="login">
      <label :for="`${id}-mobile`" class="mb-2 mt-0! block text-sm">手机号</label>
      <input :id="`${id}-mobile`" v-model="mobile" class="ui-input w-full" type="tel" inputmode="numeric"
        maxlength="11" pattern="1[2-9][0-9]{9}" required autofocus :disabled="working" placeholder="请输入手机号" />
      <label :for="`${id}-code`" class="mb-2 mt-4 block text-sm">短信验证码</label>
      <div class="flex items-center gap-2">
        <input :id="`${id}-code`" v-model="code" class="ui-input min-w-0 flex-1" type="text" inputmode="numeric" autocomplete="one-time-code"
          maxlength="8" pattern="[0-9]{4,8}" required :disabled="working" placeholder="请输入验证码" />
        <button type="button" class="ui-btn ui-btn-secondary ui-btn-md shrink-0" :disabled="!validMobile || working || secondsLeft > 0 || !accepted" @click="sendCode">
          {{ sending ? '发送中…' : secondsLeft ? `${secondsLeft} 秒后重发` : '获取验证码' }}
        </button>
      </div>
      <label class="mt-4 mb-0! flex items-start gap-2 text-sm text-[var(--text-secondary)]">
        <input v-model="accepted" class="ui-checkbox ui-checkbox-sm mt-0.5 shrink-0" type="checkbox" :disabled="working" />
        <span>我已阅读并同意星斗平台的
          <a class="underline text-[var(--accent-ink)] hover:opacity-80" href="https://e.reduxingxuan.com/treaty/index?type=9" target="_blank" rel="noopener noreferrer" @click="openAgreement($event, '9')">用户协议</a>和
          <a class="underline text-[var(--accent-ink)] hover:opacity-80" href="https://e.reduxingxuan.com/treaty/index?type=10" target="_blank" rel="noopener noreferrer" @click="openAgreement($event, '10')">隐私政策</a>
        </span>
      </label>
      <p v-if="notice" role="status" class="mt-4 mb-0 text-sm text-[var(--ui-status-success-text)]">{{ notice }}</p>
      <div v-if="error" role="alert" class="ui-alert ui-alert-error mt-4 text-sm"><span>{{ error }}</span></div>
    </form>

    <template #footer>
      <button type="button" class="ui-btn ui-btn-secondary ui-btn-md" :disabled="working" @click="close">取消</button>
      <button type="submit" :form="`${id}-form`" class="ui-btn ui-btn-primary ui-btn-md" :disabled="working || !validMobile || !/^\d{4,8}$/.test(code.trim()) || !accepted">
        <span v-if="pending" class="ui-spinner ui-spinner-xs text-current" aria-hidden="true"></span>
        {{ pending ? '登录中…' : '登录' }}
      </button>
    </template>
  </AppModal>
</template>
