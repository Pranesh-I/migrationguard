import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { expect, test, vi } from 'vitest'
import { App } from '../src/App'

const cutoff = '2026-12-15T10:00:00Z'
const observation = {
  service_id: 'checkout', version: '1.0.0', schema_name: 'public', table_name: 'customers',
  column_name: 'email', source: 'observed', status: 'current', reason: null,
  operation: 'SELECT', kind: 'column', first_observed_at: cutoff, last_observed_at: cutoff, count: 4,
}
const declaration = {
  id: 'declaration-a', service_id: 'billing', version: '2.0.0', schema_name: 'public',
  table_name: 'customers', column_name: 'email', source: 'declared', status: 'historical',
  reason: 'retired_version', created_at: cutoff, expires_at: '2026-12-17T10:00:00Z',
  provenance: 'Billing migration inventory',
}
const coverage = {
  status: 'UNKNOWN', reasons: ['stale_heartbeat'],
  versions: [{ service_id: 'checkout', version: '1.0.0', status: 'UNKNOWN',
    reasons: ['stale_heartbeat'], last_heartbeat_at: cutoff }],
}

function mount(query: (url: URL) => Response, path = '/dependencies') {
  const api = vi.fn(async (input: string) => {
    const url = new URL(input, 'http://localhost')
    switch (url.pathname) {
      case '/api/v1/auth/me':
        return Response.json({ id: 'viewer', email: 'viewer@example.test',
          memberships: [{ org_id: 'demo', org_slug: 'demo', role: 'viewer' }] })
      case '/api/v1/orgs/demo/projects':
        return page([{ id: 'shop', slug: 'shop', status: 'active' }])
      case '/api/v1/projects/shop/environments':
        return page([{ id: 'prod', name: 'Production', status: 'active' }])
      case '/api/v1/projects/shop/services':
        return page([{ id: 'checkout', slug: 'checkout-ui' }, { id: 'billing', slug: 'billing-api' }])
      case '/api/v1/environments/prod/dependencies':
        return query(url)
      default:
        throw new Error(`Unexpected route ${url.pathname}`)
    }
  })
  vi.stubGlobal('fetch', api)
  render(<MemoryRouter initialEntries={[path]}><App /></MemoryRouter>)
  return api
}

function page(items: object[], next_cursor: string | null = null) {
  return Response.json({ items, next_cursor })
}

function evidence(items: object[], next_cursor: string | null = null) {
  return Response.json({
    items, next_cursor, coverage, evidence_as_of: cutoff,
    baseline_snapshot_id: 'baseline-a', window_started_at: '2026-12-08T10:00:00Z',
  })
}

test('finds two services for the same column, pins later pages and labels stale coverage', async () => {
  const api = mount(url => url.searchParams.has('cursor')
    ? evidence([declaration]) : evidence([observation], 'next-page'),
  '/dependencies?org=demo&project=shop&environment=prod&schema=public&table=customers&column=email')
  const table = await screen.findByRole('table', { name: 'Dependency evidence' }, { timeout: 6000 })
  expect(await within(table).findByRole('cell', { name: /checkout-ui/ })).toBeVisible()
  expect(await within(table).findByRole('cell', { name: /billing-api/ })).toBeVisible()
  expect(within(table).getByText('Service version was retired')).toBeVisible()
  expect(screen.getAllByText('Telemetry heartbeat is stale')).toHaveLength(2)
  expect(screen.getByText('Coverage uncertain')).toBeVisible()
  expect(within(table).getAllByRole('link', { name: 'public.customers.email' })[0])
    .toHaveAttribute('href', expect.stringContaining('baseline_snapshot_id=baseline-a'))
  const next = api.mock.calls.map(([url]) => url).find(url => url.includes('cursor=next-page'))
  expect(next).toContain('column=email')
  expect(next).toContain('baseline_snapshot_id=baseline-a')
  expect(next).toContain('evidence_as_of=2026-12-15T10%3A00%3A00Z')
}, 15000)

test('applies object and version filters and narrows evidence by source', async () => {
  const api = mount(() => evidence([observation, declaration]))
  const user = userEvent.setup()
  await screen.findByRole('table', { name: 'Dependency evidence' }, { timeout: 6000 })
  await user.type(screen.getByLabelText('Schema'), 'public')
  await user.type(screen.getByLabelText('Table'), 'customers')
  await user.type(screen.getByLabelText('Column'), 'email')
  await user.type(screen.getByLabelText('Version'), '1.0.0')
  await user.selectOptions(screen.getByLabelText('Source'), 'observed')
  await user.click(screen.getByRole('button', { name: 'Apply filters' }))
  await waitFor(() => expect(api.mock.calls.map(([url]) => url)
    .some(url => url.includes('schema=public&table=customers&column=email&version=1.0.0'))).toBe(true))
  const table = await screen.findByRole('table', { name: 'Dependency evidence' }, { timeout: 6000 })
  expect(await within(table).findByRole('cell', { name: /checkout-ui/ })).toBeVisible()
  expect(within(table).queryByRole('cell', { name: /billing-api/ })).toBeNull()
}, 15000)

test('refuses an environment outside the selected project', async () => {
  const api = mount(() => evidence([]), '/dependencies?org=demo&project=shop&environment=foreign')
  expect(await screen.findByText('Choose an environment in this project.')).toBeVisible()
  expect(api.mock.calls.every(([path]) => !path.includes('/environments/'))).toBe(true)
})
