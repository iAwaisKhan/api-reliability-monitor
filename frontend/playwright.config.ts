import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './tests',
  use: { baseURL: 'http://localhost:5174', browserName: 'chromium', channel: 'chrome' },
  reporter: 'list',
})
