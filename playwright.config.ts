import { defineConfig } from 'playwright/test'

export default defineConfig({
  testDir: './tests',
  workers: 2,
  use: { viewport: { width: 1366, height: 768 }, actionTimeout: 3500 },
})
