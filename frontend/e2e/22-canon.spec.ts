import { devices, expect, test } from '@playwright/test'

for (const phone of [false, true]) {
  test.describe(phone ? 'phone reader' : 'desktop reader', () => {
    if (phone) {
      const { viewport, deviceScaleFactor, isMobile, hasTouch, userAgent } = devices['Pixel 7']
      test.use({ viewport, deviceScaleFactor, isMobile, hasTouch, userAgent })
    }
    test('correct a passage locally and review the correction after Retry', async ({ page, request }) => {
      const title = `Canon test ${Date.now()}`
      page.on('dialog', (dialog) => dialog.accept())
      const created = await request.post('/api/adventures', { data: { title, opening: 'Mira closes the gate.' } })
      expect(created.ok()).toBeTruthy()
      const { id } = await created.json()
      const turn = await request.post(`/api/adventures/${id}/actions`, { data: { action_type: 'continue', content: '' } })
      expect(turn.ok()).toBeTruthy()
      await page.goto('/')
      const drawer = page.getByRole('button', { name: 'Open navigation', exact: true })
      if (await drawer.isVisible()) await drawer.click()
      await page.locator('#app-navigation nav').getByText(title, { exact: true }).click()
      const opening = page.locator('.message-item', { hasText: 'Mira closes the gate.' }).first()
      await opening.getByRole('button', { name: 'Passage actions', exact: true }).click()
      await opening.getByRole('button', { name: 'Correct canon', exact: true }).click()
      const dialog = page.getByRole('dialog', { name: 'Correct canon' })
      await expect(dialog).toContainText('Mira closes the gate.')
      await dialog.getByLabel('What is true in this branch?').fill('Ash has the cobalt key.')
      await dialog.getByRole('button', { name: 'Save correction' }).click()
      await expect(dialog).toHaveCount(0)
      await page.getByRole('button', { name: 'Retry', exact: true }).click()
      await expect.poll(async () => (await (await request.get(`/api/adventures/${id}/story`)).json()).path.at(-1).sibling_ids.length, { timeout: 20_000 }).toBe(2)
      let releaseMemory!: () => void
      const holdMemory = new Promise<void>((resolve) => { releaseMemory = resolve })
      await page.route(`**/api/adventures/${id}/memory`, async (route) => {
        await holdMemory
        await route.continue()
      })
      await page.getByRole('button', { name: 'Details', exact: true }).click()
      await page.getByRole('button', { name: 'memory', exact: true }).click()
      const panel = page.getByRole('region', { name: 'Canon corrections' })
      try {
        await expect(panel.getByText('Ash has the cobalt key.', { exact: true })).toBeVisible()
        await panel.getByText('Passage excerpt').click()
        await expect(panel.getByText('Mira closes the gate.')).toBeVisible()
      } finally {
        releaseMemory()
      }
      await expect(page.getByRole('heading', { name: "Next turn's context" })).toBeVisible()
      await expect(panel.getByText('Mira closes the gate.')).toBeVisible()
      await panel.getByRole('button', { name: 'Remove correction' }).click()
      await expect(panel.getByText('No corrections on this branch.')).toBeVisible()
    })
  })
}
