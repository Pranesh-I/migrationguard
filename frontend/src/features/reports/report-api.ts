import { apiRequest } from '../../api/client'

type Severity = 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL'
type Coverage = 'OBSERVED' | 'UNKNOWN'
export type Evidence = {
  source: 'observed' | 'declared'
  operation?: string
  status: string
  reason: string | null
  count?: number
  first_observed_at?: string
  last_observed_at?: string
  expires_at?: string
}

export type VersionEvidence = { service_id: string; version: string; dependencies: Evidence[] }
type ObjectKey = { schema: string | null; name: string; table: string | null }
export type Finding = {
  rule_id: string
  severity: Severity
  object_key: ObjectKey | null
  original_object: ObjectKey | null
  source: { path: string; file_sequence: number; statement_index: number }
  coverage: { status: Coverage; reasons: string[] }
  reasons: string[]
  affected_versions: VersionEvidence[]
  historical_evidence: VersionEvidence[]
  uncertain_evidence: VersionEvidence[]
  remediation: string[]
}

type Report = {
  report_format: 'report-v1'
  job_id: string
  created_at: string
  max_severity: Severity
  coverage: Coverage
  coverage_reasons: string[]
  rehearsal: 'PASSED' | 'FAILED' | 'SKIPPED' | 'ERROR'
  verdict: 'BLOCK' | 'REVIEW' | 'PASS'
  verdict_reasons: string[]
  findings: Finding[]
}

export async function readReport(id: string, signal: AbortSignal) {
  const report = await apiRequest<Report>(`/reports/${encodeURIComponent(id)}`, { signal })
  return report.report_format === 'report-v1' ? report : null
}
