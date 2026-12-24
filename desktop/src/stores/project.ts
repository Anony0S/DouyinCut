import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { ApiError, type Asset, type Candidate, type Clip, type Plan, type Job, type Artifact, type ProjectDraft, type ProjectDetail } from '../api'
import { projectsApi, type JianyingDraftCover, type ShortFillerFilter } from '../services/projects'
import { useSessionStore } from './session'

export type TranscriptSentence = { start_us: number; end_us: number; text: string }

export function findExpandTargetSentence(
  sentences: readonly TranscriptSentence[],
  clip: Pick<Clip, 'source_start_us' | 'source_end_us'>,
  direction: 'prev' | 'next',
): TranscriptSentence | null {
  if (!sentences.length) return null
  const ordered = [...sentences].sort((a, b) => (a.start_us - b.start_us) || (a.end_us - b.end_us))
  if (direction === 'prev') {
    let best: TranscriptSentence | null = null
    for (const sentence of ordered) {
      if (sentence.start_us < clip.source_start_us) {
        if (!best || sentence.start_us > best.start_us || (sentence.start_us === best.start_us && sentence.end_us > best.end_us)) {
          best = sentence
        }
      }
    }
    return best
  }
  let best: TranscriptSentence | null = null
  for (const sentence of ordered) {
    if (sentence.end_us > clip.source_end_us) {
      if (!best || sentence.end_us < best.end_us || (sentence.end_us === best.end_us && sentence.start_us < best.start_us)) {
        best = sentence
      }
    }
  }
  return best
}

export function isTranscriptSentenceCoveredByClip(
  sentence: Pick<TranscriptSentence, 'start_us' | 'end_us'>,
  clip: Pick<Clip, 'source_start_us' | 'source_end_us'>,
): boolean {
  return sentence.start_us < clip.source_end_us && sentence.end_us > clip.source_start_us
}

export function isTranscriptSentenceSelected(
  sentence: Pick<TranscriptSentence, 'start_us' | 'end_us'>,
  clips: readonly Pick<Clip, 'source_start_us' | 'source_end_us'>[],
): boolean {
  return clips.some(clip => isTranscriptSentenceCoveredByClip(sentence, clip))
}

// Prefix maxima handle overlapping/nested clips in arbitrary timeline order.
export function transcriptSelection(
  sentences: readonly TranscriptSentence[],
  clips: readonly Pick<Clip, 'source_start_us' | 'source_end_us'>[],
) {
  const spans = clips.map(c => ({ start: c.source_start_us, end: c.source_end_us }))
    .sort((a, b) => a.start - b.start)
  for (let i = 1; i < spans.length; i++) spans[i].end = Math.max(spans[i].end, spans[i-1].end)
  return sentences.map((line, index) => {
    let low = 0, high = spans.length
    while (low < high) {
      const mid = (low + high) >>> 1
      if (spans[mid].start < line.end_us) low = mid + 1
      else high = mid
    }
    return { line, index, selected: low > 0 && spans[low-1].end > line.start_us }
  })
}

export function findMatchingTranscriptIndices(
  sentences: readonly Pick<TranscriptSentence, 'start_us' | 'end_us'>[],
  clip: Pick<Clip, 'source_start_us' | 'source_end_us'>,
): number[] {
  const matched: number[] = []
  for (let i = 0; i < sentences.length; i++) {
    if (isTranscriptSentenceCoveredByClip(sentences[i], clip)) matched.push(i)
  }
  return matched
}

export function transcriptTextForSpan(
  sentences: readonly TranscriptSentence[],
  startUs: number,
  endUs: number,
): string {
  return sentences
    .filter(sentence => sentence.start_us < endUs && sentence.end_us > startUs)
    .sort((a, b) => (a.start_us - b.start_us) || (a.end_us - b.end_us))
    .map(sentence => sentence.text)
    .join('\n')
}

export const useProjectStore=defineStore('project',()=>{
const projectAnalysis = ref<Job | null>(null)
const savedDraft = ref('')
let detailRequest=0
const assets = ref<Asset[]>([]), candidates = ref<Candidate[]>([])
const plans = ref<Plan[]>([]), jobs = ref<Job[]>([]), artifacts = ref<Artifact[]>([])
const assetId = ref(''), productName = ref('')
const pendingAnalyzeId = ref('')
const defaultInstructions = '保留上身效果、版型、面料和穿着感受的介绍，去掉价格、优惠、催单、无关互动及重复口播，保持表达完整。'
const promptId = ref<string | null>('default'), promptName = ref('通用商品口播')
const instructions = ref(defaultInstructions), supplement = ref('')
const targetSeconds = ref(60), toleranceSeconds = ref(15)
const refreshAsr = ref(false)
const transcript = ref<{ready:boolean;sentences:TranscriptSentence[]} | null>(null)
const transcriptVisible = ref(false)
const transcriptLoading = ref(false)
let transcriptJobId = ''
let transcriptRequest: { id: number; assetId: string; jobId: string; promise: Promise<boolean> } | null = null
let transcriptRequestSeq = 0
const session=useSessionStore()

const selectedPlan = ref<Plan | null>(null)
const clipHistory = ref<Clip[][]>([])
const MAX_CLIP_HISTORY = 50
const canUndoClips = computed(() => clipHistory.value.length > 0)
const activeAsset = computed(() => assets.value.find(a => a.id === assetId.value))
const assetPlans = computed(() => plans.value.filter(p => p.clips.every(c => c.source_asset_id === assetId.value)))
const previewArtifact = computed(() => selectedPlan.value ? artifacts.value.find(a => a.plan_id === selectedPlan.value!.id && ['preview','mp4'].includes(a.format) && a.revision === selectedPlan.value!.revision) : undefined)
const planDirty = computed(() => {
  const saved=plans.value.find(p=>p.id===selectedPlan.value?.id)
  return Boolean(saved && selectedPlan.value && JSON.stringify(saved.clips)!==JSON.stringify(selectedPlan.value.clips))
})
const assetJobs = computed(() => jobs.value.filter(j => j.payload?.asset_id === assetId.value || (j.payload?.plan_id && assetPlans.value.some(p => p.id === j.payload?.plan_id))).slice(0,5))
const analyzingAsset = computed(() => jobs.value.some(j => j.payload?.asset_id===assetId.value && j.kind === 'analyze' && ['queued','running','paused','pause_requested'].includes(j.state)))
const latestAnalysis = computed(() => projectAnalysis.value)
function currentDraft(): ProjectDraft {
  return {
    product_name: productName.value,
    prompt_id: promptId.value,
    prompt_name: promptName.value,
    instructions: instructions.value,
    supplement: '',
    target_duration_us: Math.round(targetSeconds.value * 1e6),
    duration_tolerance_us: Math.round(toleranceSeconds.value * 1e6),
  }
}
function normalizeDraft(draft: ProjectDraft): ProjectDraft {
  return {
    product_name: draft.product_name,
    prompt_id: draft.prompt_id ?? null,
    prompt_name: draft.prompt_name ?? '',
    instructions: draft.instructions,
    supplement: '',
    target_duration_us: draft.target_duration_us,
    duration_tolerance_us: draft.duration_tolerance_us,
  }
}
async function persistDraft() {
  if(!assetId.value || savedDraft.value===JSON.stringify(currentDraft())) return
  const id=assetId.value, draft=currentDraft()
  const saved=await projectsApi.saveDraft(id,draft)
  if(assetId.value===id) savedDraft.value=JSON.stringify(normalizeDraft(saved))
}
function clonePlan(plan?: Plan): Plan | null { return plan ? JSON.parse(JSON.stringify(plan)) : null }
function cloneClips(clips: Clip[]): Clip[] { return JSON.parse(JSON.stringify(clips)) }
function clearClipHistory() { clipHistory.value = [] }
function pushClipHistory() {
  if (!selectedPlan.value) return
  clipHistory.value = [...clipHistory.value.slice(-(MAX_CLIP_HISTORY - 1)), cloneClips(selectedPlan.value.clips)]
}
function recalcClipTimeline(clips: Clip[]) {
  let cursor = 0
  for (const clip of clips) {
    clip.timeline_start_us = cursor
    cursor += Math.max(0, clip.source_end_us - clip.source_start_us)
  }
}
function applyProject(detail: ProjectDetail, opening: boolean) {
  const previousAnalysisId = projectAnalysis.value?.id ?? ''
  assets.value=[detail.asset];candidates.value=detail.candidates;plans.value=detail.plans
  jobs.value=detail.jobs;artifacts.value=detail.artifacts;projectAnalysis.value=detail.latest_analysis
  if(opening) {
    assetId.value=detail.asset.id
    productName.value=detail.draft.product_name
    promptId.value=detail.draft.prompt_id ?? null
    promptName.value=detail.draft.prompt_name ?? ''
    instructions.value=detail.draft.instructions
    supplement.value=''
    targetSeconds.value=detail.draft.target_duration_us/1e6
    toleranceSeconds.value=detail.draft.duration_tolerance_us/1e6
    savedDraft.value=JSON.stringify(currentDraft())
    selectedPlan.value=clonePlan(detail.plans[0]);clearClipHistory();refreshAsr.value=false;transcript.value=null;transcriptVisible.value=false
    transcriptJobId='';transcriptLoading.value=false;transcriptRequest=null
  } else if ((detail.latest_analysis?.id ?? '') !== previousAnalysisId) {
    transcript.value=null;transcriptVisible.value=false
    transcriptJobId='';transcriptLoading.value=false;transcriptRequest=null
  }
  if(pendingAnalyzeId.value) {
    const task=detail.jobs.find(job=>job.id===pendingAnalyzeId.value)
    if(task?.state==='succeeded' && typeof task.result?.plan_id==='string') {
      if(!planDirty.value) { selectedPlan.value=clonePlan(detail.plans.find(plan=>plan.id===task.result!.plan_id)); clearClipHistory() }
      pendingAnalyzeId.value='';session.message='粗剪方案已生成，正在拼接预览'
    }
  }
  if(!detail.plans.some(plan => plan.id === selectedPlan.value?.id)) { selectedPlan.value=clonePlan(detail.plans[0]); clearClipHistory() }
}

async function load(id: string, canApply: () => boolean = () => true) {
  const request=++detailRequest
  const detail=await projectsApi.detail(id)
  if(request===detailRequest && canApply()) applyProject(detail,assetId.value!==id)
}
async function refresh() {
  if(!assetId.value || session.navigating) return
  const id=assetId.value
  await load(id,()=>assetId.value===id && !session.navigating)
}
function invalidate() { detailRequest++ }
function clear() {
  invalidate()
  assetId.value = ''
  savedDraft.value = ''
  assets.value = []
  candidates.value = []
  plans.value = []
  jobs.value = []
  artifacts.value = []
  projectAnalysis.value = null
  selectedPlan.value = null
  clearClipHistory()
  pendingAnalyzeId.value = ''
  transcript.value = null
  transcriptVisible.value = false
  transcriptJobId = ''
  transcriptLoading.value = false
  transcriptRequest = null
}
async function refreshAfterCleanup() {
  const id = assetId.value
  if (!id) return
  try {
    await load(id, () => assetId.value === id && !session.navigating)
  } catch (error) {
    if (assetId.value !== id) return
    if (!(error instanceof ApiError) || error.status !== 404) throw error
    clear()
  }
}
async function saveProjectInfo() {await session.act(async()=>{await persistDraft();session.message='项目资料与剪辑设置已保存'})}
function checkSwitch(id?: string) {
  if((!id || id!==assetId.value) && planDirty.value) throw new Error('当前片段有未保存调整，请先保存，再打开其他项目或新建视频')
}
function trackRetry(updated: Job) {
  if(updated.kind==='analyze' && updated.payload?.asset_id===assetId.value) {
    pendingAnalyzeId.value=updated.id;transcript.value=null;transcriptVisible.value=false
    transcriptJobId='';transcriptLoading.value=false;transcriptRequest=null
  }
}
async function analyze(
  shortFillerFilter: ShortFillerFilter | null,
  modelOverride?: { provider_id: string; model_id: string } | null,
) { await session.act(async()=>{
  if(!activeAsset.value) throw new Error('请先选择视频')
  if(!productName.value.trim()) throw new Error('请先填写商品名称')
  await persistDraft()
  const job=await projectsApi.analyze(assetId.value,{
    product_name:productName.value.trim(),
    prompt_id:promptId.value,
    prompt_name:promptName.value.trim(),
    instructions:instructions.value.trim()||defaultInstructions,
    supplement:'',
    target_duration_us:Math.round(targetSeconds.value*1e6),
    duration_tolerance_us:Math.round(toleranceSeconds.value*1e6),
  }, {
    refresh_asr: refreshAsr.value,
    short_filler_filter: shortFillerFilter,
    ...(modelOverride ? { model_provider_id: modelOverride.provider_id, model_id: modelOverride.model_id } : {}),
  })
  refreshAsr.value=false;transcript.value=null;transcriptVisible.value=false
  transcriptJobId='';transcriptLoading.value=false;transcriptRequest=null
  pendingAnalyzeId.value=job.id;session.message='已排队：完成全量转写 → 决策模型选择时间区间 → 裁剪拼接预览';await refresh()
}) }
async function ensureTranscriptLoaded(): Promise<boolean> {
  const job = latestAnalysis.value
  const currentAsset = assetId.value
  if (!job || !currentAsset) return false
  if (transcript.value?.ready && transcriptJobId === job.id) return true
  if (transcriptRequest && transcriptRequest.assetId === currentAsset && transcriptRequest.jobId === job.id) {
    return transcriptRequest.promise
  }
  transcriptLoading.value = true
  const requestId = ++transcriptRequestSeq
  const promise = (async () => {
    try {
      const loaded = await projectsApi.transcript(job.id)
      if (assetId.value === currentAsset && latestAnalysis.value?.id === job.id) {
        transcript.value = loaded
        transcriptJobId = job.id
        return Boolean(loaded.ready)
      }
      return false
    } catch (error) {
      if (assetId.value === currentAsset) {
        session.error = error instanceof Error ? error.message : '加载全量转写失败'
      }
      return false
    } finally {
      if (transcriptRequest?.id === requestId) {
        transcriptRequest = null
        transcriptLoading.value = false
      }
    }
  })()
  transcriptRequest = { id: requestId, assetId: currentAsset, jobId: job.id, promise }
  return promise
}
async function loadTranscript() { await session.act(async()=>{
  const job=latestAnalysis.value
  if(!job) return
  const currentAsset=assetId.value
  const loaded=await projectsApi.transcript(job.id)
  if(assetId.value===currentAsset && latestAnalysis.value?.id===job.id) {
    transcript.value=loaded;transcriptJobId=job.id;transcriptVisible.value=true
  }
}) }
function expandClipBySentence(index: number, direction: 'prev' | 'next'): boolean {
  const clips = selectedPlan.value?.clips
  const sentences = transcript.value?.ready ? transcript.value.sentences : null
  if (!clips || !sentences?.length || index < 0 || index >= clips.length) return false
  const clip = clips[index]
  const target = findExpandTargetSentence(sentences, clip, direction)
  if (!target) return false
  if (direction === 'prev') {
    const nextStart = Math.max(0, target.start_us)
    if (nextStart >= clip.source_start_us || nextStart >= clip.source_end_us) return false
    clip.source_start_us = nextStart
    return true
  }
  const maxEnd = activeAsset.value?.duration_us ?? target.end_us
  const nextEnd = Math.min(maxEnd, target.end_us)
  if (nextEnd <= clip.source_end_us || nextEnd <= clip.source_start_us) return false
  clip.source_end_us = nextEnd
  return true
}
function insertTranscriptSentence(sentence: TranscriptSentence, atIndex?: number): boolean {
  if (!selectedPlan.value || !activeAsset.value) return false
  const startUs = Math.max(0, Math.round(sentence.start_us))
  const endUs = Math.min(activeAsset.value.duration_us, Math.round(sentence.end_us))
  if (endUs <= startUs) return false
  pushClipHistory()
  const clips = selectedPlan.value.clips
  const targetIndex = atIndex === undefined ? clips.length : Math.max(0, Math.min(clips.length, atIndex))
  clips.splice(targetIndex, 0, {
    source_asset_id: activeAsset.value.id,
    source_start_us: startUs,
    source_end_us: endUs,
    timeline_start_us: 0,
    candidate_id: '',
    audio_gain_db: 0,
  })
  recalcClipTimeline(clips)
  return true
}
function removeClip(index: number): boolean {
  const clips = selectedPlan.value?.clips
  if (!clips || clips.length <= 1 || index < 0 || index >= clips.length) return false
  pushClipHistory()
  clips.splice(index, 1)
  recalcClipTimeline(clips)
  return true
}
function undoClips(): boolean {
  if (!selectedPlan.value || !clipHistory.value.length) return false
  const previous = clipHistory.value[clipHistory.value.length - 1]
  clipHistory.value = clipHistory.value.slice(0, -1)
  selectedPlan.value.clips = cloneClips(previous)
  return true
}
async function createJianyingDraft(plan: Plan, cover?: JianyingDraftCover) {
  let queued = false
  await session.act(async()=>{
    if(planDirty.value) throw new Error('请先保存片段调整，再生成剪映草稿')
    await projectsApi.createJianyingDraft(plan.id,plan.revision,cover)
    queued = true
    await refresh()
    session.message='剪映草稿生成任务已排队，完成后会显示草稿目录'
  })
  return queued
}
async function savePlan() { await session.act(async()=>{
  if(!selectedPlan.value || !planDirty.value) return
  const plan=JSON.parse(JSON.stringify(selectedPlan.value)) as Plan
  let cursor=0
  for(const clip of plan.clips){ clip.timeline_start_us=cursor; cursor+=clip.source_end_us-clip.source_start_us }
  const previous=plans.value.find(p=>p.id===plan.id)
  if(!previous||JSON.stringify(previous.clips)!==JSON.stringify(plan.clips)) plan.subtitles=[]
  // The API remaps source subtitles when clips change.
  selectedPlan.value=await projectsApi.savePlan(plan)
  clearClipHistory()
  await refresh(); session.message='修改已保存为新版本'
}) }
function restorePlan(): boolean {
  if(!selectedPlan.value || !planDirty.value) return false
  const saved=plans.value.find(p=>p.id===selectedPlan.value?.id)
  if(!saved) return false
  selectedPlan.value=clonePlan(saved)
  clearClipHistory()
  session.message='已恢复到上次保存的片段方案'
  return true
}
async function deletePlan(id: string) { await session.act(async()=>{
  const removed=plans.value.find(plan=>plan.id===id)
  if(!removed) throw new Error('粗剪方案不存在，请刷新后重试')
  const result=await projectsApi.deletePlan(id)
  const candidateIds=new Set(removed.clips.map(clip=>clip.candidate_id))
  plans.value=plans.value.filter(plan=>plan.id!==id)
  artifacts.value=artifacts.value.filter(artifact=>artifact.plan_id!==id)
  candidates.value=candidates.value.filter(candidate=>!candidateIds.has(candidate.id)||plans.value.some(plan=>plan.clips.some(clip=>clip.candidate_id===candidate.id)))
  if(selectedPlan.value?.id===id) { selectedPlan.value=clonePlan(assetPlans.value[0]); clearClipHistory() }
  session.message=result.cleanup_pending.length?'方案记录已删除，部分本地文件暂时无法清理':'粗剪方案及其本地产物已删除；源视频、ASR 对话和 OSS 临时音频已保留'
}) }
/** Move a clip to an insertion slot: slot N means "before the clip currently at N", and the clip count means the end. */
function moveClipTo(from: number, slot: number): boolean {
  const clips=selectedPlan.value?.clips
  if(!clips||from<0||from>=clips.length||slot<0||slot>clips.length||slot===from||slot===from+1) return false
  pushClipHistory()
  const [clip]=clips.splice(from,1)
  clips.splice(slot>from?slot-1:slot,0,clip)
  recalcClipTimeline(clips)
  return true
}
function moveClip(index: number, delta: number) { moveClipTo(index,delta<0?index+delta:index+delta+1) }

return {projectAnalysis,savedDraft,assets,candidates,plans,jobs,artifacts,assetId,productName,pendingAnalyzeId,
 defaultInstructions,promptId,promptName,instructions,supplement,targetSeconds,toleranceSeconds,refreshAsr,transcript,transcriptVisible,transcriptLoading,selectedPlan,
 canUndoClips,clearClipHistory,
 activeAsset,assetPlans,previewArtifact,planDirty,assetJobs,analyzingAsset,latestAnalysis,
 currentDraft,persistDraft,saveProjectInfo,load,refresh,clear,refreshAfterCleanup,invalidate,checkSwitch,trackRetry,
 analyze,ensureTranscriptLoaded,loadTranscript,expandClipBySentence,insertTranscriptSentence,removeClip,undoClips,createJianyingDraft,savePlan,restorePlan,deletePlan,moveClip,moveClipTo}
})
