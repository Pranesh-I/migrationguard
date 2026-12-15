import { useCallback } from 'react'
import type { FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { readDependencies } from '../../api/dependencies'
import type { Evidence, EvidenceFilters } from '../../api/dependencies'
import { inventory } from '../../api/inventory'
import { DataView, useInventoryData } from '../projects/data'

type Scope = { org: string; project: string; environment: string }

// oxlint-disable-next-line react/only-export-components -- Shared URL builder for the explorer's inbound links.
export function dependencyHref(scope: Scope, filters: EvidenceFilters = {}) {
  const query = new URLSearchParams(scope)
  for (const [key, value] of Object.entries(filters)) {
    if (value) query.set(key, value)
  }
  return `/dependencies?${query}`
}

const reasons: Record<string, string> = {
  missing_inventory: 'Deployment inventory is missing',
  missing_baseline: 'No baseline snapshot is available',
  missing_heartbeat: 'No matching heartbeat was recorded',
  stale_heartbeat: 'Telemetry heartbeat is stale',
  snapshot_mismatch: 'Telemetry used a different snapshot',
  unresolved_queries: 'Some queries could not be resolved',
  dropped_queries: 'Some queries were dropped',
  cutoff_overlap: 'A telemetry bucket overlaps the evidence cutoff',
  outside_observation_window: 'Outside the observation window',
  retired_version: 'Service version was retired',
  before_active_deployment: 'Observed before the active deployment',
  deployment_overlap: 'Evidence overlaps a deployment change',
  declaration_expired: 'Dependency declaration expired',
}
const reasonLabel = (reason: string) => reasons[reason] ?? reason.replaceAll('_', ' ')
const filterNames = ['schema', 'table', 'column', 'version'] as const
const display = { schema: 'Schema', table: 'Table', column: 'Column', version: 'Version' }
const dateFormat = new Intl.DateTimeFormat(undefined, {
  dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC',
})

function Timestamp({ value }: { value: string | null }) {
  return value ? <time dateTime={value} title={value}>{dateFormat.format(new Date(value))} UTC</time> : 'Unavailable'
}

export function DependencyExplorer({ scope, name }: { scope: Scope; name: string }) {
  const [params, setParams] = useSearchParams()
  const schema = params.get('schema') ?? ''
  const table = params.get('table') ?? ''
  const column = params.get('column') ?? ''
  const version = params.get('version') ?? ''
  const evidence_as_of = params.get('evidence_as_of') ?? ''
  const baseline_snapshot_id = params.get('baseline_snapshot_id') ?? ''
  const source = params.get('source') ?? ''
  const { environment, project } = scope
  const evidence = useInventoryData(useCallback((signal: AbortSignal) =>
    readDependencies(environment, { schema, table, column, version, evidence_as_of, baseline_snapshot_id }, signal),
  [environment, schema, table, column, version, evidence_as_of, baseline_snapshot_id]))
  const services = useInventoryData(useCallback((signal: AbortSignal) =>
    inventory.services(project, signal), [project]))
  const names = new Map(services.state.status === 'ready'
    ? services.state.data.map(service => [service.id, service.slug])
    : [])
  const serviceName = (id: string) => names.get(id) ?? id
  const filterValues = { schema, table, column, version }
  const versions = evidence.state.status === 'ready' ? Array.from(new Set([
    ...evidence.state.data.coverage.versions.map(row => row.version),
    ...evidence.state.data.items.map(row => row.version),
  ])).sort() : []

  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const next = new URLSearchParams(scope)
    for (const key of [...filterNames, 'source']) {
      const value = String(form.get(key) ?? '')
      if (value) next.set(key, value)
    }
    if (evidence_as_of) next.set('evidence_as_of', evidence_as_of)
    if (baseline_snapshot_id) next.set('baseline_snapshot_id', baseline_snapshot_id)
    setParams(next)
  }

  return <section className="environment-workspace" aria-labelledby="dependency-title">
    <h2 id="dependency-title">{name}</h2>
    <div className="inventory-panel">
      <h3>Find evidence</h3>
      <form className="inventory-form" onSubmit={apply} key={params.toString()}>
        <fieldset>
          {filterNames.map(field => <label key={field}>{display[field]}
            <input name={field} defaultValue={filterValues[field]} list={field === 'version' ? 'dependency-versions' : undefined} />
          </label>)}
          <datalist id="dependency-versions">{versions.map(value => <option key={value} value={value} />)}</datalist>
          <label>Source <select name="source" defaultValue={source}>
            <option value="">All sources</option>
            <option value="observed">Observed</option>
            <option value="declared">Declared</option>
          </select></label>
          <button>Apply filters</button>
          <Link to={dependencyHref(scope)}>Reset filters</Link>
        </fieldset>
      </form>
    </div>
    {services.state.status === 'error' && <p role="status">
      Service names are unavailable. Evidence shows service IDs.{' '}
      <button type="button" onClick={services.retry}>Retry service names</button>
    </p>}
    <DataView {...evidence} label="dependency evidence">{data => {
      const rows = data.items.filter(row => !source || source === row.source)
      return <>
        <section className="inventory-panel" aria-labelledby="coverage-title">
          <h3 id="coverage-title">Telemetry coverage</h3>
          <p><strong>{data.coverage.status === 'OBSERVED' ? 'Observed coverage' : 'Coverage uncertain'}</strong></p>
          {data.coverage.reasons.length > 0 && <ul>{data.coverage.reasons.map(reason =>
            <li key={reason}>{reasonLabel(reason)}</li>,
          )}</ul>}
          <p>Evidence as of <Timestamp value={data.evidence_as_of} /> · Window starts <Timestamp value={data.window_started_at} /></p>
          {data.coverage.versions.length === 0 ? <p>No version coverage is available.</p> :
            <div className="inventory-table"><table aria-label="Version coverage">
              <thead><tr><th>Service</th><th>Version</th><th>Coverage</th><th>Last heartbeat</th></tr></thead>
              <tbody>{data.coverage.versions.map(row => <tr key={JSON.stringify([row.service_id, row.version])}>
                <td>{serviceName(row.service_id)}</td><td>{row.version}</td>
                <td>{row.status === 'OBSERVED' ? 'Observed' : 'Uncertain'}
                  {row.reasons.length > 0 && <ul>{row.reasons.map(reason => <li key={reason}>{reasonLabel(reason)}</li>)}</ul>}
                </td>
                <td><Timestamp value={row.last_heartbeat_at} /></td>
              </tr>)}</tbody>
            </table></div>}
        </section>
        <section className="inventory-panel" aria-labelledby="evidence-title">
          <h3 id="evidence-title">Dependency evidence</h3>
          {rows.length === 0 ? <p>No evidence matches these filters.</p> :
            <div className="inventory-table"><table aria-label="Dependency evidence">
              <thead><tr><th>Object</th><th>Service and version</th><th>Source</th><th>Status</th><th>Evidence detail</th></tr></thead>
              <tbody>{rows.map((row, index) => <EvidenceRow key={row.source === 'declared' ? row.id : index}
                row={row} service={serviceName(row.service_id)} scope={scope}
                asOf={data.evidence_as_of} baseline={data.baseline_snapshot_id} />)}</tbody>
            </table></div>}
        </section>
      </>
    }}</DataView>
  </section>
}

function EvidenceRow({ row, service, scope, asOf, baseline }: {
  row: Evidence; service: string; scope: Scope; asOf: string; baseline: string | null
}) {
  const object = [row.schema_name, row.table_name, row.column_name].filter(value => value !== null).join('.')
  return <tr>
    <td><Link to={dependencyHref(scope, {
      schema: row.schema_name, table: row.table_name, column: row.column_name ?? undefined,
      version: row.version, evidence_as_of: asOf, baseline_snapshot_id: baseline ?? undefined,
    })}><code>{object}</code></Link></td>
    <td>{service}<br />{row.version}</td>
    <td>{row.source === 'observed' ? 'Observed' : 'Declared'}</td>
    <td>{row.status === 'current' ? 'Current' : row.status === 'historical' ? 'Historical' : 'Uncertain'}
      {row.reason && <p>{reasonLabel(row.reason)}</p>}
    </td>
    <td>{row.source === 'observed' ? <>
      <div>{row.operation} · {row.kind}</div>
      <div>First seen <Timestamp value={row.first_observed_at} /></div>
      <div>Last seen <Timestamp value={row.last_observed_at} /></div>
      <div>Count {row.count ?? 'Unavailable'}</div>
    </> : <>
      <div>{row.provenance}</div>
      <div>Declared <Timestamp value={row.created_at} /></div>
      <div>Expires <Timestamp value={row.expires_at} /></div>
    </>}</td>
  </tr>
}
