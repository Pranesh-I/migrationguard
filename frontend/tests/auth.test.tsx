import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { expect, test, vi } from 'vitest'
import { App } from '../src/App'

const account = {
  id: 'user-1', email: 'owner@example.test',
  memberships: [{ org_id: 'org-1', org_slug: 'example-shop', role: 'admin' }],
}

function endpointError(status: number, code: string) {
  return Response.json({ code }, { status })
}

function mockAuth(handle: (path: string, request: RequestInit) => Response) {
  const mock = vi.fn(async (path: string, request: RequestInit) => {
    expect(request.credentials).toBe('same-origin')
    if (path === '/api/v1/auth/csrf') return Response.json({ csrf_token: 'csrf-fixture' })
    if (request.method === 'POST') {
      expect(new Headers(request.headers).get('X-CSRF-Token')).toBe('csrf-fixture')
    }
    return handle(path, request)
  })
  vi.stubGlobal('fetch', mock)
  return mock
}

function CurrentRoute() {
  const { pathname, search } = useLocation()
  return <output aria-label="Current route">{pathname}{search}</output>
}

async function fillCredentials(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByLabelText('Email'), account.email)
  await user.type(screen.getByLabelText(/^Password/), 'test passphrase')
}

test('guards the overview, signs in, restores after reload, and signs out', async () => {
  let active = false
  mockAuth((path, request) => {
    if (path.endsWith('/me')) return active ? Response.json(account) : endpointError(401, 'invalid_session')
    if (path.endsWith('/login')) {
      expect(JSON.parse(String(request.body))).toEqual({
        email: account.email, password: 'test passphrase',
      })
      active = true
      return Response.json(account)
    }
    expect(path).toBe('/api/v1/auth/logout')
    active = false
    return new Response(null, { status: 204 })
  })
  const user = userEvent.setup()
  const view = render(<MemoryRouter><App /></MemoryRouter>)
  expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeVisible()
  await fillCredentials(user)
  await user.click(screen.getByRole('button', { name: 'Sign in' }))
  expect(await screen.findByText('example-shop')).toBeVisible()

  view.unmount()
  render(<MemoryRouter><App /></MemoryRouter>)
  expect(await screen.findByText('example-shop')).toBeVisible()
  await user.click(screen.getByRole('button', { name: 'Sign out' }))
  expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeVisible()
})

test('registers an organization and ignores an external return location', async () => {
  mockAuth((path, request) => {
    if (path.endsWith('/me')) return endpointError(401, 'invalid_session')
    expect(path).toBe('/api/v1/auth/register')
    expect(JSON.parse(String(request.body))).toEqual({
      email: account.email, password: 'test passphrase', org_slug: 'example-shop',
    })
    return Response.json(account, { status: 201 })
  })
  const user = userEvent.setup()
  render(<MemoryRouter initialEntries={[{ pathname: '/register', state: { next: '//example.test' } }]}>
    <App /><CurrentRoute />
  </MemoryRouter>)
  await screen.findByRole('heading', { name: 'Create your organization' })
  await fillCredentials(user)
  await user.type(screen.getByLabelText(/^Organization slug/), 'example-shop')
  await user.click(screen.getByRole('button', { name: 'Create your organization' }))
  expect(await screen.findByText('example-shop')).toBeVisible()
  expect(screen.getByLabelText('Current route')).toHaveTextContent(/^\/$/)
})

test('presents denied sign-in without disclosing the server response', async () => {
  mockAuth(path => path.endsWith('/me')
    ? endpointError(401, 'invalid_session')
    : Response.json({ code: 'invalid_credentials', message: 'Internal account details' }, { status: 401 }))
  const user = userEvent.setup()
  render(<MemoryRouter><App /></MemoryRouter>)
  await screen.findByRole('heading', { name: 'Sign in' })
  await fillCredentials(user)
  await user.click(screen.getByRole('button', { name: 'Sign in' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Invalid email or password.')
  expect(screen.queryByText('Internal account details')).toBeNull()
})

test('requires sign-in when a restored session expires', async () => {
  let expired = false
  mockAuth(() => expired ? endpointError(401, 'invalid_session') : Response.json(account))
  render(<MemoryRouter><App /></MemoryRouter>)
  expect(await screen.findByText('example-shop')).toBeVisible()
  expired = true
  window.dispatchEvent(new Event('focus'))
  expect(await screen.findByText('Your session expired. Sign in again to continue.')).toBeVisible()
  expect(screen.queryByText(account.email)).toBeNull()
})

test('preserves an invitation in memory through sign-in and removes its token from the URL', async () => {
  let signedIn = false
  mockAuth((path, request) => {
    if (path.endsWith('/me')) return endpointError(401, 'invalid_session')
    if (path.endsWith('/login')) {
      signedIn = true
      return Response.json(account)
    }
    expect(path).toBe('/api/v1/auth/invitations/accept')
    expect(JSON.parse(String(request.body))).toEqual({ token: 'fixture-invite' })
    return signedIn ? Response.json(account) : endpointError(401, 'login_required')
  })
  const user = userEvent.setup()
  render(<MemoryRouter initialEntries={['/invite?token=fixture-invite']}><App /><CurrentRoute /></MemoryRouter>)
  const invitation = await screen.findByLabelText('Invitation token')
  expect(invitation).toHaveValue('fixture-invite')
  expect(screen.getByLabelText('Current route')).toHaveTextContent(/^\/invite$/)
  await user.click(screen.getByRole('button', { name: 'Accept invitation' }))
  await screen.findByRole('heading', { name: 'Sign in' })
  await fillCredentials(user)
  await user.click(screen.getByRole('button', { name: 'Sign in' }))
  expect(await screen.findByLabelText('Invitation token')).toHaveValue('fixture-invite')
  await user.click(screen.getByRole('button', { name: 'Accept invitation' }))
  expect(await screen.findByText('example-shop')).toBeVisible()
})

test('accepts an invitation and creates a new account with a password', async () => {
  mockAuth((path, request) => {
    if (path.endsWith('/me')) return endpointError(401, 'invalid_session')
    expect(path).toBe('/api/v1/auth/invitations/accept')
    expect(JSON.parse(String(request.body))).toEqual({
      token: 'fixture-invite', password: 'test passphrase',
    })
    return Response.json(account)
  })
  const user = userEvent.setup()
  render(<MemoryRouter initialEntries={['/invite']}><App /></MemoryRouter>)
  await user.type(await screen.findByLabelText('Invitation token'), 'fixture-invite')
  await user.type(screen.getByLabelText(/^New password/), 'test passphrase')
  await user.click(screen.getByRole('button', { name: 'Accept invitation' }))
  expect(await screen.findByText('example-shop')).toBeVisible()
})

test('keeps the account visible if sign-out is denied', async () => {
  const mock = mockAuth(path => path.endsWith('/me')
    ? Response.json(account)
    : endpointError(403, 'invalid_csrf'))
  const user = userEvent.setup()
  render(<MemoryRouter><App /></MemoryRouter>)
  await user.click(await screen.findByRole('button', { name: 'Sign out' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Your browser verification expired.')
  expect(screen.getByText('example-shop')).toBeVisible()
  await waitFor(() => expect(mock.mock.calls.map(([path]) => path)).toEqual([
    '/api/v1/auth/me', '/api/v1/auth/csrf', '/api/v1/auth/logout',
  ]))
})
