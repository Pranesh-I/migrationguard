import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { expect, test, vi } from 'vitest'
import destructive from '../../backend/tests/contract/reports/v1/01_destructive.json'
import additive from '../../backend/tests/contract/reports/v1/02_additive.json'
import uncertainty from '../../backend/tests/contract/reports/v1/03_uncertainty.json'
import { App } from '../src/App'

const account = { id: 'actor', email: 'viewer@example.test', memberships: [] }

function mount(report: { report_id: string }, { guest = false, unavailable = false } = {}) {
  let signedIn = !guest
  const reads: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    if (path === '/api/v1/auth/me') return signedIn ? Response.json(account) : new Response(null, { status: 401 })
    if (path === '/api/v1/auth/csrf') return Response.json({ csrf_token: 'test-csrf' })
    if (path === '/api/v1/auth/login') {
      signedIn = true
      return Response.json(account)
    }
    if (path === `/api/v1/reports/${report.report_id}` && signedIn) {
      reads.push(path)
      return unavailable ? Response.json({ code: 'not_found' }, { status: 404 }) : Response.json(report)
    }
    throw new Error(`Unexpected request ${path}`)
  }))
  render(<MemoryRouter initialEntries={[`/reports/${report.report_id}`]}><App /></MemoryRouter>)
  return reads
}

test('a GitHub report link resumes after login and renders the direct-drop findings', async () => {
  const reads = mount({ ...destructive.report, sql: destructive.migration_files[0].sql, token: 'private-token' }, { guest: true })
  const user = userEvent.setup()
  await screen.findByRole('heading', { name: 'Sign in' })
  expect(reads).toEqual([])
  await user.type(screen.getByLabelText('Email'), account.email)
  await user.type(screen.getByLabelText('Password'), 'example-password')
  await user.click(screen.getByRole('button', { name: 'Sign in' }))
  expect(await screen.findByText('BLOCK')).toBeVisible()
  expect(reads).toEqual([`/api/v1/reports/${destructive.report.report_id}`])
  expect(screen.getByText('SKIPPED')).toBeVisible()
  expect(screen.getByRole('heading', { name: /HIGH.*drop column.*users\.email/i })).toBeVisible()
  expect(screen.getByText('0001_drop_email.sql')).toBeVisible()
  const evidence = within(screen.getByRole('region', { name: 'Affected versions' }))
  expect(evidence.getByText('user-v1')).toBeVisible()
  expect(evidence.getByText('order-v1')).toBeVisible()
  expect(evidence.getAllByText(/Observed.*SELECT.*42 observations/)).toHaveLength(2)
  expect(screen.getByText(/retire affected versions/i)).toBeVisible()
  expect(screen.queryByText(/alice@private\.example|private-token|ALTER TABLE/)).toBeNull()
})

test('renders the additive control report with a passing rehearsal', async () => {
  mount(additive.report)
  expect(await screen.findByText('PASS')).toBeVisible()
  expect(screen.getByText('PASSED')).toBeVisible()
  expect(screen.getByRole('heading', { name: /LOW.*add nullable column/i })).toBeVisible()
})

test('shows stale coverage at report and finding level', async () => {
  mount(uncertainty.report)
  expect(await screen.findByText('REVIEW')).toBeVisible()
  expect(within(screen.getByRole('region', { name: 'Verdict reasons and limitations' }))
    .getByText('An active version had a stale heartbeat.')).toBeVisible()
  const finding = within(screen.getByRole('article'))
  expect(finding.getByText('Dependency coverage: UNKNOWN')).toBeVisible()
  expect(finding.getByText('An active version had a stale heartbeat.')).toBeVisible()
})

test('rejects unknown formats and presents unavailable reports without rendering details', async () => {
  mount({ ...destructive.report, report_format: 'report-v2' })
  expect(await screen.findByRole('alert')).toHaveTextContent('This report format is unsupported.')
  expect(screen.queryByText('BLOCK')).toBeNull()
})

test('a report outside the signed-in scope presents the same unavailable state', async () => {
  mount(destructive.report, { unavailable: true })
  expect(await screen.findByRole('alert')).toHaveTextContent('This item is unavailable in the selected scope.')
  expect(screen.queryByText('BLOCK')).toBeNull()
})
