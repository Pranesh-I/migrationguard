import { useCallback } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { inventory } from '../../api/inventory'
import type { Environment, Project, Snapshot } from '../../api/inventory'
import { useSession } from '../auth/session'
import { DependencyExplorer, dependencyHref } from '../dependencies/Explorer'
import { MigrationWorkspace } from '../migrations/Migrations'
import { Tokens } from '../services/Tokens'
import { Versions } from '../services/Versions'
import { ActionFeedback, DataView, InventoryForm, slugPattern, useInventoryAction, useInventoryData } from './data'

type View = 'inventory' | 'dependencies' | 'migrations'
const titles: Record<View, string> = {
  inventory: 'Projects and environments', dependencies: 'Dependency explorer', migrations: 'Migrations and jobs',
}

export function Projects({ view = 'inventory' }: { view?: View }) {
  const { session } = useSession()
  const [params, setParams] = useSearchParams()
  if (session.status !== 'ready') return null
  const memberships = session.account.memberships
  const requested = params.get('org')
  const org = requested === null ? memberships[0] : memberships.find(row => row.org_slug === requested)

  return <div className="inventory-page">
    <h1>{titles[view]}</h1>
    {view === 'inventory' && org && org.role !== 'admin' && <p className="field-hint">Inventory is read-only for your role.</p>}
    {memberships.length === 0 ? <p>You do not have any organization memberships yet.</p> :
      <div className="scope-selection">
        <label>Organization <select value={org?.org_slug ?? ''}
          onChange={event => setParams({ org: event.target.value })}>
          <option value="" disabled>Select an organization</option>
          {memberships.map(row => <option key={row.org_id} value={row.org_slug}>{row.org_slug}</option>)}
        </select></label>
        {org ? <OrganizationProjects key={`${org.org_id}:${org.role}:${view}`} org={org.org_slug} view={view}
          canManage={view === 'inventory' && org.role === 'admin'} canAnalyze={org.role !== 'viewer'} />
          : <p role="status">Choose an organization you belong to.</p>}
      </div>}
  </div>
}

function useProjects(org: string) {
  return useInventoryData(useCallback((signal: AbortSignal) => inventory.projects(org, signal), [org]))
}

type ScopeOptions = { org: string; canManage: boolean; canAnalyze: boolean; view: View }

function OrganizationProjects({ org, canManage, canAnalyze, view }: ScopeOptions) {
  const [params, setParams] = useSearchParams()
  const projects = useProjects(org)
  return <DataView {...projects} label="projects">{rows => {
    const id = params.get('project')
    const current = id === null ? rows[0] : rows.find(row => row.id === id)
    return <>
      {rows.length === 0 ? <p>No projects yet.</p> : <label>Project <select value={current?.id ?? ''}
        onChange={event => setParams({ org, project: event.target.value })}>
        <option value="" disabled>Select a project</option>
        {rows.map(row => <option key={row.id} value={row.id}>{row.slug}</option>)}
      </select></label>}
      {id !== null && !current && rows.length > 0 && <p role="status">Choose a project in this organization.</p>}
      {canManage && <details open={rows.length === 0 || undefined}>
        <summary>Add a project</summary>
        <InventoryForm label="Create project" onSave={async data => {
          await inventory.createProject(org, String(data.get('slug')).trim())
          projects.reload()
        }}>
          <label>Project slug <input name="slug" maxLength={63} pattern={slugPattern} required /></label>
        </InventoryForm>
      </details>}
      {current && <ProjectEnvironments key={current.id} org={org} project={current}
        canManage={canManage} canAnalyze={canAnalyze} view={view} />}
    </>
  }}</DataView>
}

function ProjectEnvironments({ org, project, canManage, canAnalyze, view }: ScopeOptions & { project: Project }) {
  const [params, setParams] = useSearchParams()
  const environments = useInventoryData(useCallback(
    (signal: AbortSignal) => inventory.environments(project.id, signal), [project.id],
  ))
  return <DataView {...environments} label="environments">{rows => {
    const id = params.get('environment')
    const current = id === null ? rows[0] : rows.find(row => row.id === id)
    return <>
      {rows.length === 0 ? <p>No environments in this project.</p> : <label>Environment <select value={current?.id ?? ''}
        onChange={event => setParams({ org, project: project.id, environment: event.target.value })}>
        <option value="" disabled>Select an environment</option>
        {rows.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
      </select></label>}
      {id !== null && !current && rows.length > 0 && <p role="status">Choose an environment in this project.</p>}
      {canManage && <details open={rows.length === 0 || undefined}>
        <summary>Add an environment</summary>
        <InventoryForm label="Create environment" onSave={async data => {
          await inventory.createEnvironment(project.id, {
            name: String(data.get('name')).trim(),
            target_key: String(data.get('target')).trim(),
            allowed_schemas: String(data.get('schemas')).split(/\r?\n/).map(value => value.trim()).filter(Boolean),
          })
          environments.reload()
        }}>
          <label>Environment name <input name="name" maxLength={128} required /></label>
          <label>Target key <input name="target" maxLength={255} required /></label>
          <label>Allowed schemas (one per line) <textarea name="schemas" rows={2} defaultValue="public" /></label>
        </InventoryForm>
      </details>}
      {current && view === 'dependencies' && <DependencyExplorer key={current.id + params.toString()} name={current.name}
        scope={{ org, project: project.id, environment: current.id }} />}
      {current && view === 'inventory' && <EnvironmentWorkspace key={current.id} org={org} projectId={project.id}
        environment={current} canManage={canManage} reloadEnvironment={environments.reload} />}
      {current && view === 'migrations' && <MigrationWorkspace key={current.id} environment={current}
        canUpload={canAnalyze && project.status === 'active' && current.status === 'active'} />}
    </>
  }}</DataView>
}

function EnvironmentWorkspace({ org, projectId, environment, canManage, reloadEnvironment }: {
  org: string; projectId: string; environment: Environment; canManage: boolean; reloadEnvironment: () => void
}) {
  const environmentId = environment.id
  const details = useInventoryData(useCallback(async (signal: AbortSignal) => {
    const [snapshots, services, deployments] = await Promise.all([
      inventory.snapshots(environmentId, signal), inventory.services(projectId, signal),
      inventory.deployments(environmentId, signal),
    ])
    return { snapshots, services, deployments }
  }, [environmentId, projectId]))

  return <section className="environment-workspace" aria-labelledby="environment-title">
    <h2 id="environment-title">{environment.name}</h2>
    <Link to={dependencyHref({ org, project: projectId, environment: environment.id })}>Explore dependencies</Link>
    <dl className="environment-metadata">
      <div><dt>Target key</dt><dd>{environment.target_key}</dd></div>
      <div><dt>Allowed schemas</dt><dd>{environment.allowed_schemas.join(', ') || 'None configured'}</dd></div>
    </dl>
    <DataView {...details} label="environment inventory">{({ snapshots, services, deployments }) => <>
      <dl className="inventory-counts" aria-label="Environment counts">
        <div><dt>Snapshots</dt><dd>{snapshots.length}</dd></div>
        <div><dt>Active project services</dt><dd>{services.filter(row => row.status === 'active').length}</dd></div>
        <div><dt>Active versions</dt><dd>{deployments.filter(row => row.ended_at === null).length}</dd></div>
      </dl>
      <Snapshots environment={environment} snapshots={snapshots} canManage={canManage} reload={reloadEnvironment} />
      <Versions projectId={projectId} environmentId={environment.id} services={services} deployments={deployments}
        canManage={canManage} reload={details.reload} />
      {canManage && <Tokens environment={environment} services={services} />}
    </>}</DataView>
  </section>
}

function Snapshots({ environment, snapshots, canManage, reload }: {
  environment: Environment; snapshots: Snapshot[]; canManage: boolean; reload: () => void
}) {
  const action = useInventoryAction()
  return <section className="inventory-panel" aria-labelledby="snapshots-title">
    <h3 id="snapshots-title">Schema snapshots</h3>
    {!environment.baseline_snapshot_id && <p>No baseline selected.</p>}
    {snapshots.length === 0 ? <p>No schema snapshots have been imported.</p> :
      <div className="inventory-table"><table aria-label="Schema snapshots">
        <thead><tr><th>Captured</th><th>Target</th><th>Source</th><th>SHA-256</th><th>Baseline</th></tr></thead>
        <tbody>{snapshots.map(row => <tr key={row.id}>
          <td><time dateTime={row.created_at}>{new Date(row.created_at).toLocaleString()}</time></td>
          <td>{row.target_key}</td>
          <td>{row.source}</td>
          <td><code>{row.sha256}</code></td>
          <td>{row.id === environment.baseline_snapshot_id ? 'Current baseline' : (
            canManage && row.target_key === environment.target_key
              ? <button type="button" className="secondary-button" disabled={action.pending}
                aria-label={`Set baseline ${row.sha256.slice(0, 12)}`} onClick={() => {
                  void action.run(async () => { await inventory.baseline(environment.id, row.id); reload() }, 'Baseline selected.')
                }}>Set baseline</button> : '—'
          )}</td>
        </tr>)}</tbody>
      </table></div>}
    <ActionFeedback feedback={action.feedback} />
  </section>
}
