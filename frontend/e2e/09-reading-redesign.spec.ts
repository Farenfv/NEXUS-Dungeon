/// <reference lib="dom" />
import { devices, expect, test } from '@playwright/test'
import { takeTurn } from './helpers.ts'

// Isolated fake backend only. Parent runs browser integration on reserved ports.
test.use({ ...devices['Pixel 7'], viewport: { width: 390, height: 844 } })

test('reading tools, contextual passage editing, details fields and compact composer', async ({ page, baseURL }) => {
  expect(baseURL).toBe(`http://127.0.0.1:${process.env.NEXUS_E2E_UI_PORT ?? 5181}`)
  const models = await page.request.get('/api/models')
  expect((await models.json()).models).toEqual(['fake-model'])
  const scenarioResponse = await page.request.post('/api/scenarios', { data: {
    title: 'Reading regression - quiet harbour', description: 'Synthetic reading test.', mode: 'adventure',
    opening: 'A lantern glows beside the quiet harbour. A small boat waits at the pier.',
    tags: 'synthetic', characters: [], world_entries: [],
  } })
  expect(scenarioResponse.ok()).toBeTruthy()
  const scenario = await scenarioResponse.json()
  const started = await page.request.post(`/api/scenarios/${scenario.id}/start`, { data: {} })
  expect(started.ok()).toBeTruthy()
  const adventure = await started.json()
  await page.goto('/')
  await page.getByRole('button', { name: 'Open navigation', exact: true }).click()
  await page.locator('#app-navigation nav').getByText(adventure.title, { exact: true }).click()
  const passage = page.locator('[id^="msg-"]').first()
  await expect(passage).toContainText('quiet harbour')

  const tools = page.getByRole('button', { name: 'Story tools', exact: true })
  await expect(tools).toHaveAttribute('aria-expanded', 'false')
  await tools.click()
  await expect(page.getByRole('button', { name: /Undo/ })).toBeVisible()
  await page.getByLabel('Story text size').selectOption('22')
  expect(await page.evaluate(() => localStorage.getItem('nexus-story-size'))).toBe('22')
  await page.getByText('⇩ Export', { exact: true }).click()
  await expect(page.getByRole('menuitem', { name: /Full archive/ })).toHaveAttribute('href', new RegExp(`/adventures/${adventure.id}/export`))
  await page.keyboard.press('Escape')
  await expect(page.getByRole('menuitem', { name: /Full archive/ })).toBeHidden()
  await page.keyboard.press('Escape')
  await expect(tools).toBeFocused()
  await expect(tools).toHaveAttribute('aria-expanded', 'false')

  await expect(passage.getByRole('button', { name: /Erase from here/ })).toBeHidden()
  await passage.getByRole('button', { name: 'Passage actions', exact: true }).click()
  await passage.getByRole('button', { name: /Edit/ }).click()
  await passage.getByLabel('Edit passage').fill('The harbour is peaceful, edited by hand.')
  await passage.getByRole('button', { name: /Save/ }).click()
  await expect(passage).toContainText('edited by hand')

  await page.getByRole('button', { name: /Details/ }).click()
  const panel = page.getByRole('complementary', { name: 'Adventure details' })
  await expect(panel.getByRole('heading', { name: 'Adventure details', exact: true })).toBeVisible()
  await panel.getByLabel('Plot essentials', { exact: true }).fill('The harbour is safe.')
  await panel.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(panel.getByRole('status')).toContainText('Saved')
  await panel.getByRole('button', { name: 'gallery', exact: true }).click()
  await expect(panel.getByLabel('Image prompt', { exact: true })).toBeVisible()
  await panel.getByRole('button', { name: 'Close panel', exact: true }).click()
  await expect(panel).toHaveCount(0)

  await takeTurn(page)
  await page.getByRole('radio', { name: 'Story', exact: true }).click()
  const input = page.getByLabel('Your next passage')
  await input.fill('I step onto the pier.\nThe boat rocks gently.')
  await page.setViewportSize({ width: 844, height: 250 })
  // Measure before Playwright can scroll a clipped target into view.
  const boxes = await page.evaluate(() => [...document.querySelectorAll('.game-composer textarea, .game-composer [role="radio"], .game-composer .composer-submit')].map((el) => {
    const { x, y, right, bottom, width, height } = el.getBoundingClientRect()
    return { x, y, right, bottom, width, height }
  }))
  expect(boxes).toHaveLength(6) // entry, Do/Say/Story/Ask and Send
  for (const box of boxes) {
    expect(box.x).toBeGreaterThanOrEqual(0)
    expect(box.y).toBeGreaterThanOrEqual(0)
    expect(box.right).toBeLessThanOrEqual(845)
    expect(box.bottom).toBeLessThanOrEqual(251)
    expect(box.height).toBeGreaterThanOrEqual(44)
  }
  await page.getByRole('button', { name: 'Send', exact: true }).click()
  const stop = page.getByRole('button', { name: /■ Stop/ })
  await expect(stop).toBeVisible()
  const stopBox = await stop.boundingBox()
  expect(stopBox!.y + stopBox!.height).toBeLessThanOrEqual(251)
  await stop.click()
  await expect(stop).toHaveCount(0)
  const saved = await page.request.get(`/api/adventures/${adventure.id}`)
  expect((await saved.json()).plot_essentials).toBe('The harbour is safe.')
})

test('gallery prompt reuse and modal illustration controls keep focus and avoid GPU requests', async ({ page, baseURL }) => {
  expect(baseURL).toBe(`http://127.0.0.1:${process.env.NEXUS_E2E_UI_PORT ?? 5181}`)
  const models = await page.request.get('/api/models')
  expect((await models.json()).models).toEqual(['fake-model'])
  const created = await page.request.post('/api/adventures', { data: { title: 'Reading gallery regression', mode: 'adventure' } })
  expect(created.ok()).toBeTruthy()
  const adventure = await created.json()
  const job = { id: 'reading-image', adventure_id: adventure.id, kind: 'custom', message_id: null, character_id: null, user_prompt: 'A quiet harbour', prompt: 'A small boat beside a quiet harbour', width: 1024, height: 1024, seed: 7, status: 'done', error: '', nsfw: false, seconds: 1, created_at: '' }
  await page.route('**/api/adventures/*/images', async (route) => {
    expect(route.request().method(), 'this test must not create image jobs').toBe('GET')
    await route.fulfill({ json: [job] })
  })
  await page.route('**/api/images/reading-image/file', (route) => route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="64" fill="#22261f"/></svg>' }))
  await page.goto('/')
  await page.getByRole('button', { name: 'Open navigation', exact: true }).click()
  await page.locator('#app-navigation nav').getByText(adventure.title, { exact: true }).click()
  await page.getByRole('button', { name: /Details/ }).click()
  const panel = page.getByRole('complementary', { name: 'Adventure details' })
  await panel.getByRole('button', { name: 'gallery', exact: true }).click()
  await panel.getByText('Prompt details', { exact: true }).click()
  await panel.getByRole('button', { name: 'Edit as new image' }).click()
  await expect(panel.getByLabel('Image prompt', { exact: true })).toHaveValue(job.prompt)
  await expect(panel.getByLabel('Image prompt', { exact: true })).toBeFocused()
  const thumb = panel.getByRole('button', { name: `Open illustration: ${job.prompt}`, exact: true })
  await thumb.click()
  const lightbox = page.getByRole('dialog', { name: 'Story illustration', exact: true })
  await expect(lightbox).toBeVisible()
  await expect(lightbox.getByRole('button', { name: 'Close illustration', exact: true })).toBeFocused()
  await page.setViewportSize({ width: 844, height: 250 })
  await expect(lightbox.getByRole('button', { name: 'Close illustration', exact: true })).toBeInViewport({ ratio: 1 })
  await expect(lightbox.getByRole('button', { name: /Same prompt/ })).toBeInViewport({ ratio: 1 })
  await page.keyboard.press('Escape')
  await expect(lightbox).toHaveCount(0)
  await expect(thumb).toBeFocused()
  await expect(panel).toBeVisible()
})
