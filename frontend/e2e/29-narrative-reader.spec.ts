/// <reference lib="dom" />
import { devices, expect, test, type Locator, type Page } from '@playwright/test'
import type { Story, StoryNode } from '../src/api.ts'

const opening = [
  '## Salt Archive', 'The **signal** fades. Nera turns the dial.',
  '“Wait for the third bell,” Nera said.',
  '<thought>Perhaps the tide is listening.</thought>',
  '<system>The archive is open.</system>', '<item>Salt-stained ledger</item>', '<reward>Brass token ×2</reward>',
  '<discovery>A second dial is hidden under the map.</discovery>',
  '<warning>The lower steps are flooded.</warning>', '<effect>Ward active.</effect>',
  '<mystery>The sender is unknown.</mystery>',
  '<stats>\nPhysical status: Fine\nInventory: ["Smartphone", "Brass token ×2"]\nEquipment:\n  - Canvas coat\n  - Map case\nClass: [REDACTED]\nGold: 0G\nLevel: 1\nEXP: 3/10\nBattle Power: ???\nCompanion:\n  Mood: Alert\n  Signal: Unknown\n</stats>',
  'Gold: a warm colour on the wall, not a statistic.',
  '<stats>\nNone of the dials have labels.\n</stats>',
  '```text\n<stats>\nLevel: 99\n</stats>\n```',
  '<custom-data>Unrecognized payload</custom-data>', '<img src=x onerror="window.narrativeUnsafe = true">',
  '---', '1. Turn the dial\n2. Read the needle',
].join('\n\n')

const node = (id: string, content: string, role: StoryNode['role'] = 'ai'): StoryNode => ({
  id, role, content, action_type: role === 'ai' ? 'continue' : 'do', sibling_index: 0, sibling_ids: [id],
  adventure_id: 'isolated-fixture', parent_id: null, seq: 0, created_at: '2026-01-01T00:00:00Z',
})

const storyRegion = (page: Page) => page.getByRole('region', { name: 'Story passages' })
const latestButton = (page: Page) => page.getByRole('button', { name: 'Jump to latest passage' })
const gap = (reader: Locator) => reader.evaluate((el) => el.scrollHeight - el.clientHeight - el.scrollTop)
const pinned = async (reader: Locator) => expect.poll(() => gap(reader), { timeout: 3500 }).toBeLessThanOrEqual(2)
const settle = (page: Page) => page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))

async function create(page: Page, text: string) {
  const response = await page.request.post('/api/adventures', { data: { title: `Salt Archive ${Date.now()}`, opening: text } })
  expect(response.ok(), await response.text()).toBeTruthy()
  return (await response.json()).id as string
}

async function openStoryTools(page: Page) {
  const tools = page.getByRole('button', { name: 'Story tools', exact: true })
  if (await tools.isVisible()) await tools.click()
}

test.use({ launchOptions: { args: ['--disable-gpu', '--disable-background-networking'] } })
test.beforeEach(async ({ context, baseURL }) => {
  expect(baseURL).toBe(`http://127.0.0.1:${process.env.NEXUS_E2E_UI_PORT ?? 5181}`)
  await context.route('**/*', (route) => new URL(route.request().url()).origin === baseURL ? route.fallback() : route.abort())
})

test('explicit narrator structures style safely without changing the saved source', async ({ page }, info) => {
  const id = await create(page, opening)
  await page.goto(`/#adventure/${id}`)
  const reader = storyRegion(page)
  await expect(reader.getByRole('heading', { name: 'Salt Archive' })).toBeVisible()
  await expect(reader.locator('p strong')).toHaveText('signal')
  await expect(reader.locator('[data-narrative="dialogue"]')).toContainText('third bell')
  for (const kind of ['thought', 'system', 'item', 'reward', 'discovery', 'warning', 'effect', 'mystery']) {
    await expect(reader.locator(`[data-narrative="${kind}"]`)).toHaveCount(1)
  }
  const status = reader.locator('details.narrative-status')
  await expect(status).toHaveCount(1)
  await status.locator('summary').click()
  await expect(status.getByRole('progressbar', { name: 'EXP' })).toHaveAttribute('value', '3')
  await expect(status.getByRole('listitem').filter({ hasText: 'Brass token ×2' })).toBeVisible()
  await expect(status.getByRole('listitem').filter({ hasText: 'Map case' })).toBeVisible()
  await expect(status).toContainText('[REDACTED]')
  await expect(status).toContainText('???')
  await expect(status.locator('dd dt')).toHaveText(['Mood', 'Signal'])
  await expect(reader).toContainText('Gold: a warm colour on the wall, not a statistic.')
  await expect(reader).toContainText(/<stats>\s+None of the dials have labels\.\s+<\/stats>/)
  await expect(reader.locator('pre code')).toContainText('Level: 99')
  await expect(reader).toContainText('<custom-data>Unrecognized payload</custom-data>')
  await expect(reader.locator('img')).toHaveCount(0)
  await expect(reader.locator('hr')).toHaveCount(1)
  await status.scrollIntoViewIfNeeded()
  await page.mouse.move(0, 0)
  await page.screenshot({ path: info.outputPath('midnight-narrative-status.png'), scale: 'css' })

  await reader.getByRole('button', { name: 'Passage actions' }).click()
  await reader.getByRole('button', { name: 'Edit', exact: true }).click()
  await expect(reader.getByRole('textbox', { name: 'Edit passage' })).toHaveValue(opening)
  const archived = await (await page.request.get(`/api/adventures/${id}/export?format=json`)).json()
  expect(archived.messages[0].content).toBe(opening)
})

type StreamInput = { type: string; text?: string; message_id?: string; saved?: boolean; status?: string }
type StreamFixtureWindow = Window & { narrativeEvent?: (event: StreamInput) => void }

async function controlledStream(page: Page, endpoint: string) {
  // A gated browser ReadableStream feeds the real SSE decoder one event at a time.
  // All other fetches use the loopback disposable server. No model is called here.
  await page.addInitScript((url) => {
    const nativeFetch = window.fetch.bind(window)
    window.fetch = (input, init) => {
      if (input !== url || init?.method !== 'POST') return nativeFetch(input, init)
      const encoder = new TextEncoder()
      return Promise.resolve(new Response(new ReadableStream<Uint8Array>({
        start(controller) {
          (window as StreamFixtureWindow).narrativeEvent = (event) => {
            controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`))
            if (event.type === 'done') controller.close()
          }
        },
      }), { headers: { 'Content-Type': 'text/event-stream' } }))
    }
  }, endpoint)
  return async (event: StreamInput) => {
    await expect.poll(() => page.evaluate(() => typeof (window as StreamFixtureWindow).narrativeEvent)).toBe('function')
    await page.evaluate((value) => (window as StreamFixtureWindow).narrativeEvent!(value), event)
  }
}

function longPath() {
  return Array.from({ length: 241 }, (_, index) => node(`fixture-${index}`,
    `Ledger ${index}. The lamps glimmer beneath the vault. Rain pools on the landing.\n\nThe steps lead deeper into the archive.`))
}

async function fixedStory(page: Page, id: string, path: StoryNode[]) {
  const story: Story = { path, head_id: path.at(-1)?.id ?? null, can_redo: false }
  await page.route(`**/api/adventures/${id}/story`, (route) => route.fulfill({ json: story }))
  return story
}

test('long reader follows layout and streaming, pauses on upward scroll and resumes on Jump', async ({ page }, info) => {
  const id = await create(page, 'Unused opening')
  const path = longPath()
  const story = await fixedStory(page, id, path)
  const emit = await controlledStream(page, `/api/adventures/${id}/actions`)
  await page.goto(`/#adventure/${id}`)
  const reader = storyRegion(page)
  const live = page.getByTestId('streaming')
  await expect(reader.locator('#msg-fixture-240')).toContainText('Ledger 240')
  await pinned(reader)

  const startHeight = await reader.evaluate((el) => el.clientHeight)
  const box = page.getByRole('textbox', { name: 'Your action' })
  await box.fill('I reach for the brass dial.\n\nI listen.\n\nI wait for a reply.\n\nI keep my hand steady.')
  await expect.poll(() => reader.evaluate((el) => el.clientHeight)).toBeLessThan(startHeight - 20)
  await pinned(reader)
  await page.getByRole('button', { name: 'Send', exact: true }).click()
  await expect(page.getByRole('button', { name: /Stop/ })).toBeVisible()
  await pinned(reader)

  const action = node('fixture-action', 'I reach for the brass dial.', 'user')
  story.path.push(action)
  story.head_id = action.id
  await emit({ type: 'user_message', message_id: action.id })
  await expect(reader.locator('#msg-fixture-action')).toContainText('brass dial')
  const chunk = (n: number) => (`\n\nThe bell answers. Water slips between the stone blocks. Beat ${n}.`).repeat(12)
  let answer = ''
  for (const n of [1, 2]) {
    const text = chunk(n)
    answer += text
    await emit({ type: 'token', text })
    await expect(live).toContainText(`Beat ${n}.`)
    await pinned(reader)
  }
  const height = await reader.evaluate((el) => el.clientHeight)
  await page.setViewportSize({ width: 1300, height: 645 })
  await expect.poll(() => reader.evaluate((el) => el.clientHeight)).toBeLessThan(height - 100)
  await pinned(reader)
  await page.getByRole('button', { name: 'Details', exact: true }).click()
  await expect(page.getByRole('complementary', { name: 'Adventure details' })).toBeVisible()
  await pinned(reader)

  await reader.hover()
  await page.mouse.wheel(0, -540)
  await expect(latestButton(page)).toBeVisible()
  expect(await gap(reader)).toBeGreaterThan(300)
  const top = await reader.evaluate((el) => el.scrollTop)
  const paused = chunk(3)
  answer += paused
  await emit({ type: 'token', text: paused })
  await expect(live).toContainText('Beat 3.')
  await settle(page)
  expect(Math.abs(await reader.evaluate((el) => el.scrollTop) - top)).toBeLessThanOrEqual(2)
  await latestButton(page).click()
  await pinned(reader)
  const final = '\n\n<stats>\nCharge: 4/8\n</stats>\n\nThe last bell falls silent.'
  answer += final
  await emit({ type: 'token', text: final })
  await expect(live).toContainText('The last bell falls silent.')
  await pinned(reader)
  const saved = node('fixture-saved', answer.trim())
  story.path.push(saved)
  story.head_id = saved.id
  await emit({ type: 'done', status: 'completed', saved: true, message_id: saved.id })
  await expect(live).toBeHidden()
  await expect(reader.locator('#msg-fixture-saved')).toContainText('The last bell falls silent.')
  await pinned(reader)
  const status = reader.locator('#msg-fixture-saved details.narrative-status')
  const collapsedHeight = await reader.evaluate((el) => el.scrollHeight)
  await status.locator('summary').click()
  await expect(status.getByRole('progressbar', { name: 'Charge' })).toHaveAttribute('value', '4')
  await expect.poll(() => reader.evaluate((el) => el.scrollHeight)).toBeGreaterThan(collapsedHeight + 20)
  await pinned(reader)
  await expect(latestButton(page)).toBeHidden()
  await page.screenshot({ path: info.outputPath('long-reader-follow.png'), scale: 'css' })
})

test('historical edit and Retry keep the reader at the same passage', async ({ page }) => {
  const id = await create(page, 'Unused opening')
  const path = longPath()
  const story = await fixedStory(page, id, path)
  const emit = await controlledStream(page, `/api/adventures/${id}/retry`)
  await page.goto(`/#adventure/${id}`)
  const reader = storyRegion(page)
  await expect(reader.locator('#msg-fixture-240')).toContainText('Ledger 240')
  await pinned(reader)
  await reader.hover()
  await page.mouse.wheel(0, -2000)
  await expect(latestButton(page)).toBeVisible()
  await expect.poll(() => gap(reader)).toBeGreaterThan(1400)
  // Select a passage already painted after real wheel input. A giant
  // scrollIntoView would measure offscreen intrinsic placeholders first.
  await settle(page)
  const visibleId = await reader.evaluate((el) => {
    const { top, left, width } = el.getBoundingClientRect()
    return document.elementsFromPoint(left + width / 2, top + 190)
      .map((element) => element.closest('.message-item')?.id).find(Boolean)
  })
  expect(visibleId).toBeTruthy()
  const passage = reader.locator(`#${visibleId}`)
  const historical = path.find((entry) => `msg-${entry.id}` === visibleId)!
  await page.route(`**/api/adventures/${id}/messages/${historical.id}`, async (route) => {
    historical.content = route.request().postDataJSON().content
    await route.fulfill({ json: story })
  })
  const relativeTop = () => passage.evaluate((el) => el.getBoundingClientRect().top - el.closest('.story-scroller')!.getBoundingClientRect().top)
  await passage.getByRole('button', { name: 'Passage actions' }).click()
  await passage.getByRole('button', { name: 'Edit', exact: true }).click()
  const revision = 'Ledger revised. The lamp is blue.\n\nThe stairs are dry.\n\nThe bell is quiet.'
  await passage.getByRole('textbox', { name: 'Edit passage' }).fill(revision)
  await settle(page)
  // Measure after Playwright's actionability scrolling for the edit controls.
  const previousTop = await relativeTop()
  await page.keyboard.press('Control+Enter')
  await expect(passage).toContainText('Ledger revised.')
  await settle(page)
  await expect(latestButton(page)).toBeVisible()
  expect(Math.abs(await relativeTop() - previousTop)).toBeLessThanOrEqual(3)

  await page.getByRole('button', { name: 'Retry', exact: true }).click()
  await emit({ type: 'token', text: 'An alternate bell tolls.' })
  await expect(page.getByTestId('streaming')).toContainText('An alternate bell tolls.')
  const saved = node('fixture-retry', 'An alternate bell tolls.')
  story.path.splice(-1, 1, saved)
  story.head_id = saved.id
  await emit({ type: 'done', status: 'completed', saved: true, message_id: saved.id })
  await expect(reader.locator('#msg-fixture-retry')).toContainText('An alternate bell tolls.')
  await expect(latestButton(page)).toBeVisible()
  expect(Math.abs(await relativeTop() - previousTop)).toBeLessThanOrEqual(3)
})

test('passage typeface presets override reading settings only when selected', async ({ page }) => {
  test.setTimeout(15_000)
  const id = await create(page, 'The ink dries overnight.')
  await page.addInitScript(() => {
    if (!localStorage.getItem('nexus-reading-preferences-v1')) {
      localStorage.setItem('nexus-reading-preferences-v1', JSON.stringify({ face: 'sans', spacing: 'airy', width: 'narrow', tone: 'midnight', accent: 'blue' }))
    }
  })
  await page.goto(`/#adventure/${id}`)
  const prose = storyRegion(page).locator('.prose-story')
  await expect(prose).toHaveCSS('font-family', /Segoe UI/)
  await expect(prose).toHaveCSS('line-height', '40px')
  await openStoryTools(page)
  const typeface = page.getByLabel('Passage typeface')
  await expect(typeface).toBeVisible({ timeout: 4000 })
  await expect(typeface.locator('option')).toHaveText(['Reading settings', 'Literary', 'Modern', 'Classic', 'System'])
  await typeface.selectOption('classic')
  await expect(prose).toHaveCSS('font-family', /Georgia/)
  await page.reload()
  await expect(prose).toHaveCSS('font-family', /Georgia/)
  await openStoryTools(page)
  await typeface.selectOption('inherit')
  await expect(prose).toHaveCSS('font-family', /Segoe UI/)
})

test.describe('phone', () => {
  const { deviceScaleFactor, hasTouch, isMobile, userAgent } = devices['Pixel 7']
  test.use({ viewport: { width: 390, height: 844 }, deviceScaleFactor, hasTouch, isMobile, userAgent })

  test('legacy status fits Midnight Black at mobile reading size', async ({ page }, info) => {
    const id = await create(page, 'The night guard checks the ledger.\n\n<stats>\nInventory: ["Copper key", "A very long item description with spaces"]\nClass: [REDACTED]\nEXP: 0/10\n')
    await page.goto(`/#adventure/${id}`)
    const reader = storyRegion(page)
    const status = reader.locator('details.narrative-status')
    await status.locator('summary').tap()
    await expect(status.getByRole('listitem').filter({ hasText: 'Copper key' })).toBeVisible()
    await expect(status.getByRole('progressbar', { name: 'EXP' })).toHaveAttribute('value', '0')
    expect(await reader.evaluate((el) => el.scrollWidth)).toBe(await reader.evaluate((el) => el.clientWidth))
    await page.screenshot({ path: info.outputPath('phone-midnight-status.png'), scale: 'css' })
  })
})
