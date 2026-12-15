import { ApiError, apiRequest } from './client'
import { list } from './inventory'

export type SqlFile = { path: string; sql: string }
export type Job = {
  job_id: string
  environment_id: string
  state: 'QUEUED' | 'RUNNING' | 'COMPLETED' | 'FAILED'
  phase: string | null
  attempt: number
  created_at: string
  updated_at: string
  report_id: string | null
}
type JobDetail = Job & { can_rerun: boolean }
type Accepted = { job_id: string }
type Report = { job_id: string; verdict: string; max_severity: string; rehearsal: string }

const segment = encodeURIComponent

export const jobs = {
  upload: (environment: string, files: SqlFile[], signal: AbortSignal) =>
    apiRequest<{ id: string }>(`/environments/${segment(environment)}/migrations`, {
      method: 'POST', body: { files }, signal,
    }),
  submit: (migration: string, baseline: string, idempotencyKey: string, signal: AbortSignal) =>
    apiRequest<Accepted>(`/migrations/${segment(migration)}/analyses`, {
      method: 'POST', body: { baseline_snapshot_id: baseline }, idempotencyKey, signal,
    }),
  list: (environment: string, signal: AbortSignal) => list<Job>(`/environments/${segment(environment)}/jobs`, signal),
  async get(id: string, signal: AbortSignal): Promise<JobDetail> {
    let can_rerun = false
    const job = await apiRequest<Job>(`/jobs/${segment(id)}`, {
      signal, onResponseHeaders: headers => { can_rerun = headers.get('X-Can-Rerun') === 'true' },
    })
    return { ...job, can_rerun }
  },
  rerun: (id: string, signal: AbortSignal) =>
    apiRequest<Accepted>(`/jobs/${segment(id)}/rerun`, { method: 'POST', signal }),
  report: (id: string, signal: AbortSignal) => apiRequest<Report>(`/reports/${segment(id)}`, { signal }),
}

export const jobHref = (id: string) => `/jobs/${segment(id)}`
export const reportHref = (id: string) => `/reports/${segment(id)}`

export function jobRequestMessage(error: unknown, fallback: string) {
  if (!(error instanceof ApiError)) return fallback
  switch (error.status) {
    case 403: return 'Your account or browser cannot perform this action.'
    case 404: return 'The requested job, migration, or baseline is no longer available.'
    case 409: return 'The request conflicts with the current environment or job state. Review it and try again.'
    case 413: return 'The SQL bundle exceeds the server limit. Select smaller files and try again.'
    case 422: return 'The server rejected the SQL files or analysis inputs. Review them and try again.'
    case 429: return 'Too many requests. Wait before trying again.'
    default: return fallback
  }
}
