import react from '@vitejs/plugin-react'
import { defaultExclude, defineConfig } from 'vitest/config'

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api/v1': 'http://localhost:8080',
    },
  },
  test: {
    environment: 'jsdom',
    maxWorkers: 2,
    testTimeout: 15_000,
    setupFiles: ['./tests/setup.ts'],
    exclude: [...defaultExclude, 'tests/browser/**'],
  },
})
