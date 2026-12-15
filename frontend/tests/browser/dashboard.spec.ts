import { expect, test as base } from '@playwright/test'
import type { Page } from '@playwright/test'

type Scenario = { admin: string; viewer: string; golden: string; additive: string; failed: string }

const test = base.extend<{ scenario: Scenario }>({
  scenario: async ({ request }, provide) => {
    const response = await request.get('/_browser-test/fixtures')
    expect(response.ok()).toBeTruthy()
    await provide(await response.json())
  },
})

async function signIn(page: Page, email: string) {
  await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
  await page.getByLabel('Email', { exact: true }).fill(email)
  await page.getByLabel('Password', { exact: true }).fill('synthetic test passphrase')
  await page.getByRole('button', { name: 'Sign in' }).click()
}

async function expectNoPageOverflow(page: Page) {
  await expect.poll(() => page.evaluate(() =>
    document.documentElement.scrollWidth <= document.documentElement.clientWidth,
  )).toBe(true)
}

test('keyboard sign-in resumes the blocked report and exposes the affected versions', async ({ page, scenario }) => {
  const reportPath = `/reports/${scenario.golden}`
  const denied = await page.request.get(`/api/v1${reportPath}`)
  expect(denied.status()).toBe(401)
  await page.goto(reportPath)
  await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()

  await page.keyboard.press('Tab')
  await expect(page.getByRole('link', { name: 'Service health' })).toBeFocused()
  await page.keyboard.press('Tab')
  const email = page.getByLabel('Email', { exact: true })
  await expect(email).toBeFocused()
  await expect(email).toHaveCSS('outline-style', 'solid')
  await page.keyboard.type(scenario.viewer)
  await page.keyboard.press('Tab')
  await expect(page.getByLabel('Password', { exact: true })).toBeFocused()
  await page.keyboard.type('synthetic test passphrase')
  await page.keyboard.press('Tab')
  await expect(page.getByRole('button', { name: 'Sign in' })).toBeFocused()
  await page.keyboard.press('Enter')

  await expect(page).toHaveURL(new RegExp(`${reportPath}$`))
  await expect(page.getByText('BLOCK', { exact: true })).toBeVisible()
  await expect(page.getByText('SKIPPED', { exact: true })).toBeVisible()
  const affected = page.getByRole('region', { name: 'Affected versions' })
  await expect(affected.getByText('user-v1')).toBeVisible()
  await expect(affected.getByText('order-v1')).toBeVisible()
  await expect(affected.getByText('payment-v1')).toHaveCount(0)
  await expect(page.getByRole('heading', { name: /HIGH.*drop column.*users\.email/i })).toBeVisible()
  await expectNoPageOverflow(page)
})

test('the additive report shows a passing rehearsal and the upload controls have labels', async ({ page, scenario }) => {
  await page.goto(`/reports/${scenario.additive}`)
  await signIn(page, scenario.admin)
  await expect(page.getByText('PASS', { exact: true })).toBeVisible()
  await expect(page.getByText('PASSED', { exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: /LOW.*add nullable column/i })).toBeVisible()
  await expectNoPageOverflow(page)

  await page.getByRole('link', { name: 'Migrations and jobs' }).click()
  await expect(page.getByLabel('Organization')).toBeVisible()
  await expect(page.getByLabel('Project').locator('option:checked')).toHaveText('shopsphere')
  await expect(page.getByLabel('Environment')).toBeVisible()
  const files = page.getByLabel('SQL files')
  await expect(files).toBeVisible()
  await files.setInputFiles({ name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('example') })
  await expect(page.getByRole('alert')).toContainText('Choose nonempty .sql files')
  await expect(page.getByRole('button', { name: 'Upload and analyze' })).toBeDisabled()
  await expectNoPageOverflow(page)
})

test('a viewer reads the failed job, receives 403 for rerun, and sees the real 422 state', async ({ page, scenario }) => {
  await page.goto(`/jobs/${scenario.failed}`)
  await signIn(page, scenario.viewer)
  const status = page.getByRole('region', { name: 'Job details' }).getByRole('status')
  await expect(status).toHaveText(/^Failed\b/)
  await expect(page.getByRole('button', { name: 'Rerun analysis' })).toHaveCount(0)
  const csrf = await page.request.get('/api/v1/auth/csrf')
  const rejected = await page.request.post(`/api/v1/jobs/${scenario.failed}/rerun`, {
    headers: { Origin: new URL(page.url()).origin, 'X-CSRF-Token': (await csrf.json()).csrf_token },
  })
  expect(rejected.status()).toBe(403)
  expect(await rejected.json()).toMatchObject({ code: 'forbidden' })
  await expectNoPageOverflow(page)

  const response = page.waitForResponse(item => item.url().endsWith('/api/v1/jobs/not-a-uuid'))
  await page.goto('/jobs/not-a-uuid')
  expect((await response).status()).toBe(422)
  await expect(page.getByRole('alert')).toContainText('Check the job link and try again')
  await expect(page.getByRole('button', { name: 'Retry status check' })).toBeVisible()
})

test('an administrator can rerun a terminal failure and read the queued state', async ({ page, scenario }) => {
  await page.goto(`/jobs/${scenario.failed}`)
  await signIn(page, scenario.admin)
  const status = page.getByRole('region', { name: 'Job details' }).getByRole('status')
  await expect(status).toHaveText(/^Failed\b/)
  const response = page.waitForResponse(item => item.url().endsWith(`/api/v1/jobs/${scenario.failed}/rerun`))
  await page.getByRole('button', { name: 'Rerun analysis' }).click()
  const accepted = await response
  expect(accepted.status()).toBe(202)
  const { job_id: jobId } = await accepted.json()
  await expect(page).toHaveURL(new RegExp(`/jobs/${jobId}\\?follow=1$`))
  await expect(status).toHaveText(/^Queued\b/)
  await expectNoPageOverflow(page)
})
