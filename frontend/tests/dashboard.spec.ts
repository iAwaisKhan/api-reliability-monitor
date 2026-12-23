import { expect, test } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

test('sign in and use the main dashboard controls', async ({ page }) => {
  const localCredentials = resolve(process.cwd(), '../.local-admin-credentials')
  const [email, password] = process.env.E2E_EMAIL && process.env.E2E_PASSWORD
    ? [process.env.E2E_EMAIL, process.env.E2E_PASSWORD]
    : readFileSync(localCredentials, 'utf8').trim().split(/\r?\n/)
  await page.goto('/')
  await page.getByLabel('Email').fill(email)
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible()

  await page.getByRole('button', { name: 'Add monitor' }).click()
  await expect(page.getByRole('heading', { name: 'Add monitor' })).toBeVisible()
  await page.getByRole('button', { name: 'Cancel' }).click()

  const firstMonitor = page.locator('.monitor-card').first()
  await expect(firstMonitor).toBeVisible()
  await firstMonitor.getByRole('button', { name: 'Details' }).click()
  await expect(page.locator('.check-detail')).toBeVisible()
  await page.getByLabel('Window').selectOption('7d')
  await expect(page.getByLabel('Window')).toHaveValue('7d')
  await page.getByRole('button', { name: 'Close' }).click()
  await expect(page.locator('.check-detail')).toHaveCount(0)

  await firstMonitor.locator('summary').click()
  await expect(firstMonitor.getByRole('button', { name: 'Edit' })).toBeVisible()
  await expect(firstMonitor.getByRole('button', { name: 'Delete' })).toBeVisible()
})
