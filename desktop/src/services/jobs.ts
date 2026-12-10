import { api, type EnrichedJob, type Job, type JobSummary } from '../api'

export const JOB_PAGE_SIZE = 20
export type JobCursor = Pick<Job, 'created' | 'id'>
export type JobScope = 'all' | 'active' | 'attention' | 'live_clips'
export type JobListOptions = { scope?: JobScope; assetId?: string | null }

export const jobsApi = {
  list: () => api<EnrichedJob[]>('/jobs'),
  page: (before?: JobCursor, options: JobListOptions = {}) => {
    const query = new URLSearchParams({ limit: String(JOB_PAGE_SIZE + 1) })
    if (before) {
      query.set('before_created', String(before.created))
      query.set('before_id', before.id)
    }
    if (options.scope && options.scope !== 'all') query.set('scope', options.scope)
    if (options.assetId) query.set('asset_id', options.assetId)
    return api<EnrichedJob[]>(`/jobs?${query}`)
  },
  summary: () => api<JobSummary>('/jobs-summary'),
  get: (id: string) => api<Job>(`/jobs/${encodeURIComponent(id)}`),
  control: (id: string, action: string) => api<Job>(`/jobs/${encodeURIComponent(id)}/${action}`, 'POST'),
}
