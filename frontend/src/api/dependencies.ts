import { apiRequest } from './client'

type EvidenceObject = {
  service_id: string
  version: string
  schema_name: string
  table_name: string
  column_name: string | null
  status: 'current' | 'historical' | 'uncertain'
  reason: string | null
}

export type Evidence = EvidenceObject & (
  | {
    source: 'observed'
    operation: string
    kind: string
    snapshot_sha256: string
    first_observed_at: string
    last_observed_at: string | null
    count: number | null
  }
  | { source: 'declared'; id: string; created_at: string; expires_at: string; provenance: string }
)

type VersionCoverage = {
  service_id: string
  version: string
  status: 'OBSERVED' | 'UNKNOWN'
  reasons: string[]
  last_heartbeat_at: string | null
  seen: number
  unresolved: number
  dropped: number
}

type EvidencePage = {
  items: Evidence[]
  next_cursor: string | null
  evidence_as_of: string
  baseline_snapshot_id: string | null
  baseline_sha256: string | null
  window_started_at: string
  coverage: { status: 'OBSERVED' | 'UNKNOWN'; reasons: string[]; versions: VersionCoverage[] }
}

export type EvidenceFilters = {
  schema?: string
  table?: string
  column?: string
  version?: string
  evidence_as_of?: string
  baseline_snapshot_id?: string
}

export async function readDependencies(environment: string, filters: EvidenceFilters, signal: AbortSignal) {
  const path = `/environments/${encodeURIComponent(environment)}/dependencies` as const
  const query = new URLSearchParams({ limit: '100' })
  for (const [key, value] of Object.entries(filters)) {
    if (value) query.set(key, value)
  }
  const first = await apiRequest<EvidencePage>(`${path}?${query}`, { signal })
  const items = [...first.items]
  const seen = new Set<string>()
  query.set('evidence_as_of', first.evidence_as_of)
  if (first.baseline_snapshot_id) query.set('baseline_snapshot_id', first.baseline_snapshot_id)
  for (let cursor = first.next_cursor; cursor !== null;) {
    if (seen.has(cursor)) throw new Error('Dependency explorer returned a repeated page')
    seen.add(cursor)
    query.set('cursor', cursor)
    const page = await apiRequest<EvidencePage>(`${path}?${query}`, { signal })
    items.push(...page.items)
    cursor = page.next_cursor
  }
  return { ...first, items }
}
