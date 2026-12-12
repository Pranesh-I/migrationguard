import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { expect, test, vi } from 'vitest'
import { App } from '../src/App'

const time = '2026-12-12T12:00:00Z'
const project = { id: 'project-a', slug: 'shop', status: 'active' }
const environment = {
  id: 'prod', name: 'Production', status: 'active', target_key: 'prod-db',
  allowed_schemas: ['public'], baseline_snapshot_id: null as string | null,
}
const staging = { ...environment, id: 'stage', name: 'Staging', target_key: 'stage-db' }
const service = { id: 'service-a', slug: 'payments', status: 'active' }
const snapshot = { id: 'snapshot-a', sha256: 'a'.repeat(64), target_key: 'prod-db', source: 'collector', created_at: time }
const version = { id: 'deployment-a', service_id: service.id, version: '1.0.0', started_at: time, ended_at: null }
const token = { id: 'token-a', environment_id: 'prod', service_id: service.id, target_key: 'prod-db', created_at: time }

function page(items: object[], next_cursor: string | null = null) {
  return Response.json({ items, next_cursor })
}

function mount(role: 'admin' | 'viewer', endpoint: (path: string, request: RequestInit, url: URL) => Response | Promise<Response>,
               entry = '/projects') {
  const fetchMock = vi.fn(async (input: string, request: RequestInit) => {
    const url = new URL(input, 'http://localhost')
    const path = url.pathname
    if (path === '/api/v1/auth/me') {
      return Response.json({
        id: 'user-a', email: 'owner@example.test',
        memberships: [{ org_id: 'org-a', org_slug: 'shop-org', role }],
      })
    }
    if (path === '/api/v1/auth/csrf') return Response.json({ csrf_token: 'inventory-test' })
    if (request.method !== 'GET') {
      expect(new Headers(request.headers).get('X-CSRF-Token')).toBe('inventory-test')
    }
    return endpoint(path, request, url)
  })
  vi.stubGlobal('fetch', fetchMock)
  render(<MemoryRouter initialEntries={[entry]}><App /></MemoryRouter>)
  return fetchMock
}

function common(path: string, env = environment) {
  switch (path) {
    case '/api/v1/orgs/shop-org/projects': return page([project])
    case '/api/v1/projects/project-a/environments': return page([env, staging])
    case '/api/v1/projects/project-a/services': return page([service])
    case '/api/v1/environments/prod/snapshots': return page([snapshot])
    case '/api/v1/environments/stage/snapshots': return page([])
    case '/api/v1/environments/stage/deployments': return page([])
    default: throw new Error(`Unexpected inventory request ${path}`)
  }
}

test('admin selects a baseline, records and retires a version, and manages a scoped token', async () => {
  let env = environment
  let deployments = [version]
  let issued = false
  let revoked = false
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
  try {
    mount('admin', (path, request) => {
      const body = request.body ? JSON.parse(String(request.body)) : undefined
      switch (path) {
        case '/api/v1/environments/prod/baseline':
          expect(body).toEqual({ snapshot_id: snapshot.id })
          env = { ...environment, baseline_snapshot_id: snapshot.id }
          return Response.json({ environment_id: env.id, baseline_snapshot_id: snapshot.id })
        case '/api/v1/environments/prod/deployments':
          if (request.method === 'GET') return page(deployments)
          if (body.action === 'deploy') {
            expect(body).toEqual({ action: 'deploy', service_id: service.id, version: '2.0.0' })
            const deployed = { ...version, id: 'deployment-b', version: '2.0.0' }
            deployments = [deployed, ...deployments]
            return Response.json(deployed, { status: 201 })
          }
          expect(body).toEqual({ action: 'retire', deployment_id: 'deployment-a' })
          deployments = deployments.map(row => row.id === 'deployment-a' ? { ...row, ended_at: time } : row)
          return Response.json(deployments[1])
        case '/api/v1/environments/prod/telemetry-tokens':
          return page(issued ? [{ ...token, revoked_at: revoked ? time : null }] : [])
        case '/api/v1/services/service-a/telemetry-tokens':
          expect(body).toEqual({ environment_id: 'prod' })
          issued = true
          return Response.json({ ...token, token: 'fixture-issued' }, { status: 201 })
        case '/api/v1/telemetry-tokens/token-a/rotate':
          return Response.json({ ...token, token: 'fixture-replacement' })
        case '/api/v1/telemetry-tokens/token-a':
          expect(request.method).toBe('DELETE')
          revoked = true
          return new Response(null, { status: 204 })
        default: return common(path, env)
      }
    })
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: /Set baseline/ }, { timeout: 5000 }))
    expect(await screen.findByText('Current baseline')).toBeVisible()
    await user.click(screen.getByText('Record a deployed version'))
    await user.type(screen.getByLabelText('Version', { exact: true }), '2.0.0')
    await user.click(screen.getByRole('button', { name: 'Record version' }))
    expect(await screen.findByText('2.0.0')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Retire payments 1.0.0' }))
    expect(await screen.findByText('Retired')).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'Issue token' }))
    expect(await screen.findByLabelText('New telemetry token')).toHaveValue('fixture-issued')
    await user.click(await screen.findByRole('button', { name: 'Rotate token token-a' }))
    expect(await screen.findByLabelText('New telemetry token')).toHaveValue('fixture-replacement')
    await user.click(screen.getByRole('button', { name: 'Revoke token token-a' }))
    expect(await screen.findByText('Revoked')).toBeVisible()
    expect(screen.queryByLabelText('New telemetry token')).toBeNull()
  } finally {
    confirm.mockRestore()
  }
}, 15000)

test('viewer sees inventory without mutation controls or token requests', async () => {
  const fetchMock = mount('viewer', path => path === '/api/v1/environments/prod/deployments'
    ? page([version]) : common(path, { ...environment, baseline_snapshot_id: snapshot.id }))
  expect(await screen.findByText('Current baseline')).toBeVisible()
  expect(within(screen.getByRole('table', { name: 'Deployed versions' })).getByText('1.0.0')).toBeVisible()
  expect(screen.getByText('Inventory is read-only for your role.')).toBeVisible()
  expect(screen.queryByText('Add a project')).toBeNull()
  expect(screen.queryByText('Add an environment')).toBeNull()
  expect(screen.queryByText('Record a deployed version')).toBeNull()
  expect(screen.queryByRole('button', { name: /Set baseline|Retire|Issue token/ })).toBeNull()
  expect(fetchMock.mock.calls.every(([path]) => !path.includes('telemetry-tokens'))).toBe(true)
})

test('does not request a foreign environment from a forged URL', async () => {
  const fetchMock = mount('admin', path => common(path),
    '/projects?org=shop-org&project=project-a&environment=foreign')
  expect(await screen.findByText('Choose an environment in this project.')).toBeVisible()
  expect(fetchMock.mock.calls.every(([path]) => !path.includes('/environments/'))).toBe(true)
})

test('shows loading, retries a failed listing, and renders the empty state', async () => {
  let attempt = 0
  let release: (result: Response) => void
  const pending = new Promise<Response>(resolve => { release = resolve })
  mount('viewer', path => {
    expect(path).toBe('/api/v1/orgs/shop-org/projects')
    attempt += 1
    return attempt === 1 ? pending : page([])
  })
  const user = userEvent.setup()
  expect(await screen.findByText('Loading projects…')).toBeVisible()
  release(Response.json({ code: 'unavailable' }, { status: 503 }))
  await user.click(await screen.findByRole('button', { name: 'Retry projects' }))
  expect(await screen.findByText('No projects yet.')).toBeVisible()
})

test('loads subsequent pages and discards a delayed response after changing environment', async () => {
  let release: (result: Response) => void
  const pending = new Promise<Response>(resolve => { release = resolve })
  const fetchMock = mount('viewer', (path, _request, url) => {
    if (path === '/api/v1/orgs/shop-org/projects') {
      return url.searchParams.has('cursor')
        ? page([{ ...project, id: 'project-b', slug: 'catalog' }])
        : page([project], 'next-page')
    }
    if (path === '/api/v1/environments/prod/snapshots') return pending
    if (path === '/api/v1/environments/prod/deployments') return page([version])
    return common(path)
  })
  const user = userEvent.setup()
  expect(await screen.findByRole('option', { name: 'catalog' })).toBeVisible()
  await waitFor(() => expect(fetchMock.mock.calls.some(([path]) => path.includes('/prod/snapshots'))).toBe(true))
  await user.selectOptions(await screen.findByLabelText('Environment', { exact: true }), 'stage')
  expect(await screen.findByText('No schema snapshots have been imported.')).toBeVisible()
  release(page([snapshot]))
  expect(await screen.findByRole('heading', { name: 'Staging' })).toBeVisible()
  expect(screen.queryByText(snapshot.sha256)).toBeNull()
})
