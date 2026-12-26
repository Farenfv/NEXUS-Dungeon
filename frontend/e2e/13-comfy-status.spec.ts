import { expect, test } from '@playwright/test'

// Status-only fixtures: no real ComfyUI launch, image job, or GPU inference.
test('Images settings refresh ComfyUI status without reopening the dialog', async ({ page, baseURL }) => {
  expect(baseURL).toBe(`http://127.0.0.1:${process.env.NEXUS_E2E_UI_PORT ?? 5181}`)
  let running = false
  let checks = 0
  await page.route('**/api/images/status', async (route) => {
    checks++
    await route.fulfill({ json: {
      comfy_up: running, comfy_folder_found: true, missing: [], queue: 0, current: null,
      gpu: { text_jobs: 0, exclusive: false, exclusive_waiting: 0, label: '' },
    } })
  })
  await page.goto('/')
  await page.getByRole('button', { name: /⚙ Settings/ }).click()
  const settings = page.getByRole('dialog', { name: 'Settings', exact: true })
  await settings.getByRole('button', { name: 'Images', exact: true }).click()
  const service = settings.locator('.settings-service-status')
  await expect(service).toContainText('ComfyUI not running')
  running = true
  await expect(service).toContainText('ComfyUI running', { timeout: 8_000 })
  expect(checks).toBeGreaterThanOrEqual(2)
  running = false
  await expect(service).toContainText('ComfyUI not running', { timeout: 8_000 })
  await settings.getByRole('button', { name: 'Story', exact: true }).click()
  const checksAfterLeaving = checks
  await page.waitForTimeout(3_500)
  expect(checks).toBe(checksAfterLeaving)
})
