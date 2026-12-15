import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { expect, test, vi } from 'vitest'
import { App } from '../src/App'

test('boots the overview and checks readiness from the health route', async () => {
  const fetchMock = vi.fn(async (path: string) =>
    path === '/api/v1/auth/me'
      ? Response.json({ id: 'user-1', email: 'owner@example.test', memberships: [] })
      : new Response(null, { status: 200 }),
  )
  vi.stubGlobal('fetch', fetchMock)
  const user = userEvent.setup()
  render(<MemoryRouter><App /></MemoryRouter>)

  expect(await screen.findByRole('heading', { name: 'MigrationGuard overview' })).toBeVisible()
  await user.click(screen.getByRole('link', { name: 'Service health' }))
  expect(screen.getByRole('heading', { name: 'Service health' })).toBeVisible()
  await user.click(screen.getByRole('button', { name: 'Check readiness' }))

  expect(await screen.findByText('Services are ready')).toBeVisible()
  expect(fetchMock).toHaveBeenCalledWith('/api/v1/readyz', expect.any(Object))
})

test('reports an unavailable dependency from a direct health route', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 503 })))
  const user = userEvent.setup()
  render(<MemoryRouter initialEntries={['/health']}><App /></MemoryRouter>)

  await user.click(screen.getByRole('button', { name: 'Check readiness' }))
  expect(await screen.findByText('Services are unavailable')).toBeVisible()
})
