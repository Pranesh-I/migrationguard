import { apiRequest } from './client'

type Resource = { id: string; status: 'active' | 'archived' }
export type Project = Resource & { slug: string }
export type Environment = Resource & {
  name: string
  target_key: string
  allowed_schemas: string[]
  baseline_snapshot_id: string | null
}
export type Service = Resource & { slug: string }
export type Deployment = {
  id: string
  service_id: string
  version: string
  started_at: string
  ended_at: string | null
}
export type Snapshot = { id: string; sha256: string; target_key: string; source: 'collector'; created_at: string }
export type Token = {
  id: string
  environment_id: string
  service_id: string
  target_key: string
  created_at: string
  revoked_at: string | null
}
export type IssuedToken = Omit<Token, 'created_at' | 'revoked_at'> & { token: string }

type Page<T> = { items: T[]; next_cursor: string | null }

export async function list<T>(path: `/${string}`, signal: AbortSignal, includeArchived = false): Promise<T[]> {
  const items: T[] = []
  const seen = new Set<string>()
  const query = new URLSearchParams({ limit: '100' })
  if (includeArchived) query.set('include_archived', 'true')
  for (;;) {
    const page = await apiRequest<Page<T>>(`${path}?${query}`, { signal })
    items.push(...page.items)
    if (page.next_cursor === null) return items
    if (seen.has(page.next_cursor)) throw new Error('Inventory returned a repeated page')
    seen.add(page.next_cursor)
    query.set('cursor', page.next_cursor)
  }
}

function post<T>(path: `/${string}`, body?: object) {
  return apiRequest<T>(path, { method: 'POST', body })
}

const segment = encodeURIComponent

export const inventory = {
  projects: (org: string, signal: AbortSignal) =>
    list<Project>(`/orgs/${segment(org)}/projects`, signal),
  environments: (project: string, signal: AbortSignal) =>
    list<Environment>(`/projects/${segment(project)}/environments`, signal),
  services: (project: string, signal: AbortSignal) =>
    list<Service>(`/projects/${segment(project)}/services`, signal, true),
  snapshots: (environment: string, signal: AbortSignal) =>
    list<Snapshot>(`/environments/${segment(environment)}/snapshots`, signal),
  deployments: (environment: string, signal: AbortSignal) =>
    list<Deployment>(`/environments/${segment(environment)}/deployments`, signal),
  tokens: (environment: string, signal: AbortSignal) =>
    list<Token>(`/environments/${segment(environment)}/telemetry-tokens`, signal),
  createProject: (org: string, slug: string) =>
    post<Project>(`/orgs/${segment(org)}/projects`, { slug }),
  createEnvironment: (project: string, body: { name: string; target_key: string; allowed_schemas: string[] }) =>
    post<Environment>(`/projects/${segment(project)}/environments`, body),
  createService: (project: string, slug: string) =>
    post<Service>(`/projects/${segment(project)}/services`, { slug }),
  baseline: (environment: string, snapshot_id: string) =>
    post<{ environment_id: string; baseline_snapshot_id: string }>(
      `/environments/${segment(environment)}/baseline`, { snapshot_id },
    ),
  deploy: (environment: string, service_id: string, version: string) =>
    post<Deployment>(`/environments/${segment(environment)}/deployments`, { action: 'deploy', service_id, version }),
  retire: (environment: string, deployment_id: string) =>
    post<Deployment>(`/environments/${segment(environment)}/deployments`, { action: 'retire', deployment_id }),
  issue: (service: string, environment_id: string) =>
    post<IssuedToken>(`/services/${segment(service)}/telemetry-tokens`, { environment_id }),
  rotate: (token: string) => post<IssuedToken>(`/telemetry-tokens/${segment(token)}/rotate`),
  revoke: (token: string) => apiRequest<void>(`/telemetry-tokens/${segment(token)}`, { method: 'DELETE' }),
}
