import { devices, expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { createHash } from 'node:crypto'
import type { Story } from '../src/api.ts'

test.use({ launchOptions: { args: ['--disable-gpu', '--disable-software-rasterizer'] } })

const plot = 'Keep the tide chart dry.'
const opening = 'The brass bell hangs above the ferry. '.repeat(18).trim()

async function create(request: APIRequestContext, text = opening) {
  const created = await request.post('/api/adventures', { data: { title: 'Remember fixture', opening: text } })
  expect(created.ok()).toBeTruthy()
  const { id } = await created.json() as { id: string }
  const root = `/api/adventures/${id}`
  expect((await request.patch(root, { data: { plot_essentials: plot, track_state: false, auto_summarize: false } })).ok()).toBeTruthy()
  const before: Story = await (await request.get(`${root}/story`)).json()
  return { id, root, before }
}

async function mount(page: Page, id: string) {
  await page.route('**/__remember-fixture?*', (route) => route.fulfill({
    contentType: 'text/html',
    body: `<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
      <script type="module">import RefreshRuntime from '/@react-refresh'; RefreshRuntime.injectIntoGlobalHook(window);
        window.$RefreshReg$ = () => {}; window.$RefreshSig$ = () => (type) => type;</script>
      <div id="root"></div><script type="module" src="/e2e/remember-fixture.jsx"></script></html>`,
  }))
  await page.goto(`/__remember-fixture?adventure=${encodeURIComponent(id)}`)
}

async function importArchive(request: APIRequestContext, archive: unknown) {
  const result = await request.post('/api/adventures/import', { multipart: { file: {
    name: 'remember-fixture.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(archive)),
  } } })
  expect(result.ok()).toBeTruthy()
  const { id } = await result.json() as { id: string }
  const root = `/api/adventures/${id}`
  const story: Story = await (await request.get(`${root}/story`)).json()
  return { id, root, story }
}

test('the integrated reader remembers, reviews, jumps and removes a passage', async ({ page, request }) => {
  const { root, before } = await create(request, 'The ferryman promised to return at sunrise.')
  await page.goto('/')
  await page.locator('#app-navigation nav').getByText('Remember fixture', { exact: true }).first().click()
  const passage = page.locator(`[id="msg-${before.head_id}"]`)
  await expect(passage).toBeVisible()
  await passage.getByRole('button', { name: 'Passage actions' }).click()
  await passage.getByRole('button', { name: 'Remember', exact: true }).click({ timeout: 4500 })
  await expect(page.getByRole('status').filter({ hasText: 'Remembered on this branch.' })).toBeVisible()
  expect((await (await request.get(root)).json()).plot_essentials).toBe(plot)
  expect((await (await request.get(`${root}/remember`)).json()).items).toEqual([
    expect.objectContaining({ passage_id: before.head_id, kind: 'passage' }),
  ])
  const openReview = async () => {
    await page.getByRole('button', { name: /Details/ }).click()
    await page.getByRole('button', { name: 'memory', exact: true }).click()
  }
  await openReview()
  const review = page.getByRole('region', { name: 'Remembered on this branch' })
  await expect(review).toContainText('The ferryman promised to return at sunrise.')
  await review.getByRole('button', { name: 'Jump to source' }).click()
  await expect(review).toHaveCount(0)
  await expect(passage).toHaveClass(/passage-highlight/)
  await openReview()
  page.once('dialog', (dialog) => dialog.accept())
  await review.getByRole('button', { name: 'Remove bookmark' }).click()
  await expect(review.getByText('Bookmark removed.')).toBeVisible()
  expect((await (await request.get(`${root}/remember`)).json()).items).toEqual([])
  expect((await (await request.get(`${root}/story`)).json()).head_id).toBe(before.head_id)
})

test('acknowledges a persisted whole passage without touching plot essentials', async ({ page, request }) => {
  const { id, root, before } = await create(request)
  await mount(page, id)
  const passage = page.locator(`[id="msg-${before.head_id}"]`)
  await passage.getByRole('button', { name: 'Passage actions' }).click()
  await passage.getByRole('button', { name: 'Remember', exact: true }).click()
  await expect(page.getByRole('status')).toHaveText('Remembered on this branch.', { timeout: 2_000 })
  const list = await (await request.get(`${root}/remember`)).json()
  expect(list).toEqual({ head_id: before.head_id, items: [expect.objectContaining({
    anchor_id: before.head_id, passage_id: before.head_id, kind: 'passage', selected: false, text: opening.slice(0, 500),
  })] })
  expect((await (await request.get(root)).json()).plot_essentials).toBe(plot)
  expect(await (await request.get(`${root}/story`)).json()).toEqual(before)
  expect((await (await request.get(`${root}/canon`)).json()).corrections).toEqual([])
})

test('remembers the exact selection without flattening whitespace', async ({ page, request }) => {
  const excerpt = 'Mara heard  the bell 🌙'
  const { id, root, before } = await create(request, `Earlier: ${excerpt} twice before dawn.`)
  await mount(page, id)
  const passage = page.locator(`[id="msg-${before.head_id}"]`)
  await passage.locator('.prose-story p').evaluate((el, selected) => {
    const node = el.firstChild!
    const range = document.createRange()
    const start = node.textContent!.indexOf(selected)
    range.setStart(node, start)
    range.setEnd(node, start + selected.length)
    window.getSelection()!.removeAllRanges()
    window.getSelection()!.addRange(range)
  }, excerpt)
  await passage.getByRole('button', { name: 'Passage actions' }).click()
  const sent = page.waitForRequest((req) => req.method() === 'POST' && req.url().endsWith(`${root}/remember`))
  await passage.getByRole('button', { name: 'Remember', exact: true }).click()
  expect((await sent).postDataJSON()).toEqual({ head_id: before.head_id, passage_id: before.head_id, selected_text: excerpt })
  await expect(page.getByText('Remembered on this branch.', { exact: true })).toBeVisible()
})

for (const invalid of ['outside the passage', 'over 500 characters', 'nonliteral Markdown selection']) {
  test(`rejects selection ${invalid} without falling back to whole passage`, async ({ page, request }) => {
    const text = invalid === 'nonliteral Markdown selection' ? 'The **brass bell** hangs above the ferry.' : opening
    const { id, root, before } = await create(request, text)
    await mount(page, id)
    const passage = page.locator(`[id="msg-${before.head_id}"]`)
    const selector = invalid === 'outside the passage' ? page.locator('#off-passage') : passage.locator('.prose-story p')
    await selector.evaluate((el) => {
      const selection = window.getSelection()!
      selection.selectAllChildren(el)
    })
    const requests: string[] = []
    page.on('request', (req) => { if (req.method() === 'POST' && req.url().endsWith(`${root}/remember`)) requests.push(req.url()) })
    await passage.getByRole('button', { name: 'Passage actions' }).click()
    await passage.getByRole('button', { name: 'Remember', exact: true }).click()
    await expect(passage.getByRole('alert')).toContainText(invalid === 'over 500 characters' ? '500 characters or fewer' : 'Select exact text')
    expect(requests).toEqual([])
    expect((await (await request.get(`${root}/remember`)).json()).items).toEqual([])
  })
}

test('reviews remembered evidence by branch and removes an inherited bookmark at the listed head', async ({ page, request }) => {
  const { id, root, before } = await create(request, 'The ferry keeps a brass bell.')
  const turn = async (content: string) => {
    const response = await request.post(`${root}/actions`, { data: { action_type: 'do', content } })
    expect(response.ok()).toBeTruthy()
    const current: Story = await (await request.get(`${root}/story`)).json()
    return current.head_id
  }
  const anchor = await turn('Walk to the pier.')
  expect(anchor).not.toBe(before.head_id)
  const pin = await request.post(`${root}/remember`, { data: { head_id: anchor, passage_id: before.head_id } })
  expect(pin.status()).toBe(201)
  const { id: itemId } = await pin.json()
  const descendant = await turn('Inspect the bollard.')
  expect(descendant).not.toBe(anchor)
  const select = async (head: string | null) => {
    expect((await request.post(`${root}/select`, { data: { message_id: head } })).ok()).toBeTruthy()
    await page.getByRole('button', { name: 'Reload branch' }).click()
  }
  await mount(page, id)
  await page.getByRole('button', { name: 'Memory', exact: true }).click()
  const review = page.getByRole('region', { name: 'Remembered on this branch' })
  await expect(review).toContainText('Historical reference', { timeout: 2_000 })
  await review.getByRole('button', { name: 'Jump to source' }).click()
  await expect(page.getByText(`Jumped to ${before.head_id} (this branch)`)).toBeVisible()
  for (let i = 0; i < 2; i++) expect((await request.post(`${root}/undo`)).ok()).toBeTruthy()
  expect((await (await request.get(`${root}/story`)).json()).head_id).toBe(before.head_id)
  await page.getByRole('button', { name: 'Reload branch' }).click()
  await expect(review).toContainText('Nothing remembered on this branch yet.')
  await select(descendant)
  const removing = page.waitForRequest((req) => req.method() === 'DELETE' && req.url().includes(`${root}/remember/`))
  page.once('dialog', (dialog) => dialog.accept())
  await review.getByRole('button', { name: 'Remove bookmark' }).click()
  expect(new URL((await removing).url()).searchParams.get('head_id')).toBe(descendant)
  expect(new URL((await removing).url()).pathname).toBe(`${root}/remember/${itemId}`)
  await expect(review).toContainText('Bookmark removed.')
  await expect(review).toContainText('Nothing remembered on this branch yet.')
  expect((await (await request.get(`${root}/remember`)).json()).items).toEqual([])
})

test('bookmarks only an Ask entry with saved current-head metadata, using its exact detail', async ({ page, request }) => {
  const draft = await create(request, 'Your hand rests on the carved oak chest.')
  const archive = await (await request.get(`${draft.root}/export?format=json`)).json()
  const passage = archive.messages[0]
  const detail = 'The oak chest feels rough at the edges.'
  const origin = createHash('sha256').update(JSON.stringify([passage.role, passage.action_type, passage.content])).digest('hex')
  passage.observations = [{ origin, question: 'How does the oak chest feel?', detail, subject: 'oak chest', trait: 'texture', scope: 'lasting' }]
  const { id, root, story: before } = await importArchive(request, archive)
  // Only the Ask stream is supplied by the test; archive import and the bookmark use the real backend.
  const cases = [
    { type: 'error', message: 'No reply from the narrator.' },
    { type: 'done', answer: 'The old record says rough.', observation_saved: false, observation: { passage_id: before.head_id, text: detail } },
    { type: 'done', answer: 'It might be rough.' },
    { type: 'done', answer: 'Saved but no exact metadata.', observation_saved: true },
    { type: 'done', answer: 'Rough at the edges.', observation_saved: true, observation: { passage_id: before.head_id, text: detail } },
  ]
  let event = 0
  await page.route(`**${root}/ask`, (route) => route.fulfill({
    contentType: 'text/event-stream', body: `data: ${JSON.stringify(cases[event++])}\n\n`,
  }))
  await mount(page, id)
  const ask = page.getByRole('button', { name: 'Ask fixture question' })
  const answer = page.getByRole('article', { name: 'Ask answer' })
  const remember = answer.getByRole('button', { name: 'Remember observation' })
  for (const text of ['No reply from the narrator.', 'The old record says rough.', 'It might be rough.', 'Saved but no exact metadata.']) {
    await ask.click()
    await expect(answer).toContainText(text)
    await expect(remember).toHaveCount(0)
  }
  await ask.click()
  await expect(answer).toContainText('Rough at the edges.')
  await expect(remember).toBeVisible({ timeout: 2_000 })
  const sent = page.waitForRequest((req) => req.method() === 'POST' && req.url().endsWith(`${root}/remember`))
  await remember.click()
  expect((await sent).postDataJSON()).toEqual({ head_id: before.head_id, passage_id: before.head_id, observation_detail: detail })
  await expect(page.getByText('Remembered on this branch.', { exact: true })).toBeVisible()
  expect((await (await request.get(`${root}/remember`)).json()).items).toEqual([expect.objectContaining({ kind: 'observation', text: detail })])
  expect(await (await request.get(`${root}/story`)).json()).toEqual(before)
  await page.getByRole('button', { name: 'Memory', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Remembered on this branch' })).toContainText('Saved Ask observation')
  expect((await request.post(`${root}/undo`)).ok()).toBeTruthy()
  await page.getByRole('button', { name: 'Reload branch' }).click()
  await expect(ask).toBeDisabled()
  await expect(remember).toHaveCount(0)
})

test.describe('phone bookmark review', () => {
  const { viewport, deviceScaleFactor, isMobile, hasTouch, userAgent } = devices['Pixel 7']
  test.use({ viewport, deviceScaleFactor, isMobile, hasTouch, userAgent })

  test('retires stale controls when another view switches the active branch', async ({ page, request }, testInfo) => {
    const { id, root, before } = await create(request, 'The pier is edged in white stone.')
    const pin = await request.post(`${root}/remember`, { data: { head_id: before.head_id, passage_id: before.head_id } })
    expect(pin.status()).toBe(201)
    const item = await pin.json()
    await mount(page, id)
    await page.getByRole('button', { name: 'Memory', exact: true }).tap()
    const review = page.getByRole('region', { name: 'Remembered on this branch' })
    const remove = review.getByRole('button', { name: 'Remove bookmark' })
    await expect(remove).toBeVisible()
    expect((await remove.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    await review.screenshot({ path: testInfo.outputPath('remember-phone.png') })
    expect((await request.post(`${root}/undo`)).ok()).toBeTruthy()
    const response = page.waitForResponse((res) => res.request().method() === 'DELETE' && res.url().includes(`${root}/remember/`))
    page.once('dialog', (dialog) => dialog.accept())
    await remove.tap()
    expect((await response).status()).toBe(409)
    await expect(review.getByRole('alert')).toBeVisible()
    await expect(review.getByRole('button', { name: 'Jump to source' })).toHaveCount(0, { timeout: 2_000 })
    await expect(review.getByText('Bookmark removed.')).toHaveCount(0)
    expect((await request.post(`${root}/select`, { data: { message_id: before.head_id } })).ok()).toBeTruthy()
    expect((await (await request.get(`${root}/remember`)).json()).items).toEqual([item])
  })
})
