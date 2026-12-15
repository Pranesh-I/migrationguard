import { defineConfig } from '@playwright/test'

const port = process.env.BROWSER_TEST_PORT ?? '18074'
const baseURL = `http://127.0.0.1:${port}`

export default defineConfig({
  testDir: './tests/browser',
  fullyParallel: true,
  forbidOnly: true,
  workers: 1,
  timeout: 90_000,
  expect: { timeout: 30_000 },
  use: { baseURL, browserName: 'chromium' },
  projects: [
    { name: 'desktop', use: { viewport: { width: 1280, height: 800 } } },
    { name: 'mobile', use: { viewport: { width: 320, height: 740 }, isMobile: true, hasTouch: true } },
  ],
  webServer: {
    command: 'python -m tests.browser_server',
    cwd: '../backend',
    url: `${baseURL}/_browser-test/fixtures`,
    timeout: 120_000,
    reuseExistingServer: false,
  },
})
