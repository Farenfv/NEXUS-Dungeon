/// <reference lib="dom" />
import { devices, expect, test, type Page } from '@playwright/test'

const opening = 'At low tide, the causeway appeared a stone at a time. Mara waited beside the last lantern, watching its reflection break into pieces.\n\nBeyond the harbour, a bell rang once. Nobody on the quay moved until the echo had gone. A folded letter lay on the wall between you, its seal softened by the salt air.\n\n“The road will hold for another hour,” Mara said. “Less if the wind turns.”'

async function makeStory(page: Page, title: string, description = '') {
  expect((await (await page.request.get('/api/models')).json()).models).toEqual(['fake-model'])
  const created = await page.request.post('/api/adventures', { data: { title, description, opening, mode: 'adventure' } })
  expect(created.ok()).toBeTruthy()
  return (await created.json()) as { id: string; title: string }
}

function readerSettings(page: Page) {
  return page.getByRole('dialog', { name: 'Settings' })
}

async function openReadingSettings(page: Page) {
  await page.getByRole('button', { name: /Settings/ }).filter({ visible: true }).first().click()
  const settings = readerSettings(page)
  await settings.getByRole('button', { name: 'Reading', exact: true }).click({ timeout: 5_000 })
  return settings
}

test('reading preferences restyle the preview and actual prose, persist across reload, and can be reset', async ({ page }, info) => {
  const story = await makeStory(page, 'The Last Lantern', 'A letter, a failing light, and one hour to cross the causeway.')
  await page.goto('/#library')
  await expect(page.getByRole('region', { name: 'Continue reading' })).toContainText(story.title)
  await page.screenshot({ path: info.outputPath('desktop-library.png') })
  await page.goto(`/#adventure/${story.id}`)
  const passage = page.locator('.message-item .prose-story').first()
  const canvas = page.locator('.story-scroller')
  const measure = page.locator('.story-pages')
  await expect(passage).toContainText('At low tide')
  await page.screenshot({ path: info.outputPath('desktop-reader.png') })
  const defaults = {
    font: await passage.evaluate((el) => getComputedStyle(el).fontFamily),
    leading: await passage.evaluate((el) => getComputedStyle(el).lineHeight),
    width: await measure.evaluate((el) => el.getBoundingClientRect().width),
    tone: await canvas.evaluate((el) => getComputedStyle(el).backgroundColor),
  }
  const settings = await openReadingSettings(page)
  const preview = settings.getByLabel('Reading preview', { exact: true })
  await settings.getByLabel('Typeface').selectOption('sans')
  await settings.getByLabel('Line spacing').selectOption('airy')
  await settings.getByLabel('Page width').selectOption('narrow')
  await settings.getByLabel('Page tone').selectOption('dusk')
  await expect(preview.locator('.prose-story')).toHaveCSS('font-family', /Segoe UI/)
  await expect(passage).toHaveCSS('font-family', /Segoe UI/)
  expect(parseFloat(await passage.evaluate((el) => getComputedStyle(el).lineHeight))).toBeGreaterThan(parseFloat(defaults.leading))
  expect(await measure.evaluate((el) => el.getBoundingClientRect().width)).toBeLessThan(defaults.width)
  expect(await canvas.evaluate((el) => getComputedStyle(el).backgroundColor)).not.toEqual(defaults.tone)
  await settings.getByRole('button', { name: 'Done', exact: true }).click()
  await page.reload()
  await expect(passage).toHaveCSS('font-family', /Segoe UI/)
  await openReadingSettings(page)
  await expect(settings.getByLabel('Page tone')).toHaveValue('dusk')
  await expect(settings.getByLabel('Page width')).toHaveValue('narrow')
  await expect(settings.getByLabel('Line spacing')).toHaveValue('airy')
  await page.screenshot({ path: info.outputPath('reading-settings.png') })
  await settings.getByRole('button', { name: 'Reset reading preferences' }).click()
  await settings.getByRole('button', { name: 'Done', exact: true }).click()
  await expect(passage).toHaveCSS('font-family', defaults.font)
  await expect(passage).toHaveCSS('line-height', defaults.leading)
  await expect(canvas).toHaveCSS('background-color', defaults.tone)
})

test('cast and world indexes filter real entries without discarding an open draft', async ({ page }, info) => {
  const story = await makeStory(page, 'Harbour Notes')
  const base = `/api/adventures/${story.id}`
  for (const name of ['Mara Vale', 'Quill the Ferryman']) {
    expect((await page.request.post(`${base}/characters`, { data: { name, description: 'A familiar face at the harbour.' } })).ok()).toBeTruthy()
  }
  for (const name of ['The Causeway', 'The Lantern Guild']) {
    expect((await page.request.post(`${base}/world`, { data: { name, content: 'A landmark recorded by the harbour watch.' } })).ok()).toBeTruthy()
  }
  await page.goto(`/#adventure/${story.id}`)
  await page.getByRole('button', { name: 'Details', exact: true }).click()
  const panel = page.getByRole('complementary', { name: 'Adventure details' })
  await panel.getByRole('button', { name: 'characters', exact: true }).click()
  const castSearch = panel.getByLabel('Search characters')
  await expect(panel.getByRole('button', { name: /Quill/ })).toBeVisible()
  await page.screenshot({ path: info.outputPath('desktop-cast.png') })
  await castSearch.fill('mara', { timeout: 5_000 })
  const mara = panel.getByRole('button', { name: /Mara Vale/ })
  await expect(panel.getByRole('button', { name: /Quill/ })).toBeHidden()
  await mara.click()
  await panel.getByLabel('Name', { exact: true }).fill('Mara of the Lantern')
  await castSearch.fill('quill')
  await expect(mara).toBeHidden()
  await expect(panel.getByRole('button', { name: /Quill/ })).toBeVisible()
  await castSearch.fill('mara')
  await expect(panel.getByLabel('Name', { exact: true })).toHaveValue('Mara of the Lantern')
  await panel.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(panel.getByRole('button', { name: /Mara of the Lantern/ })).toBeVisible()
  await panel.getByRole('button', { name: 'world', exact: true }).click()
  await panel.getByLabel('Search world entries').fill('causeway')
  await expect(panel.getByRole('button', { name: /The Causeway/ })).toBeVisible()
  await expect(panel.getByRole('button', { name: /The Lantern Guild/ })).toBeHidden()
  await page.screenshot({ path: info.outputPath('desktop-world.png') })
  await panel.getByRole('button', { name: 'memory', exact: true }).click()
  await panel.getByLabel('Search the whole story').fill('causeway')
  await panel.getByRole('button', { name: 'Search', exact: true }).click()
  await expect(panel.locator('.memory-hit').first()).toContainText('causeway')
  await page.screenshot({ path: info.outputPath('desktop-memory.png') })
  await panel.locator('.memory-hit').first().click()
  await expect(page.locator('.message-item').first()).toHaveClass(/passage-highlight/)
})

test.describe('touch reading room', () => {
  const { viewport, deviceScaleFactor, hasTouch, isMobile, userAgent } = devices['Pixel 7']
  test.use({ viewport: { ...viewport, width: 390, height: 844 }, deviceScaleFactor, hasTouch, isMobile, userAgent })

  test('all four modes and the Ask submit fit in simulated keyboard space', async ({ page }, info) => {
    const story = await makeStory(page, 'A Harbour at Low Tide')
    await page.goto(`/#adventure/${story.id}`)
    await expect(page.locator('.prose-story').first()).toContainText('At low tide')
    await expect.poll(() => page.evaluate(() => matchMedia('(pointer: coarse)').matches)).toBe(true)
    await page.screenshot({ path: info.outputPath('phone-reader.png') })
    await page.getByRole('button', { name: 'Take a turn', exact: true }).tap()
    await page.getByRole('radio', { name: 'Ask', exact: true }).tap()
    await page.locator('.game-composer textarea').fill('What did Mara say about the causeway?')
    await page.screenshot({ path: info.outputPath('phone-composer.png') })
    await page.setViewportSize({ width: 844, height: 250 })
    const controls = await page.locator('.game-composer :is([role="radio"], textarea, .composer-submit)').evaluateAll((items) => items.map((item) => {
      const { x, y, right, bottom, height } = item.getBoundingClientRect()
      return { x, y, right, bottom, height }
    }))
    expect(controls).toHaveLength(6)
    for (const control of controls) {
      expect(control.x).toBeGreaterThanOrEqual(0)
      expect(control.y).toBeGreaterThanOrEqual(0)
      expect(control.right).toBeLessThanOrEqual(844)
      expect(control.bottom).toBeLessThanOrEqual(250)
      expect(control.height).toBeGreaterThanOrEqual(44)
    }
    await page.screenshot({ path: info.outputPath('phone-keyboard-space.png') })
  })
})
