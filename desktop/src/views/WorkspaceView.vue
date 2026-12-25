<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useRoute, useRouter } from 'vue-router'
import { duration, seconds } from '../api'
import { validateForm } from '../utils/formValidation'
import type { Clip, Plan } from '../api'
import { useTranscriptWindow } from '../composables/useTranscriptWindow'
import { transcriptSelection, findMatchingTranscriptIndices, isTranscriptSentenceCoveredByClip, isTranscriptSentenceSelected, transcriptTextForSpan, useProjectStore, type TranscriptSentence } from '../stores/project'
import { useSessionStore } from '../stores/session'
import { jobStateBadgeClass, kindLabels, stateLabels } from '../presentation'
import { useWorkspace } from '../workspace'
import { useVideoImport } from '../composables/useVideoImport'
import LiveIcon from '../components/live/LiveIcon.vue'
import JobErrorDetails from '../components/JobErrorDetails.vue'
import ConfirmPopover from '../components/ConfirmPopover.vue'
import CoverPromptPicker from '../components/CoverPromptPicker.vue'
import EditingPromptPicker from '../components/EditingPromptPicker.vue'
import ModelSelectMenu from '../components/models/ModelSelectMenu.vue'
import { projectsApi, type CoverReference } from '../services/projects'
import {
  effectiveRoleBinding,
  modelsApi,
  resolveBindingDisplay,
  type ModelBinding,
  type ModelHubState,
} from '../services/models'
import { productPlatformApi, isProductPlatformAuthError, isXingdongliAuthError } from '../services/productPlatform'
const props = withDefaults(defineProps<{ active?: boolean }>(), { active: true })
const project=useProjectStore(),session=useSessionStore(),workspace=useWorkspace(),route=useRoute(),router=useRouter()
const lastRouteProjectId=ref(typeof route.params.id==='string'?route.params.id:'')
watch([()=>props.active,()=>route.params.id],([isActive,paramId])=>{
  if(!isActive) return
  lastRouteProjectId.value=typeof paramId==='string'?paramId:''
},{immediate:true})
const routeProjectId=computed(()=>lastRouteProjectId.value)
const {busy,connected,pendingImportId}=storeToRefs(session)
const {assetId,activeAsset,productName,promptId,promptName,instructions,targetSeconds,toleranceSeconds,refreshAsr,analyzingAsset,
 latestAnalysis,transcript,transcriptVisible,transcriptLoading,assetJobs,selectedPlan,canUndoClips,previewArtifact,assetPlans,planDirty}=storeToRefs(project)
const numberedPlans = computed(() => assetPlans.value.map((plan, index) => ({
  plan,
  number: assetPlans.value.length - index,
})))
const {analyze,ensureTranscriptLoaded,loadTranscript,insertTranscriptSentence,removeClip: removeClipFromPlan,undoClips,clearClipHistory,savePlan,restorePlan,deletePlan,createJianyingDraft,moveClip,moveClipTo}=project
const filterShortFillers = ref(false)
const fillerMaxChars = ref<number | ''>(5)
const fillerMaxSeconds = ref<number | ''>(1)
const modelHub = ref<ModelHubState | null>(null)
const selectedRoughcutModel = ref<ModelBinding | null>(null)
const defaultRoughcutDisplay = computed(() =>
  resolveBindingDisplay(modelHub.value, effectiveRoleBinding(modelHub.value, 'roughcut')),
)
const defaultRoughcutChipLabel = computed(() => defaultRoughcutDisplay.value?.modelLabel || '默认模型')
const defaultRoughcutSubLabel = computed(() =>
  defaultRoughcutDisplay.value
    ? `默认：${defaultRoughcutDisplay.value.providerName} · ${defaultRoughcutDisplay.value.modelLabel}`
    : '使用「默认模型」设置中的粗剪模型',
)
async function refreshModelHub() {
  if (!connected.value) return
  try {
    modelHub.value = await modelsApi.load()
  } catch {
    // Keep existing snapshot on transient error.
  }
}
watch(connected, (ok) => {
  if (ok) void refreshModelHub()
}, { immediate: true })
watch(() => session.settingsModalOpen, (open, wasOpen) => {
  if (wasOpen && !open) void refreshModelHub()
})
watch(assetId, () => {
  filterShortFillers.value = false
  fillerMaxChars.value = 5
  fillerMaxSeconds.value = 1
  selectedRoughcutModel.value = null
})
function submitAnalysis() {
  if (!filterShortFillers.value) return analyze(null, selectedRoughcutModel.value)
  if (fillerMaxChars.value === '' || fillerMaxSeconds.value === '') return
  return analyze(
    { max_chars: fillerMaxChars.value, max_duration_ms: Math.round(fillerMaxSeconds.value * 1000) },
    selectedRoughcutModel.value,
  )
}
const {chooseNewVideo}=useVideoImport()
const controlJob=workspace.controlJob
const productImages=ref<CoverReference[]>([]), selectedReferenceId=ref('')
const uploadedImages=ref<CoverReference[]>([])
const coverReferences=computed(()=>[
  ...uploadedImages.value.map(image=>({...image, uploaded:true})),
  ...productImages.value.map(image=>({...image, uploaded:false})),
])
const productImageStates=ref<Record<string,'loading'|'loaded'|'error'>>({})
const matchedProductTitle=ref('')
const coverImageKeyword=ref('')
const coverPrompt=ref('')
const showCoverPrompts=ref(false)
const coverError=ref(''), coverBusy=ref(false), loadingCoverImages=ref(false)
const platformImageError=ref(''), platformLoginRequired=ref<'xingdou' | 'xingdongli' | null>(null), uploadingCoverImage=ref(false)
const loadingUploadedImages=ref(false), deletingCoverImage=ref('')
const coverUploadInput=ref<HTMLInputElement|null>(null)
let coverDialogVersion=0
const coverDialog=ref<HTMLDialogElement|null>(null)
const originalDialog=ref<HTMLDialogElement|null>(null)
const originalState=ref<'loading'|'loaded'|'error'>('loading')
const originalJobId=ref('')
const coverPreviewState=ref<'loading'|'loaded'|'error'>('loading')
const matchingCoverJobs=computed(()=>assetJobs.value.filter(job=>job.kind==='cover'&&job.payload?.plan_id===selectedPlan.value?.id&&job.payload?.revision===selectedPlan.value?.revision).sort((a,b)=>b.created-a.created))
const successfulCoverJobs=computed(()=>matchingCoverJobs.value.filter(job=>job.state==='succeeded'&&typeof job.result?.cover_id==='string'))
const selectedCoverJob=computed(()=>successfulCoverJobs.value[0]||null)
const activeCoverJob=computed(()=>matchingCoverJobs.value.find(job=>['queued','running','pause_requested','paused','cancel_requested'].includes(job.state))||null)
watch(()=>selectedCoverJob.value?.id,()=>{coverPreviewState.value='loading'})
function coverMediaUrl(jobId:string) { return `/api/v1/assets/${encodeURIComponent(assetId.value)}/covers/${encodeURIComponent(jobId)}/media` }
function originalMediaUrl(jobId:string) { return `/api/v1/assets/${encodeURIComponent(assetId.value)}/covers/${encodeURIComponent(jobId)}/original` }
async function openOriginal() { originalState.value='loading'; originalJobId.value=selectedCoverJob.value?.id||''; await nextTick(); originalDialog.value?.showModal() }
function closeOriginal() { originalDialog.value?.close(); originalJobId.value='' }
function markCoverPreviewLoaded() { coverPreviewState.value='loaded' }
function markCoverPreviewFailed() { coverPreviewState.value='error' }
const canGenerateCover=computed(()=>Boolean(connected.value&&selectedPlan.value&&activeAsset.value&&coverPrompt.value.trim()&&
  productImageStates.value[selectedReferenceId.value]==='loaded'&&
  !planDirty.value&&!activeCoverJob.value&&!coverBusy.value&&!uploadingCoverImage.value&&!deletingCoverImage.value))
const canCreateCoveredDraft=computed(()=>Boolean(selectedCoverJob.value&&!busy.value&&!coverBusy.value&&!planDirty.value&&
  !loadingCoverImages.value&&!loadingUploadedImages.value&&!uploadingCoverImage.value&&!deletingCoverImage.value))
function handleCoverPlatformError(error:unknown, message:string) {
  platformImageError.value=error instanceof Error?error.message:message
  platformLoginRequired.value=isProductPlatformAuthError(error) ? 'xingdou' : isXingdongliAuthError(error) ? 'xingdongli' : null
}
async function openCoverDraftDialog() {
  const plan=selectedPlan.value
  const asset=activeAsset.value
  if(!plan||planDirty.value||!asset||!connected.value||coverBusy.value) return
  const version=++coverDialogVersion
  coverError.value=''; matchedProductTitle.value=''; productImages.value=[]; selectedReferenceId.value=''
  platformImageError.value=''; platformLoginRequired.value=null; loadingCoverImages.value=false
  uploadedImages.value=[]; productImageStates.value={}; uploadingCoverImage.value=false
  deletingCoverImage.value=''; loadingUploadedImages.value=true
  const original=productName.value.trim()
  coverImageKeyword.value=original
  coverPrompt.value=''
  showCoverPrompts.value=true
  await nextTick()
  if(version!==coverDialogVersion) return
  coverDialog.value?.showModal()
  await Promise.all([loadUploadedCoverImages(asset.id,version),loadCoverImages(false)])
}
function closeCoverDraftDialog() {
  if(coverBusy.value) return
  coverDialogVersion++
  coverDialog.value?.close()
  showCoverPrompts.value=false
}
watch([assetId,()=>selectedPlan.value?.id,()=>selectedPlan.value?.revision],()=>{
  coverDialogVersion++
  if(coverDialog.value?.open) coverDialog.value.close()
  showCoverPrompts.value=false
},{flush:'sync'})
async function loadCoverImages(refresh=false) {
  const keyword=coverImageKeyword.value.trim()
  const currentAsset=assetId.value
  if(!keyword||!currentAsset||loadingCoverImages.value) return
  const version=coverDialogVersion
  platformImageError.value=''; platformLoginRequired.value=null; loadingCoverImages.value=true
  matchedProductTitle.value=''
  for(const image of productImages.value) delete productImageStates.value[image.id]
  productImages.value=[]
  selectAvailableCoverReference()
  try {
    const match=await productPlatformApi.searchCoverProduct(currentAsset,keyword,refresh)
    if(version!==coverDialogVersion) return
    if(!match.product?.id) {platformImageError.value='平台未查询到可取图的商品';return}
    const images=match.reference_images ?? (await productPlatformApi.images(currentAsset,match.product.id,refresh)).images
    if(version!==coverDialogVersion) return
    matchedProductTitle.value=match.product.title||''
    productImages.value=images
    selectAvailableCoverReference()
    if(!images.length) platformImageError.value=match.reference_image_error||'该商品没有可用图片'
  } catch(error) {
    if(version===coverDialogVersion) handleCoverPlatformError(error,'获取商品图片失败，请重试')
  } finally {
    if(version===coverDialogVersion) loadingCoverImages.value=false
  }
}
function selectAvailableCoverReference() {
  const usable=coverReferences.value.filter(image=>productImageStates.value[image.id]!=='error')
  if(!usable.some(image=>image.id===selectedReferenceId.value)) selectedReferenceId.value=usable[0]?.id||''
}
async function loadUploadedCoverImages(currentAsset:string,version:number) {
  try {
    const result=await projectsApi.uploadedCoverReferences(currentAsset)
    if(version!==coverDialogVersion) return
    uploadedImages.value=result.images
    selectAvailableCoverReference()
  } catch(error) {
    if(version===coverDialogVersion) coverError.value=error instanceof Error?error.message:'无法读取已上传的图片'
  } finally {
    if(version===coverDialogVersion) loadingUploadedImages.value=false
  }
}
async function uploadCoverImage(event:Event) {
  const input=event.target as HTMLInputElement
  const file=input.files?.[0]
  input.value=''
  if(!file||!assetId.value||uploadingCoverImage.value||loadingUploadedImages.value||deletingCoverImage.value||coverBusy.value) return
  if(file.size>20*1024*1024) {coverError.value='参考图片不能超过 20 MB';return}
  const version=coverDialogVersion
  uploadingCoverImage.value=true
  coverError.value=''
  try {
    const image=await projectsApi.uploadCoverReference(assetId.value,file)
    if(version!==coverDialogVersion) return
    if(!uploadedImages.value.some(item=>item.id===image.id)) uploadedImages.value.unshift(image)
    selectedReferenceId.value=image.id
  } catch(error) {
    if(version===coverDialogVersion) coverError.value=error instanceof Error?error.message:'上传参考图失败，请重试'
  } finally {
    if(version===coverDialogVersion) uploadingCoverImage.value=false
  }
}
async function deleteCoverImage(imageId:string) {
  if(deletingCoverImage.value||coverBusy.value||uploadingCoverImage.value) return
  const version=coverDialogVersion
  deletingCoverImage.value=imageId
  coverError.value=''
  try {
    await projectsApi.deleteCoverReference(assetId.value,imageId)
    if(version!==coverDialogVersion) return
    uploadedImages.value=uploadedImages.value.filter(image=>image.id!==imageId)
    delete productImageStates.value[imageId]
    selectAvailableCoverReference()
  } catch(error) {
    if(version===coverDialogVersion) coverError.value=error instanceof Error?error.message:'删除图片失败，请重试'
  } finally {
    if(version===coverDialogVersion) deletingCoverImage.value=''
  }
}
function markProductImageLoaded(id:string) { productImageStates.value[id]='loaded' }
function markProductImageFailed(id:string) {
  productImageStates.value[id]='error'
  if(selectedReferenceId.value===id) {
    selectAvailableCoverReference()
    if(uploadedImages.value.some(image=>image.id===id)) coverError.value='上传的图片无法打开，请换一张参考图'
  }
}
async function generateCover() {
  const plan=selectedPlan.value
  if(!plan||!activeAsset.value||!canGenerateCover.value) return
  coverBusy.value=true;coverError.value=''
  try {
    const name = productName.value.trim()
    const prompt = name ? `${coverPrompt.value.trim()}\n商品名称：${name}` : coverPrompt.value.trim()
    await projectsApi.generateCover(activeAsset.value.id,plan.id,plan.revision,selectedReferenceId.value,prompt)
    session.message='封面生成任务已排队，可在当前项目任务状态查看进度'
    await project.refresh()
  } catch(error) { coverError.value=error instanceof Error?error.message:'封面任务提交失败，请重试' }
  finally { coverBusy.value=false }
}
async function createCoveredDraft() {
  const plan=selectedPlan.value
  const cover=selectedCoverJob.value
  if(!plan||!cover||!canCreateCoveredDraft.value) return
  const version=coverDialogVersion
  coverError.value=''
  const queued=await createJianyingDraft(plan, {
    id: cover.id,
    referenceIds: coverReferences.value.map(image=>image.id),
  })
  if(version!==coverDialogVersion) return
  if(queued) closeCoverDraftDialog()
  else coverError.value=session.error
}
const video=ref<HTMLVideoElement|null>(null),joinedVideo=ref<HTMLVideoElement|null>(null),mediaUrl=ref('')
const sourcePosterUrl=computed(()=>assetId.value ? `/api/v1/assets/${encodeURIComponent(assetId.value)}/thumbnail` : undefined)
type StageTab = 'joined' | 'source'
const activeStageTab=ref<StageTab>('joined')
const transcriptFilter=ref<'all' | 'unselected'>('all')
const activeParamPopover=ref<'target' | 'tolerance' | 'filler' | null>(null)
const paramPopoverStyle=ref<Record<string, string>>({})
const paramChipTargetRef=ref<HTMLElement|null>(null)
const paramChipToleranceRef=ref<HTMLElement|null>(null)
const paramChipFillerRef=ref<HTMLElement|null>(null)
const paramPopoverRef=ref<HTMLElement|null>(null)
const TARGET_PRESETS = [30, 45, 60, 90, 120] as const
const TOLERANCE_PRESETS = [5, 10, 15, 20] as const
let cleanupPlayback: (()=>void) | undefined

const roughcutGridRef = ref<HTMLElement | null>(null)
const stagePanelRef = ref<HTMLElement | null>(null)
const stageViewportRef = ref<HTMLElement | null>(null)
const controlsPanelRef = ref<HTMLElement | null>(null)
const assetTaskRowsRef = ref<HTMLElement | null>(null)
const gridWidth = ref(0)
const gridHeight = ref(0)
const viewportWidth = ref(0)
const viewportHeight = ref(0)
const controlsPanelHeight = ref(0)
const naturalVideoAspect = ref<number | null>(null)
const stableLeftWidth = ref<number | null>(null)

const stageAspectRatio = computed(() => {
  const raw = naturalVideoAspect.value
    ?? (activeAsset.value && activeAsset.value.width > 0 && activeAsset.value.height > 0
      ? activeAsset.value.width / activeAsset.value.height
      : 9 / 16)
  return Math.min(2.5, Math.max(0.35, raw))
})
function onStageVideoMetadata(event: Event) {
  const el = event.target as HTMLVideoElement | null
  const activeEl = activeStageTab.value === 'joined' ? joinedVideo.value : video.value
  if (activeEl && el && el !== activeEl && naturalVideoAspect.value !== null) return
  if (el && el.videoWidth > 0 && el.videoHeight > 0) {
    naturalVideoAspect.value = el.videoWidth / el.videoHeight
    recomputeStageLeftWidth()
  }
}
function recomputeStageLeftWidth() {
  if (gridWidth.value <= 0) return
  const aspect = stageAspectRatio.value
  const availH = viewportHeight.value > 0 ? viewportHeight.value : Math.max(240, gridHeight.value - 170)
  const idealVideoW = aspect > 1.05
    ? Math.min(availH * aspect, Math.min(440, gridWidth.value * 0.36))
    : availH * aspect
  const maxLeft = Math.max(224, Math.min(480, Math.floor(gridWidth.value - 640)))
  const nextLeft = Math.min(maxLeft, Math.max(224, Math.round(idealVideoW + 28)))
  if (stableLeftWidth.value === null || Math.abs(nextLeft - stableLeftWidth.value) >= 3) {
    stableLeftWidth.value = nextLeft
  }
}
const roughcutGridStyle = computed<Record<string, string>>(() => {
  const style: Record<string, string> = {}
  if (stableLeftWidth.value) style['--workspace-left-width'] = `${stableLeftWidth.value}px`
  return style
})
const stageFrameStyle = computed<Record<string, string>>(() => {
  const aspect = stageAspectRatio.value
  const style: Record<string, string> = {}
  if (viewportWidth.value > 0 && viewportHeight.value > 0) {
    let w = viewportWidth.value
    let h = w / aspect
    if (h > viewportHeight.value) {
      h = viewportHeight.value
      w = h * aspect
    }
    style.width = `${Math.max(1, Math.floor(w))}px`
    style.height = `${Math.max(1, Math.floor(h))}px`
    return style
  }
  style.aspectRatio = String(aspect)
  return style
})

let layoutObserver: ResizeObserver | undefined
let layoutFrame = 0
function cancelScheduledLayout() {
  if (layoutFrame && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(layoutFrame)
    layoutFrame = 0
  }
}
function scheduleMeasureLayout() {
  if (typeof requestAnimationFrame !== 'function') {
    measureLayout()
    return
  }
  if (layoutFrame) return
  layoutFrame = requestAnimationFrame(() => {
    layoutFrame = 0
    measureLayout()
  })
}
function measureLayout() {
  if (!props.active) return
  if (roughcutGridRef.value) {
    if (roughcutGridRef.value.clientWidth <= 0) return
    gridWidth.value = roughcutGridRef.value.clientWidth
    gridHeight.value = roughcutGridRef.value.clientHeight
  }
  if (stagePanelRef.value) {
    const panel = stagePanelRef.value
    const panelStyles = typeof getComputedStyle === 'function' ? getComputedStyle(panel) : null
    const padX = (parseFloat(panelStyles?.paddingLeft || '14') || 0) + (parseFloat(panelStyles?.paddingRight || '14') || 0)
    const padY = (parseFloat(panelStyles?.paddingTop || '14') || 0) + (parseFloat(panelStyles?.paddingBottom || '14') || 0)
    viewportWidth.value = Math.max(1, panel.clientWidth - padX)
    const stacked = typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(max-width: 850px)').matches
    if (stacked) {
      viewportHeight.value = Math.min(Math.round((window.innerHeight || 800) * 0.56), 420)
    } else {
      let siblingsH = 0
      for (const child of Array.from(panel.children ?? []) as HTMLElement[]) {
        if (child === stageViewportRef.value) continue
        const cs = typeof getComputedStyle === 'function' ? getComputedStyle(child) : null
        siblingsH += (child.offsetHeight || 0) + (parseFloat(cs?.marginTop || '0') || 0) + (parseFloat(cs?.marginBottom || '0') || 0)
      }
      viewportHeight.value = Math.max(180, (panel.clientHeight || 0) - padY - siblingsH)
    }
  }
  if (controlsPanelRef.value) {
    controlsPanelHeight.value = controlsPanelRef.value.clientHeight
  }
  recomputeStageLeftWidth()
}
function attachLayoutObservers() {
  layoutObserver?.disconnect()
  cancelScheduledLayout()
  if (typeof ResizeObserver === 'undefined') return
  layoutObserver = new ResizeObserver(scheduleMeasureLayout)
  if (roughcutGridRef.value) layoutObserver.observe(roughcutGridRef.value)
  if (stagePanelRef.value) layoutObserver.observe(stagePanelRef.value)
  if (controlsPanelRef.value) layoutObserver.observe(controlsPanelRef.value)
  measureLayout()
}
watch([roughcutGridRef, stagePanelRef, controlsPanelRef], attachLayoutObservers, { flush: 'post' })
watch([() => selectedPlan.value?.id, () => selectedPlan.value?.warnings.length, () => numberedPlans.value.length], measureLayout, { flush: 'post' })
watch([assetId, activeStageTab, () => previewArtifact.value?.id], () => {
  const activeEl = activeStageTab.value === 'joined' ? joinedVideo.value : video.value
  if (activeEl && activeEl.videoWidth > 0 && activeEl.videoHeight > 0) {
    naturalVideoAspect.value = activeEl.videoWidth / activeEl.videoHeight
  } else {
    naturalVideoAspect.value = null
  }
  recomputeStageLeftWidth()
})

const TASK_LIST_MIN_HEIGHT = 64
const taskListHeight = ref<number | null>(null)
const taskListResizing = ref(false)
let taskResizePointer: number | null = null
let taskResizeHandle: HTMLElement | null = null
let taskResizeStartY = 0
let taskResizeStartHeight = 128

const taskListMaxHeight = computed(() =>
  controlsPanelHeight.value > 0
    ? Math.min(360, Math.max(120, Math.floor(controlsPanelHeight.value * 0.52)))
    : 300,
)
const clampedTaskListHeight = computed(() =>
  taskListHeight.value === null
    ? null
    : Math.min(taskListMaxHeight.value, Math.max(TASK_LIST_MIN_HEIGHT, taskListHeight.value)),
)
const taskRowsStyle = computed<Record<string, string>>(() => {
  const style: Record<string, string> = {}
  if (clampedTaskListHeight.value !== null) {
    style.height = `${clampedTaskListHeight.value}px`
    style.maxHeight = `${taskListMaxHeight.value}px`
  }
  return style
})
function startTaskListResize(event: PointerEvent) {
  if (event.button !== 0 || taskResizePointer !== null) return
  measureLayout()
  const handle = event.currentTarget as HTMLElement
  taskResizePointer = event.pointerId
  taskResizeHandle = handle
  taskResizeStartY = event.clientY
  taskResizeStartHeight = assetTaskRowsRef.value?.getBoundingClientRect().height
    ?? clampedTaskListHeight.value
    ?? 128
  try { handle.setPointerCapture(taskResizePointer) } catch { taskResizePointer = null; taskResizeHandle = null; return }
  taskListResizing.value = true
  event.preventDefault()
}
function moveTaskListResize(event: PointerEvent) {
  if (event.pointerId !== taskResizePointer) return
  const next = taskResizeStartHeight + (taskResizeStartY - event.clientY)
  taskListHeight.value = Math.round(Math.min(taskListMaxHeight.value, Math.max(TASK_LIST_MIN_HEIGHT, next)))
}
function finishTaskListResize() {
  const previous = taskResizePointer
  taskResizePointer = null
  taskListResizing.value = false
  if (previous !== null && taskResizeHandle?.hasPointerCapture(previous)) {
    taskResizeHandle.releasePointerCapture(previous)
  }
  taskResizeHandle = null
}
function endTaskListResize(event: PointerEvent) {
  if (event.pointerId === taskResizePointer) finishTaskListResize()
}
function resetTaskListHeight() {
  finishTaskListResize()
  taskListHeight.value = null
}
function resizeTaskListWithKey(event: KeyboardEvent) {
  const step = event.shiftKey ? 40 : 20
  if (event.key === 'Enter') { event.preventDefault(); resetTaskListHeight(); return }
  const current = clampedTaskListHeight.value ?? Math.round(assetTaskRowsRef.value?.getBoundingClientRect().height ?? 128)
  const actions: Record<string, number> = {
    ArrowUp: current + step,
    ArrowDown: current - step,
    Home: TASK_LIST_MIN_HEIGHT,
    End: taskListMaxHeight.value,
  }
  if (!(event.key in actions)) return
  event.preventDefault()
  taskListHeight.value = Math.round(Math.min(taskListMaxHeight.value, Math.max(TASK_LIST_MIN_HEIGHT, actions[event.key])))
}

let draftAutoSaveTimer: ReturnType<typeof setTimeout> | undefined
function clearDraftAutoSaveTimer() {
  if (draftAutoSaveTimer !== undefined) {
    clearTimeout(draftAutoSaveTimer)
    draftAutoSaveTimer = undefined
  }
}
watch([productName, promptId, promptName, instructions, targetSeconds, toleranceSeconds], () => {
  if (typeof window === 'undefined' || !props.active || !connected.value || !assetId.value || !routeProjectId.value || activeAsset.value?.id !== routeProjectId.value) return
  clearDraftAutoSaveTimer()
  draftAutoSaveTimer = setTimeout(() => {
    draftAutoSaveTimer = undefined
    if (!busy.value && props.active && connected.value && assetId.value && routeProjectId.value && activeAsset.value?.id === routeProjectId.value) {
      void project.persistDraft().catch(() => {})
    }
  }, 600)
})

function currentParamAnchor(kind: 'target' | 'tolerance' | 'filler'): HTMLElement | null {
  if (kind === 'target') return paramChipTargetRef.value
  if (kind === 'tolerance') return paramChipToleranceRef.value
  return paramChipFillerRef.value
}
function updateParamPopoverPosition() {
  const kind = activeParamPopover.value
  if (!kind) return
  const anchor = currentParamAnchor(kind)
  if (!anchor || typeof window === 'undefined' || typeof anchor.getBoundingClientRect !== 'function') return
  const rect = anchor.getBoundingClientRect()
  const viewportWidth = window.innerWidth || 1280
  const viewportHeight = window.innerHeight || 800
  const margin = 12
  const width = Math.min(284, viewportWidth - margin * 2)
  const left = Math.max(margin, Math.min(rect.left, viewportWidth - width - margin))
  const spaceBelow = viewportHeight - rect.bottom - margin - 8
  const top = spaceBelow >= 140 ? rect.bottom + 8 : Math.max(margin, rect.top - 168)
  paramPopoverStyle.value = {
    top: `${Math.round(top)}px`,
    left: `${Math.round(left)}px`,
    width: `${Math.round(width)}px`,
  }
}
async function toggleParamPopover(kind: 'target' | 'tolerance' | 'filler') {
  if (activeParamPopover.value === kind) {
    activeParamPopover.value = null
    return
  }
  activeParamPopover.value = kind
  await nextTick()
  updateParamPopoverPosition()
}
function closeParamPopover() {
  activeParamPopover.value = null
}
function onParamGlobalPointerDown(event: PointerEvent) {
  if (!props.active || !activeParamPopover.value) return
  const target = event.target as Node | null
  const anchor = currentParamAnchor(activeParamPopover.value)
  if (target && (anchor?.contains(target) || paramPopoverRef.value?.contains(target))) return
  closeParamPopover()
}
function onParamGlobalKeyDown(event: KeyboardEvent) {
  if (!props.active) return
  if (event.key === 'Escape' && activeParamPopover.value) {
    event.preventDefault()
    closeParamPopover()
  }
}
function onParamViewportChange() {
  if (props.active && activeParamPopover.value) updateParamPopoverPosition()
}
if (typeof window !== 'undefined') {
  window.addEventListener('pointerdown', onParamGlobalPointerDown, true)
  window.addEventListener('keydown', onParamGlobalKeyDown)
  window.addEventListener('resize', onParamViewportChange)
  window.addEventListener('scroll', onParamViewportChange, true)
}

const playingClipKey = ref<string | null>(null)
function setStageTab(tab: StageTab) {
  if (tab === 'joined') stopSourcePlayback()
  else joinedVideo.value?.pause?.()
  activeStageTab.value = tab
}
async function playFullSource() {
  if (!assetId.value) return
  playingClipKey.value = null
  cleanupPlayback?.(); cleanupPlayback = undefined
  setStageTab('source')
  mediaUrl.value = `/api/v1/assets/${assetId.value}/media`
  await nextTick()
  if (video.value) {
    video.value.currentTime = 0
    void video.value.play().catch(() => {})
  }
}
async function toggleTranscript() {
  if (transcriptVisible.value) {
    transcriptVisible.value = false
    return
  }
  if (transcript.value?.ready) {
    transcriptVisible.value = true
    return
  }
  await loadTranscript()
}
function stopSourcePlayback() {playingClipKey.value=null;cleanupPlayback?.();cleanupPlayback=undefined;video.value?.pause?.()}
async function playSourceRange(sourceAssetId: string, startUs: number, endUs: number) {
  stopSourcePlayback()
  joinedVideo.value?.pause?.()
  activeStageTab.value = 'source'
  mediaUrl.value=`/api/v1/assets/${sourceAssetId}/media`
  await nextTick()
  const el = video.value
  if (!el) return
  const audioStartUs=activeAsset.value?.audio_start_us??0
  const mediaStartUs=Math.min(audioStartUs,activeAsset.value?.video_start_us??0)
  const clipStartSeconds=Math.max(0,(startUs+audioStartUs-mediaStartUs)/1e6)
  const clipEndSeconds=Math.max(clipStartSeconds,(endUs+audioStartUs-mediaStartUs)/1e6)
  let rafId: number | undefined
  let active = true
  let seeked = false
  const cancelRaf = () => {
    if (rafId !== undefined) {
      cancelAnimationFrame(rafId)
      rafId = undefined
    }
  }
  const checkStop = () => {
    if (!active || !seeked) return
    if (el.currentTime >= clipEndSeconds) {
      el.pause()
      stopSourcePlayback()
      return
    }
    if (!el.paused && !el.ended) {
      rafId = requestAnimationFrame(checkStop)
    }
  }
  const startRaf = () => {
    if (!active || !seeked) return
    cancelRaf()
    rafId = requestAnimationFrame(checkStop)
  }
  const seek = () => {
    if (!active) return
    el.currentTime = clipStartSeconds
    seeked = true
    void el.play().then(startRaf).catch(() => {})
  }
  cleanupPlayback = () => {
    active = false
    cancelRaf()
    el.removeEventListener('timeupdate', checkStop)
    el.removeEventListener('playing', startRaf)
    el.removeEventListener('pause', cancelRaf)
    el.removeEventListener('ended', cancelRaf)
    el.removeEventListener('loadedmetadata', seek)
  }
  el.addEventListener('timeupdate', checkStop)
  el.addEventListener('playing', startRaf)
  el.addEventListener('pause', cancelRaf)
  el.addEventListener('ended', cancelRaf)
  if(el.readyState && el.currentSrc.endsWith(`/assets/${sourceAssetId}/media`)) seek()
  else el.addEventListener('loadedmetadata', seek, { once: true })
}
async function playClip(index: number) {
  const clip=selectedPlan.value?.clips[index]
  if(!clip) return
  const key = clipIdentityKey(clip)
  void locateClipInTranscript(clip)
  await playSourceRange(clip.source_asset_id,clip.source_start_us,clip.source_end_us)
  playingClipKey.value = key
}
async function playTranscriptSentence(sentence: TranscriptSentence) {
  if(!activeAsset.value) return
  playingClipKey.value = null
  clearLinkedAsrHighlight()
  await playSourceRange(activeAsset.value.id,sentence.start_us,sentence.end_us)
}

const asrScrollRef = ref<HTMLElement | null>(null)
const linkedClipRange = ref<Pick<Clip, 'source_start_us' | 'source_end_us'> | null>(null)
const asrLocatePulse = ref(false)
let asrLocateToken = 0
let asrLocatePulseTimer: ReturnType<typeof setTimeout> | undefined

function clearLinkedAsrHighlight() {
  asrLocateToken++
  clearTimeout(asrLocatePulseTimer)
  linkedClipRange.value = null
  asrLocatePulse.value = false
}
function isSentenceLinkedActive(sentence: TranscriptSentence): boolean {
  return Boolean(linkedClipRange.value && isTranscriptSentenceCoveredByClip(sentence, linkedClipRange.value))
}
async function locateClipInTranscript(clip: Clip) {
  if (!latestAnalysis.value && !transcript.value?.ready) return
  const token = ++asrLocateToken
  const span = { source_start_us: clip.source_start_us, source_end_us: clip.source_end_us }
  if (!transcript.value?.ready) {
    const ready = await ensureTranscriptLoaded()
    if (!ready || token !== asrLocateToken) return
  }
  const sentences = transcript.value?.sentences ?? []
  const matchedIndices = findMatchingTranscriptIndices(sentences, span)
  if (!matchedIndices.length) {
    if (token === asrLocateToken) linkedClipRange.value = null
    return
  }
  const wasVisible = transcriptVisible.value
  linkedClipRange.value = span
  if (transcriptFilter.value !== 'all') transcriptFilter.value = 'all'
  if (!transcriptVisible.value) transcriptVisible.value = true
  clearTimeout(asrLocatePulseTimer)
  asrLocatePulse.value = false
  await nextTick()
  if (token !== asrLocateToken) return
  await locate(matchedIndices[0], matchedIndices[matchedIndices.length - 1],
    wasVisible && !prefersReducedMotion(), () => token === asrLocateToken)
  if (token !== asrLocateToken) return
  if (!prefersReducedMotion()) {
    asrLocatePulse.value = true
    asrLocatePulseTimer = setTimeout(() => {
      asrLocatePulse.value = false
    }, 700)
  }
}

function clipEvidence(id: string) {return project.candidates.find(c=>c.id===id)}
const clipLocalKeys = new WeakMap<Clip, number>()
let nextClipLocalKey = 1
function clipIdentityKey(clip: Clip): string {
  if (clip.candidate_id) return clip.candidate_id
  let localId = clipLocalKeys.get(clip)
  if (!localId) {
    localId = nextClipLocalKey++
    clipLocalKeys.set(clip, localId)
  }
  return `manual-${localId}`
}
// Keep manual clip text resolution off the scroll and pointer-move paths.
const clipDialogues = computed(() => new Map(
  selectedPlan.value?.clips.map(clip => [clip, resolveClipDialogue(clip)] as const),
))
function clipDialogueText(clip: Clip): string {
  return clipDialogues.value.get(clip) ?? ''
}
function resolveClipDialogue(clip: Clip): string {
  const candidate = clip.candidate_id ? clipEvidence(clip.candidate_id) : undefined
  const rangeChanged = !candidate
    || clip.source_start_us !== candidate.start_us
    || clip.source_end_us !== candidate.end_us
  if (transcript.value?.ready && rangeChanged) {
    const liveText = transcriptTextForSpan(transcript.value.sentences, clip.source_start_us, clip.source_end_us)
    if (liveText) return liveText
  }
  return candidate?.evidence || ''
}
function isSentenceSelected(sentence: TranscriptSentence): boolean {
  return isTranscriptSentenceSelected(sentence, selectedPlan.value?.clips ?? [])
}
const transcriptRows = computed(() => transcriptSelection(
  transcript.value?.ready ? transcript.value.sentences : [], selectedPlan.value?.clips ?? [],
))
const selectedTranscriptCount = computed(() => transcriptRows.value.reduce((n, row) => n + Number(row.selected), 0))
const filteredTranscriptRows = computed(() => transcriptFilter.value === 'unselected'
  ? transcriptRows.value.filter(row => !row.selected) : transcriptRows.value)
const { range: asrWindow, onScroll: onAsrScroll, locate } = useTranscriptWindow(asrScrollRef, filteredTranscriptRows)

const selectedPlanDurationUs = computed(() =>
  selectedPlan.value ? selectedPlan.value.clips.reduce((sum, c) => sum + c.source_end_us - c.source_start_us, 0) : 0,
)
const recentlyInsertedKey = ref<string | null>(null)
let insertHighlightTimer: ReturnType<typeof setTimeout> | undefined
function markRecentlyInserted(clip: Clip | undefined) {
  if (!clip) return
  clearTimeout(insertHighlightTimer)
  const key = clipIdentityKey(clip)
  recentlyInsertedKey.value = key
  insertHighlightTimer = setTimeout(() => {
    if (recentlyInsertedKey.value === key) recentlyInsertedKey.value = null
  }, 900)
}
function addTranscriptSentence(sentence: TranscriptSentence, atIndex?: number) {
  if (busy.value || isSentenceSelected(sentence)) return
  const targetIdx = atIndex ?? (selectedPlan.value?.clips.length ?? 0)
  if (insertTranscriptSentence(sentence, atIndex)) {
    markRecentlyInserted(selectedPlan.value?.clips[targetIdx])
    session.message = '已插入片段（Ctrl+Z 可撤回），请点击保存调整'
  }
}
const switchPlanDialog = ref<HTMLDialogElement>()
const pendingPlanId = ref<Plan['id']>()
function selectPlan(plan: Plan) {
  if (busy.value || plan.id === selectedPlan.value?.id) return
  if (planDirty.value) {
    pendingPlanId.value = plan.id
    switchPlanDialog.value?.showModal()
    return
  }
  applyPlan(plan)
}
function cancelPlanSwitch() {
  pendingPlanId.value = undefined
  if (switchPlanDialog.value?.open) switchPlanDialog.value.close()
}
watch([assetId, () => selectedPlan.value?.id], cancelPlanSwitch)
function confirmPlanSwitch() {
  if (busy.value) return
  const plan = assetPlans.value.find(item => item.id === pendingPlanId.value)
  cancelPlanSwitch()
  if (plan) applyPlan(plan)
}
function applyPlan(plan: Plan) {
  closeClipContextMenu()
  selectedPlan.value=JSON.parse(JSON.stringify(plan))
  clearClipHistory()
  setStageTab('joined')
}
function planDeleteTitle(plan: Plan, number: number) {
  return `删除方案 ${number}（修订 ${plan.revision}）？`
}
function planDeleteMessage(plan: Plan) {
  const dirty=planDirty.value&&selectedPlan.value?.id===plan.id
  return `该方案的本地预览和导出文件会一并删除。源视频、ASR 对话及其他方案会保留。${dirty?'当前未保存的片段调整也会丢失。':''}此操作不可撤销。`
}
function removeClip(index: number) {
  if (busy.value) return
  const clip = selectedPlan.value?.clips[index]
  if (clip && playingClipKey.value === clipIdentityKey(clip)) stopSourcePlayback()
  if (clip && linkedClipRange.value
    && linkedClipRange.value.source_start_us === clip.source_start_us
    && linkedClipRange.value.source_end_us === clip.source_end_us) {
    clearLinkedAsrHighlight()
  }
  if (removeClipFromPlan(index)) {
    session.message = '已移除片段，可点击「撤回」或按 Ctrl+Z 恢复'
  }
}
function undoClipEdit() {
  if (busy.value) return
  closeClipContextMenu()
  cancelActiveDrag()
  if (undoClips()) {
    session.message = '已撤回上一步片段调整'
  }
}

// Right-click context menu for script clip cards.
const clipContextMenu = ref<{ index: number; x: number; y: number } | null>(null)
const clipContextMenuRef = ref<HTMLElement | null>(null)
function closeClipContextMenu() {
  clipContextMenu.value = null
}
function openClipContextMenu(index: number, event: MouseEvent) {
  if (busy.value || activeDrag.value || !selectedPlan.value?.clips[index]) return
  closeParamPopover()
  const menuWidth = 156
  const menuHeight = 92
  const margin = 8
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1280
  const vh = typeof window !== 'undefined' ? window.innerHeight : 800
  const x = Math.max(margin, Math.min(event.clientX, vw - menuWidth - margin))
  const y = Math.max(margin, Math.min(event.clientY, vh - menuHeight - margin))
  clipContextMenu.value = { index, x, y }
}
function playFromContextMenu() {
  if (!clipContextMenu.value) return
  const { index } = clipContextMenu.value
  closeClipContextMenu()
  void playClip(index)
}
function deleteFromContextMenu() {
  if (!clipContextMenu.value) return
  const { index } = clipContextMenu.value
  closeClipContextMenu()
  removeClip(index)
}
function onClipMenuGlobalPointerDown(event: PointerEvent) {
  if (!props.active || !clipContextMenu.value) return
  const target = event.target as Node | null
  if (target && clipContextMenuRef.value?.contains(target)) return
  closeClipContextMenu()
}
function onClipGlobalKeyDown(event: KeyboardEvent) {
  if (!props.active || switchPlanDialog.value?.open) return
  if (event.key === 'Escape') {
    if (clipContextMenu.value) {
      event.preventDefault()
      closeClipContextMenu()
      return
    }
    if (activeDrag.value) {
      event.preventDefault()
      cancelActiveDrag()
      return
    }
  }
  if ((event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey && event.key.toLowerCase() === 'z') {
    const target = event.target as HTMLElement | null
    if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable)) {
      return
    }
    if (canUndoClips.value && !busy.value && selectedPlan.value && !activeDrag.value) {
      event.preventDefault()
      undoClipEdit()
    }
  }
}
if (typeof window !== 'undefined') {
  window.addEventListener('pointerdown', onClipMenuGlobalPointerDown, true)
  window.addEventListener('keydown', onClipGlobalKeyDown)
  window.addEventListener('blur', closeClipContextMenu)
}

// Smooth pointer-based dragging with live FLIP-style displacement and cross-column ASR insert.
// Uses pointer events so desktop WebView keeps native drag-and-drop reserved for file drops.
type ReorderDrag = {
  kind: 'reorder'
  from: number
  targetIndex: number
  pointerX: number
  pointerY: number
  offsetX: number
  offsetY: number
  originLeft: number
  width: number
  height: number
  step: number
  gap: number
  indexLabel: string
  durationLabel: string
  text: string
  settling: boolean
  settleX: number
  settleY: number
}
type AsrInsertDrag = {
  kind: 'asr'
  sentence: TranscriptSentence
  overList: boolean
  insertSlot: number
  pointerX: number
  pointerY: number
  offsetX: number
  offsetY: number
  width: number
  height: number
  gap: number
  durationLabel: string
  text: string
  settling: boolean
  settleX: number
  settleY: number
}
type ActiveDrag = ReorderDrag | AsrInsertDrag
type PendingDrag =
  | { kind: 'reorder'; index: number; pointerId: number; startX: number; startY: number; rect: DOMRect }
  | { kind: 'asr'; sentence: TranscriptSentence; pointerId: number; startX: number; startY: number; rect: DOMRect }

const DRAG_THRESHOLD_PX = 6
const INSERT_SLOT_HEIGHT = 46
const clipList = ref<HTMLElement | null>(null)
const clipElements: (HTMLElement | null)[] = []
const activeDrag = ref<ActiveDrag | null>(null)
const suppressClipTransition = ref(false)
let pendingDrag: PendingDrag | null = null
let dragLayout: { top: number; height: number }[] = []
let dragScrollRaf: number | undefined
let settleTimer: ReturnType<typeof setTimeout> | undefined

function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches
}
function setClipElement(index: number, element: unknown) {
  clipElements[index] = element as HTMLElement | null
}
function measureClipLayout(): { items: { top: number; height: number }[]; gap: number } {
  const count = selectedPlan.value?.clips.length ?? 0
  const items: { top: number; height: number }[] = []
  for (let i = 0; i < count; i++) {
    const el = clipElements[i]
    items.push({ top: el?.offsetTop ?? 0, height: el?.offsetHeight ?? 56 })
  }
  const gap = items.length >= 2
    ? Math.max(0, items[1].top - (items[0].top + items[0].height))
    : 8
  return { items, gap }
}
function computeReorderTarget(drag: ReorderDrag, clientY: number): number {
  const list = clipList.value
  if (!list || !dragLayout.length) return drag.from
  const listRect = list.getBoundingClientRect()
  const contentY = clientY - listRect.top + list.scrollTop
  const draggedCenterY = contentY - drag.offsetY + drag.height / 2
  let target = drag.from
  while (target > 0 && draggedCenterY < dragLayout[target - 1].top + dragLayout[target - 1].height / 2) {
    target--
  }
  while (target < dragLayout.length - 1 && draggedCenterY > dragLayout[target + 1].top + dragLayout[target + 1].height / 2) {
    target++
  }
  return target
}
function computeAsrInsertTarget(clientX: number, clientY: number): { overList: boolean; insertSlot: number } {
  const list = clipList.value
  if (!list) return { overList: false, insertSlot: -1 }
  const rect = list.getBoundingClientRect()
  const pad = 22
  if (clientX < rect.left - pad || clientX > rect.right + pad || clientY < rect.top - pad || clientY > rect.bottom + pad) {
    return { overList: false, insertSlot: -1 }
  }
  const contentY = clientY - rect.top + list.scrollTop
  let slot = 0
  for (let i = 0; i < dragLayout.length; i++) {
    if (contentY > dragLayout[i].top + dragLayout[i].height / 2) slot = i + 1
  }
  return { overList: true, insertSlot: slot }
}
function clipTransformStyle(index: number): Record<string, string> | undefined {
  const drag = activeDrag.value
  if (!drag) return undefined
  if (drag.kind === 'reorder') {
    if (index === drag.from) return undefined
    let shift = 0
    if (drag.from < drag.targetIndex && index > drag.from && index <= drag.targetIndex) {
      shift = -drag.step
    } else if (drag.targetIndex < drag.from && index >= drag.targetIndex && index < drag.from) {
      shift = drag.step
    }
    return shift ? { transform: `translate3d(0, ${shift}px, 0)` } : undefined
  }
  if (drag.overList && drag.insertSlot >= 0 && index >= drag.insertSlot) {
    return { transform: `translate3d(0, ${INSERT_SLOT_HEIGHT + drag.gap}px, 0)` }
  }
  return undefined
}
const asrInsertSlotTop = computed<number | null>(() => {
  const drag = activeDrag.value
  if (!drag || drag.kind !== 'asr' || !drag.overList || drag.insertSlot < 0) return null
  let top = 6
  if (dragLayout.length > 0) {
    if (drag.insertSlot < dragLayout.length) {
      top = dragLayout[drag.insertSlot].top
    } else {
      const last = dragLayout[dragLayout.length - 1]
      top = last.top + last.height + drag.gap
    }
  }
  return top
})
const asrInsertSlotStyle = computed<Record<string, string> | null>(() => {
  const top = asrInsertSlotTop.value
  if (top === null) return null
  return {
    transform: `translate3d(0, ${top}px, 0)`,
    height: `${INSERT_SLOT_HEIGHT}px`,
  }
})
const dragGhostStyle = computed<Record<string, string> | null>(() => {
  const drag = activeDrag.value
  if (!drag) return null
  const x = drag.settling ? drag.settleX : drag.pointerX - drag.offsetX
  const y = drag.settling ? drag.settleY : drag.pointerY - drag.offsetY
  const scale = drag.settling ? 1 : 1.02
  return {
    width: `${drag.width}px`,
    transform: `translate3d(${Math.round(x)}px, ${Math.round(y)}px, 0) scale(${scale})`,
  }
})
function stopDragScrollLoop() {
  if (dragScrollRaf !== undefined) {
    cancelAnimationFrame(dragScrollRaf)
    dragScrollRaf = undefined
  }
}
function runDragScrollLoop() {
  dragScrollRaf = undefined
  const drag = activeDrag.value
  const list = clipList.value
  if (!drag || drag.settling || !list) return
  const shouldScroll = drag.kind === 'reorder' || drag.overList
  if (shouldScroll) {
    const rect = list.getBoundingClientRect()
    const edge = 56
    let delta = 0
    if (drag.pointerY < rect.top + edge) {
      delta = -Math.max(2, Math.round(((rect.top + edge - drag.pointerY) / edge) * 11))
    } else if (drag.pointerY > rect.bottom - edge) {
      delta = Math.max(2, Math.round(((drag.pointerY - (rect.bottom - edge)) / edge) * 11))
    }
    if (delta !== 0) {
      const prev = list.scrollTop
      list.scrollTop += delta
      if (list.scrollTop !== prev) {
        if (drag.kind === 'reorder') {
          drag.targetIndex = computeReorderTarget(drag, drag.pointerY)
        } else {
          const hit = computeAsrInsertTarget(drag.pointerX, drag.pointerY)
          drag.overList = hit.overList
          drag.insertSlot = hit.insertSlot
        }
      }
    }
  }
  dragScrollRaf = requestAnimationFrame(runDragScrollLoop)
}
function detachWindowDragListeners() {
  if (typeof window === 'undefined') return
  window.removeEventListener('pointermove', onWindowDragMove)
  window.removeEventListener('pointerup', onWindowDragEnd)
  window.removeEventListener('pointercancel', onWindowDragEnd)
}
function cancelActiveDrag() {
  clearTimeout(settleTimer)
  settleTimer = undefined
  stopDragScrollLoop()
  detachWindowDragListeners()
  pendingDrag = null
  activeDrag.value = null
  dragLayout = []
}
function activatePendingDrag(pending: PendingDrag, event: PointerEvent) {
  closeClipContextMenu()
  const { items, gap } = measureClipLayout()
  dragLayout = items
  if (pending.kind === 'reorder') {
    const clip = selectedPlan.value?.clips[pending.index]
    if (!clip) {
      cancelActiveDrag()
      return
    }
    const height = items[pending.index]?.height ?? pending.rect.height
    activeDrag.value = {
      kind: 'reorder',
      from: pending.index,
      targetIndex: pending.index,
      pointerX: event.clientX,
      pointerY: event.clientY,
      offsetX: pending.startX - pending.rect.left,
      offsetY: pending.startY - pending.rect.top,
      originLeft: pending.rect.left,
      width: pending.rect.width,
      height,
      step: height + gap,
      gap,
      indexLabel: String(pending.index + 1).padStart(2, '0'),
      durationLabel: `${seconds(clip.source_end_us - clip.source_start_us)}s`,
      text: clipDialogueText(clip) || '暂无口播文本',
      settling: false,
      settleX: pending.rect.left,
      settleY: pending.rect.top,
    }
    activeDrag.value.targetIndex = computeReorderTarget(activeDrag.value, event.clientY)
  } else {
    const listWidth = clipList.value?.clientWidth
    const ghostWidth = Math.min(Math.max(240, listWidth ? listWidth - 10 : pending.rect.width), 420)
    const hit = computeAsrInsertTarget(event.clientX, event.clientY)
    activeDrag.value = {
      kind: 'asr',
      sentence: pending.sentence,
      overList: hit.overList,
      insertSlot: hit.insertSlot,
      pointerX: event.clientX,
      pointerY: event.clientY,
      offsetX: Math.min(ghostWidth * 0.45, Math.max(24, pending.startX - pending.rect.left)),
      offsetY: Math.min(36, Math.max(16, pending.startY - pending.rect.top)),
      width: ghostWidth,
      height: INSERT_SLOT_HEIGHT,
      gap,
      durationLabel: `${seconds(pending.sentence.end_us - pending.sentence.start_us)}s`,
      text: pending.sentence.text,
      settling: false,
      settleX: event.clientX,
      settleY: event.clientY,
    }
  }
  dragScrollRaf = requestAnimationFrame(runDragScrollLoop)
}
function onClipPointerDown(index: number, event: PointerEvent) {
  if (event.button !== 0 || busy.value || activeDrag.value || pendingDrag) return
  if (!selectedPlan.value?.clips[index]) return
  closeClipContextMenu()
  const el = event.currentTarget as HTMLElement
  pendingDrag = {
    kind: 'reorder',
    index,
    pointerId: event.pointerId,
    startX: event.clientX,
    startY: event.clientY,
    rect: el.getBoundingClientRect(),
  }
  window.addEventListener('pointermove', onWindowDragMove)
  window.addEventListener('pointerup', onWindowDragEnd)
  window.addEventListener('pointercancel', onWindowDragEnd)
}
function onAsrSentencePointerDown(sentence: TranscriptSentence, event: PointerEvent) {
  if (event.button !== 0 || busy.value || activeDrag.value || pendingDrag) return
  if (!selectedPlan.value || isSentenceSelected(sentence)) return
  const target = event.target as HTMLElement | null
  if (target?.closest('button')) return
  closeClipContextMenu()
  const el = event.currentTarget as HTMLElement
  pendingDrag = {
    kind: 'asr',
    sentence,
    pointerId: event.pointerId,
    startX: event.clientX,
    startY: event.clientY,
    rect: el.getBoundingClientRect(),
  }
  window.addEventListener('pointermove', onWindowDragMove)
  window.addEventListener('pointerup', onWindowDragEnd)
  window.addEventListener('pointercancel', onWindowDragEnd)
}
function onWindowDragMove(event: PointerEvent) {
  if (pendingDrag && event.pointerId === pendingDrag.pointerId) {
    const dist = Math.hypot(event.clientX - pendingDrag.startX, event.clientY - pendingDrag.startY)
    if (dist < DRAG_THRESHOLD_PX) return
    if (pendingDrag.kind === 'reorder' && (selectedPlan.value?.clips.length ?? 0) < 2) return
    const pending = pendingDrag
    pendingDrag = null
    activatePendingDrag(pending, event)
    return
  }
  const drag = activeDrag.value
  if (!drag || drag.settling) return
  drag.pointerX = event.clientX
  drag.pointerY = event.clientY
  if (drag.kind === 'reorder') {
    drag.targetIndex = computeReorderTarget(drag, event.clientY)
  } else {
    const hit = computeAsrInsertTarget(event.clientX, event.clientY)
    drag.overList = hit.overList
    drag.insertSlot = hit.insertSlot
  }
}
function commitWithSuppressedTransition(mutate: () => void) {
  suppressClipTransition.value = true
  mutate()
  activeDrag.value = null
  dragLayout = []
  void nextTick(() => {
    requestAnimationFrame(() => {
      suppressClipTransition.value = false
    })
  })
}
function onWindowDragEnd(event: PointerEvent) {
  if (pendingDrag && event.pointerId === pendingDrag.pointerId) {
    const pending = pendingDrag
    pendingDrag = null
    detachWindowDragListeners()
    if (event.type === 'pointerup' && pending.kind === 'reorder') {
      void playClip(pending.index)
    }
    return
  }
  const drag = activeDrag.value
  if (!drag || drag.settling) return
  stopDragScrollLoop()
  detachWindowDragListeners()
  if (event.type !== 'pointerup') {
    cancelActiveDrag()
    return
  }
  const settleMs = prefersReducedMotion() ? 0 : 155
  if (drag.kind === 'reorder') {
    const list = clipList.value
    const listRect = list?.getBoundingClientRect()
    let landingTop = dragLayout[drag.from]?.top ?? 0
    if (drag.targetIndex < drag.from) {
      landingTop = dragLayout[drag.targetIndex].top
    } else if (drag.targetIndex > drag.from) {
      landingTop = dragLayout[drag.targetIndex].top + dragLayout[drag.targetIndex].height - drag.height
    }
    const finalize = () => {
      commitWithSuppressedTransition(() => {
        if (drag.targetIndex !== drag.from) {
          const slot = drag.targetIndex > drag.from ? drag.targetIndex + 1 : drag.targetIndex
          moveClipTo(drag.from, slot)
        }
      })
    }
    if (!settleMs || !list || !listRect) {
      finalize()
      return
    }
    drag.settling = true
    drag.settleX = drag.originLeft
    drag.settleY = listRect.top + landingTop - list.scrollTop
    settleTimer = setTimeout(finalize, settleMs)
    return
  }
  if (!drag.overList || drag.insertSlot < 0) {
    cancelActiveDrag()
    return
  }
  const list = clipList.value
  const listRect = list?.getBoundingClientRect()
  const slotTop = asrInsertSlotTop.value
  const finalizeInsert = () => {
    commitWithSuppressedTransition(() => {
      addTranscriptSentence(drag.sentence, drag.insertSlot)
    })
  }
  if (!settleMs || !list || !listRect || slotTop === null) {
    finalizeInsert()
    return
  }
  drag.settling = true
  drag.settleX = listRect.left + 4
  drag.settleY = listRect.top + slotTop - list.scrollTop
  settleTimer = setTimeout(finalizeInsert, settleMs)
}
function onClipCardKeyDown(index: number, event: KeyboardEvent) {
  if (busy.value) return
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault()
    void playClip(index)
    return
  }
  if ((event.key === 'ArrowUp' || event.key === 'ArrowDown') && event.altKey) {
    event.preventDefault()
    moveClip(index, event.key === 'ArrowUp' ? -1 : 1)
    return
  }
  if (event.key === 'Delete' || event.key === 'Backspace') {
    if ((selectedPlan.value?.clips.length ?? 0) > 1) {
      event.preventDefault()
      removeClip(index)
    }
  }
}
watch(assetId,id=>{clearDraftAutoSaveTimer();stopSourcePlayback();clearLinkedAsrHighlight();closeParamPopover();closeClipContextMenu();cancelActiveDrag();transcriptFilter.value='all';mediaUrl.value=id ? `/api/v1/assets/${id}/media` : '';activeStageTab.value=selectedPlan.value ? 'joined' : 'source'},{immediate:true})
watch(()=>selectedPlan.value?.id,(id,prev)=>{cancelActiveDrag();closeClipContextMenu();playingClipKey.value=null;clearLinkedAsrHighlight();if(id&&!prev) activeStageTab.value='joined';else if(!id) activeStageTab.value='source'})
watch(
  () => {
    const job = latestAnalysis.value
    if (!job) return null
    return `${job.id}:${job.state}:${job.progress >= 0.7 ? 'asr-ready' : 'asr-pending'}`
  },
  async key => {
    if (!key) return
    const job = latestAnalysis.value
    if (!job || transcript.value?.ready) return
    const shouldFetch = job.state === 'succeeded' || job.state === 'failed' || job.progress >= 0.7
    if (!shouldFetch) return
    const id = job.id
    const ready = await ensureTranscriptLoaded()
    if (ready && latestAnalysis.value?.id === id) transcriptVisible.value = true
  },
  { immediate: true },
)
watch(() => props.active, (isActive, wasActive) => {
  if (isActive === wasActive) return
  if (!isActive) {
    clearDraftAutoSaveTimer()
    stopSourcePlayback()
    joinedVideo.value?.pause?.()
    closeParamPopover()
    closeClipContextMenu()
    cancelActiveDrag()
    finishTaskListResize()
  } else {
    void nextTick(() => measureLayout())
  }
})
onUnmounted(()=>{
  coverDialogVersion++;clearDraftAutoSaveTimer();clearTimeout(insertHighlightTimer);clearLinkedAsrHighlight();stopSourcePlayback();cancelActiveDrag();closeClipContextMenu();finishTaskListResize();closeParamPopover();cancelScheduledLayout();layoutObserver?.disconnect()
  if (typeof window !== 'undefined') {
    window.removeEventListener('pointerdown', onParamGlobalPointerDown, true)
    window.removeEventListener('keydown', onParamGlobalKeyDown)
    window.removeEventListener('resize', onParamViewportChange)
    window.removeEventListener('scroll', onParamViewportChange, true)
    window.removeEventListener('pointerdown', onClipMenuGlobalPointerDown, true)
    window.removeEventListener('keydown', onClipGlobalKeyDown)
    window.removeEventListener('blur', closeClipContextMenu)
  }
})
</script>
<template><template v-if="routeProjectId && activeAsset?.id===routeProjectId">
        <div class="workspace-project-bar">
          <button type="button" class="btn btn-sm border border-base-300 bg-base-100 text-base-content hover:bg-base-200 font-medium" :disabled="busy" @click="workspace.goProjects()"><LiveIcon name="sidebar-collapse" />返回视频项目</button>
          <div class="workspace-project-name"><LiveIcon name="video" /><strong :title="activeAsset.name">{{ activeAsset.name }}</strong><small>{{ duration(activeAsset.duration_us) }} · {{ activeAsset.width }} × {{ activeAsset.height }}</small></div>
          <button type="button" class="btn btn-sm btn-soft btn-primary border border-primary/25 font-medium" :disabled="busy||!connected||Boolean(pendingImportId)" @click="chooseNewVideo"><LiveIcon name="plus" />{{ pendingImportId?'正在导入…':'新建视频项目' }}</button>
        </div>
        <div ref="roughcutGridRef" class="roughcut-grid" :style="roughcutGridStyle">
          <div class="workspace-pane">
          <section ref="stagePanelRef" class="panel roughcut-stage-panel">
            <div class="stage-header">
              <div class="join" role="tablist" aria-label="预览画面切换">
                <button
                  type="button"
                  role="tab"
                  class="btn btn-xs join-item"
                  :class="activeStageTab === 'joined' ? 'btn-primary' : 'btn-ghost'"
                  :aria-selected="activeStageTab === 'joined'"
                  @click="setStageTab('joined')"
                >
                  拼接成片<template v-if="selectedPlan"> · {{ seconds(selectedPlanDurationUs) }}s</template>
                </button>
                <button
                  type="button"
                  role="tab"
                  class="btn btn-xs join-item"
                  :class="activeStageTab === 'source' ? 'btn-primary' : 'btn-ghost'"
                  :aria-selected="activeStageTab === 'source'"
                  @click="setStageTab('source')"
                >原素材</button>
              </div>
              <button v-if="activeAsset" type="button" class="preview-heading-action" title="从头播放完整原素材" @click="playFullSource"><LiveIcon name="play" />播放全片</button>
            </div>
            <div ref="stageViewportRef" class="stage-viewport">
              <div class="stage-frame" :style="stageFrameStyle">
                <video
                  v-if="selectedPlan && previewArtifact"
                  ref="joinedVideo"
                  :key="previewArtifact.id"
                  class="stage-video"
                  :class="{ 'is-view-hidden': activeStageTab !== 'joined' }"
                  :src="`/api/v1/exports/${previewArtifact.id}/media`"
                  controls
                  preload="metadata"
                  @loadedmetadata="onStageVideoMetadata"
                />
                <div v-if="activeStageTab === 'joined' && selectedPlan && !previewArtifact" class="empty stage-empty">
                  <div class="preview-wave" aria-hidden="true">
                    <i v-for="(height, i) in [12,22,16,34,50,30,64,42,24,38,18,24,10]" :key="i" :style="{ height: height + '%' }"></i>
                  </div>
                  <strong>正在生成当前版本的拼接预览</strong>
                  <span>请留意任务状态</span>
                </div>
                <div v-else-if="activeStageTab === 'joined' && !selectedPlan" class="empty stage-empty">完成语音分析与粗剪后<br/>在这里查看拼接成片</div>
                <video
                  v-if="mediaUrl"
                  ref="video"
                  :key="mediaUrl"
                  class="stage-video"
                  :class="{ 'is-view-hidden': activeStageTab !== 'source' }"
                  :src="mediaUrl"
                  :poster="sourcePosterUrl"
                  controls
                  preload="metadata"
                  @loadedmetadata="onStageVideoMetadata"
                />
                <div v-else-if="activeStageTab === 'source'" class="empty stage-empty">选择视频开始</div>
              </div>
            </div>
            <div v-if="selectedPlan" class="stage-meta-bar">
              <span>{{ activeStageTab === 'joined' ? `${selectedPlan.clips.length} 段 · 共 ${seconds(selectedPlanDurationUs)} 秒` : '点击片段「源片段」或 ASR 时间定位播放' }}</span>
              <span>版本 {{ selectedPlan.revision }}</span>
            </div>
            <div v-if="selectedPlan?.warnings.length" class="preview-warnings"><p v-for="warning in selectedPlan.warnings" :key="warning" class="hint">{{ warning }}</p></div>
            <details v-if="numberedPlans.length" class="saved-plans" open @toggle="measureLayout">
              <summary>粗剪方案 · {{ numberedPlans.length }}</summary>
              <div class="saved-plan-list">
                <div v-for="{ plan, number } in numberedPlans" :key="plan.id" class="saved-plan-row">
                  <button class="secondary saved-plan" :class="{ 'saved-plan-selected': plan.id === selectedPlan?.id }"
                    :title="`方案 ${number}${plan.prompt_name ? ` · ${plan.prompt_name}` : ''} · ${seconds(plan.clips.reduce((sum, clip) => sum + clip.source_end_us - clip.source_start_us, 0))} 秒 · 修订 ${plan.revision}`"
                    :aria-pressed="plan.id === selectedPlan?.id" :disabled="busy" @click="selectPlan(plan)">
                    方案 {{ number }}<template v-if="plan.prompt_name"> · {{ plan.prompt_name }}</template> · {{ seconds(plan.clips.reduce((sum, clip) => sum + clip.source_end_us - clip.source_start_us, 0)) }} 秒 · 修订 {{ plan.revision }}
                  </button>
                  <ConfirmPopover :title="planDeleteTitle(plan, number)" :message="planDeleteMessage(plan)"
                    :confirm-action="() => deletePlan(plan.id)" :disabled="busy" v-slot="{ open, expanded, popoverId }">
                    <button class="danger-button saved-plan-delete" :aria-label="`删除方案 ${number}`" title="删除方案"
                      :disabled="busy" :aria-expanded="expanded" :aria-controls="popoverId" aria-haspopup="dialog" @click="open">删除</button>
                  </ConfirmPopover>
                </div>
              </div>
            </details>
          </section>
          </div>
          <div class="workspace-pane">
          <div class="roughcut-work-columns">
            <section ref="controlsPanelRef" class="panel roughcut-controls" :class="{ 'is-task-resizing': taskListResizing }">
              <div class="roughcut-config-top">
                <div class="panel-title"><h2 class="editor-title"><span class="editor-emblem"><LiveIcon name="bag" /></span>商品资料与要求</h2></div>
                <form id="roughcut-analysis-form" class="hidden" autocomplete="off" novalidate
                  @submit.prevent="validateForm($event) && submitAnalysis()"></form>
                <div class="product-name-field">
                  <label for="product-name" class="field-section-title m-0!">商品名称</label>
                  <input id="product-name" form="roughcut-analysis-form" v-model="productName" required maxlength="200" placeholder="独束分身型微定制【奶黄千层】假两件针织开衫"/>
                </div>
                <EditingPromptPicker
                  v-model:prompt-id="promptId"
                  v-model:prompt-name="promptName"
                  v-model:instructions="instructions"
                  :asset-id="assetId"
                  :disabled="busy || analyzingAsset"
                  :connected="connected"
                >
                  <template #params>
                    <div class="param-chips-row" role="group" aria-label="粗剪参数设置">
                      <button
                        ref="paramChipTargetRef"
                        type="button"
                        class="param-chip"
                        :class="{ 'is-open': activeParamPopover === 'target' }"
                        :aria-expanded="activeParamPopover === 'target'"
                        aria-controls="roughcut-param-popover"
                        :disabled="busy || analyzingAsset"
                        title="点击调整成片目标时长"
                        @click="toggleParamPopover('target')"
                      >
                        <span class="param-chip-label">目标</span>
                        <strong class="tabular-nums">约 {{ targetSeconds }} 秒</strong>
                        <span class="param-chip-caret" aria-hidden="true">▾</span>
                      </button>
                      <button
                        ref="paramChipToleranceRef"
                        type="button"
                        class="param-chip"
                        :class="{ 'is-open': activeParamPopover === 'tolerance' }"
                        :aria-expanded="activeParamPopover === 'tolerance'"
                        aria-controls="roughcut-param-popover"
                        :disabled="busy || analyzingAsset"
                        title="点击调整允许时长偏差"
                        @click="toggleParamPopover('tolerance')"
                      >
                        <span class="param-chip-label">偏差</span>
                        <strong class="tabular-nums">± {{ toleranceSeconds }} 秒</strong>
                        <span class="param-chip-caret" aria-hidden="true">▾</span>
                      </button>
                      <button
                        ref="paramChipFillerRef"
                        type="button"
                        class="param-chip"
                        :class="{ 'is-open': activeParamPopover === 'filler', 'is-active': filterShortFillers }"
                        :aria-expanded="activeParamPopover === 'filler'"
                        aria-controls="roughcut-param-popover"
                        :disabled="busy || analyzingAsset"
                        title="点击配置短语气词过滤"
                        @click="toggleParamPopover('filler')"
                      >
                        <span class="param-chip-label">语气词</span>
                        <strong>{{ filterShortFillers ? `<${fillerMaxChars}字/<${fillerMaxSeconds}s` : '关' }}</strong>
                        <span class="param-chip-caret" aria-hidden="true">▾</span>
                      </button>
                      <button
                        type="button"
                        class="param-chip"
                        :class="{ 'is-warning': refreshAsr }"
                        :aria-pressed="refreshAsr"
                        :disabled="busy || analyzingAsset"
                        title="开启后将重新调用云端 ASR 识别语音（会再次计费）"
                        @click="refreshAsr = !refreshAsr"
                      >
                        <span class="param-chip-label">重识 ASR</span>
                        <strong>{{ refreshAsr ? '开' : '关' }}</strong>
                      </button>
                      <ModelSelectMenu
                        v-model="selectedRoughcutModel"
                        :hub="modelHub"
                        capability="text"
                        variant="chip"
                        chip-label="模型"
                        allow-null
                        :null-label="defaultRoughcutChipLabel"
                        :null-sub-label="defaultRoughcutSubLabel"
                        :disabled="busy || analyzingAsset"
                        @manage-providers="session.openSettings('model-providers')"
                      />
                    </div>
                  </template>
                </EditingPromptPicker>
                <div
                  id="roughcut-param-popover"
                  ref="paramPopoverRef"
                  role="dialog"
                  aria-label="调整粗剪参数"
                  class="workspace-popover param-popover"
                  :class="{ 'is-open': activeParamPopover !== null }"
                  :style="paramPopoverStyle"
                  :aria-hidden="activeParamPopover === null"
                >
                  <div class="param-popover-body" :class="{ hidden: activeParamPopover !== 'target' }">
                    <div class="flex items-center justify-between gap-2">
                      <label for="target-duration" class="m-0! text-xs font-semibold text-base-content">目标时长</label>
                      <output for="target-duration" class="text-xs font-semibold tabular-nums text-primary">约 {{ targetSeconds }} 秒</output>
                    </div>
                    <div class="mt-2 flex flex-wrap gap-1">
                      <button v-for="sec in TARGET_PRESETS" :key="sec" type="button"
                        class="btn btn-xs h-6 min-h-0 px-2 text-xs!"
                        :class="targetSeconds === sec ? 'btn-primary' : 'btn-ghost'"
                        :disabled="busy || analyzingAsset"
                        @click="targetSeconds = sec">{{ sec }}s</button>
                    </div>
                    <input id="target-duration" form="roughcut-analysis-form" v-model.number="targetSeconds" class="range range-xs mt-2.5 w-full min-w-0 p-0! text-primary [--range-bg:var(--color-base-300)] [--range-thumb:var(--color-primary)] [--range-fill:0] [--range-fill-x:-9999px]" type="range" min="15" max="120" step="15" :disabled="busy||analyzingAsset" :aria-valuetext="'目标时长约 ' + targetSeconds + ' 秒'" />
                    <p class="mt-2 mb-0 text-[11px] leading-relaxed text-base-content/65">优先控制在 {{ Math.max(0,targetSeconds-toleranceSeconds) }}～{{ targetSeconds+toleranceSeconds }} 秒；素材不足可更短。</p>
                  </div>
                  <div class="param-popover-body" :class="{ hidden: activeParamPopover !== 'tolerance' }">
                    <div class="flex items-center justify-between gap-2">
                      <label for="duration-tolerance" class="m-0! text-xs font-semibold text-base-content">允许偏差</label>
                      <output for="duration-tolerance" class="text-xs font-semibold tabular-nums text-primary">± {{ toleranceSeconds }} 秒</output>
                    </div>
                    <div class="mt-2 flex flex-wrap gap-1">
                      <button v-for="sec in TOLERANCE_PRESETS" :key="sec" type="button"
                        class="btn btn-xs h-6 min-h-0 px-2 text-xs!"
                        :class="toleranceSeconds === sec ? 'btn-primary' : 'btn-ghost'"
                        :disabled="busy || analyzingAsset"
                        @click="toleranceSeconds = sec">±{{ sec }}s</button>
                    </div>
                    <input id="duration-tolerance" form="roughcut-analysis-form" v-model.number="toleranceSeconds" class="range range-xs mt-2.5 w-full min-w-0 p-0! text-primary [--range-bg:var(--color-base-300)] [--range-thumb:var(--color-primary)] [--range-fill:0] [--range-fill-x:-9999px]" type="range" min="0" max="30" step="1" :disabled="busy||analyzingAsset" :aria-valuetext="'允许偏差 ' + toleranceSeconds + ' 秒'" aria-describedby="duration-tolerance-hint"/>
                    <p id="duration-tolerance-hint" class="mt-2 mb-0 text-[11px] leading-relaxed text-base-content/65">优先控制在 {{ Math.max(0,targetSeconds-toleranceSeconds) }}～{{ targetSeconds+toleranceSeconds }} 秒；最长不超过 {{ targetSeconds+toleranceSeconds }} 秒。</p>
                  </div>
                  <div class="param-popover-body" :class="{ hidden: activeParamPopover !== 'filler' }">
                    <label class="m-0! flex cursor-pointer items-center justify-between gap-2 text-xs font-semibold text-base-content">
                      <span>过滤短语气词</span>
                      <input form="roughcut-analysis-form" v-model="filterShortFillers" class="toggle toggle-xs toggle-primary" type="checkbox" :disabled="busy||analyzingAsset" />
                    </label>
                    <p class="mt-1.5 mb-0 text-[11px] leading-relaxed text-base-content/65">开启后从模型输入省略纯语气词短句（如“嗯”“啊”），保留完整原声与转写。</p>
                    <div v-if="filterShortFillers" class="mt-2.5 flex items-center gap-2 text-xs">
                      <label class="m-0! flex items-center gap-1">
                        <span>少于</span>
                        <input form="roughcut-analysis-form" v-model.number="fillerMaxChars" class="input input-xs w-12 px-1! py-0! text-center [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none" type="number" min="1" step="1" required :disabled="busy||analyzingAsset" aria-label="少于多少字" />
                        <span>字</span>
                      </label>
                      <label class="m-0! flex items-center gap-1">
                        <span>且短于</span>
                        <input form="roughcut-analysis-form" v-model.number="fillerMaxSeconds" class="input input-xs w-12 px-1! py-0! text-center [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none" type="number" min="0.1" step="0.1" required :disabled="busy||analyzingAsset" aria-label="时长小于多少秒" />
                        <span>秒</span>
                      </label>
                    </div>
                  </div>
                </div>
                <button type="submit" form="roughcut-analysis-form" class="primary full mt-2.5" :disabled="busy||!connected||!activeAsset||!productName.trim()||!instructions.trim()||analyzingAsset"><LiveIcon name="sparkles" />{{ analyzingAsset?'正在分析与粗剪…':'使用云端 AI 分析并粗剪' }}</button>
              </div>

              <div class="roughcut-asr-pane">
                <div class="roughcut-asr-header">
                  <div class="flex items-center gap-1.5 min-w-0">
                    <h3 class="field-section-title m-0">全量 ASR 对话</h3>
                    <span v-if="transcript?.ready" class="text-[11px] text-base-content/60 tabular-nums">
                      {{ transcript.sentences.length }} 句<template v-if="selectedPlan"> · 已选 {{ selectedTranscriptCount }}</template>
                    </span>
                  </div>
                  <div class="flex items-center gap-1">
                    <div v-if="transcript?.ready && transcriptVisible && selectedPlan" class="join" role="group" aria-label="口播筛选">
                      <button type="button" class="btn btn-xs join-item h-5 min-h-0 px-1.5 text-[11px]!"
                        :class="transcriptFilter === 'all' ? 'btn-primary' : 'btn-ghost'"
                        @click="transcriptFilter = 'all'">全部</button>
                      <button type="button" class="btn btn-xs join-item h-5 min-h-0 px-1.5 text-[11px]!"
                        :class="transcriptFilter === 'unselected' ? 'btn-primary' : 'btn-ghost'"
                        @click="transcriptFilter = 'unselected'">未入选</button>
                    </div>
                    <button v-if="latestAnalysis" type="button" class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 text-[11px]! font-normal!" :disabled="busy" :aria-expanded="transcriptVisible" @click="toggleTranscript">{{ transcriptVisible ? '收起' : '展开' }}</button>
                  </div>
                </div>
                <div v-if="!latestAnalysis" class="roughcut-asr-empty">
                  <p class="m-0 text-xs text-base-content/60 leading-relaxed">每 2 分钟分段识别语音，完成分析后将在此展示全量口播，支持点击时间试听或一键补入片段。</p>
                </div>
                <div v-else-if="!transcriptVisible && analyzingAsset && !transcript?.ready" class="roughcut-asr-empty">
                  <p class="m-0 text-xs text-base-content/60 leading-relaxed">正在分段识别语音，完成后将自动展示全量口播…</p>
                </div>
                <div v-else-if="transcriptVisible" ref="asrScrollRef" class="roughcut-asr-scroll" style="overflow-anchor: none" @scroll.passive="onAsrScroll">
                  <p v-if="transcriptLoading && !transcript?.ready" class="m-0 py-4 text-center text-xs text-base-content/60">正在加载全量转写…</p>
                  <p v-else-if="!transcript?.ready" class="m-0 py-4 text-center text-xs text-base-content/60">全量转写尚未完成，请稍后再次查看。</p>
                  <p v-else-if="!filteredTranscriptRows.length" class="m-0 py-4 text-center text-xs text-base-content/60">当前筛选下没有口播句子。</p>
                  <div v-else class="flex flex-col" :style="asrWindow.style">
                    <div
                      v-for="{ line, index, selected } in asrWindow.items"
                      :key="index"
                      class="roughcut-asr-item rounded-field border border-base-300 px-2.5 py-1.5 transition-colors"
                      :class="[
                        selected
                          ? 'is-selected'
                          : 'bg-base-100/80 hover:bg-base-200/60',
                        {
                          'is-linked-active': isSentenceLinkedActive(line),
                          'is-linked-pulse': asrLocatePulse && isSentenceLinkedActive(line),
                          'is-draggable': Boolean(selectedPlan) && !busy && !selected,
                          'is-drag-source': activeDrag?.kind === 'asr' && activeDrag.sentence === line,
                        },
                      ]"
                      :title="selectedPlan && !selected ? '按住拖动到右侧「入选片段」任意位置插入' : undefined"
                      @pointerdown="onAsrSentencePointerDown(line, $event)"
                    >
                      <div class="flex flex-wrap items-center justify-between gap-1.5">
                        <button
                          type="button"
                          class="btn btn-ghost btn-xs h-auto min-h-0 px-1 py-0.5 inline-flex items-center gap-1.5 font-semibold tabular-nums text-base-content asr-play-btn"
                          :disabled="busy || !activeAsset"
                          title="切至原素材播放器试听该句"
                          @click="playTranscriptSentence(line)"
                        >
                          <svg class="asr-play-icon" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="6 4 20 12 6 20 6 4"/></svg>
                          <span>{{ seconds(line.start_us) }}～{{ seconds(line.end_us) }} 秒</span>
                        </button>
                        <span v-if="selected" class="badge badge-soft badge-primary badge-xs">已入选</span>
                        <button
                          v-else-if="selectedPlan"
                          type="button"
                          class="btn btn-soft btn-primary btn-xs h-5 min-h-0 px-1.5 text-[11px]!"
                          :disabled="busy"
                          title="追加到入选片段末尾，或按住整条拖入指定位置"
                          @click="addTranscriptSentence(line)"
                        >+ 加入片段</button>
                      </div>
                      <div class="asr-text mt-0.5 text-base-content/90 break-words">{{ line.text }}</div>
                    </div>
                  </div>
                </div>
              </div>

              <section v-if="assetJobs.length" class="asset-task-list" aria-label="当前项目任务">
                <div
                  class="task-list-resizer"
                  role="separator"
                  aria-orientation="horizontal"
                  aria-label="调整任务状态区域高度"
                  :aria-valuemin="TASK_LIST_MIN_HEIGHT"
                  :aria-valuemax="taskListMaxHeight"
                  :aria-valuenow="clampedTaskListHeight ?? 128"
                  tabindex="0"
                  title="上下拖动调整任务状态高度；双击或按 Enter 恢复默认"
                  @pointerdown="startTaskListResize"
                  @pointermove="moveTaskListResize"
                  @pointerup="endTaskListResize"
                  @pointercancel="endTaskListResize"
                  @lostpointercapture="finishTaskListResize"
                  @dblclick="resetTaskListHeight"
                  @keydown="resizeTaskListWithKey"
                ><span/></div>
                <h2 class="field-section-title m-0">任务状态</h2>
                <div ref="assetTaskRowsRef" class="asset-task-rows" :style="taskRowsStyle">
                  <div v-for="job in assetJobs" :key="job.id" class="roughcut-job"
                    :class="{ 'is-finished': ['succeeded', 'cancelled'].includes(job.state) }">
                    <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
                      <small>{{ kindLabels[job.kind] || job.kind }}</small>
                      <span class="badge badge-soft badge-xs roughcut-job-status" :class="jobStateBadgeClass(job.state)">
                        {{ stateLabels[job.state] || job.state }}
                      </span>
                    </div>
                    <progress v-if="!['succeeded', 'cancelled'].includes(job.state)" class="progress progress-primary roughcut-job-progress"
                      :value="job.progress" max="1" :aria-label="`${kindLabels[job.kind] || job.kind}进度`" />
                    <div v-if="job.kind === 'jianying' && job.result?.draft_path" class="jianying-job-path">
                      <strong>剪映草稿目录</strong>
                      <code>{{ job.result.draft_path }}</code>
                      <small>视频片段 {{ job.result.clip_count }} · 字幕 {{ job.result.subtitle_count }}</small>
                    </div>
                    <div v-if="job.error" class="job-error-line">
                      <JobErrorDetails :key="`${job.id}-${job.attempts}`" :job-id="job.id" />
                      <p class="error-text">{{ job.error }}</p>
                    </div>
                    <button v-if="job.state === 'failed' && job.error?.includes('请求结果不确定')" class="secondary"
                      title="确认已核查云端请求记录后，解除防重复提交保护" @click="controlJob(job, 'acknowledge_asr_uncertain')">已核查云端，重试</button>
                    <button v-else-if="job.state === 'failed'" class="secondary" @click="controlJob(job, 'retry')">重试任务</button>
                  </div>
                </div>
              </section>
            </section>

            <section class="panel roughcut-editor-panel">
              <div class="roughcut-editor">
                <div class="clip-list-heading">
                  <h3 class="editor-title"><span class="editor-emblem"><LiveIcon name="layers" /></span>入选片段 <span class="editor-count" v-if="selectedPlan">{{ selectedPlan.clips.length }} 段 · {{ seconds(selectedPlanDurationUs) }} 秒</span></h3>
                  <div class="clip-list-heading-right">
                    <button
                      v-if="canUndoClips"
                      type="button"
                      class="btn btn-soft btn-primary btn-xs h-6 min-h-0 px-2 gap-1 text-xs font-medium"
                      :disabled="busy"
                      title="撤回上一步片段调整 (Ctrl+Z)"
                      @click="undoClipEdit"
                    >
                      <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 5.5 5.5a5.5 5.5 0 0 1-5.5 5.5H11"/></svg>
                      <span>撤回</span>
                    </button>
                    <span v-else class="clip-list-heading-hint">拖动排序 · 右键操作</span>
                  </div>
                </div>
                <template v-if="selectedPlan">
                  <div
                    ref="clipList"
                    class="roughcut-clip-list"
                    :class="{
                      'is-reordering': activeDrag?.kind === 'reorder',
                      'is-asr-drop-zone': activeDrag?.kind === 'asr',
                      'is-asr-drop-active': activeDrag?.kind === 'asr' && activeDrag.overList,
                      'no-clip-transition': suppressClipTransition,
                    }"
                    @scroll="closeClipContextMenu"
                  >
                    <div
                      v-if="asrInsertSlotStyle"
                      class="roughcut-insert-slot"
                      :style="asrInsertSlotStyle"
                      aria-hidden="true"
                    >
                      <span>松手插入此处</span>
                    </div>
                    <article
                      v-for="(clip,index) in selectedPlan.clips"
                      :key="`${selectedPlan.id}:${clipIdentityKey(clip)}`"
                      :ref="element => setClipElement(index,element)"
                      class="roughcut-clip"
                      :class="{
                        'is-placeholder': activeDrag?.kind === 'reorder' && activeDrag.from === index,
                        'is-playing': playingClipKey === clipIdentityKey(clip),
                        'is-context-open': clipContextMenu?.index === index,
                        'is-just-inserted': recentlyInsertedKey === clipIdentityKey(clip),
                        'is-manual-clip': !clip.candidate_id,
                      }"
                      :style="clipTransformStyle(index)"
                      tabindex="0"
                      role="button"
                      :aria-label="`片段 ${index + 1}，时长 ${seconds(clip.source_end_us - clip.source_start_us)} 秒，单击播放，拖动排序，右键操作`"
                      @pointerdown="onClipPointerDown(index, $event)"
                      @contextmenu.prevent="openClipContextMenu(index, $event)"
                      @keydown="onClipCardKeyDown(index, $event)"
                    >
                      <div class="clip-script-meta">
                        <span class="clip-script-index">{{ String(index + 1).padStart(2, '0') }}</span>
                        <span v-if="!clip.candidate_id" class="clip-script-new-tag">ASR 新增</span>
                        <span class="clip-script-duration">
                          <LiveIcon v-if="playingClipKey !== clipIdentityKey(clip)" name="clock" />
                          <svg v-if="playingClipKey === clipIdentityKey(clip)" class="clip-playing-dot" viewBox="0 0 24 24" width="11" height="11" fill="currentColor" aria-hidden="true"><path d="M7.5 4.8a1.2 1.2 0 0 1 1.8-1.03l10.6 6.2a1.2 1.2 0 0 1 0 2.06l-10.6 6.2A1.2 1.2 0 0 1 7.5 17.2V4.8Z"/></svg>
                          {{ seconds(clip.source_end_us - clip.source_start_us) }}s
                        </span>
                      </div>
                      <p class="clip-script-text">{{ clipDialogueText(clip) || '暂无口播文本' }}</p>
                    </article>
                  </div>
                  <div class="roughcut-editor-footer">
                    <p class="hint" :class="{'unsaved-hint':planDirty}">
                      {{ planDirty ? '有未保存的调整，保存后会重新生成预览；支持 Ctrl+Z 撤回或恢复已保存版本。' : '单击片段播放画面，拖动调整顺序，右键删除，或从左侧全量 ASR 拖入未选句子。' }}
                    </p>
                    <div class="roughcut-save-actions">
                      <button v-if="planDirty" type="button" class="secondary" :disabled="busy" title="放弃未保存的片段调整，恢复到上次保存的版本（不会重新生成预览）" @click="restorePlan">恢复已保存</button>
                      <button class="secondary" :disabled="busy||!planDirty||!selectedPlan.clips.length" :title="planDirty ? undefined : '当前片段暂无修改'" @click="savePlan">保存并重新预览</button>
                      <button class="secondary" :disabled="busy||planDirty||!selectedPlan.clips.length" @click="createJianyingDraft(selectedPlan)">生成剪映草稿</button>
                      <button class="primary" :disabled="busy||planDirty||!selectedPlan.clips.length||!connected" @click="openCoverDraftDialog"><LiveIcon name="image" />生成带封面剪映草稿</button>
                    </div>
                  </div>
                </template>
                <div v-else class="empty editor-empty"><LiveIcon name="layers" />填写商品资料和剪辑要求<br/>分析完成后，入选片段会显示在这里</div>
              </div>
            </section>
          </div>
          </div>
        </div>
      </template>
<section v-else-if="!routeProjectId" class="panel project-empty-state min-h-80">
  <span class="workspace-empty-icon" aria-hidden="true">
    <LiveIcon name="video" />
  </span>
  <strong>暂无打开的视频项目</strong>
  <span>新建视频项目导入本地视频，或前往直播监控选择商品片段进行粗剪。</span>
  <div class="project-empty-actions">
    <button
      type="button"
      class="btn btn-primary"
      :disabled="busy || !connected || Boolean(pendingImportId)"
      @click="chooseNewVideo"
    >
      <LiveIcon name="plus" />{{ pendingImportId ? '正在导入…' : '新建视频项目' }}
    </button>
    <button type="button" class="btn" :disabled="busy" @click="workspace.go('live-monitoring')">
      <LiveIcon name="radio" />前往直播监控
    </button>
  </div>
  <p v-if="pendingImportId" class="hint m-0" role="status">
    视频正在导入，完成后会自动进入智能粗剪。
  </p>
</section>
<section v-else class="panel empty">项目暂未加载，请刷新状态或返回视频项目。<button class="secondary" @click="workspace.goProjects()">返回视频项目</button></section>

<dialog ref="switchPlanDialog" class="modal" aria-labelledby="switch-plan-title" aria-describedby="switch-plan-description" @cancel.prevent="cancelPlanSwitch">
  <div class="modal-box max-w-md">
    <h2 id="switch-plan-title" class="dialog-title is-danger"><LiveIcon name="alert" />切换粗剪方案？</h2>
    <p id="switch-plan-description" class="dialog-description">当前方案有未保存的片段调整，切换后将丢失这些调整。</p>
    <div class="modal-action">
      <button type="button" class="btn" autofocus @click="cancelPlanSwitch">取消</button>
      <button type="button" class="btn btn-error" :disabled="busy" @click="confirmPlanSwitch">放弃调整并切换</button>
    </div>
  </div>
  <form method="dialog" class="modal-backdrop" @submit.prevent="cancelPlanSwitch"><button>取消</button></form>
</dialog>
<dialog ref="coverDialog" class="modal" aria-labelledby="cover-dialog-title" @cancel.prevent="closeCoverDraftDialog">
  <div class="modal-box cover-dialog-box">
    <h3 id="cover-dialog-title" class="dialog-title"><LiveIcon name="image" />生成带封面剪映草稿</h3>
    <form class="cover-image-search" autocomplete="off" @submit.prevent="loadCoverImages(true)">
      <label for="cover-image-keyword" class="sr-only">用于获取图片的商品标题</label>
      <input id="cover-image-keyword" v-model="coverImageKeyword" class="input input-sm w-full"
        type="text" maxlength="200" placeholder="输入商品标题" :disabled="loadingCoverImages" />
      <button type="submit" class="btn btn-sm" :disabled="!coverImageKeyword.trim()||loadingCoverImages||coverBusy">
        <span v-if="loadingCoverImages" class="loading loading-spinner loading-xs" aria-hidden="true"></span>获取图片
      </button>
      <button type="button" class="btn btn-sm" :disabled="uploadingCoverImage||loadingUploadedImages||coverBusy||Boolean(deletingCoverImage)"
        @click="coverUploadInput?.click()">
        <span v-if="uploadingCoverImage" class="loading loading-spinner loading-xs" aria-hidden="true"></span>上传图片
      </button>
      <input ref="coverUploadInput" type="file" hidden
        accept="image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp" @change="uploadCoverImage" />
    </form>
    <p v-if="matchedProductTitle" class="hint">匹配商品：{{ matchedProductTitle }}</p>
    <h4 class="cover-dialog-image-heading">商品参考图</h4>
    <div v-if="!coverReferences.length&&(loadingCoverImages||loadingUploadedImages)" class="cover-dialog-images" aria-label="商品参考图加载中" aria-busy="true">
      <div class="cover-reference-skeleton"><div class="skeleton"></div></div>
    </div>
    <div v-else-if="coverReferences.length" class="cover-dialog-images" role="group" aria-label="选择商品参考图">
      <div v-for="image in coverReferences" :key="image.id" class="cover-reference-item">
        <button type="button" class="cover-reference" :class="{'is-selected':selectedReferenceId===image.id}" :aria-pressed="selectedReferenceId===image.id" :disabled="productImageStates[image.id]==='error'" @click="selectedReferenceId=image.id">
          <div v-if="productImageStates[image.id]!=='loaded'" class="cover-reference-skeleton" :class="{'has-error':productImageStates[image.id]==='error'}" aria-hidden="true">
            <span v-if="productImageStates[image.id]==='error'">图片暂不可用</span>
            <div v-else class="skeleton"></div>
          </div>
          <img :src="image.url" :alt="image.uploaded?'本地参考图':'平台商品参考图'" :loading="selectedReferenceId===image.id?'eager':'lazy'" :class="{'is-loaded':productImageStates[image.id]==='loaded'}" @load="markProductImageLoaded(image.id)" @error="markProductImageFailed(image.id)" />
          <span v-if="selectedReferenceId===image.id">已选择</span>
        </button>
        <button v-if="image.uploaded" type="button" class="btn btn-circle btn-xs cover-reference-delete"
          aria-label="删除上传的参考图" title="删除上传的参考图"
          :disabled="Boolean(deletingCoverImage)||coverBusy||uploadingCoverImage" @click="deleteCoverImage(image.id)">×</button>
      </div>
    </div>
    <p v-if="platformImageError" class="hint">
      {{ platformImageError }}
      <button v-if="platformLoginRequired" type="button" class="btn btn-link btn-xs"
        @click="router.push({path:'/settings',query:{cloudTab:'product-platform',platform:platformLoginRequired}})">打开平台设置</button>
    </p>
    <p v-else-if="!coverReferences.length&&!loadingCoverImages&&!loadingUploadedImages" class="hint">获取商品图片，或上传 PNG、JPEG、WebP 图片（最大 20 MB）。</p>
    <div class="cover-dialog-workarea">
      <CoverPromptPicker v-if="showCoverPrompts" v-model="coverPrompt" :disabled="Boolean(activeCoverJob)||coverBusy" />
      <section class="cover-dialog-preview" aria-label="生成的封面预览">
        <div class="cover-preview-heading">
          <span class="cover-dialog-preview-label">生成封面</span>
          <button v-if="selectedCoverJob" type="button" class="btn btn-ghost btn-xs" @click="openOriginal">查看原图</button>
        </div>
        <div class="cover-preview-frame" :aria-busy="Boolean(activeCoverJob)||Boolean(selectedCoverJob&&coverPreviewState==='loading')">
          <template v-if="selectedCoverJob">
            <div v-if="coverPreviewState==='loading'" class="cover-preview-skeleton"><div class="skeleton"></div></div>
            <div v-else-if="coverPreviewState==='error'" class="cover-preview-empty">封面预览加载失败</div>
            <img :src="coverMediaUrl(selectedCoverJob.id)" alt="生成的 3:4 剪映草稿封面预览" :class="{'is-loaded':coverPreviewState==='loaded'}" @load="markCoverPreviewLoaded" @error="markCoverPreviewFailed" />
          </template>
          <div v-else-if="activeCoverJob" class="cover-preview-skeleton" aria-live="polite"><div class="skeleton"></div><span>封面生成中…</span></div>
          <div v-else class="cover-preview-empty">生成后在此预览</div>
        </div>
      </section>
    </div>
    <p v-if="coverError" class="error-text" role="alert">{{ coverError }}</p>
    <div class="modal-action">
      <button type="button" class="btn" :disabled="coverBusy" @click="closeCoverDraftDialog">关闭</button>
      <button type="button" class="btn btn-primary" :disabled="!canGenerateCover" @click="generateCover">{{ activeCoverJob?'封面生成中…':coverBusy?'正在提交…':'生成封面' }}</button>
      <button v-if="selectedCoverJob" type="button" class="btn btn-success" :disabled="!canCreateCoveredDraft" @click="createCoveredDraft">创建带封面草稿</button>
    </div>
  </div>
  <form method="dialog" class="modal-backdrop" @submit.prevent="closeCoverDraftDialog"><button>关闭</button></form>
</dialog>
<dialog ref="originalDialog" class="modal" aria-labelledby="original-dialog-title" @cancel.prevent="closeOriginal">
  <div class="modal-box cover-original-box">
    <div class="cover-original-heading"><h3 id="original-dialog-title" class="dialog-title"><LiveIcon name="image" />封面原图</h3><button type="button" class="btn btn-sm" @click="closeOriginal">关闭</button></div>
    <div class="cover-original-content" :aria-busy="originalState==='loading'">
      <p v-if="originalState==='loading'" class="hint">原图加载中…</p>
      <p v-else-if="originalState==='error'" class="error-text" role="alert">原图不可用，请重新生成封面。</p>
      <img v-if="originalJobId" v-show="originalState==='loaded'" :src="originalMediaUrl(originalJobId)" alt="生图服务返回的完整原图" @load="originalState='loaded'" @error="originalState='error'" />
    </div>
  </div>
  <form method="dialog" class="modal-backdrop" @submit.prevent="closeOriginal"><button>关闭</button></form>
</dialog>
<Teleport to="body">
  <div
    v-if="activeDrag && dragGhostStyle"
    class="roughcut-drag-ghost"
    :class="{ 'is-settling': activeDrag.settling }"
    :style="dragGhostStyle"
    aria-hidden="true"
  >
    <div class="clip-script-meta">
      <span class="clip-script-index">{{ activeDrag.kind === 'reorder' ? activeDrag.indexLabel : '+ 插入' }}</span>
      <span v-if="activeDrag.kind === 'asr'" class="clip-script-new-tag">{{ activeDrag.overList ? '松手插入此处' : '拖至右侧插入' }}</span>
      <span class="clip-script-duration">{{ activeDrag.durationLabel }}</span>
    </div>
    <p class="clip-script-text">{{ activeDrag.text }}</p>
  </div>
  <Transition name="app-popover">
    <div
      v-if="clipContextMenu && selectedPlan"
      ref="clipContextMenuRef"
      class="clip-context-menu"
      role="menu"
      aria-label="片段操作菜单"
      :style="{ left: `${clipContextMenu.x}px`, top: `${clipContextMenu.y}px` }"
    >
      <button type="button" role="menuitem" class="clip-context-menu-item" @click="playFromContextMenu">
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="6 4 20 12 6 20 6 4"/></svg>
        <span>播放源片段</span>
      </button>
      <div class="clip-context-menu-divider" role="separator"></div>
      <button
        type="button"
        role="menuitem"
        class="clip-context-menu-item is-danger"
        :disabled="selectedPlan.clips.length <= 1"
        :title="selectedPlan.clips.length <= 1 ? '至少需要保留 1 个片段' : '从当前方案草稿中移除该片段（支持撤回）'"
        @click="deleteFromContextMenu"
      >
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M9 6V4h6v2"/><path d="M6 6l1 14h10l1-14"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>
        <span>删除片段</span>
      </button>
    </div>
  </Transition>
</Teleport>
</template>
