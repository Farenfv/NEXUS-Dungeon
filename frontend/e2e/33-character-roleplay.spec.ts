import { expect, test, type Page } from '@playwright/test'

type Passage = { id: string; parent_id: string | null; role: string; action_type: string; content: string }
type Story = { head_id: string; path: Passage[] }
const origin = `http://127.0.0.1:${process.env.NEXUS_E2E_UI_PORT ?? 5181}`
const opening = '“Mind the tide,” Mara says. Orin stands by the counter; Kit waits outside.'

test.use({ launchOptions: { args: ['--disable-gpu', '--disable-background-networking'] } })
test.beforeEach(async ({ context, baseURL }) => {
  expect(baseURL).toBe(origin)
  await context.route('**/*', (route) => new URL(route.request().url()).origin === origin ? route.fallback() : route.abort())
})

async function seed(page: Page, title: string, scene = opening) {
  const res = await page.request.post('/api/adventures', { data: { title, opening: scene, mode: 'roleplay', experience: 'character_roleplay', model_name: 'fake-model' } })
  expect(res.ok(), await res.text()).toBeTruthy()
  const a = await res.json() as { id: string; head_id: string }
  const url = `/api/adventures/${a.id}`
  expect((await page.request.patch(url, { data: { track_state: false, auto_summarize: false } })).ok()).toBeTruthy()
  for (const profile of [
    { name: 'Mara', description: 'The harbor courier.', personality: 'Patient and direct.', speech_style: 'Short sentences.' },
    { name: 'Orin', description: 'The counter attendant.' },
    { name: 'Kit', is_player: true },
    { name: 'Ash', description: 'Tracked on a different branch.', auto_created: true },
  ]) expect((await page.request.post(`${url}/characters`, { data: profile })).ok()).toBeTruthy()
  expect((await page.request.put(`${url}/state`, { data: { present: ['Mara', 'Orin'], character_memories: { Mara: ['Saw the evening ferry leave.'] } } })).ok()).toBeTruthy()
  return { ...a, url }
}

async function story(page: Page, url: string): Promise<Story> {
  const res = await page.request.get(`${url}/story`)
  expect(res.ok(), await res.text()).toBeTruthy()
  return res.json()
}

async function encounter(page: Page) {
  await page.getByRole('button', { name: 'Cast & conversation', exact: true }).click()
  return page.getByRole('dialog', { name: 'Cast & conversation' })
}

const draft = 'Keep this separate free-form draft.'
const maraLine = 'Did the ferry leave before dark?'
const orinLine = 'Can I buy a ticket for tomorrow?'

test('cast distinguishes an exit from an unconfirmed location during catch-up', async ({ page }) => {
  const a = await seed(page, 'A crowded wharf')
  const state = await (await page.request.get(`${a.url}/state`)).json()
  state.pending = true
  state.history_progress = [30, 100]
  state.state.present = ['Mara']
  state.state.whereabouts = { Orin: 'Left the room' }
  await page.route(`**${a.url}/state`, (route) => route.fulfill({ json: state }))
  await page.goto(`/#adventure/${a.id}`)
  const cast = page.locator('.rp-cast')
  await expect(cast).toContainText('In the scene')
  await expect(cast).toContainText('Away from the scene')
  state.pending = false
  state.state.whereabouts = {}
  await expect(cast).toContainText('Presence unknown')
  await expect(cast).not.toContainText('Away from the scene')
})

test('speech attribution uses the spoken line, not a name mentioned inside it', async ({ page }) => {
  const opening = '“Mara says the gate is locked,” Orin told you.\n\n“Orin said to wait,” Mara replies.\n\n“Anyone there?” The wind dies.'
  const a = await seed(page, 'Who said it at the gate?', opening)
  await page.goto(`/#adventure/${a.id}`)
  const passage = page.locator(`#msg-${a.head_id}`)
  await expect(passage.locator('[data-speaker="Orin"]')).toContainText('Mara says the gate is locked')
  await expect(passage.locator('[data-speaker="Mara"]')).toContainText('Orin said to wait')
  await expect(passage.locator('[data-speaker]')).toHaveCount(2)
  await expect(passage.getByText(/Anyone there/)).toBeVisible()
  expect((await story(page, a.url)).path[0].content).toBe(opening)
})

test('targeted Say saves a linked exchange, and reopening only shows the selected branch', async ({ page }, info) => {
  const a = await seed(page, 'A ticket at the harbor')
  const actions: unknown[] = []
  page.on('request', (req) => { if (req.method() === 'POST' && req.url().endsWith(`${a.url}/actions`)) actions.push(req.postDataJSON()) })
  await page.goto(`/#adventure/${a.id}`)
  const composer = page.locator('.game-composer textarea')
  await composer.fill(draft)
  let desk = await encounter(page)
  const cast = desk.getByRole('region', { name: 'Encounter cast' })
  const say = desk.getByLabel('Your words')
  const submit = desk.getByRole('button', { name: 'Send dialogue', exact: true })
  await expect(submit).toBeDisabled()
  await expect(cast.getByRole('button', { name: 'Address Kit' })).toHaveCount(0)
  await expect(cast.getByRole('button', { name: 'Address Ash' })).toHaveCount(0)
  await cast.getByRole('button', { name: 'Address Mara' }).click()
  await expect(desk.getByText('Short sentences.', { exact: true })).toBeVisible()
  await expect(desk.getByText('Saw the evening ferry leave.', { exact: true })).toBeVisible()
  await expect(submit).toBeDisabled()
  await say.fill(maraLine)
  expect(actions).toEqual([])
  expect((await story(page, a.url)).head_id).toBe(a.head_id)
  await page.screenshot({ path: info.outputPath('encounter-desktop.png'), scale: 'css' })

  async function send(line: string, target: string) {
    const responsePromise = page.waitForResponse((res) => res.request().method() === 'POST' && res.url().endsWith(`${a.url}/actions`))
    await submit.click()
    const res = await responsePromise
    expect(res.ok(), await res.text()).toBeTruthy()
    const payload = { action_type: 'say', content: `[to ${target}] ${line}`, expected_head: a.head_id }
    expect(res.request().postDataJSON()).toEqual(payload)
    expect(res.request().headers()['idempotency-key']).toBeTruthy()
    await expect(desk).toHaveCount(0)
    await expect.poll(async () => (await story(page, a.url)).path.length).toBe(3)
    await expect(page.getByRole('button', { name: 'Undo', exact: true })).toBeEnabled()
    const saved = await story(page, a.url)
    const [, words, reply] = saved.path
    expect(words).toMatchObject({ role: 'user', parent_id: a.head_id, action_type: 'say', content: payload.content })
    expect(reply).toMatchObject({ role: 'ai', parent_id: words.id, id: saved.head_id })
    await expect(composer).toHaveValue(draft)
    return { words, reply, requestId: res.request().headers()['idempotency-key'], payload }
  }

  const mara = await send(maraLine, 'Mara')
  await page.reload()
  desk = await encounter(page)
  const history = desk.getByRole('region', { name: 'Saved exchanges' })
  await expect(history.getByText('To Mara', { exact: true })).toBeVisible()
  await expect(history.getByText(maraLine, { exact: true })).toBeVisible()
  await expect(history).toContainText(mara.reply.content.trim().replace(/\s+/g, ' ').slice(0, 240))
  await history.getByRole('button', { name: /Read dialogue/ }).click()
  await expect(page.locator(`#msg-${mara.words.id}`)).toContainText(`To Mara: ${maraLine}`)
  desk = await encounter(page)
  await history.getByRole('button', { name: /Read narrator response/ }).click()
  await expect(page.locator(`#msg-${mara.reply.id}`)).toHaveClass(/passage-highlight/)
  expect((await story(page, a.url)).head_id).toBe(mara.reply.id)

  await page.getByRole('button', { name: 'Undo', exact: true }).click()
  await expect.poll(async () => (await story(page, a.url)).head_id).toBe(a.head_id)
  desk = await encounter(page)
  await expect(history.getByText(maraLine, { exact: true })).toHaveCount(0)
  await cast.getByRole('button', { name: 'Address Orin' }).click()
  await say.fill(orinLine)
  const orin = await send(orinLine, 'Orin')
  await page.reload()
  desk = await encounter(page)
  await expect(history.getByText(orinLine, { exact: true })).toBeVisible()
  await expect(history.getByText(maraLine, { exact: true })).toHaveCount(0)
  expect(actions).toHaveLength(2)

  const replay = await page.request.post(`${a.url}/actions`, { data: mara.payload, headers: { 'Idempotency-Key': mara.requestId } })
  expect(replay.ok(), await replay.text()).toBeTruthy()
  expect(await replay.text()).toContain(mara.reply.id)
  expect((await story(page, a.url)).head_id).toBe(orin.reply.id)
  await desk.getByRole('button', { name: 'Close', exact: true }).click()
  await page.locator(`#msg-${orin.words.id}`).getByRole('button', { name: 'Previous version' }).click()
  await expect.poll(async () => (await story(page, a.url)).head_id).toBe(mara.reply.id)
  await page.reload()
  await encounter(page)
  await expect(history.getByText(maraLine, { exact: true })).toBeVisible()
  await expect(history.getByText(orinLine, { exact: true })).toHaveCount(0)
})

test('linked narrator alternatives follow Retry, and explicit listening uses the existing speaker settings', async ({ page }) => {
  const a = await seed(page, 'Harbor voices')
  const play = async (content: string) => {
    const res = await page.request.post(`${a.url}/actions`, { data: { action_type: 'say', content } })
    expect(res.ok(), await res.text()).toBeTruthy()
  }
  await play(`[to Mara] ${maraLine}`)
  await play(`[to Orin] ${orinLine}`)
  const before = await story(page, a.url)
  await page.addInitScript(({ id }) => localStorage.setItem(`nexus-narrator-cast:${id}`, JSON.stringify({ Orin: 'velvet' })), { id: a.id })
  await page.route('**/api/voice/status', (route) => route.fulfill({ json: { ready: true, preset: 'Elder Storyteller', detail: '' } }))
  const plans: { path: string; body: unknown }[] = []
  await page.route(`**${a.url}/voice/**`, (route) => {
    plans.push({ path: new URL(route.request().url()).pathname, body: route.request().postDataJSON() })
    return route.fulfill({ json: { chunks: 0, version: 'fixture-plan' } })
  })
  await page.goto(`/#adventure/${a.id}`)
  await expect(page.locator(`#msg-${before.head_id}`)).toBeVisible()
  await page.locator('.game-toolbar').getByRole('button', { name: 'Retry', exact: true }).click()
  await expect.poll(async () => (await story(page, a.url)).head_id).not.toBe(before.head_id)
  const after = await story(page, a.url)
  expect(after.path.slice(0, -1)).toEqual(before.path.slice(0, -1))
  const desk = await encounter(page)
  const history = desk.getByRole('region', { name: 'Saved exchanges' })
  await expect(history.getByText(maraLine, { exact: true })).toBeVisible()
  await history.getByLabel('Addressed to').selectOption('Orin')
  await expect(history.getByText(maraLine, { exact: true })).toHaveCount(0)
  await expect(history.getByText(orinLine, { exact: true })).toBeVisible()
  await expect(history).toContainText(after.path.at(-1)!.content.trim().replace(/\s+/g, ' ').slice(0, 240))
  expect(plans).toEqual([])
  await history.getByRole('button', { name: 'Listen to response', exact: true }).click()
  await expect.poll(() => plans).toEqual([{ path: `${a.url}/voice/${after.head_id}/cast`, body: { speakers: { Orin: 'velvet' } } }])
  expect((await story(page, a.url)).head_id).toBe(after.head_id)
})

test('a lost acknowledgement cannot clear a matching free-form draft during readback', async ({ page }) => {
  const a = await seed(page, 'The uncertain crossing')
  const text = `[to Mara] ${maraLine}`
  await page.route(`**${a.url}/actions`, async (route) => {
    const response = await route.fetch()
    expect(response.ok(), await response.text()).toBeTruthy()
    await route.abort('failed')
  })
  await page.goto(`/#adventure/${a.id}`)
  const composer = page.locator('.game-composer textarea')
  await composer.fill(text)
  const desk = await encounter(page)
  await desk.getByRole('button', { name: 'Address Mara' }).click()
  await desk.getByLabel('Your words').fill(maraLine)
  await desk.getByRole('button', { name: 'Send dialogue', exact: true }).click()
  await expect(desk.getByRole('alert')).toBeVisible()
  page.once('dialog', (dialog) => dialog.accept())
  await desk.getByRole('button', { name: 'Close', exact: true }).click()
  const recovery = page.getByRole('region', { name: 'Pending turn recovery' })
  await recovery.getByRole('button', { name: 'Check saved turn', exact: true }).click()
  await expect(recovery).toHaveCount(0)
  await expect(composer).toHaveValue(text)
  expect((await story(page, a.url)).path.map(({ action_type }) => action_type)).toEqual(['opening', 'say', 'continue'])
  await encounter(page)
  await expect(desk.getByRole('region', { name: 'Saved exchanges' }).getByText(maraLine, { exact: true })).toBeVisible()
})

test.describe('touch phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true })

  test('a stale encounter cannot address a new branch and keeps the words for review', async ({ page }, info) => {
    const a = await seed(page, 'Dialogue in two windows')
    await page.goto(`/#adventure/${a.id}`)
    await page.getByRole('button', { name: 'Cast & conversation', exact: true }).tap()
    const desk = page.getByRole('dialog', { name: 'Cast & conversation' })
    const address = desk.getByRole('button', { name: 'Address Mara' })
    const say = desk.getByLabel('Your words')
    const send = desk.getByRole('button', { name: 'Send dialogue', exact: true })
    await address.tap()
    await say.fill(maraLine)
    await send.scrollIntoViewIfNeeded()
    expect((await send.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    expect(await desk.evaluate((el) => el.scrollWidth === el.clientWidth)).toBe(true)
    await page.screenshot({ path: info.outputPath('encounter-phone.png'), scale: 'css' })

    const other = await page.request.post(`${a.url}/actions`, { data: { action_type: 'say', content: 'Is the harbor still open?' } })
    expect(other.ok(), await other.text()).toBeTruthy()
    const latest = await story(page, a.url)
    const rejected = page.waitForResponse((res) => res.request().method() === 'POST' && res.url().endsWith(`${a.url}/actions`))
    await send.tap()
    const failure = await rejected
    expect(failure.status()).toBe(422)
    await expect(desk.getByRole('alert')).toContainText('The active branch changed')
    await expect(desk.getByText('The selected branch changed. Your words are kept; choose who to address again.')).toBeVisible()
    await expect(say).toHaveValue(maraLine)
    await expect(send).toBeDisabled()
    const requestId = failure.request().headers()['idempotency-key']
    expect((await page.request.get(`${a.url}/turns/by-request/${requestId}`)).status()).toBe(404)
    expect(await story(page, a.url)).toEqual(latest)
    await address.tap()
    await expect(send).toBeEnabled()
    await desk.getByRole('button', { name: 'Clear dialogue draft' }).tap()
    await expect(send).toBeDisabled()
    await desk.getByRole('button', { name: 'Close', exact: true }).tap()
    await expect(page.getByRole('region', { name: 'Pending turn recovery' })).toHaveCount(0)
    expect(await story(page, a.url)).toEqual(latest)

    await page.getByRole('button', { name: 'Cast & conversation', exact: true }).tap()
    await expect(send).toBeDisabled()
    await address.tap()
    await say.fill(maraLine)
    await send.tap()
    await expect(desk).toHaveCount(0)
    await expect.poll(async () => (await story(page, a.url)).path.length).toBe(latest.path.length + 2)
    const saved = await story(page, a.url)
    expect(saved.path.at(-2)).toMatchObject({ parent_id: latest.head_id, action_type: 'say', content: `[to Mara] ${maraLine}` })
    expect(saved.path.at(-1)?.parent_id).toBe(saved.path.at(-2)?.id)
  })
})
