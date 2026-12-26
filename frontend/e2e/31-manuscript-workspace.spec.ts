import { expect, test, type Page } from '@playwright/test'
import { readFile } from 'node:fs/promises'

const suiteURL = `http://127.0.0.1:${process.env.NEXUS_E2E_UI_PORT ?? 5181}`
const opening = '## Chapter 1: The ferry\n\nThe river is low.'

test.use({ launchOptions: { args: ['--disable-gpu', '--disable-background-networking'] } })
test.beforeEach(async ({ context, baseURL }) => {
  expect(baseURL).toBe(suiteURL)
  await context.route('**/*', (route) => new URL(route.request().url()).origin === suiteURL ? route.fallback() : route.abort())
})

async function seed(page: Page, title: string) {
  const response = await page.request.post('/api/adventures', { data: { title, opening, model_name: 'fake-model', experience: 'story_cowriting' } })
  expect(response.ok(), await response.text()).toBeTruthy()
  const a = await response.json() as { id: string; head_id: string }
  const url = `/api/adventures/${a.id}`
  expect((await page.request.patch(url, { data: { track_state: false, auto_summarize: false } })).ok()).toBeTruthy()
  return { ...a, url }
}

async function getStory(page: Page, url: string) {
  const response = await page.request.get(`${url}/story`)
  expect(response.ok(), await response.text()).toBeTruthy()
  return await response.json() as { head_id: string; path: { id: string; content: string; action_type: string }[] }
}

async function addTurn(page: Page, url: string, content: string, action_type = 'story') {
  const response = await page.request.post(`${url}/actions`, { data: { action_type, content } })
  expect(response.ok(), await response.text()).toBeTruthy()
  return getStory(page, url)
}

async function openDesk(page: Page) {
  const studio = page.getByRole('region', { name: 'Writing studio', exact: true })
  await expect(studio).toBeVisible()
  return studio
}

test('revises a saved scene in place without editing its alternate branch', async ({ page }, info) => {
  const title = 'River Lantern Draft'
  const firstDraft = '## Chapter 2: East pier\n\nThe lantern hangs from an iron hook.'
  const alternate = '## Chapter 2: West pier\n\nThe lantern hangs from a willow branch.'
  const revised = '## Chapter 2: East pier, revised\n\nThe **brass** lantern swings in the wind.\n\n> Keep the lower light burning.'
  const a = await seed(page, title)
  await addTurn(page, a.url, 'Ask the ferryman to lower the rope.', 'do')
  const first = await addTurn(page, a.url, firstDraft)
  const target = first.path.find((node) => node.content === firstDraft)!
  expect(target).toBeDefined()
  const firstThread = 'Who lit the brass lantern?'
  expect((await page.request.put(`${a.url}/state`, { data: { threads: [firstThread] } })).ok()).toBeTruthy()
  expect((await page.request.post(`${a.url}/undo`)).ok()).toBeTruthy()
  const second = await addTurn(page, a.url, alternate)
  expect(second.path.some((node) => node.id === target.id)).toBe(false)
  const secondThread = 'Who left the willow branch?'
  expect((await page.request.put(`${a.url}/state`, { data: { threads: [secondThread] } })).ok()).toBeTruthy()
  expect((await page.request.post(`${a.url}/select`, { data: { message_id: first.head_id } })).ok()).toBeTruthy()

  await page.goto(`/#adventure/${a.id}`)
  const panel = await openDesk(page)
  await panel.getByRole('button', { name: 'Chapter 2: East pier', exact: true }).click()
  const editor = panel.getByRole('textbox', { name: 'Scene text' })
  await expect(editor).toHaveValue(firstDraft)
  await editor.fill(revised)
  const saved = page.waitForResponse((res) => res.url().endsWith(`${a.url}/messages/${target.id}`) && res.request().method() === 'PATCH')
  await panel.getByRole('button', { name: 'Save scene', exact: true }).click()
  const response = await saved
  expect(response.ok()).toBeTruthy()
  expect(response.request().postDataJSON()).toEqual({ content: revised })
  await expect(panel.getByRole('status', { name: 'Scene save status' })).toHaveText('Scene saved.')
  await expect(editor).toHaveValue(revised)
  await expect(panel.getByRole('button', { name: 'Chapter 2: East pier, revised', exact: true })).toHaveAttribute('aria-current', 'true')
  const edited = await getStory(page, a.url)
  expect(edited.head_id).toBe(first.head_id)
  expect(edited.path.map((n) => n.id)).toEqual(first.path.map((n) => n.id))
  expect(edited.path.find((n) => n.id === target.id)?.content).toBe(revised)

  await page.reload()
  const reopened = await openDesk(page)
  await reopened.getByRole('button', { name: 'Chapter 2: East pier, revised', exact: true }).click()
  await expect(reopened.getByRole('textbox', { name: 'Scene text' })).toHaveValue(revised)
  await expect(reopened.getByText(firstThread, { exact: true })).toBeVisible()
  await page.screenshot({ path: info.outputPath('writing-desk-desktop.png'), scale: 'css' })
  const downloadEvent = page.waitForEvent('download')
  await reopened.getByRole('button', { name: 'Download manuscript (.md)' }).click()
  const download = await downloadEvent
  const path = info.outputPath(download.suggestedFilename())
  await download.saveAs(path)
  expect(await readFile(path, 'utf8')).toBe(`# ${title}\n\n${edited.path.filter((node) => node.action_type !== 'do').map((node) => node.content).join('\n\n')}\n`)

  expect((await page.request.post(`${a.url}/select`, { data: { message_id: second.head_id } })).ok()).toBeTruthy()
  await page.reload()
  const other = await openDesk(page)
  await expect(other.getByRole('button', { name: 'Chapter 2: East pier, revised', exact: true })).toHaveCount(0)
  await other.getByRole('button', { name: 'Chapter 2: West pier', exact: true }).click()
  await expect(other.getByRole('textbox', { name: 'Scene text' })).toHaveValue(alternate)
  await expect(other.getByText(secondThread, { exact: true })).toBeVisible()
  await expect(other.getByText(firstThread, { exact: true })).toHaveCount(0)
  await other.getByRole('button', { name: 'Read in story', exact: true }).click()
  await expect(other).toHaveCount(0)
  const sibling = second.path.find((node) => node.content === alternate)!
  await expect(page.locator(`#msg-${sibling.id}`)).toHaveClass(/passage-highlight/)
  expect((await getStory(page, a.url)).path).toEqual(second.path)
})

test('previews an alternate scene without touching the manuscript or either draft', async ({ page }, info) => {
  const title = 'Proposal at the ferry'
  const a = await seed(page, title)
  const story = await getStory(page, a.url)
  const composerDraft = 'A separate draft for the next passage.\nKeep the lamp lit.'
  const firstDraft = '## Chapter 1: The ferry\n\nThe ferryman checks the rope.'
  const newerDraft = `${firstDraft}\n\nInez waits on the landing.`
  const direction = 'Add one sensory beat.'
  const proposalPath = `${a.url}/manuscript/proposal`
  const writes: string[] = []
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname
    if (path.startsWith(a.url) && path !== proposalPath && request.method() !== 'GET') writes.push(path)
  })
  let begin!: () => void
  const started = new Promise<void>((resolve) => { begin = resolve })
  let finish!: () => void
  const release = new Promise<void>((resolve) => { finish = resolve })
  await page.route(`**${proposalPath}`, async (route) => {
    const response = await route.fetch()
    begin()
    await release
    await route.fulfill({ response })
  }, { times: 1 })

  await page.goto(`/#adventure/${a.id}`)
  const composer = page.locator('.game-composer textarea')
  await page.getByRole('button', { name: 'Read story', exact: true }).click()
  await composer.fill(composerDraft)
  await page.getByRole('button', { name: 'Writing studio', exact: true }).click()
  const panel = await openDesk(page)
  const editor = panel.getByRole('textbox', { name: 'Scene text' })
  await editor.fill(firstDraft)
  const aid = panel.getByRole('region', { name: 'AI writing proposal', exact: true })
  await expect(aid).toBeVisible({ timeout: 5000 })
  await panel.getByLabel('Writing direction (optional)').fill(direction)
  const sent = page.waitForRequest((request) => request.url().endsWith(proposalPath))
  await panel.getByRole('button', { name: 'Propose expansion', exact: true }).click()
  expect((await sent).postDataJSON()).toEqual({
    head_id: story.head_id, scene_id: a.head_id, saved_text: opening,
    source: firstDraft, mode: 'expand', direction,
  })
  await started
  await editor.fill(newerDraft)
  finish()
  const use = panel.getByRole('button', { name: 'Use as scene draft', exact: true })
  const proposal = panel.getByRole('textbox', { name: 'Proposal (not saved)' })
  await expect(proposal).not.toHaveValue('')
  await expect(use).toBeDisabled()
  await expect(panel.getByText('The draft or writing direction changed after this request.', { exact: true })).toBeVisible()
  await expect(editor).toHaveValue(newerDraft)
  expect(await getStory(page, a.url)).toEqual(story)

  await panel.getByRole('button', { name: 'Propose revision', exact: true }).click()
  await expect(use).toBeEnabled()
  const proposedText = await proposal.inputValue()
  expect(proposedText).not.toBe(newerDraft)
  await expect(editor).toHaveValue(newerDraft)
  await proposal.evaluate((element) => element.scrollIntoView({ block: 'center' }))
  await page.screenshot({ path: info.outputPath('writing-proposal-desktop.png'), scale: 'css' })
  page.once('dialog', (dialog) => dialog.dismiss())
  await use.click()
  await expect(editor).toHaveValue(newerDraft)
  page.once('dialog', (dialog) => dialog.accept())
  await use.click()
  await expect(editor).toHaveValue(proposedText)
  expect(writes).toEqual([])
  expect(await getStory(page, a.url)).toEqual(story)

  const exported = page.waitForEvent('download')
  await panel.getByRole('button', { name: 'Download manuscript (.md)' }).click()
  const download = await exported
  const path = info.outputPath(download.suggestedFilename())
  await download.saveAs(path)
  expect(await readFile(path, 'utf8')).toBe(`# ${title}\n\n${opening}\n`)
  await panel.getByRole('button', { name: 'Save scene', exact: true }).click()
  await expect(panel.getByRole('status', { name: 'Scene save status' })).toHaveText('Scene saved.')
  expect(writes).toEqual([`${a.url}/messages/${a.head_id}`])
  const saved = await getStory(page, a.url)
  expect(saved.head_id).toBe(story.head_id)
  expect(saved.path.map((node) => [node.id, node.content])).toEqual([[a.head_id, proposedText]])
  await page.getByRole('button', { name: 'Read story', exact: true }).click()
  await expect(composer).toHaveValue(composerDraft)
})

test.describe('touch phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true })

  test('keeps saved plot and branch threads beside the scene editor and allows free-form writing', async ({ page }, info) => {
    const a = await seed(page, 'Ferry Notes')
    const plot = 'The route is closed until the river drops.'
    const note = 'Use the ferryman’s point of view.'
    const thread = 'Who tied the red ribbon to the pier?'
    const prose = 'A silver ribbon catches on the gangplank.'
    expect((await page.request.patch(a.url, { data: { plot_essentials: plot, authors_note: note } })).ok()).toBeTruthy()
    const story = await addTurn(page, a.url, prose)
    const scene = story.path.find((node) => node.content === prose)!
    expect(scene).toBeDefined()
    expect((await page.request.put(`${a.url}/state`, { data: { threads: [thread] } })).ok()).toBeTruthy()

    await page.goto(`/#adventure/${a.id}`)
    const panel = await openDesk(page)
    const context = panel.getByRole('complementary', { name: 'Writing context' })
    await expect(context.getByText(thread, { exact: true })).toBeVisible()
    await context.getByText('Plot & style notes', { exact: true }).tap()
    await expect(context.getByRole('textbox', { name: 'Plot essentials' })).toHaveValue(plot)
    const writingNote = context.getByRole('textbox', { name: 'Author’s note' })
    await expect(writingNote).toHaveValue(note)
    const revisedNote = 'Retain the ferryman’s point of view at high tide.'
    await writingNote.fill(revisedNote)
    await context.getByRole('button', { name: 'Save writing notes' }).tap()
    await expect(context.getByText('Writing notes saved.', { exact: true })).toBeVisible()
    expect((await (await page.request.get(a.url)).json())).toMatchObject({ authors_note: revisedNote, plot_essentials: plot })
    await page.reload()
    await context.getByText('Plot & style notes', { exact: true }).tap()
    await expect(writingNote).toHaveValue(revisedNote)

    await panel.getByRole('button', { name: 'Chapter 1: The ferry', exact: true }).tap()
    const editor = panel.getByRole('textbox', { name: 'Scene text' })
    await expect(editor).toHaveValue(opening)
    expect((await editor.boundingBox())!.height).toBeGreaterThanOrEqual(200)
    await panel.getByLabel('Scene in chapter').selectOption(scene.id)
    await expect(editor).toHaveValue(prose)
    await editor.fill('A violet ribbon catches on the gangplank.')

    let failed = false
    await page.route(`**${a.url}/messages/${scene.id}`, async (route) => {
      if (route.request().method() !== 'PATCH' || failed) return route.fallback()
      failed = true
      await route.fulfill({ status: 503, json: { detail: 'Fixture save interruption' } })
    })
    await panel.getByRole('button', { name: 'Save scene', exact: true }).tap()
    await expect(panel.getByRole('alert')).toContainText('Fixture save interruption')
    await expect(editor).toHaveValue('A violet ribbon catches on the gangplank.')
    expect((await getStory(page, a.url)).path).toEqual(story.path)
    await page.getByRole('button', { name: 'Read story', exact: true }).tap()
    await page.getByRole('button', { name: 'Writing studio', exact: true }).tap()
    await expect(editor).toHaveValue('A violet ribbon catches on the gangplank.')
    await panel.getByRole('button', { name: 'Save scene', exact: true }).tap()
    await expect(panel.getByRole('status', { name: 'Scene save status' })).toHaveText('Scene saved.')
    expect((await getStory(page, a.url)).path.find((node) => node.id === scene.id)?.content).toBe('A violet ribbon catches on the gangplank.')
    const bounds = await panel.evaluate((el) => ({ viewport: document.documentElement.clientWidth, scroll: el.scrollWidth, width: el.clientWidth }))
    expect(bounds.viewport).toBe(390)
    expect(bounds.scroll).toBe(bounds.width)
    await page.screenshot({ path: info.outputPath('writing-desk-phone-context.png'), scale: 'css' })
    await editor.evaluate((element) => element.scrollIntoView({ block: 'center' }))
    await page.screenshot({ path: info.outputPath('writing-desk-phone-editor.png'), scale: 'css' })

    const revise = panel.getByRole('button', { name: 'Propose revision', exact: true })
    expect((await revise.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    const sceneBeforeProposal = await getStory(page, a.url)
    const started = page.waitForRequest((request) => request.url().endsWith('/manuscript/proposal'))
    await revise.tap()
    await started
    await panel.getByRole('button', { name: 'Cancel proposal', exact: true }).tap()
    await expect(panel.getByRole('textbox', { name: 'Proposal (not saved)' })).toHaveCount(0)
    await expect(editor).toHaveValue('A violet ribbon catches on the gangplank.')
    await revise.tap()
    const suggestion = panel.getByRole('textbox', { name: 'Proposal (not saved)' })
    await expect(suggestion).not.toHaveValue('')
    const proposalBounds = await panel.evaluate((el) => ({ scroll: el.scrollWidth, width: el.clientWidth }))
    expect(proposalBounds.scroll).toBe(proposalBounds.width)
    await suggestion.evaluate((element) => element.scrollIntoView({ block: 'center' }))
    await page.screenshot({ path: info.outputPath('writing-proposal-phone.png'), scale: 'css' })
    await panel.getByRole('button', { name: 'Discard proposal', exact: true }).tap()
    expect(await getStory(page, a.url)).toEqual(sceneBeforeProposal)

    await panel.getByRole('button', { name: 'New scene', exact: true }).tap()
    await expect(panel).toHaveCount(0)
    await expect(page.getByRole('radio', { name: 'Story', exact: true })).toBeChecked()
    const composer = page.locator('.game-composer textarea')
    await expect(composer).toBeFocused()
    await composer.fill('The ferryman watches the tide.\nHe sets the lantern down.')
    await expect(composer).toHaveValue('The ferryman watches the tide.\nHe sets the lantern down.')
    expect((await getStory(page, a.url)).head_id).toBe(story.head_id)
  })
})
