import { inventory } from '../../api/inventory'
import type { Deployment, Service } from '../../api/inventory'
import { ActionFeedback, InventoryForm, slugPattern, useInventoryAction } from '../projects/data'

export function Versions({ projectId, environmentId, services, deployments, canManage, reload }: {
  projectId: string; environmentId: string; services: Service[]; deployments: Deployment[]; canManage: boolean; reload: () => void
}) {
  const activeServices = services.filter(service => service.status === 'active')
  const names = new Map(services.map(service => [service.id, service.slug]))
  const retirement = useInventoryAction()
  return <section className="inventory-panel" aria-labelledby="versions-title">
    <h3 id="versions-title">Deployed versions</h3>
    {deployments.length === 0 ? <p>No versions have been recorded for this environment.</p> :
      <div className="inventory-table"><table aria-label="Deployed versions">
        <thead><tr><th>Service</th><th>Version</th><th>Status</th><th>Started</th>{canManage && <th>Actions</th>}</tr></thead>
        <tbody>{deployments.map(row => <tr key={row.id}>
          <td>{names.get(row.service_id) ?? row.service_id}</td>
          <td>{row.version}</td>
          <td>{row.ended_at ? 'Retired' : 'Active'}</td>
          <td><time dateTime={row.started_at}>{new Date(row.started_at).toLocaleString()}</time></td>
          {canManage && <td>{!row.ended_at && <button type="button" className="secondary-button"
            disabled={retirement.pending} aria-label={`Retire ${names.get(row.service_id) ?? 'service'} ${row.version}`}
            onClick={() => {
              if (window.confirm(`Retire version ${row.version} from this environment?`)) {
                void retirement.run(async () => { await inventory.retire(environmentId, row.id); reload() }, 'Version retired.')
              }
            }}>Retire</button>}</td>}
        </tr>)}</tbody>
      </table></div>}
    <ActionFeedback feedback={retirement.feedback} />
    {canManage && <>
      <details open={activeServices.length === 0 || undefined}>
        <summary>Add a service</summary>
        <InventoryForm label="Create service" onSave={async data => {
          await inventory.createService(projectId, String(data.get('slug')).trim())
          reload()
        }}>
          <label>Service slug <input name="slug" maxLength={63} pattern={slugPattern} required /></label>
        </InventoryForm>
      </details>
      {activeServices.length > 0 && <details>
        <summary>Record a deployed version</summary>
        <InventoryForm label="Record version" onSave={async data => {
          await inventory.deploy(environmentId, String(data.get('service')), String(data.get('version')).trim())
          reload()
        }}>
          <label>Deployment service <select name="service" required>
            {activeServices.map(service => <option key={service.id} value={service.id}>{service.slug}</option>)}
          </select></label>
          <label>Version <input name="version" maxLength={255} required /></label>
        </InventoryForm>
      </details>}
    </>}
  </section>
}
