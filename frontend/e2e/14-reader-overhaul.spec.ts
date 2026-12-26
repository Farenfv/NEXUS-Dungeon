/// <reference lib="dom" />
import { devices, expect, test, type Page } from '@playwright/test'
import { drawer, takeTurn } from './helpers.ts'

test.use({ ...devices['Pixel 7'], viewport: { width: 390, height: 844 } })
test.setTimeout(35_000)

async function createReader(page: Page, title: string, opening = 'The harbour is quiet. A lantern burns beside the last boat.') {
  const models = await page.request.get('/api/models')
  expect((await models.json()).models, 'isolated fake-model server only').toEqual(['fake-model'])
  const response = await page.request.post('/api/adventures', { data: { title: `Reader ${title} ${Date.now()}`, mode: 'adventure', opening } })
  expect(response.ok()).toBeTruthy()
  return await response.json() as { id: string; title: string }
}

async function openReader(page: Page, adventure: { id: string; title: string }) {
  await page.goto(`/#adventure/${encodeURIComponent(adventure.id)}`)
  await expect(page.locator('.game-toolbar')).toContainText(adventure.title)
  await expect(page.getByRole('region', { name: 'Story passages' })).toBeVisible()
}

const input = (page: Page) => page.locator('.game-composer textarea')
const sse = (...events: object[]) => events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join('')

test('calm serif reader has compact tools and an explicit take-a-turn flow in portrait and keyboard space', async ({ page }) => {
  const adventure = await createReader(page, 'geometry')
  await openReader(page, adventure)
  await expect(page.getByRole('button', { name: 'Take a turn', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Continue', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: /Retry/ })).toBeVisible()
  const reading = await page.locator('.prose-story').first().evaluate((el) => ({ font: getComputedStyle(el).fontFamily, size: getComputedStyle(el).fontSize, line: parseFloat(getComputedStyle(el).lineHeight), bg: getComputedStyle(document.querySelector('.game-layout')!).backgroundColor }))
  expect(reading.size).toBe('20px')
  expect(reading.font).toMatch(/Georgia|Iowan|serif/i)
  expect(reading.line).toBeGreaterThanOrEqual(34)
  expect(reading.bg).toBe('rgb(8, 9, 13)')
  // Portrait intentionally gives the title its own line. Keep the toolbar
  // bounded without forcing titles back into the crowded strip of buttons.
  const toolbar = page.locator('.game-toolbar')
  expect((await toolbar.boundingBox())!.height).toBeLessThanOrEqual(104)
  await expect(toolbar.getByRole('heading', { name: adventure.title, exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Take a turn', exact: true }).click()
  await expect(input(page)).toBeFocused()
  await page.getByRole('radio', { name: 'Say', exact: true }).click()
  await input(page).fill('Hello, boat keeper.')
  await input(page).press('Enter')
  await expect(input(page)).toHaveValue('Hello, boat keeper.\n')
  for (const viewport of [{ width: 390, height: 480 }, { width: 844, height: 250 }]) {
    await page.setViewportSize(viewport)
    if (viewport.width === 844) await expect.poll(async () => (await toolbar.boundingBox())!.height).toBeLessThanOrEqual(68)
    await expect.poll(async () => page.locator('.game-composer').evaluate((el) => el.getBoundingClientRect().bottom)).toBeLessThanOrEqual(viewport.height + 1)
    for (const selector of ['textarea', '.composer-submit', '[role="radio"]']) {
      const boxes = await page.locator(`.game-composer ${selector}`).evaluateAll((els) => els.map((el) => { const r = el.getBoundingClientRect(); return { x: r.x, y: r.y, right: r.right, bottom: r.bottom, height: r.height } }))
      for (const box of boxes) {
        expect(box.x).toBeGreaterThanOrEqual(0)
        expect(box.y).toBeGreaterThanOrEqual(0)
        expect(box.right).toBeLessThanOrEqual(viewport.width + 1)
        expect(box.bottom).toBeLessThanOrEqual(viewport.height + 1)
        expect(box.height).toBeGreaterThanOrEqual(44)
      }
    }
  }
})

test('unsent text and its action mode persist independently for each adventure', async ({ page }) => {
  const first = await createReader(page, 'first draft')
  const second = await createReader(page, 'second draft')
  await openReader(page, first)
  await takeTurn(page)
  await page.getByRole('radio', { name: 'Say', exact: true }).click()
  await input(page).fill('First unsent line.\nA second line.')
  await openReader(page, second)
  await takeTurn(page)
  await expect(input(page)).toHaveValue('')
  await page.getByRole('radio', { name: 'Story', exact: true }).click()
  await input(page).fill('A different unfinished passage.')
  await openReader(page, first)
  await expect(input(page)).toHaveValue('First unsent line.\nA second line.')
  await expect(page.getByRole('radio', { name: 'Say', exact: true })).toHaveAttribute('aria-checked', 'true')
  await openReader(page, second)
  await expect(input(page)).toHaveValue('A different unfinished passage.')
  await expect(page.getByRole('radio', { name: 'Story', exact: true })).toHaveAttribute('aria-checked', 'true')
})

test('a rejected turn keeps the unsent text ready to retry without a duplicate request', async ({ page }) => {
  const adventure = await createReader(page, 'failed draft')
  let requests = 0
  await page.route(`**/api/adventures/${adventure.id}/actions`, async (route) => {
    requests++
    await route.fulfill({ status: 503, json: { detail: 'Narrator unavailable. Try again.' } })
  })
  await openReader(page, adventure)
  await takeTurn(page)
  await input(page).fill('Wait beside the lantern.\nKeep this text.')
  await page.getByRole('button', { name: 'Send', exact: true }).evaluate((el) => { (el as HTMLButtonElement).click(); (el as HTMLButtonElement).click() })
  await expect(page.getByRole('alert')).toContainText('Narrator unavailable')
  await expect(input(page)).toHaveValue('Wait beside the lantern.\nKeep this text.')
  expect(requests).toBe(1)
  await openReader(page, adventure)
  await expect(input(page)).toHaveValue('Wait beside the lantern.\nKeep this text.')
})

test('scrolling back exposes an accessible latest-passage control without pulling the reader down', async ({ page }) => {
  const opening = Array.from({ length: 32 }, (_, i) => `Passage ${i + 1}. The lantern casts a patient light across the harbour. Nothing disturbs the water.`).join('\n\n')
  const adventure = await createReader(page, 'scroll', opening)
  await openReader(page, adventure)
  await expect(page.locator('.prose-story').first()).toContainText('Passage 32.')
  const reader = page.getByRole('region', { name: 'Story passages' })
  await expect.poll(() => reader.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeGreaterThan(100)
  await reader.evaluate((el) => { el.scrollTop = 0; el.dispatchEvent(new Event('scroll')) })
  const latest = page.getByRole('button', { name: 'Jump to latest passage', exact: true })
  await expect(latest).toBeVisible()
  await page.getByRole('button', { name: /Details/ }).click()
  await page.getByRole('button', { name: 'Close panel', exact: true }).click()
  expect(await reader.evaluate((el) => el.scrollTop)).toBeLessThan(10)
  await latest.click()
  await expect(latest).toBeHidden()
  await expect.poll(() => reader.evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeLessThan(3)
})

test('done quality warns about partial text with actionable Continue rather than claiming completion', async ({ page }) => {
  const adventure = await createReader(page, 'quality')
  let calls = 0
  await page.route(`**/api/adventures/${adventure.id}/actions`, async (route) => {
    calls++
    await route.fulfill({ contentType: 'text/event-stream', body: sse({ type: 'token', text: 'A lantern sways above the' }, { type: 'done', message_id: null, stopped: false, finish_reason: 'length', quality: { status: 'truncated', tail_issue: 'unfinished_sentence' } }) })
  })
  await openReader(page, adventure)
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  const note = page.getByRole('status').filter({ hasText: /partial response/i })
  await expect(note).toBeVisible()
  await expect(note).toContainText(/Continue/)
  await expect(note).not.toContainText(/response complete/i)
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await expect.poll(() => calls).toBe(2)
})

test('leaving an active narrator stops and persists its partial reply before retiring the stream', async ({ page }) => {
  const adventure = await createReader(page, 'cleanup')
  await openReader(page, adventure)
  await takeTurn(page)
  await input(page).fill('Watch the lantern.')
  await page.getByRole('button', { name: 'Send', exact: true }).click()
  await expect(page.getByTestId('streaming')).toContainText('[Reply')
  const stopped = page.waitForRequest((request) => request.method() === 'POST' && request.url().endsWith(`/adventures/${adventure.id}/stop`), { timeout: 6000 })
  await drawer(page, 'Your library')
  await stopped
  await expect.poll(async () => {
    const story = await (await page.request.get(`/api/adventures/${adventure.id}/story`)).json()
    return story.path.at(-1)?.content ?? ''
  }).toContain('[Reply')
  await openReader(page, adventure)
  await takeTurn(page)
  await expect(input(page)).toHaveValue('')
  await expect(page.locator('[id^="msg-"]').last()).toContainText('[Reply')
})
