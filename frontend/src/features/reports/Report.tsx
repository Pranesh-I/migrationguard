import { useCallback } from 'react'
import { Link, useParams } from 'react-router-dom'
import { jobHref } from '../../api/jobs'
import { DataView, useInventoryData } from '../projects/data'
import { readReport } from './report-api'
import type { Evidence, Finding, VersionEvidence } from './report-api'

const explanations: Record<string, string> = {
  high_or_critical_severity: 'The report includes a high or critical severity finding.',
  medium_severity: 'The report includes a medium severity finding.',
  rehearsal_failed: 'The rehearsal failed while applying SQL or checking invariants.',
  rehearsal_error: 'The rehearsal could not finish because of a platform error.',
  rehearsal_skipped: 'The migration was not exercised in a rehearsal.',
  unknown_coverage: 'Available observations do not establish full dependency coverage.',
  unsupported_change: 'The analyzer could not model part of the migration.',
  baseline_mismatch: 'The evidence does not match the analysis baseline.',
  missing_baseline: 'No matching baseline was available.',
  missing_inventory: 'Deployment inventory was unavailable.',
  missing_heartbeat: 'An active version had no matching heartbeat.',
  stale_heartbeat: 'An active version had a stale heartbeat.',
  snapshot_mismatch: 'An observation was collected against a different snapshot.',
  unresolved_queries: 'Some observed queries could not be resolved.',
  dropped_queries: 'Some query observations were dropped.',
  cutoff_overlap: 'An observation window crossed the analysis cutoff.',
}

function ReasonList({ codes }: { codes: string[] }) {
  return <ul>{codes.map(code => <li key={code}>{explanations[code] ?? code}</li>)}</ul>
}

function Timestamp({ value }: { value: string }) {
  return <time dateTime={value}>{new Date(value).toLocaleString()}</time>
}

function objectName(object: Finding['object_key']) {
  return object ? [object.schema, object.table, object.name].filter(Boolean).join('.') : undefined
}

function Dependency({ row }: { row: Evidence }) {
  return <li>
    {row.source === 'observed' ? 'Observed' : 'Declared'}{row.operation && <> · {row.operation}</>} · {row.status}
    {row.count != null && <> · {row.count} observations</>}
    {row.first_observed_at && <> · first seen <Timestamp value={row.first_observed_at} /></>}
    {row.last_observed_at && <> · last seen <Timestamp value={row.last_observed_at} /></>}
    {row.expires_at && <> · expires <Timestamp value={row.expires_at} /></>}
    {row.reason && <> · {explanations[row.reason] ?? row.reason}</>}
  </li>
}

function EvidenceGroup({ title, versions }: { title: string; versions: VersionEvidence[] }) {
  return <section aria-label={title}>
    <h4>{title}</h4>
    {versions.length ? <ul>{versions.map(item => <li key={`${item.service_id}/${item.version}`}>
      <strong>{item.version}</strong> <span className="field-hint">Service <code>{item.service_id}</code></span>
      {item.dependencies.length > 0 && <ul>{item.dependencies.map((row, index) => <Dependency key={index} row={row} />)}</ul>}
    </li>)}</ul> : <p>None recorded.</p>}
  </section>
}

function FindingCard({ finding }: { finding: Finding }) {
  const name = objectName(finding.object_key)
  const original = objectName(finding.original_object)
  const operation = finding.rule_id.replace(/^schema\./, '').replaceAll('_', ' ')
  const source = finding.source
  return <article className="inventory-panel report-finding">
    <h3>{finding.severity} — <span className="report-operation">{operation}</span>{name && <> <code>{name}</code></>}</h3>
    <p><code>{source.path}</code> · file {source.file_sequence}, statement {source.statement_index}</p>
    {original && original !== name && <p>Original object <code>{original}</code></p>}
    <p>Dependency coverage: {finding.coverage.status}</p>
    {finding.coverage.reasons.length > 0 && <ReasonList codes={finding.coverage.reasons} />}
    {finding.reasons.length > 0 && <ReasonList codes={finding.reasons} />}
    <details open={finding.affected_versions.length > 0 || undefined}>
      <summary>Version evidence</summary>
      <EvidenceGroup title="Affected versions" versions={finding.affected_versions} />
      {finding.uncertain_evidence.length > 0 && <EvidenceGroup title="Uncertain evidence" versions={finding.uncertain_evidence} />}
      {finding.historical_evidence.length > 0 && <EvidenceGroup title="Historical evidence" versions={finding.historical_evidence} />}
    </details>
    {finding.remediation.length > 0 && <>
      <h4>Remediation</h4>
      <ol>{finding.remediation.map((step, index) => <li key={index}>{step}</li>)}</ol>
    </>}
  </article>
}

export function ReportRoute() {
  const { reportId } = useParams()
  return reportId && <ReportPage key={reportId} id={reportId} />
}

function ReportPage({ id }: { id: string }) {
  const load = useCallback((signal: AbortSignal) => readReport(id, signal), [id])
  const report = useInventoryData(load)
  return <div className="inventory-page report-page">
    <h1>Analysis report</h1>
    <DataView {...report} label="report">{row => row === null ?
      <p role="alert">This report format is unsupported.</p> : <>
        <Link to={jobHref(row.job_id)}>Back to analysis job</Link>
        <p>Published <Timestamp value={row.created_at} /></p>
        <dl className="environment-metadata">
          <div><dt>Verdict</dt><dd>{row.verdict}</dd></div>
          <div><dt>Highest severity</dt><dd>{row.max_severity}</dd></div>
          <div><dt>Rehearsal</dt><dd>{row.rehearsal}</dd></div>
          <div><dt>Dependency coverage</dt><dd>{row.coverage}</dd></div>
        </dl>
        {(row.verdict_reasons.length > 0 || row.coverage_reasons.length > 0) && <section aria-label="Verdict reasons and limitations">
          <h2>Verdict reasons and limitations</h2>
          <ReasonList codes={[...new Set([...row.verdict_reasons, ...row.coverage_reasons])]} />
        </section>}
        <section aria-label="Findings">
          <h2>Findings</h2>
          {row.findings.length ? row.findings.map((finding, index) => <FindingCard key={index} finding={finding} />) :
            <p>No findings were recorded.</p>}
        </section>
      </>}</DataView>
  </div>
}
