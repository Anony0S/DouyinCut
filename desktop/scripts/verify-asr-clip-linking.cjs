// Verify ASR <-> clip linking helpers, project store actions, and WorkspaceView wiring.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { parse, compileScript, compileTemplate } = require('vue/compiler-sfc')
const { createPinia, setActivePinia } = require('pinia')
const { modules } = require('./test-modules.cjs')

const copy = value => JSON.parse(JSON.stringify(value))

const sentences = [
  { start_us: 0, end_us: 4_000_000, text: '今天给大家看这件针织开衫。' },
  { start_us: 4_000_000, end_us: 9_000_000, text: '上身显瘦不臃肿。' },
  { start_us: 9_000_000, end_us: 14_000_000, text: '面料软糯亲肤。' },
  { start_us: 14_000_000, end_us: 20_000_000, text: '袖口收边利落。' },
  { start_us: 20_000_000, end_us: 26_000_000, text: '单穿叠穿都百搭。' },
]

const asset = {
  id: 'video-1',
  name: '针织开衫.mp4',
  path: 'local.mp4',
  duration_us: 30_000_000,
  width: 1080,
  height: 1920,
}

let candidates = [
  {
    id: 'cand-1',
    source_asset_id: 'video-1',
    product_id: 'prod-1',
    start_us: 4_000_000,
    end_us: 9_000_000,
    tags: ['fit'],
    reason: '显瘦',
    evidence: '上身显瘦不臃肿。',
    quality: 0.9,
  },
  {
    id: 'cand-2',
    source_asset_id: 'video-1',
    product_id: 'prod-1',
    start_us: 14_000_000,
    end_us: 20_000_000,
    tags: ['detail'],
    reason: '细节',
    evidence: '袖口收边利落。',
    quality: 0.85,
  },
]

let plans = [
  {
    id: 'plan-1',
    revision: 1,
    product_id: 'prod-1',
    target_duration_us: 60_000_000,
    canvas: { width: 1080, height: 1920, fps: 30 },
    clips: [
      {
        source_asset_id: 'video-1',
        source_start_us: 4_000_000,
        source_end_us: 9_000_000,
        timeline_start_us: 0,
        candidate_id: 'cand-1',
        audio_gain_db: 0,
      },
      {
        source_asset_id: 'video-1',
        source_start_us: 14_000_000,
        source_end_us: 20_000_000,
        timeline_start_us: 5_000_000,
        candidate_id: 'cand-2',
        audio_gain_db: 0,
      },
    ],
    subtitles: [
      { start_us: 0, end_us: 5_000_000, text: '上身显瘦不臃肿。' },
      { start_us: 5_000_000, end_us: 11_000_000, text: '袖口收边利落。' },
    ],
    status: 'needs_review',
    prompt_name: '通用商品口播',
    instructions: '保留卖点',
    warnings: [],
    schema_version: '1.0',
  },
]

let transcriptRequests = 0
let lastSavedPayload = null
let mockAnalysis = {
  id: 'analysis-1',
  kind: 'analyze',
  state: 'succeeded',
  progress: 1,
  error: null,
  result: { plan_id: 'plan-1' },
  payload: { asset_id: 'video-1' },
  created: 1,
  updated: 2,
}
let transcriptReady = true

const api = async (url, method = 'GET', body) => {
  if (url === '/projects/video-1' && method === 'GET') {
    return copy({
      asset,
      draft: {
        product_name: '奶黄千层开衫',
        prompt_id: 'default',
        prompt_name: '通用商品口播',
        instructions: '保留卖点',
        supplement: '',
        target_duration_us: 60_000_000,
        duration_tolerance_us: 15_000_000,
      },
      plans,
      candidates,
      artifacts: [],
      jobs: [],
      latest_analysis: mockAnalysis,
    })
  }
  if ((url === '/jobs/analysis-1/transcript' || url === '/jobs/analysis-2/transcript') && method === 'GET') {
    transcriptRequests += 1
    await new Promise(resolve => setTimeout(resolve, 10))
    return transcriptReady ? { ready: true, sentences: copy(sentences) } : { ready: false, sentences: [] }
  }
  if (url === '/plans/plan-1' && method === 'PATCH') {
    lastSavedPayload = copy(body)
    const savedClips = body.clips.map((clip, index) => {
      if (!clip.candidate_id) {
        const newCand = {
          id: `cand-manual-${index}`,
          source_asset_id: clip.source_asset_id,
          product_id: body.product_id,
          start_us: clip.source_start_us,
          end_us: clip.source_end_us,
          tags: ['manual_asr'],
          reason: '手动从全量 ASR 插入',
          evidence: '单穿叠穿都百搭。',
          quality: 1,
        }
        candidates.push(newCand)
        return { ...clip, candidate_id: newCand.id }
      }
      const existing = candidates.find(item => item.id === clip.candidate_id)
      if (existing && (clip.source_start_us < existing.start_us || clip.source_end_us > existing.end_us)) {
        const expanded = {
          id: `cand-expanded-${index}`,
          source_asset_id: clip.source_asset_id,
          product_id: body.product_id,
          start_us: clip.source_start_us,
          end_us: clip.source_end_us,
          tags: [...existing.tags, 'manual_asr'],
          reason: existing.reason,
          evidence: '今天给大家看这件针织开衫。\n上身显瘦不臃肿。\n面料软糯亲肤。',
          quality: existing.quality,
        }
        candidates.push(expanded)
        return { ...clip, candidate_id: expanded.id }
      }
      return clip
    })
    const saved = {
      ...copy(body),
      revision: body.revision + 1,
      clips: savedClips,
      status: 'needs_review',
    }
    plans = [saved]
    return copy(saved)
  }
  throw new Error(`Unexpected API call: ${method} ${url}`)
}

const loaded = modules({
  [path.resolve(__dirname, '../src/api.ts')]: {
    api,
    ApiError: class ApiError extends Error {},
    uploadVideo: async () => { throw new Error('unused') },
  },
})

const projectModule = loaded.load('stores/project.ts')
const {
  useProjectStore,
  findExpandTargetSentence,
  findMatchingTranscriptIndices,
  isTranscriptSentenceCoveredByClip,
  isTranscriptSentenceSelected,
  transcriptTextForSpan,
} = projectModule

async function verifyHelpers() {
  const shuffled = [sentences[3], sentences[0], sentences[4], sentences[1], sentences[2]]
  assert.deepEqual(
    findExpandTargetSentence(shuffled, { source_start_us: 4_000_000, source_end_us: 9_000_000 }, 'prev'),
    sentences[0],
  )
  assert.deepEqual(
    findExpandTargetSentence(shuffled, { source_start_us: 4_000_000, source_end_us: 9_000_000 }, 'next'),
    sentences[2],
  )
  assert.equal(
    findExpandTargetSentence(shuffled, { source_start_us: 0, source_end_us: 9_000_000 }, 'prev'),
    null,
  )
  assert.equal(
    findExpandTargetSentence(shuffled, { source_start_us: 14_000_000, source_end_us: 26_000_000 }, 'next'),
    null,
  )
  // Partial overlap counts as selected; touching boundary does not.
  const clips = [{ source_start_us: 4_000_000, source_end_us: 9_000_000 }]
  assert.equal(isTranscriptSentenceSelected(sentences[0], clips), false)
  assert.equal(isTranscriptSentenceSelected(sentences[1], clips), true)
  assert.equal(isTranscriptSentenceSelected(sentences[2], clips), false)
  assert.equal(isTranscriptSentenceSelected({ start_us: 8_000_000, end_us: 10_000_000 }, clips), true)
  assert.equal(isTranscriptSentenceCoveredByClip(sentences[1], clips[0]), true)
  assert.equal(isTranscriptSentenceCoveredByClip(sentences[0], clips[0]), false)
  assert.deepEqual(
    findMatchingTranscriptIndices(sentences, { source_start_us: 4_000_000, source_end_us: 14_000_000 }),
    [1, 2],
  )
  assert.deepEqual(
    findMatchingTranscriptIndices(sentences, { source_start_us: 26_000_000, source_end_us: 29_000_000 }),
    [],
  )

  assert.equal(
    transcriptTextForSpan(shuffled, 0, 14_000_000),
    '今天给大家看这件针织开衫。\n上身显瘦不臃肿。\n面料软糯亲肤。',
  )
}

async function verifyStoreWorkflow() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = useProjectStore(pinia)

  await store.load('video-1')
  assert.equal(transcriptRequests, 0, 'Transcript should stay lazy on initial project load')
  assert.equal(store.transcriptVisible, false)
  assert.equal(store.planDirty, false)

  // Concurrent ensureTranscriptLoaded calls share one request and do not force-open the drawer.
  const [firstReady, secondReady] = await Promise.all([
    store.ensureTranscriptLoaded(),
    store.ensureTranscriptLoaded(),
  ])
  assert.equal(firstReady, true)
  assert.equal(secondReady, true)
  assert.equal(transcriptRequests, 1)
  assert.equal(store.transcriptVisible, false)

  // Expand clip 0 forward and backward; boundary returns false.
  assert.equal(store.expandClipBySentence(0, 'prev'), true)
  assert.equal(store.selectedPlan.clips[0].source_start_us, 0)
  assert.equal(store.expandClipBySentence(0, 'prev'), false, 'Should stop at first sentence boundary')
  assert.equal(store.expandClipBySentence(0, 'next'), true)
  assert.equal(store.selectedPlan.clips[0].source_end_us, 14_000_000)
  assert.equal(store.planDirty, true)

  // Insert an unselected ASR sentence at a specific index and verify undo stack.
  assert.equal(isTranscriptSentenceSelected(sentences[4], store.selectedPlan.clips), false)
  assert.equal(store.insertTranscriptSentence(sentences[4], 1), true)
  assert.equal(store.selectedPlan.clips.length, 3)
  assert.equal(store.selectedPlan.clips[1].candidate_id, '')
  assert.equal(store.selectedPlan.clips[1].source_start_us, 20_000_000)
  assert.equal(store.canUndoClips, true)
  assert.equal(store.undoClips(), true)
  assert.equal(store.selectedPlan.clips.length, 2)
  assert.equal(store.canUndoClips, false)

  // Reorder and remove clip, then undo both steps cleanly.
  assert.equal(store.moveClipTo(0, 2), true)
  assert.equal(store.selectedPlan.clips[0].candidate_id, 'cand-2')
  assert.equal(store.removeClip(0), true)
  assert.equal(store.selectedPlan.clips.length, 1)
  assert.equal(store.removeClip(0), false, 'must keep at least 1 clip')
  assert.equal(store.undoClips(), true)
  assert.equal(store.selectedPlan.clips.length, 2)
  assert.equal(store.undoClips(), true)
  assert.equal(store.selectedPlan.clips[0].candidate_id, 'cand-1')

  // Append an unselected ASR sentence from full transcript for save verification.
  assert.equal(store.insertTranscriptSentence(sentences[4]), true)
  assert.equal(store.selectedPlan.clips.length, 3)
  assert.equal(store.selectedPlan.clips[2].candidate_id, '')
  assert.equal(store.selectedPlan.clips[2].source_asset_id, 'video-1')
  assert.equal(store.selectedPlan.clips[2].source_start_us, 20_000_000)
  assert.equal(store.selectedPlan.clips[2].source_end_us, 26_000_000)
  assert.equal(isTranscriptSentenceSelected(sentences[4], store.selectedPlan.clips), true)

  // Save plan and confirm continuous timeline, cleared subtitles, and clean state after refresh.
  await store.savePlan()
  assert.ok(lastSavedPayload)
  assert.deepEqual(lastSavedPayload.subtitles, [])
  assert.deepEqual(
    lastSavedPayload.clips.map(c => c.timeline_start_us),
    [0, 14_000_000, 20_000_000],
  )
  assert.equal(lastSavedPayload.clips[2].candidate_id, '')
  assert.equal(lastSavedPayload.clips[2].audio_gain_db, 0)

  assert.equal(store.selectedPlan.revision, 2)
  assert.equal(store.selectedPlan.clips[0].candidate_id, 'cand-expanded-0')
  assert.equal(store.selectedPlan.clips[1].candidate_id, 'cand-2')
  assert.equal(store.selectedPlan.clips[2].candidate_id, 'cand-manual-2')
  assert.equal(store.planDirty, false)

  // Make an unsaved edit, then restorePlan() should discard it without saving or calling API.
  const savedBeforeDiscard = lastSavedPayload
  store.moveClip(0, 1)
  assert.equal(store.planDirty, true)
  assert.equal(store.restorePlan(), true)
  assert.equal(store.planDirty, false)
  assert.equal(store.selectedPlan.clips[0].candidate_id, 'cand-expanded-0')
  assert.equal(lastSavedPayload, savedBeforeDiscard, 'restorePlan must not call savePlan API')
  assert.equal(store.restorePlan(), false, 'restorePlan returns false when plan is already clean')

  // A new analysis job arriving on refresh invalidates stale transcript and refetches once ready.
  transcriptReady = false
  mockAnalysis = { ...mockAnalysis, id: 'analysis-2', state: 'running', progress: 0.3 }
  await store.refresh()
  assert.equal(store.transcript, null, 'New latestAnalysis id should clear previous transcript')
  assert.equal(await store.ensureTranscriptLoaded(), false)
  assert.equal(store.transcript.ready, false)

  // Once ASR completes for the same job id, ensureTranscriptLoaded refetches and returns ready=true.
  transcriptReady = true
  mockAnalysis = { ...mockAnalysis, state: 'succeeded', progress: 1 }
  await store.refresh()
  assert.equal(await store.ensureTranscriptLoaded(), true)
  assert.equal(store.transcript.ready, true)
  assert.equal(store.transcript.sentences.length, sentences.length)
}

function verifyWorkspaceTemplate() {
  const filePath = path.resolve(__dirname, '../src/views/WorkspaceView.vue')
  const source = fs.readFileSync(filePath, 'utf8')
  const { descriptor, errors } = parse(source, { filename: filePath })
  assert.deepEqual(errors, [])

  const script = compileScript(descriptor, { id: 'workspace-asr-link-test' })
  const template = compileTemplate({
    source: descriptor.template.content,
    filename: filePath,
    id: 'workspace-asr-link-test',
    compilerOptions: { bindingMetadata: script.bindings },
  })
  assert.deepEqual(template.errors, [])

  for (const marker of ['已入选', '+ 加入片段', 'playTranscriptSentence', 'clipDialogueText', 'clipIdentityKey', '恢复已保存', 'restorePlan', 'transcript.value?.ready', 'asr-ready', 'openClipContextMenu', 'undoClipEdit', 'onClipPointerDown', 'onAsrSentencePointerDown', 'roughcut-drag-ghost', 'roughcut-insert-slot', 'locateClipInTranscript', 'is-linked-active']) {
    assert.ok(source.includes(marker), `WorkspaceView.vue should include ${marker}`)
  }
}

;(async () => {
  await verifyHelpers()
  await verifyStoreWorkflow()
  verifyWorkspaceTemplate()
  console.log('verify-asr-clip-linking: all assertions passed')
})().catch(error => {
  console.error(error)
  process.exit(1)
})
