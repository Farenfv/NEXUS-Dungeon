import { devices, expect, test } from '@playwright/test'

test.use({ ...devices['Pixel 7'], viewport: { width: 390, height: 844 } })

test('unconfirmed streamed text survives a save failure and reload as a downloadable recovery copy', async ({ page }) => {
  const made = await page.request.post('/api/adventures', { data: { title: `Recovery ${Date.now()}`, opening: 'The harbour sleeps.' } })
  const adventure = await made.json()
  const text = 'A lantern shines above the empty road.'
  const body = [{ type: 'token', text }, { type: 'error', message: 'Failed to save response: synthetic disk error' }, { type: 'done', message_id: null, stopped: false, quality: { status: 'interrupted', tail_issue: null } }].map((event) => `data: ${JSON.stringify(event)}\n\n`).join('')
  await page.route(`**/api/adventures/${adventure.id}/actions`, (route) => route.fulfill({ contentType: 'text/event-stream', body }))
  await page.goto(`/#adventure/${adventure.id}`)
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  const recovery = page.getByRole('region', { name: 'Recovered response', exact: true })
  await expect(recovery).toBeVisible()
  await expect(recovery).toContainText(text)
  await expect(recovery).toContainText(/not confirmed saved/i)
  await page.reload()
  await expect(recovery).toContainText(text)
  const [download] = await Promise.all([page.waitForEvent('download'), recovery.getByRole('link', { name: 'Download recovered text', exact: true }).click()])
  expect(download.suggestedFilename()).toMatch(/recovered.*\.txt$/)
})

test('Do actions that already begin with You are not prefixed a second time', async ({ page }) => {
  const made = await page.request.post('/api/adventures', { data: { title: `Action display ${Date.now()}`, opening: 'The harbour sleeps.' } })
  const adventure = await made.json()
  const action = await page.request.post(`/api/adventures/${adventure.id}/actions`, { data: { action_type: 'do', content: 'You open the gate.' } })
  expect(action.ok()).toBeTruthy()
  await page.goto(`/#adventure/${adventure.id}`)
  await expect(page.locator('.player-action')).toHaveText('You open the gate.')
})

test('the three primary turn actions fit on a narrow phone without horizontal hunting', async ({ page }) => {
  const made = await page.request.post('/api/adventures', { data: { title: `Phone actions ${Date.now()}`, opening: 'The harbour sleeps.' } })
  const adventure = await made.json()
  await page.goto(`/#adventure/${adventure.id}`)
  for (const width of [360, 390, 430]) {
    await page.setViewportSize({ width, height: 844 })
    for (const name of ['Take a turn', 'Continue', 'Retry']) await expect(page.getByRole('button', { name, exact: true })).toBeInViewport({ ratio: 1 })
  }
})
