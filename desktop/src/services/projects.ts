import { api, apiJson, uploadVideo, type ProjectDetail, type ProjectDraft, type ProjectPage, type Plan, type Job } from '../api'

export type ProjectSort = 'created' | 'updated'
export type ProjectFilter = { page: number; search: string; status: string; sort?: ProjectSort }
export type ShortFillerFilter = { max_chars: number; max_duration_ms: number }
export type CoverReference = { id: string; url: string }
export type JianyingDraftCover = { id: string; referenceIds: string[] }
export type CoverPromptDraft = { name: string; prompt: string }
export type CoverPrompt = CoverPromptDraft & { id: string }
export type EditingPromptDraft = { name: string; prompt: string; is_default?: boolean }
export type EditingPrompt = { id: string; name: string; prompt: string; is_default: boolean }
export const PROJECT_PAGE_SIZE = 24
export const projectsApi = {
  editingPrompts: () => api<EditingPrompt[]>('/settings/editing-prompts'),
  createEditingPrompt: (draft: EditingPromptDraft) => api<EditingPrompt>('/settings/editing-prompts', 'POST', draft),
  updateEditingPrompt: (id: string, draft: EditingPromptDraft) =>
    api<EditingPrompt>(`/settings/editing-prompts/${encodeURIComponent(id)}`, 'PUT', draft),
  setDefaultEditingPrompt: (id: string) =>
    api<EditingPrompt[]>(`/settings/editing-prompts/${encodeURIComponent(id)}/default`, 'POST'),
  deleteEditingPrompt: (id: string) =>
    api<{deleted: boolean}>(`/settings/editing-prompts/${encodeURIComponent(id)}`, 'DELETE'),
  list: (filter: ProjectFilter) => api<ProjectPage>(`/projects?${new URLSearchParams({page:String(filter.page),page_size:String(PROJECT_PAGE_SIZE),search:filter.search,status:filter.status,sort:filter.sort ?? 'created'})}`),
  detail: (id: string) => api<ProjectDetail>(`/projects/${encodeURIComponent(id)}`),
  saveDraft: (id: string, draft: ProjectDraft) => api<ProjectDraft>(`/projects/${encodeURIComponent(id)}`, 'PATCH', draft),
  deleteProject: (id: string) => api<{deleted_asset_id:string;deleted_plans:number;oss_audio_retained:boolean;cleanup_pending:string[]}>(`/projects/${encodeURIComponent(id)}`, 'DELETE'),
  upload: uploadVideo,
  importLocal: (path: string) => api<Job>('/assets/import-local', 'POST', { path }),
  analyze: (
    id: string,
    draft: ProjectDraft,
    options: {
      refresh_asr: boolean
      short_filler_filter: ShortFillerFilter | null
      model_provider_id?: string | null
      model_id?: string | null
    },
  ) =>
    api<Job>(`/assets/${encodeURIComponent(id)}/analyze`, 'POST', { ...draft, ...options }),
  savePlan: (plan: Plan) => api<Plan>(`/plans/${encodeURIComponent(plan.id)}`, 'PATCH', plan),
  deletePlan: (id: string) => api<{deleted_plan_id:string;source_asset_id:string;cleanup_pending:string[]}>(`/plans/${encodeURIComponent(id)}`, 'DELETE'),
  createJianyingDraft: (id: string, revision: number, cover?: JianyingDraftCover) =>
    api<Job>(`/plans/${encodeURIComponent(id)}/jianying-drafts`, 'POST', {
      revision, ...(cover ? {cover_id: cover.id, reference_ids: cover.referenceIds} : {}),
    }),
  uploadCoverReference: (assetId: string, file: File) => apiJson<CoverReference>(
    `/assets/${encodeURIComponent(assetId)}/cover-references`,
    { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file },
  ),
  uploadedCoverReferences: (assetId: string) =>
    api<{images: CoverReference[]}>(`/assets/${encodeURIComponent(assetId)}/cover-references`),
  deleteCoverReference: (assetId: string, referenceId: string) =>
    api<{deleted: boolean}>(`/assets/${encodeURIComponent(assetId)}/cover-references/${encodeURIComponent(referenceId)}`, 'DELETE'),
  coverPrompts: () => api<CoverPrompt[]>('/settings/cover-prompts'),
  createCoverPrompt: (draft: CoverPromptDraft) => api<CoverPrompt>('/settings/cover-prompts', 'POST', draft),
  updateCoverPrompt: (id: string, draft: CoverPromptDraft) =>
    api<CoverPrompt>(`/settings/cover-prompts/${encodeURIComponent(id)}`, 'PUT', draft),
  deleteCoverPrompt: (id: string) =>
    api<{deleted: boolean}>(`/settings/cover-prompts/${encodeURIComponent(id)}`, 'DELETE'),
  generateCover: (assetId:string, planId:string, revision:number, referenceId:string, prompt:string) =>
    api<Job>(`/assets/${encodeURIComponent(assetId)}/covers`, 'POST', {plan_id:planId, revision, reference_id:referenceId, prompt}),
  transcript: (id: string) => api<TranscriptResult>(`/jobs/${encodeURIComponent(id)}/transcript`),
}
export type TranscriptResult = { ready: boolean; sentences: {start_us:number;end_us:number;text:string}[] }
