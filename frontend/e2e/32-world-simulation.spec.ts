import { expect, test, type Page } from '@playwright/test'

type Passage = { id: string; parent_id: string | null; role: string; action_type: string; content: string }
type Story = { head_id: string; path: Passage[] }
const suiteURL = `http://127.0.0.1:${process.env.NEXUS_E2E_UI_PORT ?? 5181}`

test.use({ launchOptions: { args: ['--disable-gpu', '--disable-background-networking'] } })
test.beforeEach(async ({ context, baseURL }) => {
  expect(baseURL).toBe(suiteURL)
  await context.route('**/*', (route) => new URL(route.request().url()).origin === suiteURL ? route.fallback() : route.abort())
})

async function seed(page: Page, title: string) {
  const response = await page.request.post('/api/adventures', { data: {
    title, opening: 'At first light the Tide Council sealed the lockhouse ahead of the high tide.',
    model_name: 'fake-model', experience: 'world_simulation',
  } })
  expect(response.ok(), await response.text()).toBeTruthy()
  const adventure = await response.json() as { id: string; head_id: string }
  const url = `/api/adventures/${adventure.id}`
  expect((await page.request.patch(url, { data: { track_state: false, auto_summarize: false } })).ok()).toBeTruthy()
  expect((await page.request.post(`${url}/world`, { data: { name: 'Tide Council', kind: 'faction', content: 'The council controls the lockhouse.', always_on: true } })).ok()).toBeTruthy()
  expect((await page.request.put(`${url}/state`, { data: { time: 'First light', location: 'Lockhouse', events: ['The Tide Council sealed the lockhouse.'] } })).ok()).toBeTruthy()
  return { ...adventure, url }
}

async function getStory(page: Page, url: string): Promise<Story> {
  const response = await page.request.get(`${url}/story`)
  expect(response.ok(), await response.text()).toBeTruthy()
  return response.json()
}

async function openDesk(page: Page) {
  await page.getByRole('button', { name: 'Chronicle', exact: true }).click()
  return page.getByRole('dialog', { name: 'Chronicle' })
}

test('explicit time orders save a development on the chosen branch and never consume the free-form draft', async ({ page }, info) => {
  const a = await seed(page, 'Tides at the Lockhouse')
  const visits: object[] = []
  page.on('request', (req) => { if (req.method() === 'POST' && req.url().endsWith(`${a.url}/actions`)) visits.push(req.postDataJSON()) })
  await page.goto(`/#adventure/${a.id}`)
  const composer = page.locator('.game-composer textarea')
  await composer.fill('Keep this unrelated free-form draft.')
  let desk = await openDesk(page)
  await expect(desk.getByText('First light', { exact: true })).toBeVisible()
  await expect(desk.getByText('The Tide Council sealed the lockhouse.', { exact: true })).toBeVisible()
  await expect(desk.getByRole('heading', { name: 'Tide Council · faction' })).toBeVisible()
  await desk.getByRole('button', { name: 'Advance time', exact: true }).click()
  await desk.getByLabel('Elapsed story time').selectOption('1 day')
  await desk.getByLabel('Focus (optional)').fill('Watch for changes at the lockhouse.')
  await expect(desk.getByText('No world orders are saved on this branch yet.')).toBeVisible()
  expect(visits).toEqual([])
  expect((await getStory(page, a.url)).head_id).toBe(a.head_id)
  await page.screenshot({ path: info.outputPath('world-desk-desktop.png'), scale: 'css' })

  const advance = page.waitForResponse((res) => res.request().method() === 'POST' && res.url().endsWith(`${a.url}/actions`))
  await desk.getByRole('button', { name: 'Advance world', exact: true }).click()
  const response = await advance
  expect(response.ok(), await response.text()).toBeTruthy()
  expect(response.request().headers()['idempotency-key']).toBeTruthy()
  const payload = response.request().postDataJSON()
  expect(payload).toMatchObject({ action_type: 'do', expected_head: a.head_id })
  expect(payload.content).toContain('Advance the world by 1 day.')
  expect(payload.content).toContain('Watch for changes at the lockhouse.')
  expect(payload.content).toContain('Do not decide or speak for the player.')
  await expect(desk).toHaveCount(0)
  await expect.poll(async () => (await getStory(page, a.url)).path.length).toBe(3)
  const after = await getStory(page, a.url)
  const [, order, development] = after.path
  expect(order).toMatchObject({ role: 'user', parent_id: a.head_id, action_type: 'do', content: payload.content })
  expect(development).toMatchObject({ role: 'ai', parent_id: order.id, id: after.head_id })
  expect(development.content).not.toBe('')
  expect(visits).toHaveLength(1)
  await expect(composer).toHaveValue('Keep this unrelated free-form draft.')

  await page.reload()
  desk = await openDesk(page)
  const timeline = desk.getByRole('region', { name: 'Branch timeline' })
  await expect(timeline.getByText('Advance time · 1 day', { exact: true })).toBeVisible()
  await expect(timeline.getByText('Watch for changes at the lockhouse.', { exact: true })).toBeVisible()
  await expect(timeline.getByText('First light', { exact: true })).toBeVisible() // Never invent a new tracked time.
  await expect(timeline).toContainText(development.content.trim().replace(/\s+/g, ' ').slice(0, 240))
  await page.screenshot({ path: info.outputPath('world-timeline-desktop.png'), scale: 'css' })
  await timeline.getByRole('button', { name: /Read development/ }).click()
  await expect(page.locator(`#msg-${development.id}`)).toHaveClass(/passage-highlight/)
  expect((await getStory(page, a.url)).head_id).toBe(development.id)

  await page.getByRole('button', { name: 'Undo', exact: true }).click()
  await expect.poll(async () => (await getStory(page, a.url)).head_id).toBe(a.head_id)
  await page.getByRole('radio', { name: 'Do', exact: true }).click()
  await composer.fill('Check the old lock before dawn.')
  await page.getByRole('button', { name: 'Send', exact: true }).click()
  await expect.poll(async () => (await getStory(page, a.url)).path.at(-1)?.parent_id).not.toBe(a.head_id)
  await expect.poll(async () => (await getStory(page, a.url)).path.length).toBe(3)
  const sibling = await getStory(page, a.url)
  expect(sibling.path).not.toContainEqual(order)
  desk = await openDesk(page)
  await expect(desk.getByText('No world orders are saved on this branch yet.')).toBeVisible()
  await expect(desk.getByText('Watch for changes at the lockhouse.', { exact: true })).toHaveCount(0)
  expect((await getStory(page, a.url)).head_id).toBe(sibling.head_id)
  const replay = await page.request.post(`${a.url}/actions`, {
    data: payload, headers: { 'Idempotency-Key': response.request().headers()['idempotency-key'] },
  })
  expect(replay.ok(), await replay.text()).toBeTruthy()
  expect(await replay.text()).toContain(development.id)
  expect(await getStory(page, a.url)).toEqual(sibling)
})

test('a stale dashboard cannot advance another browser tab’s active branch', async ({ page }) => {
  const a = await seed(page, 'The Lockhouse in Two Windows')
  await page.goto(`/#adventure/${a.id}`)
  const desk = await openDesk(page)
  await desk.getByRole('button', { name: 'Advance time', exact: true }).click()
  // An ordinary turn arrives from a different tab/client while this form is open.
  const other = await page.request.post(`${a.url}/actions`, { data: { action_type: 'do', content: 'Check the flood marks.' } })
  expect(other.ok(), await other.text()).toBeTruthy()
  const latest = await getStory(page, a.url)
  expect(latest.head_id).not.toBe(a.head_id)
  const rejected = page.waitForResponse((res) => res.request().method() === 'POST' && res.url().endsWith(`${a.url}/actions`))
  await desk.getByRole('button', { name: 'Advance world', exact: true }).click()
  const failure = await rejected
  expect(failure.status()).toBe(422)
  await expect(page.getByRole('alert')).toContainText('The active branch changed')
  await expect(page.getByRole('region', { name: 'Pending turn recovery' })).toHaveCount(0)
  const requestId = failure.request().headers()['idempotency-key']
  expect((await page.request.get(`${a.url}/turns/by-request/${requestId}`)).status()).toBe(404)
  expect(await getStory(page, a.url)).toEqual(latest)
})

test('tracked factions, agreements and schedules disappear when their source leaves the branch', async ({ page }) => {
  const a = await seed(page, 'The Council’s Recorded Terms')
  const turn = await page.request.post(`${a.url}/actions`, { data: { action_type: 'do', content: 'Hear the council’s terms.' } })
  expect(turn.ok(), await turn.text()).toBeTruthy()
  const active = await getStory(page, a.url)
  const state = await page.request.put(`${a.url}/state`, { data: {
    factions: { 'Tide Council': 'Refuses passage to unlicensed freighters.' },
    places: { 'Lockhouse': 'Its south gate is being repaired.' },
    schedules: { 'Ferry': 'Reopens at the evening bell.' },
    promises: ['The two guilds agreed not to divert copper from flood repairs.'],
  } })
  expect(state.ok(), await state.text()).toBeTruthy()
  await page.goto(`/#adventure/${a.id}`)
  let desk = await openDesk(page)
  let records = desk.getByRole('region', { name: 'Tracked world records' })
  await expect(records.getByText('Refuses passage to unlicensed freighters.', { exact: true })).toBeVisible()
  await expect(records.getByText('Its south gate is being repaired.', { exact: true })).toBeVisible()
  await expect(records.getByText('Reopens at the evening bell.', { exact: true })).toBeVisible()
  await expect(records.getByText('The two guilds agreed not to divert copper from flood repairs.', { exact: true })).toBeVisible()
  expect((await getStory(page, a.url)).head_id).toBe(active.head_id)

  await desk.getByRole('button', { name: 'Close', exact: true }).click()
  await page.getByRole('button', { name: 'Undo', exact: true }).click()
  await expect.poll(async () => (await getStory(page, a.url)).head_id).toBe(a.head_id)
  desk = await openDesk(page)
  await expect(desk.getByText('First light', { exact: true })).toBeVisible()
  await expect(desk.getByRole('heading', { name: 'Tide Council · faction' })).toBeVisible()
  records = desk.getByRole('region', { name: 'Tracked world records' })
  await expect(records).toHaveCount(0)
})

test.describe('touch phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true })

  test('a world intervention targets a saved resource without assuming success or advancing time', async ({ page }, info) => {
    const a = await seed(page, 'Copper at the Lockhouse')
    const resource = 'The copper allotment belongs to the flood crews until the gates are repaired.'
    const created = await page.request.post(`${a.url}/world`, { data: { name: 'Copper Stores', kind: 'item', content: resource } })
    expect(created.ok(), await created.text()).toBeTruthy()
    const { id: targetId } = await created.json() as { id: string }
    const beforeWorld = await (await page.request.get(`${a.url}/world`)).json()
    const beforeMemory = await (await page.request.get(`${a.url}/memory`)).json()
    await page.goto(`/#adventure/${a.id}`)
    await page.getByRole('button', { name: 'Chronicle', exact: true }).tap()
    let desk = page.getByRole('dialog', { name: 'Chronicle' })
    const plan = () => desk.getByRole('button', { name: 'Plan intervention', exact: true }).tap()
    await expect(desk.getByRole('button', { name: 'Plan intervention', exact: true })).toBeVisible()
    await plan()
    const target = desk.getByLabel('World entry (optional)')
    const action = desk.getByLabel('What do you want to attempt?')
    const submit = desk.getByRole('button', { name: 'Issue order', exact: true })
    await expect(submit).toBeDisabled()
    await expect(target.getByRole('option', { name: 'Copper Stores · item' })).toHaveCount(1)
    await target.selectOption(targetId)
    await action.fill('Propose an exchange of copper for ferry access.')
    await desk.getByRole('button', { name: 'Cancel order', exact: true }).tap()
    expect((await getStory(page, a.url)).head_id).toBe(a.head_id)
    await plan()
    await expect(action).toHaveValue('')
    await target.selectOption(targetId)
    await action.fill('Propose an exchange of copper for ferry access.')
    expect((await submit.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    expect(await desk.evaluate((el) => el.scrollWidth === el.clientWidth)).toBe(true)
    await page.screenshot({ path: info.outputPath('world-desk-phone.png'), scale: 'css' })

    const ordered = page.waitForResponse((res) => res.request().method() === 'POST' && res.url().endsWith(`${a.url}/actions`))
    await submit.tap()
    const response = await ordered
    expect(response.ok(), await response.text()).toBeTruthy()
    const payload = response.request().postDataJSON()
    expect(payload).toMatchObject({ action_type: 'do', expected_head: a.head_id })
    expect(payload.content).toContain('Target: Copper Stores · item')
    expect(payload.content).toContain('Attempt: Propose an exchange of copper for ferry access.')
    expect(payload.content).toContain('do not assume success')
    expect(payload.content).toContain('Do not skip ahead in story time')
    await expect.poll(async () => (await getStory(page, a.url)).path.length).toBe(3)
    expect((await getStory(page, a.url)).path[1].content).toBe(payload.content)
    expect(await (await page.request.get(`${a.url}/world`)).json()).toEqual(beforeWorld)
    const memory = await (await page.request.get(`${a.url}/memory`)).json()
    expect(memory.state).toEqual(beforeMemory.state)
    expect(memory.state_message_id).toBe(beforeMemory.state_message_id)
    expect(memory.prompt.some((message: { content: string }) => message.content.includes(resource))).toBe(true)

    await page.getByRole('button', { name: 'Chronicle', exact: true }).tap()
    desk = page.getByRole('dialog', { name: 'Chronicle' })
    const timeline = desk.getByRole('region', { name: 'Branch timeline' })
    await expect(timeline.getByText('Intervention · Copper Stores · item', { exact: true })).toBeVisible()
    await expect(timeline.getByText('Propose an exchange of copper for ferry access.', { exact: true })).toBeVisible()
    await expect(timeline.getByRole('button', { name: /Read development/ })).toBeVisible()
    await expect(desk.getByText(resource, { exact: true })).toBeVisible()
  })
})
