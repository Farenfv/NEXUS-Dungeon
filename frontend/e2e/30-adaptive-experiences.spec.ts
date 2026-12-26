import { expect, test } from '@playwright/test'

const suiteURL = `http://127.0.0.1:${process.env.NEXUS_E2E_UI_PORT ?? 5181}`
test.use({ launchOptions: { args: ['--disable-gpu', '--disable-background-networking'] } })
test.beforeEach(async ({ context, baseURL }) => {
  expect(baseURL).toBe(suiteURL)
  await context.route('**/*', (route) => new URL(route.request().url()).origin === suiteURL ? route.fallback() : route.abort())
})

test('scenario experience persists, start can override it, and a saved story can change and reset', async ({ page }) => {
  const title = `Lantern Road ${Date.now()}`
  const opening = 'The lantern marks the north road.'
  await page.goto('/#scenarios')
  await page.getByRole('button', { name: 'New scenario' }).click()
  let dialog = page.getByRole('dialog')
  await dialog.getByRole('textbox', { name: 'Title', exact: true }).fill(title)
  await dialog.getByRole('textbox', { name: 'Opening passage', exact: true }).fill(opening)
  await dialog.getByLabel('Experience', { exact: true }).selectOption('world_simulation')
  await dialog.getByRole('button', { name: 'Save scenario' }).click()
  await page.getByRole('button', { name: new RegExp(title) }).click()
  dialog = page.getByRole('dialog')
  await expect(dialog.getByLabel('Starting experience')).toHaveValue('inherit')
  await dialog.getByLabel('Starting experience').selectOption('character_roleplay')
  await dialog.getByRole('button', { name: 'Play' }).click()
  const toolbar = page.locator('.game-toolbar')
  await expect(toolbar).toContainText('Character Roleplay')
  await expect(page.getByRole('region', { name: 'Story passages' })).toContainText(opening)
  const id = decodeURIComponent(new URL(page.url()).hash.split('/')[1])
  const settings = async () => {
    await toolbar.getByRole('button', { name: 'Details', exact: true }).click()
    await page.getByRole('button', { name: 'settings', exact: true }).click()
    return page.getByRole('complementary', { name: 'Adventure details' })
  }
  let panel = await settings()
  await panel.getByLabel('Experience', { exact: true }).selectOption('story_cowriting')
  await panel.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(toolbar).toContainText('Story Co-writing')
  await page.reload()
  await expect(toolbar).toContainText('Story Co-writing')
  panel = await settings()
  await panel.getByLabel('Experience', { exact: true }).selectOption('auto')
  await panel.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(toolbar).toContainText('Standard Adventure')
  const adventures = await (await page.request.get('/api/adventures')).json()
  expect(adventures.find((a: { id: string }) => a.id === id)).toMatchObject({ experience: null, effective_experience: 'standard_adventure' })
  const scenarios = await (await page.request.get('/api/scenarios')).json()
  expect(scenarios.find((s: { title: string }) => s.title === title)).toMatchObject({ experience: 'world_simulation' })
})


async function seed(page: import('@playwright/test').Page, data: Record<string, unknown>) {
  const res = await page.request.post('/api/adventures', { data })
  expect(res.ok(), await res.text()).toBeTruthy()
  const a = await res.json()
  const url = `/api/adventures/${a.id}`
  await page.request.patch(url, { data: { track_state: false, auto_summarize: false } })
  return { ...a, url } as { id: string; head_id: string; url: string }
}

async function withState(page: import('@playwright/test').Page, url: string, data: Record<string, unknown>) {
  const res = await page.request.put(`${url}/state`, { data })
  expect(res.ok(), await res.text()).toBeTruthy()
}

test('one adventure opens five primary workspaces without opening a dialog', async ({ page }, info) => {
  await page.setViewportSize({ width: 1234, height: 811 })
  const opening = 'The old milepost leans into the wind. Mara studies a map scored with rain.\n\n“Take the north road,” Mara says.\n\nBeyond the treeline, a brief light flickers from the signal tower.'
  const a = await seed(page, { title: 'North road field journal', opening, model_name: 'fake-model' })
  expect((await page.request.post(`${a.url}/characters`, { data: { name: 'Mara', description: 'The guide.' } })).ok()).toBeTruthy()
  expect((await page.request.post(`${a.url}/characters`, { data: { name: 'Vale', is_player: true, description: 'A traveler following the old mileposts.' } })).ok()).toBeTruthy()
  await withState(page, a.url, { time: 'Day 2', location: 'North road', factions: { 'Lantern Guild': 'Guards the pass' }, events: ['The eastern road is closed.'], present: ['Mara'], quests: ['Find the signal tower'], relationships: { Mara: 'Agreed to guide you through the pass.' }, threads: ['Who lit the tower after closing the eastern road?'] })
  const before = await (await page.request.get(`${a.url}/story`)).json()
  for (const mode of ['standard_adventure', 'rpg_adventure', 'character_roleplay', 'story_cowriting', 'world_simulation']) {
    expect((await page.request.patch(a.url, { data: { experience: mode } })).ok()).toBeTruthy()
    await page.goto(`/#adventure/${a.id}`)
    await page.reload()
    const main = page.getByRole('region', { name: 'Story passages' })
    if (mode === 'story_cowriting') {
      await expect(page.getByRole('region', { name: 'Writing studio', exact: true })).toBeVisible()
      await expect(page.getByRole('textbox', { name: 'Scene text' })).toHaveValue(opening)
      await expect(main).not.toBeVisible()
    } else if (mode === 'world_simulation') {
      await expect(page.getByRole('region', { name: 'World dashboard', exact: true })).toBeVisible()
      await expect(page.getByRole('heading', { name: 'World developments' })).toBeVisible()
      await expect(page.getByText('The eastern road is closed.', { exact: true })).toBeVisible()
      await page.getByRole('button', { name: 'Factions', exact: true }).click()
      await expect(page.getByText('Lantern Guild', { exact: true })).toBeVisible()
      await page.getByRole('button', { name: 'Overview', exact: true }).click()
      await expect(main).not.toBeVisible()
    } else {
      await expect(main).toBeVisible()
      if (mode === 'standard_adventure') await expect(page.getByRole('complementary', { name: 'Character sheet' })).not.toBeVisible()
      if (mode === 'rpg_adventure') {
        await expect(page.getByRole('complementary', { name: 'Character sheet' })).toBeVisible()
        await expect(page.getByRole('heading', { name: 'Active objective', exact: true })).toBeVisible()
        await expect(page.getByText('Find the signal tower', { exact: true }).first()).toBeVisible()
      }
      if (mode === 'character_roleplay') {
        const cast = page.getByRole('complementary', { name: 'Cast', exact: true })
        await expect(cast).toBeVisible()
        await cast.getByRole('button', { name: /Mara/ }).click()
        await expect(page.getByRole('textbox', { name: 'Your dialogue' })).toBeVisible()
      }
    }
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await page.screenshot({ path: info.outputPath(`${mode}.png`), scale: 'css' })
    expect((await (await page.request.get(`${a.url}/story`)).json()).path).toEqual(before.path)
  }
})

test('an RPG resource can be set up, spent, undone and reopened from the character sheet', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const opening = 'The ranger finds a sealed bundle of candles.'
  const a = await seed(page, { title: 'A lamp in the woods', opening, experience: 'rpg_adventure' })
  await page.goto(`/#adventure/${a.id}`)
  const sheet = page.getByRole('complementary', { name: 'Character sheet' })
  await sheet.getByRole('button', { name: 'Set up a resource', exact: true }).click()
  await sheet.getByLabel('Resource name').fill('candles')
  await sheet.getByLabel('Starting amount').fill('6')
  await sheet.getByLabel('Quote from story').fill(opening)
  await sheet.getByRole('button', { name: 'Confirm starting amount', exact: true }).click()
  await expect(sheet.getByText('6 candles', { exact: true })).toBeVisible()
  await sheet.getByLabel('Amount to spend').fill('2')
  await sheet.getByRole('button', { name: 'Spend', exact: true }).click()
  await expect(sheet.getByText('4 candles', { exact: true })).toBeVisible()
  const status = async () => (await (await page.request.get(`${a.url}/mechanics/rpg`)).json()).resource
  expect(await status()).toMatchObject({ name: 'candles', quantity: 4, initial_quantity: 6 })
  await page.getByRole('button', { name: 'Undo', exact: true }).click()
  await expect(sheet.getByText('6 candles', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Redo', exact: true }).click()
  await expect(sheet.getByText('4 candles', { exact: true })).toBeVisible()
  await page.reload()
  await expect(sheet.getByText('4 candles', { exact: true })).toBeVisible()
  expect(await status()).toMatchObject({ quantity: 4 })
})

test('the desktop reader toolbar stays clear of Adventure details at 1234 px', async ({ page }) => {
  await page.setViewportSize({ width: 1234, height: 811 })
  const a = await seed(page, { title: 'Ferry at dusk', opening: 'Mara watches the ferry.', model_name: 'fake-model', experience: 'character_roleplay' })
  await page.goto(`/#adventure/${a.id}`)
  const toolbar = page.locator('.game-toolbar')
  await toolbar.getByRole('button', { name: 'Details', exact: true }).click()
  const panel = page.getByRole('complementary', { name: 'Adventure details' })
  const close = panel.getByRole('button', { name: 'Close panel', exact: true })
  await expect(close).toBeVisible()
  const overlap = await toolbar.evaluate((el) => {
    const edge = el.getBoundingClientRect().right
    return Array.from(el.querySelectorAll('button, select, summary'))
      .filter((control) => control.getClientRects().length && control.getBoundingClientRect().right > edge + 1)
      .map((control) => control.getAttribute('aria-label') || control.textContent?.trim())
  })
  expect(overlap).toEqual([])
  await close.click({ timeout: 3_000 })
  await expect(panel).toHaveCount(0)
})

const slate = 'The salt wind settles.\n\n<stats>\nGold: 2G\nEXP: 3/10\nClass: [REDACTED]\n</stats>\n\n<inventory>\n- Compass × 2\n</inventory>'

test('RPG HUD separates mechanics owners, anchors older status and refreshes after branch changes and edit', async ({ page }, info) => {
  const a = await seed(page, { title: 'Salt gate ledger', opening: slate, model_name: 'fake-model', experience: 'rpg_adventure' })
  const made = await page.request.post(`${a.url}/mechanics`, { data: { name: 'Counter', phase: 'output', source: 'state.Gold=9;' } })
  expect(made.ok(), await made.text()).toBeTruthy()
  const script = await made.json()
  expect((await page.request.patch(`${a.url}/mechanics/${script.id}`, { data: { enabled: true, consent: true } })).ok()).toBeTruthy()
  const updated = await page.request.post(`${a.url}/actions`, { data: { action_type: 'story', content: '<stats>\nGold: 5G\n</stats>' } })
  expect(updated.ok(), await updated.text()).toBeTruthy()
  const ready = await (await page.request.get(`${a.url}/status`)).json()
  expect(ready.scripted.state).toEqual({ [script.key]: { Gold: 9 } })
  await page.goto(`/#adventure/${a.id}`)
  const button = page.getByRole('button', { name: 'Branch status', exact: true })
  await button.click()
  const dialog = page.getByRole('dialog', { name: 'Branch status' })
  const narrative = dialog.getByRole('region', { name: 'Narrative status' }).locator('.adaptive-status-groups')
  const scripted = dialog.getByRole('region', { name: 'Scripted mechanics' })
  await expect(narrative.getByText('5G', { exact: true })).toBeVisible()
  await expect(narrative.getByRole('progressbar', { name: 'EXP' })).toHaveAttribute('value', '3')
  await expect(narrative.getByText('[REDACTED]', { exact: true })).toBeVisible()
  await expect(narrative.getByText('Compass × 2', { exact: true })).toBeVisible()
  await expect(scripted.getByText('9', { exact: true })).toBeVisible()
  await page.screenshot({ path: info.outputPath('adaptive-rpg-desktop.png'), scale: 'css' })
  await dialog.getByLabel('Status at').selectOption(a.head_id)
  await expect(narrative.getByText('2G', { exact: true })).toBeVisible()
  await expect(scripted.getByText('9', { exact: true })).toHaveCount(0)
  expect((await (await page.request.get(`${a.url}/story`)).json()).head_id).toBe(ready.head_id)
  await dialog.getByRole('button', { name: 'Close', exact: true }).click()
  await page.getByRole('button', { name: 'Undo', exact: true }).click()
  await button.click()
  await expect(narrative.getByText('2G', { exact: true })).toBeVisible()
  await expect(scripted.getByText('9', { exact: true })).toHaveCount(0)
  await dialog.getByRole('button', { name: 'Close', exact: true }).click()
  await page.getByRole('button', { name: 'Redo', exact: true }).click()
  await button.click()
  await expect(narrative.getByText('5G', { exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: 'Close', exact: true }).click()
  const first = page.locator(`#msg-${a.head_id}`)
  await first.getByRole('button', { name: 'Passage actions' }).click()
  await first.getByRole('button', { name: 'Edit', exact: true }).click()
  await first.getByRole('textbox', { name: 'Edit passage' }).fill(slate.replace('EXP: 3/10', 'EXP: 4/10'))
  await first.getByRole('button', { name: 'Save (Ctrl+Enter)', exact: true }).click()
  await button.click()
  await expect(narrative.getByRole('progressbar', { name: 'EXP' })).toHaveAttribute('value', '4')
})

test('Standard Adventure leaves the reader prose-first and has no branch HUD', async ({ page }, info) => {
  const prose = 'The salt wind settles. Down by the jetty, a light swings in the gathering dusk.\n\n“Keep to the stones,” Iona calls from below.\n\nIt is the first voice you have heard since leaving the road.'
  const a = await seed(page, { title: 'A quiet trail', opening: prose, experience: 'standard_adventure' })
  await page.goto(`/#adventure/${a.id}`)
  await expect(page.getByRole('region', { name: 'Story passages' })).toContainText('The salt wind settles.')
  await expect(page.getByRole('button', { name: 'Branch status', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Details', exact: true })).toBeVisible()
  await page.screenshot({ path: info.outputPath('adaptive-standard-desktop.png'), scale: 'css' })
})

test('Roleplay shows the saved cast and branch relationships and can jump to conversation', async ({ page }, info) => {
  const a = await seed(page, { title: 'The returning courier', experience: 'character_roleplay', opening: '“The harbor bells rang twice,” Iona says.' })
  expect((await page.request.post(`${a.url}/characters`, { data: { name: 'Iona', description: 'The harbor courier.', is_player: false } })).ok()).toBeTruthy()
  await withState(page, a.url, { location: 'Bell tower', present: ['Iona'], relationships: { Iona: 'Trusts the keeper with her route.' }, character_memories: { Iona: ['Promised to return at dawn.'] } })
  await page.goto(`/#adventure/${a.id}`)
  await page.getByRole('button', { name: 'Cast & conversation', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: 'Cast & conversation' })
  await expect(dialog.getByText('The harbor courier.', { exact: true })).toBeVisible()
  await expect(dialog.getByText('Trusts the keeper with her route.', { exact: true })).toBeVisible()
  await expect(dialog.getByText('Promised to return at dawn.', { exact: true })).toBeVisible()
  await page.screenshot({ path: info.outputPath('adaptive-roleplay-desktop.png'), scale: 'css' })
  await dialog.getByRole('button', { name: /harbor bells rang twice/ }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.locator(`#msg-${a.head_id}`)).toHaveClass(/passage-highlight/)
})

test('Co-writing exposes headings and threads and downloads actual manuscript text', async ({ page }, info) => {
  const prose = '## The seventh bell\n\nThe tide covered the lowest stair.'
  const a = await seed(page, { title: 'Bellkeeper manuscript', experience: 'story_cowriting', opening: prose })
  await withState(page, a.url, { threads: ['Who rang the bell before dawn?'] })
  await page.goto(`/#adventure/${a.id}`)
  const dialog = page.getByRole('region', { name: 'Writing studio', exact: true })
  await expect(dialog.getByRole('button', { name: 'The seventh bell', exact: true })).toBeVisible()
  await expect(dialog.getByText('Who rang the bell before dawn?', { exact: true })).toBeVisible()
  await page.screenshot({ path: info.outputPath('adaptive-cowriting-desktop.png'), scale: 'css' })
  const [download] = await Promise.all([page.waitForEvent('download'), dialog.getByRole('button', { name: 'Download manuscript (.md)' }).click()])
  const path = info.outputPath('manuscript.md')
  await download.saveAs(path)
  expect(await (await import('node:fs/promises')).readFile(path, 'utf-8')).toBe(`# Bellkeeper manuscript\n\n${prose}\n`)
})

test.describe('touch phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true })
  test('World chronicle shows only established developments and saved setting', async ({ page }, info) => {
    const a = await seed(page, { title: 'The tide council', experience: 'world_simulation', opening: 'The harbor treaty is signed.' })
    expect((await page.request.post(`${a.url}/world`, { data: { name: 'Salt Council', kind: 'faction', content: 'Represents the three piers.' } })).ok()).toBeTruthy()
    await withState(page, a.url, { time: 'Third morning', location: 'Bell harbor', events: ['The three piers ratified the treaty.'], quests: ['Restore the northern pier.'] })
    await page.goto(`/#adventure/${a.id}`)
    await page.getByRole('button', { name: 'Chronicle', exact: true }).tap()
    const dialog = page.getByRole('dialog', { name: 'Chronicle' })
    await expect(dialog.getByText('The three piers ratified the treaty.', { exact: true })).toBeVisible()
    await expect(dialog.getByText('Restore the northern pier.', { exact: true })).toBeVisible()
    await expect(dialog.getByRole('heading', { name: 'Salt Council · faction' })).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
    await page.screenshot({ path: info.outputPath('adaptive-world-phone.png'), scale: 'css' })
  })
})
