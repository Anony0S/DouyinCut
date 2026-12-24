<script setup lang="ts">
import SelectionSlider from "../components/SelectionSlider.vue";
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { storeToRefs } from "pinia";
import { useRoute } from "vue-router";
import { scanDouyinLogin, type CloudConfig } from "../api";
import { cloudApi, type OssConnectionTestResult } from "../services/cloud";
import { modelsApi, type ModelHubState } from "../services/models";
import { useSessionStore } from "../stores/session";
import SecretInput from "../components/SecretInput.vue";
import LiveIcon from "../components/live/LiveIcon.vue";
import ModelProvidersCard from "../components/models/ModelProvidersCard.vue";
import ModelAssignmentsCard from "../components/models/ModelAssignmentsCard.vue";
import ProductPlatformLoginCard from "../components/product/ProductPlatformLoginCard.vue";
import DaduoduoSettingsCard from "../components/product/DaduoduoSettingsCard.vue";
import XingdongliSettingsCard from "../components/product/XingdongliSettingsCard.vue";
import FinecutCloudSettingsCard from "../components/finecut/FinecutCloudSettingsCard.vue";
import { registerExitGuard } from "../exit-guards";

const session = useSessionStore();
const { busy, connected } = storeToRefs(session);

const cloudSections = [
  { id: "model-providers", label: "模型服务商", icon: "server" },
  { id: "model-assignments", label: "默认模型", icon: "sparkles" },
  { id: "oss", label: "OSS 存储", icon: "database" },
  { id: "finecut", label: "智能精剪", icon: "video" },
  { id: "douyin", label: "抖音登录", icon: "qrcode" },
  { id: "product-platform", label: "平台", icon: "store" },
] as const;
type CloudSectionId = (typeof cloudSections)[number]["id"];

const productPlatforms = [
  { id: "xingdou", label: "星斗", desc: "短信登录 · 橱窗", icon: "store" },
  { id: "daduoduo", label: "达多多", desc: "直播间目录同步", icon: "bag" },
  { id: "xingdongli", label: "星动力", desc: "短信登录 · 签约达人", icon: "bolt" },
] as const;
type ProductPlatformId = (typeof productPlatforms)[number]["id"];

const props = defineProps<{
  embedded?: boolean;
  section?: CloudSectionId;
  platform?: ProductPlatformId | null;
}>();

const emit = defineEmits<{
  "meta-change": [meta: Record<CloudSectionId, { status: "ready" | "partial" | "empty"; dirty: boolean }>];
  "navigate-section": [section: CloudSectionId];
}>();

const activeCloudSection = ref<CloudSectionId>(props.section || "model-providers");
const activeProductPlatform = ref<ProductPlatformId>(props.platform || "xingdou");
const platformHints = ref<Partial<Record<ProductPlatformId, { label: string; ok: boolean }>>>({});

function updatePlatformHint(id: ProductPlatformId, hint: { label: string; ok: boolean }) {
  platformHints.value = { ...platformHints.value, [id]: hint };
}

function goToSection(section: CloudSectionId) {
  if (props.embedded) {
    emit("navigate-section", section);
  } else {
    activeCloudSection.value = section;
  }
}

const route = useRoute();
watch(
  () => props.section,
  (value) => {
    if (value) activeCloudSection.value = value;
  },
  { immediate: true },
);
watch(
  () => props.platform,
  (value) => {
    if (value === "daduoduo" || value === "xingdongli" || value === "xingdou") {
      activeProductPlatform.value = value;
    }
  },
  { immediate: true },
);
watch(
  () => route.query.cloudTab,
  (value) => {
    if (props.embedded) return;
    if (value === "text" || value === "cover" || value === "asr") {
      activeCloudSection.value = "model-assignments";
      return;
    }
    const section = cloudSections.find((section) => section.id === value);
    if (section) activeCloudSection.value = section.id;
  },
  { immediate: true },
);
watch(
  () => route.query.platform,
  (value) => {
    if (props.embedded) return;
    activeProductPlatform.value = value === "daduoduo" || value === "xingdongli" ? value : "xingdou";
  },
  { immediate: true },
);

function onCloudTabKeydown(event: KeyboardEvent, index: number) {
  const nextIndex =
    event.key === "ArrowRight"
      ? (index + 1) % cloudSections.length
      : event.key === "ArrowLeft"
        ? (index - 1 + cloudSections.length) % cloudSections.length
        : event.key === "Home"
          ? 0
          : event.key === "End"
            ? cloudSections.length - 1
            : -1;
  if (nextIndex < 0) return;
  event.preventDefault();
  activeCloudSection.value = cloudSections[nextIndex].id;
  (event.currentTarget as HTMLElement).parentElement
    ?.querySelectorAll<HTMLButtonElement>("[role='tab']")
    [nextIndex]?.focus();
}

const modelHub = ref<ModelHubState | null>(null);
const loadingModelHub = ref(false);

const config = ref<CloudConfig>({
  region: "cn",
  base_url: "",
  planner_model: "",
  image_base_url: "",
  image_model: "",
  image_timeout_seconds: 240,
  asr_base_url: "",
  asr_model: "",
  asr_timeout_seconds: 300,
  asr_concurrency: 2,
  oss_endpoint: "",
  oss_bucket: "",
  chat_timeout_seconds: 300,
});
const savedConfig = ref<CloudConfig | null>(null);
const secrets = ref<Record<string, boolean>>({});
const secretPreviews = ref<Record<string, string>>({});

type ServiceSecretName = "oss_access_key_id" | "oss_access_key_secret";
const ossSecretFields: {
  name: ServiceSecretName;
  label: string;
  placeholder: string;
}[] = [
  {
    name: "oss_access_key_id",
    label: "OSS AccessKey ID",
    placeholder: "填写 RAM 用户的 AccessKey ID",
  },
  {
    name: "oss_access_key_secret",
    label: "OSS AccessKey Secret",
    placeholder: "填写 RAM 用户的 AccessKey Secret",
  },
];
const secretDrafts = ref<Record<ServiceSecretName, string>>({
  oss_access_key_id: "",
  oss_access_key_secret: "",
});

const douyinCookie = ref("");
const desktopDouyinLogin = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
const scanningDouyin = ref(false);
const douyinScanMessage = ref("");

const testingOss = ref(false);
const ossTestResult = ref<OssConnectionTestResult | null>(null);
let ossTestVersion = 0;
const canTestOss = computed(
  () =>
    connected.value &&
    !busy.value &&
    !testingOss.value &&
    Boolean(
      config.value.oss_endpoint.trim() &&
        config.value.oss_bucket.trim() &&
        (secretDrafts.value.oss_access_key_id.trim() || secrets.value.oss_access_key_id) &&
        (secretDrafts.value.oss_access_key_secret.trim() || secrets.value.oss_access_key_secret),
    ),
);
watch(
  [
    () => config.value.oss_endpoint,
    () => config.value.oss_bucket,
    () => secretDrafts.value.oss_access_key_id,
    () => secretDrafts.value.oss_access_key_secret,
  ],
  () => {
    ossTestVersion++;
    ossTestResult.value = null;
  },
);

type SectionStatus = "ready" | "partial" | "empty";
type SectionMeta = { status: SectionStatus; dirty: boolean };

const providersMeta = ref<SectionMeta>({ status: "empty", dirty: false });
const assignmentsMeta = ref<SectionMeta>({ status: "empty", dirty: false });
const finecutSectionMeta = ref<SectionMeta>({ status: "empty", dirty: false });

function fieldChanged(keys: (keyof CloudConfig)[]) {
  if (!savedConfig.value) return false;
  return keys.some((key) => config.value[key] !== savedConfig.value?.[key]);
}

function summarizeStatus(items: boolean[]): SectionStatus {
  const done = items.filter(Boolean).length;
  if (done === items.length) return "ready";
  return done > 0 ? "partial" : "empty";
}

function filled(value: string | undefined) {
  return Boolean((value || "").trim());
}

const sectionMeta = computed<Record<CloudSectionId, SectionMeta>>(() => ({
  "model-providers": providersMeta.value,
  "model-assignments": assignmentsMeta.value,
  oss: {
    status: summarizeStatus([
      filled(config.value.oss_endpoint),
      filled(config.value.oss_bucket),
      Boolean(secrets.value.oss_access_key_id),
      Boolean(secrets.value.oss_access_key_secret),
    ]),
    dirty:
      fieldChanged(["oss_endpoint", "oss_bucket"]) ||
      filled(secretDrafts.value.oss_access_key_id) ||
      filled(secretDrafts.value.oss_access_key_secret),
  },
  finecut: finecutSectionMeta.value,
  douyin: {
    status: secrets.value.douyin_cookie ? "ready" : "empty",
    dirty: filled(douyinCookie.value),
  },
  "product-platform": {
    status: "empty",
    dirty: false,
  },
}));

const hasUnsavedChanges = computed(
  () =>
    providersMeta.value.dirty ||
    assignmentsMeta.value.dirty ||
    finecutSectionMeta.value.dirty ||
    sectionMeta.value.oss.dirty ||
    sectionMeta.value.douyin.dirty,
);

function statusLabel(status: SectionStatus) {
  if (status === "ready") return "已配置";
  if (status === "partial") return "未完整配置";
  return "未配置";
}

function statusBadgeClass(status: SectionStatus) {
  if (status === "ready") return "badge-success";
  if (status === "partial") return "badge-warning";
  return "badge-ghost";
}

let unregisterExitGuard: (() => void) | undefined;
let disposed = false;

async function testOssConnection() {
  if (!canTestOss.value) return;
  const version = ++ossTestVersion;
  const started = Date.now();
  testingOss.value = true;
  ossTestResult.value = null;
  try {
    const result = await cloudApi.testOss(
      { oss_endpoint: config.value.oss_endpoint, oss_bucket: config.value.oss_bucket },
      secretDrafts.value.oss_access_key_id.trim(),
      secretDrafts.value.oss_access_key_secret.trim(),
    );
    if (!disposed && version === ossTestVersion) ossTestResult.value = result;
  } catch (cause) {
    if (!disposed && version === ossTestVersion) {
      ossTestResult.value = {
        ok: false,
        elapsed_ms: Date.now() - started,
        message: cause instanceof Error ? cause.message : "测试失败，请重试",
      };
    }
  } finally {
    if (!disposed) testingOss.value = false;
  }
}

async function loadSettings() {
  loadingModelHub.value = true;
  try {
    const [cloudResult, hubResult] = await Promise.all([
      cloudApi.load(),
      modelsApi.load().catch(() => null),
    ]);
    if (disposed) return;
    config.value = cloudResult.config;
    savedConfig.value = cloudResult.config;
    secrets.value = cloudResult.secrets;
    secretPreviews.value = cloudResult.secret_previews;
    if (hubResult) modelHub.value = hubResult;
  } finally {
    if (!disposed) loadingModelHub.value = false;
  }
}

function onHubUpdated(updated: ModelHubState) {
  modelHub.value = updated;
}

async function saveOssSettings() {
  if (testingOss.value) return;
  await session.act(async () => {
    const saved = await cloudApi.saveOss({
      oss_endpoint: config.value.oss_endpoint,
      oss_bucket: config.value.oss_bucket,
    });
    config.value = { ...config.value, oss_endpoint: saved.oss_endpoint, oss_bucket: saved.oss_bucket };
    savedConfig.value = {
      ...(savedConfig.value || config.value),
      oss_endpoint: saved.oss_endpoint,
      oss_bucket: saved.oss_bucket,
    };
    for (const { name } of ossSecretFields) {
      const value = secretDrafts.value[name].trim();
      if (!value) continue;
      const result = await cloudApi.saveSecret(name, value);
      secretDrafts.value[name] = "";
      secrets.value[name] = true;
      secretPreviews.value[name] = result.preview;
    }
    session.message = "OSS 存储配置已保存";
  });
}

async function saveDouyinCookie() {
  if (scanningDouyin.value) return;
  await session.act(async () => {
    const value = douyinCookie.value.trim();
    if (!value) return;
    const result = await cloudApi.saveSecret("douyin_cookie", value);
    douyinCookie.value = "";
    secrets.value.douyin_cookie = true;
    secretPreviews.value.douyin_cookie = result.preview;
    session.message =
      "抖音登录 Cookie 已保存到应用设置；停止并恢复监控后生效，当前场次会先完成收尾";
  });
}

async function openDouyinScan() {
  if (!desktopDouyinLogin || scanningDouyin.value || busy.value || !connected.value) return;
  scanningDouyin.value = true;
  douyinScanMessage.value = "";
  try {
    const result = await scanDouyinLogin();
    if (disposed) return;
    if (result.state === "cancelled") {
      douyinScanMessage.value = "已取消扫码登录";
      return;
    }
    secrets.value.douyin_cookie = true;
    secretPreviews.value.douyin_cookie = result.preview;
    douyinCookie.value = "";
    douyinScanMessage.value = "抖音登录状态已保存，停止并恢复监控后生效。";
  } catch (cause) {
    if (!disposed) session.report(cause);
  } finally {
    scanningDouyin.value = false;
  }
}

onMounted(() => {
  unregisterExitGuard = registerExitGuard(() => hasUnsavedChanges.value);
  void session.act(loadSettings);
});

watch(
  sectionMeta,
  (meta) => {
    if (props.embedded) emit("meta-change", meta);
  },
  { immediate: true, deep: true },
);

defineExpose({ hasUnsavedChanges, sectionMeta });

onUnmounted(() => {
  unregisterExitGuard?.();
  disposed = true;
  douyinCookie.value = "";
  secretDrafts.value = { oss_access_key_id: "", oss_access_key_secret: "" };
});
</script>

<template>
  <section class="settings-panel w-full min-w-0" :class="embedded ? 'is-embedded' : 'mx-auto max-w-[820px] pb-8'">
    <div v-if="!embedded" class="cloud-page-heading">
      <div class="min-w-0">
        <h1 class="page-title"><LiveIcon name="settings" />云端设置</h1>
        <p class="cloud-page-subtitle">统一管理模型服务商、默认模型、对象存储与直播选品账号，各卡片独立保存。</p>
      </div>
      <div class="cloud-security-pill" title="模型密钥、OSS 凭据与平台令牌均保存在本机 Windows 凭据管理器">
        <LiveIcon name="shield" />
        <span>凭据管理器本地加密</span>
      </div>
    </div>

    <div v-if="!embedded" class="settings-tabs" role="tablist" aria-label="云端设置">
      <SelectionSlider :selection="activeCloudSection" />
      <button
        v-for="(section, index) in cloudSections"
        :id="`settings-tab-${section.id}`"
        :key="section.id"
        type="button"
        role="tab"
        :aria-selected="activeCloudSection === section.id"
        :aria-controls="`settings-panel-${section.id}`"
        :tabindex="activeCloudSection === section.id ? 0 : -1"
        :class="{ active: activeCloudSection === section.id }"
        @click="activeCloudSection = section.id"
        @keydown="onCloudTabKeydown($event, index)"
      >
        <LiveIcon :name="section.icon" />
        <span>{{ section.label }}</span>
        <span
          v-if="sectionMeta[section.id].dirty"
          class="tab-status-dot bg-primary"
          title="有未保存的更改"
          aria-hidden="true"
        ></span>
        <span
          v-else-if="sectionMeta[section.id].status === 'ready'"
          class="tab-status-dot bg-success"
          title="已配置"
          aria-hidden="true"
        ></span>
        <span
          v-else-if="sectionMeta[section.id].status === 'partial'"
          class="tab-status-dot bg-warning"
          title="未完整配置"
          aria-hidden="true"
        ></span>
      </button>
    </div>

    <div class="cloud-settings-panels">
      <ModelProvidersCard
        v-show="activeCloudSection === 'model-providers'"
        :hub="modelHub"
        :loading="loadingModelHub"
        @hub-updated="onHubUpdated"
        @meta-change="providersMeta = $event"
        @open-assignments="goToSection('model-assignments')"
      />

      <ModelAssignmentsCard
        v-show="activeCloudSection === 'model-assignments'"
        :hub="modelHub"
        @hub-updated="onHubUpdated"
        @meta-change="assignmentsMeta = $event"
        @open-providers="goToSection('model-providers')"
      />

      <section
        id="settings-panel-oss"
        v-show="activeCloudSection === 'oss'"
        role="tabpanel"
        aria-labelledby="settings-tab-oss"
        class="settings-card"
      >
        <div class="settings-card-header">
          <div class="settings-card-title-group">
            <div class="settings-service-icon is-oss" aria-hidden="true">
              <LiveIcon name="database" />
            </div>
            <div class="min-w-0">
              <h2>OSS 存储</h2>
              <p>语音识别依赖私有 Bucket 上传分段音频并生成临时签名地址。</p>
            </div>
          </div>
          <div class="flex shrink-0 items-center gap-1.5">
            <span v-if="sectionMeta.oss.dirty" class="badge badge-soft badge-primary badge-sm">未保存</span>
            <span class="badge badge-soft badge-sm" :class="statusBadgeClass(sectionMeta.oss.status)">
              {{ statusLabel(sectionMeta.oss.status) }}
            </span>
          </div>
        </div>
        <div class="settings-card-body">
          <form class="settings-form" autocomplete="off" @submit.prevent="saveOssSettings">
            <div class="settings-oss-grid">
              <div class="settings-field">
                <label for="oss-endpoint">
                  <span>OSS Endpoint</span>
                  <span class="settings-field-meta">HTTPS 域名</span>
                </label>
                <input
                  id="oss-endpoint"
                  v-model="config.oss_endpoint"
                  class="settings-input-mono"
                  placeholder="https://oss-cn-beijing.aliyuncs.com"
                />
              </div>

              <div class="settings-field">
                <label for="oss-bucket">
                  <span>OSS Bucket</span>
                  <span class="settings-field-meta">私有读写</span>
                </label>
                <input
                  id="oss-bucket"
                  v-model="config.oss_bucket"
                  class="settings-input-mono"
                  placeholder="私有 Bucket 名称"
                />
              </div>
            </div>

            <div class="secret-fields">
              <div
                v-for="field in ossSecretFields"
                :key="field.name"
                class="settings-field secret-field"
              >
                <label :for="field.name">
                  <span>{{ field.label }}</span>
                  <span class="secret-field-status" :class="{ 'is-configured': Boolean(secrets[field.name]) }">
                    {{ secrets[field.name] ? "已配置" : "未配置" }}
                  </span>
                </label>
                <div class="secret-field-controls">
                  <SecretInput
                    :id="field.name"
                    v-model="secretDrafts[field.name]"
                    :saved="Boolean(secrets[field.name])"
                    :secret-name="field.name"
                    :preview="secretPreviews[field.name] || ''"
                    :disabled="busy"
                    :placeholder="field.placeholder"
                  />
                </div>
              </div>
            </div>

            <div class="settings-callout">
              <LiveIcon name="info" />
              <span>建议为私有 Bucket 的 <code>douyincut/audio/</code> 前缀配置 7 天自动过期生命周期规则；密钥留空保留原凭据。</span>
            </div>

            <p v-if="testingOss" role="status" class="settings-callout m-0">
              <span class="loading loading-spinner loading-xs text-primary shrink-0 mt-0.5" aria-hidden="true"></span>
              <span>正在测试 OSS，请稍候…</span>
            </p>
            <div
              v-if="ossTestResult"
              :role="ossTestResult.ok ? 'status' : 'alert'"
              class="settings-test-result"
              :class="ossTestResult.ok ? 'is-ok' : 'is-err'"
            >
              <div class="settings-test-result-main">
                <LiveIcon :name="ossTestResult.ok ? 'check' : 'alert'" />
                <span>{{ ossTestResult.message }}</span>
              </div>
              <div class="settings-test-result-meta">
                <span class="settings-test-pill">{{ (ossTestResult.elapsed_ms / 1000).toFixed(1) }} 秒</span>
              </div>
            </div>

            <div class="settings-card-footer">
              <p class="settings-footer-note">
                测试仅上传极小测试对象并由生命周期清理，不保存表单或上传音视频（最多等待 30 秒）。
              </p>
              <div class="settings-actions">
                <button
                  type="button"
                  class="btn btn-sm btn-outline settings-btn-outline"
                  :disabled="!canTestOss"
                  @click="testOssConnection"
                >
                  <span
                    v-if="testingOss"
                    class="loading loading-spinner loading-xs"
                    aria-hidden="true"
                  ></span>
                  {{ testingOss ? "测试中…" : "测试 OSS" }}
                </button>
                <button class="btn btn-sm btn-primary" :disabled="busy || testingOss || !connected">
                  保存 OSS 配置
                </button>
              </div>
            </div>
          </form>
        </div>
      </section>

      <FinecutCloudSettingsCard
        v-show="activeCloudSection === 'finecut'"
        @meta-change="finecutSectionMeta = $event"
      />

      <section
        id="settings-panel-douyin"
        v-show="activeCloudSection === 'douyin'"
        role="tabpanel"
        aria-labelledby="settings-tab-douyin"
        class="settings-card"
      >
        <div class="settings-card-header">
          <div class="settings-card-title-group">
            <div class="settings-service-icon is-douyin" aria-hidden="true">
              <LiveIcon name="qrcode" />
            </div>
            <div class="min-w-0">
              <h2>抖音登录</h2>
              <p>{{ desktopDouyinLogin ? "用手机抖音扫描官方页面二维码自动保存登录态，也可手动粘贴 Cookie。" : "请在 Windows 桌面应用中扫码，也可手动填写 Cookie。" }}</p>
            </div>
          </div>
          <div class="flex shrink-0 items-center gap-1.5">
            <span v-if="sectionMeta.douyin.dirty" class="badge badge-soft badge-primary badge-sm">未保存</span>
            <span class="badge badge-soft badge-sm" :class="statusBadgeClass(sectionMeta.douyin.status)">
              {{ statusLabel(sectionMeta.douyin.status) }}
            </span>
          </div>
        </div>
        <div class="settings-card-body">
          <form class="settings-form" @submit.prevent="saveDouyinCookie">
            <div class="settings-field secret-field">
              <label for="douyin-cookie">
                <span>抖音登录 Cookie</span>
                <span class="secret-field-status" :class="{ 'is-configured': Boolean(secrets.douyin_cookie) }">
                  {{ secrets.douyin_cookie ? "已配置" : "未配置" }}
                </span>
              </label>
              <div class="secret-field-controls flex-col items-stretch! sm:flex-row sm:items-center!">
                <SecretInput
                  id="douyin-cookie"
                  v-model="douyinCookie"
                  :saved="Boolean(secrets.douyin_cookie)"
                  secret-name="douyin_cookie"
                  :preview="secretPreviews.douyin_cookie || ''"
                  :disabled="busy || scanningDouyin"
                  placeholder="粘贴 Cookie 请求头内容"
                />
                <div class="flex shrink-0 flex-wrap gap-2">
                  <button
                    type="submit"
                    class="btn btn-sm btn-outline settings-btn-outline"
                    :disabled="busy || scanningDouyin || !connected || !douyinCookie.trim()"
                  >
                    保存 Cookie
                  </button>
                  <button
                    v-if="desktopDouyinLogin"
                    type="button"
                    class="btn btn-sm btn-primary"
                    :disabled="busy || !connected || scanningDouyin"
                    @click="openDouyinScan"
                  >
                    <span v-if="scanningDouyin" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
                    {{ scanningDouyin ? "等待扫码…" : secrets.douyin_cookie ? "重新扫码登录" : "扫码登录" }}
                  </button>
                </div>
              </div>
              <p class="hint">用于直播商品监听与商品详情查询，保存后对新启动的直播监控场次生效。</p>
              <p v-if="desktopDouyinLogin && (scanningDouyin || douyinScanMessage)" class="settings-callout mt-2! text-primary!" role="status">
                <LiveIcon name="info" />
                <span>{{ scanningDouyin ? "请在抖音官网窗口扫码，关闭该窗口可取消。" : douyinScanMessage }}</span>
              </p>
            </div>
          </form>
        </div>
      </section>

      <section
        v-if="activeCloudSection === 'product-platform'"
        id="settings-panel-product-platform"
        role="tabpanel"
        aria-labelledby="settings-tab-product-platform"
      >
        <div class="settings-card min-w-0">
          <div class="platform-switcher-bar">
            <nav class="platform-switcher-grid" aria-label="商品平台">
              <button
                v-for="platform in productPlatforms"
                :key="platform.id"
                type="button"
                class="platform-switch-card"
                :class="{ active: activeProductPlatform === platform.id }"
                :aria-label="platform.label"
                :aria-pressed="activeProductPlatform === platform.id"
                @click="activeProductPlatform = platform.id"
              >
                <div class="platform-switch-copy">
                  <span class="platform-switch-title">
                    <LiveIcon :name="platform.icon" />
                    <span>{{ platform.label }}</span>
                  </span>
                  <span class="platform-switch-desc">{{ platform.desc }}</span>
                </div>
                <span
                  v-if="platformHints[platform.id]"
                  class="badge badge-soft badge-xs shrink-0"
                  :class="platformHints[platform.id]?.ok ? 'badge-success' : 'badge-ghost'"
                >
                  {{ platformHints[platform.id]?.label }}
                </span>
              </button>
            </nav>
          </div>
          <ProductPlatformLoginCard
            v-if="activeProductPlatform === 'xingdou'"
            @status-change="updatePlatformHint('xingdou', $event)"
          />
          <DaduoduoSettingsCard
            v-else-if="activeProductPlatform === 'daduoduo'"
            @status-change="updatePlatformHint('daduoduo', $event)"
          />
          <XingdongliSettingsCard
            v-else
            @status-change="updatePlatformHint('xingdongli', $event)"
          />
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.cloud-page-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px 16px;
  margin-bottom: 18px;
}

.cloud-page-heading h1 {
  margin: 0;
  font-size: 22px;
  font-weight: 650;
  line-height: 1.3;
}

.cloud-page-subtitle {
  margin: 5px 0 0;
  color: var(--text-muted);
  font-size: 13px;
  line-height: 1.5;
}

.cloud-security-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: none;
  margin-top: 2px;
  padding: 5px 10px;
  border: 1px solid var(--app-border);
  border-radius: 9999px;
  background: var(--color-base-100);
  color: var(--text-secondary);
  font-size: 11.5px;
  font-weight: 500;
  white-space: nowrap;
}

.cloud-security-pill .live-icon {
  width: 13px;
  height: 13px;
  color: var(--color-success);
}

.tab-status-dot {
  flex: none;
  width: 5.5px;
  height: 5.5px;
  border-radius: 9999px;
}

.platform-switcher-bar {
  padding: 14px 22px;
  border-bottom: 1px solid var(--app-border);
  background: var(--surface-soft);
}

.platform-switcher-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}

.platform-switch-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
  padding: 9px 12px;
  border: 1px solid var(--app-border);
  border-radius: 9px;
  background: var(--card-bg);
  box-shadow: var(--card-shadow);
  color: var(--text-secondary);
  text-align: left;
  transition: border-color 140ms ease, background 140ms ease, color 140ms ease, box-shadow 140ms ease;
}

.platform-switch-card:hover:not(.active) {
  border-color: var(--accent-border);
  color: var(--color-base-content);
}

.platform-switch-card.active {
  border-color: var(--color-primary);
  background: var(--accent-soft);
  color: var(--color-base-content);
  box-shadow: 0 0 0 1px var(--accent-border);
}

.platform-switch-copy {
  display: grid;
  gap: 1px;
  min-width: 0;
}

.platform-switch-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  line-height: 1.35;
}

.platform-switch-title .live-icon {
  width: 14px;
  height: 14px;
  flex: none;
  opacity: 0.78;
}

.platform-switch-card.active .platform-switch-title .live-icon {
  color: var(--color-primary);
  opacity: 1;
}

.platform-switch-desc {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-muted);
  font-size: 11px;
  line-height: 1.35;
}

@media (max-width: 600px) {
  .platform-switcher-bar {
    padding: 12px 16px;
  }

  .platform-switcher-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
