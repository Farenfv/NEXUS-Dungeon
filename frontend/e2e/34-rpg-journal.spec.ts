import { expect, test, type Page } from '@playwright/test'

type Passage = { id: string; parent_id: string | null; role: string; action_type: string; content: string }
type SavedStory = { head_id: string; path: Passage[] }
const origin = `http://127.0.0.1:${process.env.NEXUS_E2E_UI_PORT ?? 5181}`
const opening = 'The warden studies the tide chart.\n\n<quests>\n- Find the beacon keeper\n- [UNKNOWN]\n</quests>\n\n<objectives>\nNorth pier: Read the signal flags.\nSecret route: [HIDDEN]\n</objectives>\n\n<stats>\nGold: 2G\n</stats>'
const quest = 'Find the beacon keeper'
const attempt = 'I ask the warden where the keeper was last seen.\nI check the tide chart before leaving.'
const ordinaryDraft = 'Keep this free-form draft.'

test.use({ launchOptions: { args: ['--disable-gpu', '--disable-background-networking'] } })
test.beforeEach(async ({ context, baseURL }) => {
  expect(baseURL).toBe(origin)
  await context.route('**/*', (route) => new URL(route.request().url()).origin === origin ? route.fallback() : route.abort())
})

async function seed(page: Page, title: string, text = opening) {
  const res = await page.request.post('/api/adventures', { data: { title, opening: text, experience: 'rpg_adventure', model_name: 'fake-model' } })
  expect(res.ok(), await res.text()).toBeTruthy()
  const a = await res.json() as { id: string; head_id: string }
  const url = `/api/adventures/${a.id}`
  expect((await page.request.patch(url, { data: { track_state: false, auto_summarize: false } })).ok()).toBeTruthy()
  return { ...a, url }
}

async function readStory(page: Page, url: string): Promise<SavedStory> {
  const res = await page.request.get(`${url}/story`)
  expect(res.ok(), await res.text()).toBeTruthy()
  return res.json()
}

test('a recorded quest saves one attempt and a separate ledger result, then follows Retry and branch selection', async ({ page }, info) => {
  const a = await seed(page, 'Beacon journal')
  const fixture = await page.request.post(`${a.url}/mechanics`, { data: { name: 'Fixture Gold', phase: 'output', source: 'state.Gold=(state.Gold||0)+1;' } })
  expect(fixture.ok(), await fixture.text()).toBeTruthy()
  const script = await fixture.json() as { id: string; key: string }
  const consent = await page.request.patch(`${a.url}/mechanics/${script.id}`, { data: { enabled: true, consent: true } })
  expect(consent.ok(), await consent.text()).toBeTruthy()
  const readStatus = async () => {
    const res = await page.request.get(`${a.url}/status`)
    expect(res.ok(), await res.text()).toBeTruthy()
    return res.json()
  }
  const actions: unknown[] = []
  page.on('request', (req) => { if (req.method() === 'POST' && req.url().endsWith(`${a.url}/actions`)) actions.push(req.postDataJSON()) })
  await page.goto(`/#adventure/${a.id}`)
  const composer = page.locator('.game-composer textarea')
  await composer.fill(ordinaryDraft)
  const journal = page.getByRole('dialog', { name: 'Quest journal' })
  const open = page.getByRole('button', { name: 'Quest journal', exact: true })
  await open.click()
  const questList = journal.getByRole('region', { name: 'Recorded quests and objectives' })
  const send = journal.getByRole('button', { name: 'Send quest attempt' })
  await expect(questList.getByRole('button', { name: 'Pursue North pier' })).toBeVisible()
  await expect(questList.getByText('Read the signal flags.', { exact: true })).toBeVisible()
  await expect(questList.getByRole('button', { name: /Pursue .*?(UNKNOWN|Secret route)/i })).toHaveCount(0)
  await expect(send).toBeDisabled()
  await questList.getByRole('button', { name: `Pursue ${quest}`, exact: true }).click()
  await expect(send).toBeDisabled()
  await journal.getByLabel('Your attempt').fill(attempt)
  expect(actions).toEqual([])
  expect((await readStory(page, a.url)).head_id).toBe(a.head_id)
  expect((await readStatus()).scripted.state).toEqual({})
  await page.screenshot({ path: info.outputPath('quest-journal-desktop.png'), scale: 'css' })

  const sent = page.waitForResponse((res) => res.request().method() === 'POST' && res.url().endsWith(`${a.url}/actions`))
  await send.click()
  const result = await sent
  expect(result.ok(), await result.text()).toBeTruthy()
  const requestId = result.request().headers()['idempotency-key']
  const payload = { action_type: 'do', content: `[RPG quest attempt]\nQuest: ${quest}\nAttempt: ${attempt}`, expected_head: a.head_id }
  expect(requestId).toBeTruthy()
  expect(result.request().postDataJSON()).toEqual(payload)
  await expect(journal).toHaveCount(0)
  await expect.poll(async () => (await readStory(page, a.url)).path.length).toBe(3)
  const saved = await readStory(page, a.url)
  const [, move, reply] = saved.path
  expect(move).toMatchObject({ parent_id: a.head_id, role: 'user', action_type: 'do', content: payload.content })
  expect(reply).toMatchObject({ parent_id: move.id, role: 'ai', id: saved.head_id })
  await expect(composer).toHaveValue(ordinaryDraft)
  const resolved = await readStatus()
  expect(resolved.approach).toBe('hybrid')
  expect(resolved.narrative.fields).toContainEqual(expect.objectContaining({ key: 'stats:gold', value: '2G' }))
  expect(resolved.scripted.state).toEqual({ [script.key]: { Gold: 1 } })

  const replay = await page.request.post(`${a.url}/actions`, { data: payload, headers: { 'Idempotency-Key': requestId } })
  expect(replay.ok(), await replay.text()).toBeTruthy()
  expect(await replay.text()).toContain(reply.id)
  expect(await readStory(page, a.url)).toEqual(saved)
  expect(await readStatus()).toEqual(resolved)
  expect(actions).toEqual([payload])
  await page.reload()
  await open.click()
  const history = journal.getByRole('region', { name: 'Saved quest attempts' })
  await expect(history.getByText(quest, { exact: true })).toBeVisible()
  await expect(history).toContainText('I check the tide chart before leaving.')
  await history.getByRole('button', { name: /Read narrator response/ }).click()
  await expect(page.locator(`#msg-${reply.id}`)).toHaveClass(/passage-highlight/)
  expect((await readStory(page, a.url)).head_id).toBe(reply.id)

  await page.locator('.game-toolbar').getByRole('button', { name: 'Retry', exact: true }).click()
  await expect.poll(async () => (await readStory(page, a.url)).head_id).not.toBe(reply.id)
  const alternate = await readStory(page, a.url)
  expect(alternate.path.slice(0, -1)).toEqual([saved.path[0], move])
  expect((await readStatus()).scripted.state).toEqual({ [script.key]: { Gold: 1 } })
  await expect(page.locator(`#msg-${alternate.head_id}`)).toBeVisible()
  await open.click()
  await history.getByRole('button', { name: /Read narrator response/ }).click()
  await expect(page.locator(`#msg-${alternate.head_id}`)).toHaveClass(/passage-highlight/)

  await page.getByRole('button', { name: 'Undo', exact: true }).click()
  await expect.poll(async () => (await readStory(page, a.url)).head_id).toBe(a.head_id)
  await open.click()
  await expect(history.getByText('No quest attempts are saved on this branch.')).toBeVisible()
  expect((await readStatus()).scripted.state).toEqual({})
  await journal.getByRole('button', { name: 'Close', exact: true }).click()
  await page.request.post(`${a.url}/select`, { data: { message_id: reply.id } }).then(async (res) => expect(res.ok(), await res.text()).toBeTruthy())
  await page.reload()
  await open.click()
  await history.getByRole('button', { name: /Read narrator response/ }).click()
  await expect(page.locator(`#msg-${reply.id}`)).toHaveClass(/passage-highlight/)
})

test.describe('touch phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true })

  test('a stale attempt keeps the draft and requires current evidence without losing dialog focus restoration', async ({ page }, info) => {
    const a = await seed(page, 'A moving beacon')
    await page.goto(`/#adventure/${a.id}`)
    const open = page.getByRole('button', { name: 'Quest journal', exact: true })
    await open.focus()
    await page.keyboard.press('Enter')
    const journal = page.getByRole('dialog', { name: 'Quest journal' })
    const draft = journal.getByLabel('Your attempt')
    const send = journal.getByRole('button', { name: 'Send quest attempt' })
    await journal.getByRole('button', { name: `Pursue ${quest}`, exact: true }).tap()
    await draft.fill(attempt)
    await send.scrollIntoViewIfNeeded()
    expect((await send.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    expect(await journal.evaluate((el) => el.scrollWidth === el.clientWidth)).toBe(true)
    await page.screenshot({ path: info.outputPath('quest-journal-phone.png'), scale: 'css' })

    const external = await page.request.post(`${a.url}/actions`, { data: { action_type: 'story', content: '<quests>\n- Check the east light\n</quests>' } })
    expect(external.ok(), await external.text()).toBeTruthy()
    const changed = await readStory(page, a.url)
    const rejected = page.waitForResponse((res) => res.request().method() === 'POST' && res.url().endsWith(`${a.url}/actions`))
    await send.tap()
    const failure = await rejected
    expect(failure.status()).toBe(422)
    expect(failure.request().postDataJSON()).toMatchObject({ expected_head: a.head_id })
    await expect(journal.getByRole('alert')).toContainText('The active branch changed')
    await expect(draft).toHaveValue(attempt)
    await expect(send).toBeDisabled()
    await expect(journal.getByRole('button', { name: `Pursue ${quest}`, exact: true })).toHaveCount(0)
    await expect(journal.getByRole('button', { name: 'Pursue Check the east light', exact: true })).toBeVisible()
    const requestId = failure.request().headers()['idempotency-key']
    expect((await page.request.get(`${a.url}/turns/by-request/${requestId}`)).status()).toBe(404)
    expect(await readStory(page, a.url)).toEqual(changed)

    await journal.getByRole('button', { name: 'Clear attempt draft' }).tap()
    await journal.getByRole('button', { name: 'Close', exact: true }).tap()
    await expect(open).toBeFocused({ timeout: 2500 })
    await expect(page.getByRole('region', { name: 'Pending turn recovery' })).toHaveCount(0)
  })
})
