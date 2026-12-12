import { useCallback, useState } from 'react'
import { inventory } from '../../api/inventory'
import type { Environment, IssuedToken, Service } from '../../api/inventory'
import { ActionFeedback, DataView, useInventoryAction, useInventoryData } from '../projects/data'

export function Tokens({ environment, services }: { environment: Environment; services: Service[] }) {
  const load = useCallback((signal: AbortSignal) => inventory.tokens(environment.id, signal), [environment.id])
  const tokens = useInventoryData(load)
  const action = useInventoryAction()
  const [issued, setIssued] = useState<IssuedToken | null>(null)
  const [serviceId, setServiceId] = useState('')
  const activeServices = services.filter(service => service.status === 'active')
  const byId = new Map(services.map(service => [service.id, service]))
  const service = activeServices.find(row => row.id === serviceId) ?? activeServices[0]

  function change(work: () => Promise<IssuedToken | void>, success: string) {
    void action.run(async () => {
      setIssued(null)
      const result = await work()
      if (result) setIssued(result)
      tokens.reload()
    }, success)
  }

  return <section className="inventory-panel" aria-labelledby="tokens-title">
    <h3 id="tokens-title">Telemetry tokens</h3>
    {service && <form className="inventory-form" onSubmit={event => {
      event.preventDefault()
      change(() => inventory.issue(service.id, environment.id), 'Token issued.')
    }}>
      <fieldset disabled={action.pending}>
        <label>Token service <select value={service.id} onChange={event => setServiceId(event.target.value)}>
          {activeServices.map(row => <option key={row.id} value={row.id}>{row.slug}</option>)}
        </select></label>
        <button>Issue token</button>
      </fieldset>
    </form>}
    <ActionFeedback feedback={action.feedback} />
    {issued && <div className="issued-token">
      <p>Copy this token now to configure your adapter.</p>
      <label>New telemetry token <input readOnly value={issued.token} autoComplete="off"
        spellCheck={false} onFocus={event => event.currentTarget.select()} /></label>
      <button type="button" className="secondary-button" onClick={() => setIssued(null)}>Hide token</button>
    </div>}
    <DataView {...tokens} label="telemetry tokens">{rows => rows.length === 0
      ? <p>No telemetry tokens have been issued for this environment.</p>
      : <div className="inventory-table"><table aria-label="Telemetry tokens">
        <thead><tr><th>Service</th><th>Token ID</th><th>Status</th><th>Issued</th><th>Actions</th></tr></thead>
        <tbody>{rows.map(row => {
          const tokenService = byId.get(row.service_id)
          const mood = row.revoked_at ? 'Revoked'
            : tokenService?.status !== 'active' || row.target_key !== environment.target_key ? 'Inactive' : 'Active'
          return <tr key={row.id}>
            <td>{tokenService?.slug ?? row.service_id}</td>
            <td><code>{row.id}</code></td>
            <td>{mood}</td>
            <td><time dateTime={row.created_at}>{new Date(row.created_at).toLocaleString()}</time></td>
            <td><div className="row-actions">
              {mood === 'Active' && <button type="button" className="secondary-button" disabled={action.pending}
                aria-label={`Rotate token ${row.id}`} onClick={() => {
                  if (window.confirm('Rotate this token? The adapter will need the replacement value.')) {
                    change(() => inventory.rotate(row.id), 'Token rotated.')
                  }
                }}>Rotate</button>}
              {mood !== 'Revoked' && <button type="button" className="secondary-button" disabled={action.pending}
                aria-label={`Revoke token ${row.id}`} onClick={() => {
                  if (window.confirm('Revoke this telemetry token?')) {
                    change(() => inventory.revoke(row.id), 'Token revoked.')
                  }
                }}>Revoke</button>}
            </div></td>
          </tr>
        })}</tbody>
      </table></div>}
    </DataView>
  </section>
}
