import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { expect, test, vi } from 'vitest'
import { App } from '../src/App'

const time = '2026-12-15T04:00:00Z'
const baseline = { id: 'baseline', sha256: 'a'.repeat(64), created_at: time }
const job = { job_id: 'job-1', attempt: 1, created_at: time, updated_at: time, phase: null, report_id: null }
const page = (items: object[]) => Response.json({ items, next_cursor: null })

function jobResponse({ can_rerun, ...body }: { can_rerun: boolean; state: string } & Record<string, unknown>) {
  return Response.json(body, { headers: { 'X-Can-Rerun': String(can_rerun) } })
}

function mount(entry: string, role: 'developer' | 'viewer', endpoint: (path: string, request: RequestInit) => Response) {
  vi.stubGlobal('fetch', vi.fn(async (input: string, request: RequestInit) => {
    const path = new URL(input, 'http://localhost').pathname.replace('/api/v1', '')
    if (request.method === 'POST') expect(new Headers(request.headers).get('X-CSRF-Token')).toBe('token')
    switch (path) {
      case '/auth/me': return Response.json({ id: 'user', email: 'user@example.test', memberships: [
        { org_id: 'org', org_slug: 'shop', role },
      ] })
      case '/auth/csrf': return Response.json({ csrf_token: 'token' })
      case '/orgs/shop/projects': return page([{ id: 'project', slug: 'store', status: 'active' }])
      case '/projects/project/environments': return page([
        { id: 'env', name: 'Staging', target_key: 'staging-db', status: 'active', baseline_snapshot_id: baseline.id },
      ])
      case '/environments/env/snapshots': return page([baseline])
      case '/environments/env/jobs': return page([])
      default: return endpoint(path, request)
    }
  }))
  render(<MemoryRouter initialEntries={[entry]}><App /></MemoryRouter>)
  return userEvent.setup({ applyAccept: false })
}

function file(name: string, body = 'SELECT 1;') {
  const bytes = new TextEncoder().encode(body)
  const input = new File([bytes], name)
  Object.defineProperty(input, 'arrayBuffer', { value: async () => bytes.buffer })
  return input
}

test('uploads ordered files, replays a rate-limited analysis, polls, and opens the report', async () => {
  let uploads = 0
  const keys: Array<string | null> = []
  let polls = 0
  const user = mount('/migrations', 'developer', (path, request) => {
    switch (path) {
      case '/environments/env/migrations':
        uploads += 1
        expect(JSON.parse(String(request.body))).toEqual({ files: [
          { path: 'second.sql', sql: 'SELECT 1;' }, { path: 'first.sql', sql: 'SELECT 1;' },
        ] })
        return Response.json({ id: 'migration' }, { status: 201 })
      case '/migrations/migration/analyses':
        expect(JSON.parse(String(request.body))).toEqual({ baseline_snapshot_id: baseline.id })
        keys.push(new Headers(request.headers).get('Idempotency-Key'))
        if (keys.length === 1) return Response.json({ code: 'rate_limited' }, { status: 429 })
        return Response.json({ job_id: 'job-1' }, { status: 202 })
      case '/jobs/job-1':
        polls += 1
        return jobResponse(polls === 1 ? { ...job, state: 'RUNNING', can_rerun: false } :
          { ...job, state: 'COMPLETED', report_id: 'report-1', can_rerun: true })
      case '/reports/report-1':
        return Response.json({
          report_format: 'report-v1', job_id: 'job-1', created_at: time, verdict: 'PASS',
          max_severity: 'LOW', rehearsal: 'PASSED', coverage: 'OBSERVED', coverage_reasons: [],
          verdict_reasons: [], findings: [],
        })
      default: throw new Error(`Unexpected request ${path}`)
    }
  })
  const input = await screen.findByLabelText('SQL files')
  expect(screen.getByText(baseline.sha256)).toBeVisible()
  await user.upload(input, [file('first.sql'), file('second.sql')])
  await user.click(screen.getByRole('button', { name: 'Move second.sql up' }))
  await user.click(screen.getByRole('button', { name: 'Upload and analyze' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Too many requests')
  await user.click(screen.getByRole('button', { name: 'Retry analysis' }))
  expect(await screen.findByText('Running')).toBeVisible()
  expect(await screen.findByText('PASS', {}, { timeout: 3500 })).toBeVisible()
  expect(screen.getByRole('heading', { name: 'Analysis report' })).toBeVisible()
  expect(uploads).toBe(1)
  expect(keys).toEqual([expect.any(String), keys[0]])
})

test('rejects wrong extensions, duplicate names, and unusable SQL before upload', async () => {
  const endpoints = vi.fn(() => { throw new Error('No mutation expected') })
  const user = mount('/migrations', 'developer', endpoints)
  const input = await screen.findByLabelText('SQL files')
  await user.upload(input, file('migration.txt'))
  expect(screen.getByRole('alert')).toHaveTextContent('nonempty .sql files')
  await user.upload(input, [file('a.sql'), file('A.SQL')])
  expect(screen.getByRole('alert')).toHaveTextContent('unique name')
  await user.upload(input, file('blank.sql', '  '))
  await user.click(screen.getByRole('button', { name: 'Upload and analyze' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('nonempty UTF-8')
  expect(endpoints).not.toHaveBeenCalled()
})

test('recovers from a job read error and reruns a failed job when authorized', async () => {
  let reads = 0
  const user = mount('/jobs/job-1?follow=1', 'developer', (path, request) => {
    switch (path) {
      case '/jobs/job-1':
        reads += 1
        return reads === 1 ? new Response(null, { status: 503 }) :
          jobResponse({ ...job, state: 'FAILED', can_rerun: true })
      case '/jobs/job-1/rerun':
        expect(request.method).toBe('POST')
        return Response.json({ job_id: 'job-2' }, { status: 202 })
      case '/jobs/job-2': return jobResponse({ ...job, job_id: 'job-2', state: 'QUEUED', can_rerun: false })
      default: throw new Error(`Unexpected request ${path}`)
    }
  })
  await user.click(await screen.findByRole('button', { name: 'Retry status check' }))
  expect(await screen.findByText('Failed')).toBeVisible()
  await user.click(screen.getByRole('button', { name: 'Rerun analysis' }))
  expect(await screen.findByText('job-2')).toBeVisible()
  expect(screen.getByText('Queued')).toBeVisible()
})

test('a viewer can read a failed job without rerun controls', async () => {
  mount('/jobs/job-1', 'viewer', () => jobResponse({ ...job, state: 'FAILED', can_rerun: false }))
  expect(await screen.findByText('Failed')).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Rerun analysis' })).toBeNull()
})

test('job polling honors Retry-After and pauses within its one-minute budget', async () => {
  vi.useFakeTimers()
  try {
    let reads = 0
    mount('/jobs/job-1', 'viewer', () => {
      reads += 1
      return reads === 1 ? new Response(null, { status: 429, headers: { 'Retry-After': '8' } }) :
        jobResponse({ ...job, state: 'QUEUED', can_rerun: false })
    })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByText(/Status checks are rate limited/)).toBeVisible()
    await act(async () => { await vi.advanceTimersByTimeAsync(7_999) })
    expect(reads).toBe(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(reads).toBe(2)
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(screen.getByText(/Automatic updates paused/)).toBeVisible()
    expect(screen.getByRole('button', { name: 'Retry status check' })).toBeEnabled()
    expect(reads).toBe(27)
  } finally {
    vi.useRealTimers()
  }
})
