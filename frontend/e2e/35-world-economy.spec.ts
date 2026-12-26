import { expect, test, type Page } from '@playwright/test'

const origin = `http://127.0.0.1:${process.env.NEXUS_E2E_UI_PORT ?? 5181}`

test.use({ launchOptions: { args: ['--disable-gpu', '--disable-background-networking'] } })
test.beforeEach(async ({ context, baseURL }) => {
  expect(baseURL).toBe(origin)
  await context.route('**/*', (route) => new URL(route.request().url()).origin === origin ? route.fallback() : route.abort())
})

async function seed(page: Page, suffix: string) {
  const created = await page.request.post('/api/adventures', { data: {
    title: `Canal Economy ${suffix}`, opening: 'It is first light at the canal.',
    model_name: 'fake-model', experience: 'world_simulation',
  } })
  expect(created.ok(), await created.text()).toBeTruthy()
  const { id } = await created.json() as { id: string }
  const url = `/api/adventures/${id}`
  expect((await page.request.patch(url, { data: { track_state: false, auto_summarize: false } })).ok()).toBeTruthy()
  expect((await page.request.put(`${url}/state`, { data: { time: 'First light', events: ['The watch is changing.'] } })).ok()).toBeTruthy()
  await page.goto(`/#adventure/${id}`)
  const desk = page.getByRole('region', { name: 'World dashboard' })
  await expect(desk).toBeVisible()
  return { desk, url }
}

test('the dashboard commits a deterministic world turn and reloads or undoes it without narration', async ({ page }) => {
  const { desk, url } = await seed(page, 'Undo')
  const actions: string[] = []
  page.on('request', req => { if (req.method() === 'POST' && req.url().endsWith(`${url}/actions`)) actions.push(req.url()) })
  await desk.getByRole('button', { name: 'Resources', exact: true }).click()
  await desk.getByLabel('Resource name').fill('Canal timber')
  await desk.getByLabel('Starting stock').fill('20')
  await desk.getByLabel('Net change per hour').fill('-3')
  await expect(desk.getByRole('button', { name: 'Save resource rules' })).toBeDisabled()
  await desk.getByLabel('I confirm these rules agree with the saved setting.').check()
  await desk.getByRole('button', { name: 'Save resource rules' }).click()
  await expect(desk.getByText('20 in stock', { exact: true })).toBeVisible()
  await desk.getByRole('button', { name: 'Advance simulation', exact: true }).click()
  await desk.getByLabel('Simulation hours').fill('2')
  await desk.getByRole('button', { name: 'Apply 2 hours', exact: true }).click()
  await expect(desk.getByText('14 in stock', { exact: true })).toBeVisible()
  await expect(desk.getByText('First light', { exact: true }).first()).toBeVisible()
  const simulation = await (await page.request.get(`${url}/world/simulation`)).json()
  expect(simulation).toMatchObject({ elapsed_hours: 2, resources: [{ name: 'Canal timber', quantity: 14, per_hour: -3 }] })
  expect(actions).toEqual([])
  await page.reload()
  await desk.getByRole('button', { name: 'Timeline', exact: true }).click()
  await expect(desk.getByRole('region', { name: 'Simulation history' }).getByText('Canal timber: 20 → 14')).toBeVisible()
  await page.getByRole('button', { name: 'Undo', exact: true }).click()
  await desk.getByRole('button', { name: 'Resources', exact: true }).click()
  await expect(desk.getByText('20 in stock', { exact: true })).toBeVisible()
  const undone = await (await page.request.get(`${url}/world/simulation`)).json()
  expect(undone).toMatchObject({ elapsed_hours: 0, history: [] })
})

test.describe('touch phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true })
  test('stale setup stays a draft until the user checks the active branch', async ({ page }) => {
    const { desk, url } = await seed(page, 'Stale')
    await desk.getByRole('button', { name: 'Resources', exact: true }).tap()
    const name = desk.getByLabel('Resource name')
    await name.fill('Lock oil')
    await desk.getByLabel('Starting stock').fill('8')
    await desk.getByLabel('Net change per hour').fill('1')
    await desk.getByLabel('I confirm these rules agree with the saved setting.').check()
    const button = desk.getByRole('button', { name: 'Save resource rules' })
    expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    expect(await desk.evaluate(el => el.scrollWidth === el.clientWidth)).toBe(true)
    const before = await (await page.request.get(`${url}/world/simulation`)).json()
    const correction = await page.request.post(`${url}/canon`, { data: {
      head_id: before.head_id, passage_id: before.head_id, text: 'The canal gate has two levels.',
    } })
    expect(correction.ok(), await correction.text()).toBeTruthy()
    await button.tap()
    await expect(desk.getByRole('alert')).toContainText('The active world branch changed.')
    await expect(name).toHaveValue('Lock oil')
    expect(await (await page.request.get(`${url}/world/simulation`)).json()).toMatchObject({ head_id: before.head_id, resources: [], elapsed_hours: 0 })
    await desk.getByRole('button', { name: 'Refresh branch', exact: true }).tap()
    await expect(name).toHaveValue('Lock oil')
    await button.tap()
    await expect(desk.getByText('8 in stock', { exact: true })).toBeVisible()
  })
})
