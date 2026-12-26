import { expect, test } from '@playwright/test'

test('initial library refresh cannot close the phone navigation drawer', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  let release!: () => void
  const pending = new Promise<void>((resolve) => { release = resolve })
  await page.route('**/api/adventures', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    await pending
    await route.fulfill({ json: [] })
  })
  await page.goto('/')
  await page.getByRole('button', { name: 'Open navigation', exact: true }).click()
  release()
  await expect(page.getByRole('button', { name: 'Close navigation', exact: true })).toHaveAttribute('aria-expanded', 'true')
  await expect(page.locator('#app-navigation').getByRole('button', { name: 'Your library', exact: true })).toBeVisible()
})

test('initial library refresh cannot dismiss settings opened while the app is loading', async ({ page }) => {
  let release!: () => void
  const pending = new Promise<void>((resolve) => { release = resolve })
  await page.route('**/api/adventures', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    await pending
    await route.fulfill({ json: [] })
  })
  await page.goto('/')
  await page.getByRole('button', { name: /⚙ Settings/ }).click()
  const settings = page.getByRole('dialog', { name: 'Settings', exact: true })
  await expect(settings).toBeVisible()
  release()
  await expect(page.getByRole('heading', { name: 'Scenarios', exact: true })).toBeVisible()
  await expect(settings).toBeVisible()
  await settings.getByRole('button', { name: 'Backups', exact: true }).click()
  await expect(settings.getByRole('button', { name: /Back up now/ })).toBeVisible()
})
