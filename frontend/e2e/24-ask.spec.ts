import { devices, expect, test } from '@playwright/test'

for (const phone of [false, true]) {
  test.describe(phone ? 'phone reader' : 'desktop reader', () => {
    if (phone) {
      const { viewport, deviceScaleFactor, isMobile, hasTouch, userAgent } = devices['Pixel 7']
      test.use({ viewport, deviceScaleFactor, isMobile, hasTouch, userAgent })
    }
    test('Ask the narrator answers without taking a turn', async ({ page, request }) => {
      const title = `Ask test ${Date.now()}`
      const created = await request.post('/api/adventures', { data: { title, opening: 'Mira wears a red linen shirt.' } })
      expect(created.ok()).toBeTruthy()
      const { id } = await created.json()
      const before = await (await request.get(`/api/adventures/${id}/story`)).json()
      await page.goto('/')
      const drawer = page.getByRole('button', { name: 'Open navigation', exact: true })
      if (await drawer.isVisible()) await drawer.click()
      await page.locator('#app-navigation nav').getByText(title, { exact: true }).click()
      const takeTurn = page.getByRole('button', { name: 'Take a turn', exact: true })
      if (await takeTurn.isVisible()) await takeTurn.click()
      await page.getByRole('radio', { name: 'Ask', exact: true }).click()
      const box = page.getByLabel('Your question for the narrator')
      await box.fill('What color is Mira\'s shirt?')
      await page.getByRole('button', { name: 'Ask', exact: true }).last().click()
      const answers = page.getByRole('region', { name: 'Answers from the narrator' })
      await expect(answers.getByText('What color is Mira\'s shirt?')).toBeVisible()
      await expect(answers.locator('.ask-entry.is-done')).toHaveCount(1)
      await expect(answers.getByRole('button', { name: 'Listen' })).toBeVisible()
      await expect(box).toHaveValue('')
      // The answer is stubbed at the stream boundary; correction uses the real API.
      await page.route(`**/api/adventures/${id}/ask`, (route) => route.fulfill({
        contentType: 'text/event-stream',
        body: `data: ${JSON.stringify({ type: 'done', answer: 'The gate has a brass latch.', observation_saved: true })}\n\n`,
      }))
      await box.fill('What is on the gate?')
      await page.getByRole('button', { name: 'Ask', exact: true }).last().click()
      await expect(answers.getByText('Observation saved on this branch.')).toBeVisible()
      await expect(answers.getByRole('button', { name: 'Remember observation' })).toHaveCount(0)
      await answers.getByRole('button', { name: 'Correct observation' }).click()
      const correction = page.getByRole('dialog', { name: 'Correct canon' })
      await expect(correction).toContainText('The gate has a brass latch.')
      await correction.getByLabel('What is true in this branch?').fill('The gate has an iron latch.')
      await correction.getByRole('button', { name: 'Save correction' }).click()
      await expect(correction).toHaveCount(0)
      const canon = await (await request.get(`/api/adventures/${id}/canon`)).json()
      expect(canon.corrections[0].text).toBe('The gate has an iron latch.')
      const after = await (await request.get(`/api/adventures/${id}/story`)).json()
      expect(after.head_id).toBe(before.head_id)
      expect(after.path.length).toBe(before.path.length)
      await expect(page.locator('[id^="msg-"]')).toHaveCount(before.path.length)
      await answers.getByRole('button', { name: 'Close answers' }).click()
      await expect(answers).toHaveCount(0)
    })
  })
}
