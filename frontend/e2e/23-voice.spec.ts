import { expect, test, type Page } from '@playwright/test'

const opening = 'A bell rings across the quiet harbor.'
const savedText = 'A lantern flickers in the fog.'
const aid = 'voice-story'
const saved = 'saved-narration'
const voice = `/api/adventures/${aid}/voice/`

function gate() {
  let open!: () => void
  const wait = new Promise<void>((resolve) => { open = resolve })
  return { wait, open }
}

function node(id: string, content: string, role = 'ai') {
  return { id, content, role, action_type: 'continue', sibling_ids: [id], sibling_index: 0 }
}

async function reader(page: Page) {
  const initial = [node('opening', opening)]
  let path = initial
  const adventure = { id: aid, title: 'Voice fixture', mode: 'story', effective_experience: 'standard_adventure', plot_essentials: '', updated_at: '2026-11-22' }
  await page.route('**/api/adventures*', (route) => route.fulfill({ json: [adventure, { ...adventure, id: 'other', title: 'Other voice fixture' }] }))
  await page.route(`**/api/adventures/${aid}/story`, (route) => route.fulfill({ json: { head_id: path.at(-1)?.id, path, can_redo: false } }))
  await page.route('**/api/adventures/other/story', (route) => route.fulfill({ json: { head_id: 'other-opening', path: [node('other-opening', 'A hawk circles the cliffs.')], can_redo: false } }))
  await page.route('**/api/adventures/other/images', (route) => route.fulfill({ json: [] }))
  await page.route(`**/api/adventures/${aid}/images`, (route) => route.fulfill({ json: [] }))
  await page.route('**/api/voice/status', (route) => route.fulfill({ json: { ready: true, preset: 'Elder Storyteller', detail: '' } }))
  return { initial, setPath: (next: typeof initial) => { path = next } }
}

function wav(seconds: number) {
  const rate = 8000
  const bytes = Math.round(seconds * rate) * 2
  const buffer = Buffer.alloc(44 + bytes)
  buffer.write('RIFF', 0)
  buffer.writeUInt32LE(bytes + 36, 4)
  buffer.write('WAVEfmt ', 8)
  buffer.writeUInt32LE(16, 16)
  buffer.writeUInt16LE(1, 20)
  buffer.writeUInt16LE(1, 22)
  buffer.writeUInt32LE(rate, 24)
  buffer.writeUInt32LE(rate * 2, 28)
  buffer.writeUInt16LE(2, 32)
  buffer.writeUInt16LE(16, 34)
  buffer.write('data', 36)
  buffer.writeUInt32LE(bytes, 40)
  for (let i = 0; i < bytes / 2; i++) buffer.writeInt16LE(Math.round(700 * Math.sin(2 * Math.PI * 300 * i / rate)), 44 + i * 2)
  return buffer
}

const complete = { type: 'done', message_id: saved, saved: true, status: 'completed', quality: { status: 'complete', tail_issue: null } }
const sse = (...events: object[]) => events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join('')

async function openReader(page: Page) {
  await page.goto(`/#adventure/${aid}`)
  await expect(page.getByText(opening)).toBeVisible()
}

async function openVoice(page: Page) {
  const button = page.getByRole('button', { name: 'Narrator voice' })
  await expect(button).toBeVisible({ timeout: 3000 })
  if (await button.getAttribute('aria-expanded') !== 'true') await button.click()
  return page.getByRole('group', { name: 'Narrator playback' })
}

test('cast assignments are device-local and opt-in for saved-passage replay', async ({ page }) => {
  await reader(page)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.route('**/api/voice/presets', (route) => route.fulfill({ json: [
    { key: 'elder', name: 'Elder Storyteller', selected: true }, { key: 'velvet', name: 'Velvet', selected: false },
  ] }))
  const requests: [string, string, unknown][] = []
  await page.route(`**${voice}**`, (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname.slice(voice.length)
    requests.push([request.method(), path, request.postDataJSON()])
    if (path.endsWith('/0')) return route.fulfill({ contentType: 'audio/wav', body: wav(15) })
    return route.fulfill({ json: { chunks: 1, version: 'voice-plan' } })
  })
  await openReader(page)
  const panel = await openVoice(page)
  await panel.getByText('Speaker assignments', { exact: true }).click({ timeout: 3000 })
  await panel.getByRole('textbox', { name: 'Exact speaker name' }).fill('Mara')
  await panel.getByRole('combobox', { name: 'Speaker preset' }).selectOption('velvet')
  await panel.getByRole('button', { name: 'Assign voice' }).click()
  await expect(panel.getByRole('button', { name: 'Voice Off' })).toBeVisible()
  expect(requests).toEqual([])
  await page.reload()
  await openVoice(page)
  await panel.getByText('Speaker assignments', { exact: true }).click()
  await expect(panel.getByRole('button', { name: 'Remove voice for Mara' })).toBeVisible()
  await panel.getByRole('button', { name: 'Replay passage' }).click()
  await expect.poll(() => requests).toEqual([
    ['POST', 'opening/cast', { speakers: { Mara: 'velvet' } }],
    ['POST', 'opening/cast/0', { speakers: { Mara: 'velvet' } }],
  ])
  await panel.getByRole('button', { name: 'Remove voice for Mara' }).click()
  await expect(page.locator('audio')).not.toHaveAttribute('src')
  await panel.getByRole('button', { name: 'Replay passage' }).click()
  await expect.poll(() => requests.slice(2)).toEqual([['GET', 'opening', null], ['GET', 'opening/0', null]])
})

test('opt-in only: a saved complete turn plays the first WAV while just one next chunk is fetched', async ({ page }) => {
  const fixture = await reader(page)
  const requested: string[] = []
  const releaseDone = gate()
  const releaseSecond = gate()
  let turns = 0
  await page.route(`**/api/adventures/${aid}/actions`, async (route) => {
    if (++turns === 1) return route.fulfill({ contentType: 'text/event-stream', body: sse({ type: 'token', text: 'Before voice is enabled.' }, { ...complete, message_id: 'quiet' }) })
    await releaseDone.wait
    fixture.setPath([...fixture.initial, node(saved, savedText)])
    await route.fulfill({ contentType: 'text/event-stream', body: sse({ type: 'token', text: savedText }, complete) })
  })
  await page.route(`**${voice}**`, async (route) => {
    const url = new URL(route.request().url())
    requested.push(url.pathname.slice(voice.length) + url.search)
    if (url.pathname.endsWith(saved)) return route.fulfill({ json: { chunks: 3, version: 'v+&' } })
    if (url.pathname.endsWith('/1')) await releaseSecond.wait
    await route.fulfill({ contentType: 'audio/wav', body: wav(2) })
  })
  try {
    await openReader(page)
    await page.getByRole('button', { name: 'Continue', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Continue', exact: true })).toBeVisible()
    expect(requested).toEqual([])
    const panel = await openVoice(page)
    await panel.getByRole('button', { name: 'Voice Off' }).click()
    await expect(panel.getByRole('button', { name: 'Voice On' })).toBeVisible()
    expect(requested).toEqual([])
    await page.getByRole('button', { name: 'Continue', exact: true }).click()
    await expect(page.getByText('Retrieving memories and preparing the story…')).toBeVisible()
    expect(requested).toEqual([])
    releaseDone.open()
    await expect(page.getByText(savedText)).toBeVisible()
    await openVoice(page)
    await expect(panel.getByRole('status')).toHaveText('Playing passage…')
    await expect.poll(() => requested).toEqual([saved, `${saved}/0?version=v%2B%26`, `${saved}/1?version=v%2B%26`])
    await expect.poll(() => page.locator('audio').evaluate((audio: HTMLAudioElement) => audio.currentTime)).toBeGreaterThan(0)
    releaseSecond.open()
    await expect.poll(() => requested.at(-1)).toBe(`${saved}/2?version=v%2B%26`)
    await expect(panel.getByRole('status')).toHaveText('Passage finished.')
  } finally {
    releaseDone.open()
    releaseSecond.open()
  }
})

test('per-passage replay works with Voice Off and supports pause, speed, volume, Stop and reload', async ({ page }, testInfo) => {
  const fixture = await reader(page)
  fixture.setPath([...fixture.initial, node('player', 'I close the gate.', 'user'), node(saved, savedText)])
  const plans: string[] = []
  await page.route(`**${voice}**`, (route) => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/0')) return route.fulfill({ contentType: 'audio/wav', body: wav(15) })
    plans.push(path.slice(voice.length))
    return route.fulfill({ json: { chunks: 1, version: 'v1' } })
  })
  await page.setViewportSize({ width: 390, height: 844 })
  await openReader(page)
  const player = page.locator('#msg-player')
  await player.getByRole('button', { name: 'Passage actions' }).click()
  await expect(player.getByRole('button', { name: 'Replay passage' })).toHaveCount(0)
  const first = page.locator('#msg-opening')
  await first.getByRole('button', { name: 'Passage actions' }).click()
  const replay = first.getByRole('button', { name: 'Replay passage' })
  await expect(replay).toBeVisible({ timeout: 3000 })
  await replay.click()
  const panel = await openVoice(page)
  await expect(panel.getByRole('button', { name: 'Voice Off' })).toBeVisible()
  await expect(panel.getByRole('status')).toHaveText('Playing passage…')
  expect(plans).toEqual(['opening'])
  const audio = page.locator('audio')
  await panel.getByRole('button', { name: 'Pause', exact: true }).click()
  await expect.poll(() => audio.evaluate((el: HTMLAudioElement) => el.paused)).toBe(true)
  await panel.getByRole('slider', { name: 'Volume' }).fill('35')
  await panel.getByRole('combobox', { name: 'Playback speed' }).selectOption('1.5')
  await panel.getByRole('button', { name: 'Play', exact: true }).click()
  await expect.poll(() => audio.evaluate((el: HTMLAudioElement) => [el.paused, el.volume, el.playbackRate])).toEqual([false, 0.35, 1.5])
  await panel.getByRole('button', { name: 'Stop', exact: true }).click()
  await expect(audio).not.toHaveAttribute('src')
  await panel.getByRole('button', { name: 'Voice Off' }).click()
  await page.reload()
  await openVoice(page)
  await expect(panel.getByRole('button', { name: 'Voice On' })).toBeVisible()
  await expect(panel.getByRole('slider', { name: 'Volume' })).toHaveValue('35')
  await expect(panel.getByRole('combobox', { name: 'Playback speed' })).toHaveValue('1.5')
  await expect(panel).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: testInfo.outputPath('narrator-controls-390x844.png') })
  await page.setViewportSize({ width: 360, height: 844 })
  const toolbar = page.locator('.game-toolbar')
  const tools = await toolbar.getByRole('button', { name: 'Story tools' }).boundingBox()
  const details = await toolbar.getByRole('button', { name: 'Details' }).boundingBox()
  expect(tools!.x + tools!.width).toBeLessThanOrEqual(details!.x)
  await expect(panel).toBeInViewport({ ratio: 1 })
  expect(plans).toEqual(['opening'])
})

test('an older passage finishing does not retire the new turn’s playback ticket', async ({ page }) => {
  const fixture = await reader(page)
  const release = gate()
  const requests: string[] = []
  await page.route(`**/api/adventures/${aid}/actions`, async (route) => {
    await release.wait
    fixture.setPath([...fixture.initial, node(saved, savedText)])
    await route.fulfill({ contentType: 'text/event-stream', body: sse(complete) })
  })
  await page.route(`**${voice}**`, (route) => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/0')) return route.fulfill({ contentType: 'audio/wav', body: wav(path.includes('/opening/') ? 2 : 4) })
    requests.push(path.slice(voice.length))
    return route.fulfill({ json: { chunks: 1, version: 'v1' } })
  })
  try {
    await openReader(page)
    const panel = await openVoice(page)
    await panel.getByRole('button', { name: 'Voice Off' }).click()
    await panel.getByRole('button', { name: 'Replay passage' }).click()
    await expect(panel.getByRole('status')).toHaveText('Playing passage…')
    await page.getByRole('button', { name: 'Continue', exact: true }).click()
    await openVoice(page)
    await expect(panel.getByRole('status')).toHaveText('Passage finished.')
    release.open()
    await expect(page.getByText(savedText)).toBeVisible()
    await expect.poll(() => requests, { timeout: 3000 }).toEqual(['opening', saved])
  } finally { release.open() }
})

test('opening the inline editor aborts the passage WAV already in flight', async ({ page }) => {
  await reader(page)
  const chunk = gate()
  const release = gate()
  const url = `**${voice}opening/0?version=v1`
  await page.route(`**${voice}opening`, (route) => route.fulfill({ json: { chunks: 1, version: 'v1' } }))
  await page.route(url, async (route) => {
    chunk.open()
    await release.wait
    await route.fulfill({ contentType: 'audio/wav', body: wav(3) }).catch(() => {})
  })
  try {
    await openReader(page)
    const panel = await openVoice(page)
    await panel.getByRole('button', { name: 'Replay passage' }).click()
    await chunk.wait
    await page.keyboard.press('Escape')
    const aborted = page.waitForEvent('requestfailed', { predicate: (request) => request.url().includes(`${voice}opening/0`), timeout: 3000 })
    await page.locator('#msg-opening').getByRole('button', { name: 'Passage actions' }).click()
    await page.locator('#msg-opening').getByRole('button', { name: 'Edit', exact: true }).click()
    await expect(page.getByRole('textbox', { name: 'Edit passage' })).toBeVisible()
    expect((await aborted).failure()?.errorText).toContain('ERR_ABORTED')
    release.open()
    await expect(page.locator('audio')).not.toHaveAttribute('src')
  } finally { release.open() }
})

test('speculative tokens and incomplete, stopped, unsaved or idempotently replayed terminals do not autoplay', async ({ page }) => {
  const fixture = await reader(page)
  let plans = 0
  await page.route(`**${voice}**`, (route) => { plans++; return route.abort() })
  // Control the gap between a visible token and done without a second HTTP server.
  await page.addInitScript(({ path, token }) => {
    const original = window.fetch
    window.fetch = (input, options) => {
      if (input !== path) return original(input, options)
      const stream = new ReadableStream<Uint8Array>({ start(controller) {
        const encoder = new TextEncoder()
        controller.enqueue(encoder.encode(token))
        document.addEventListener('voice-fixture-done', (event) => {
          controller.enqueue(encoder.encode((event as CustomEvent<string>).detail))
          controller.close()
        }, { once: true })
      } })
      return Promise.resolve(new Response(stream, { headers: { 'Content-Type': 'text/event-stream' } }))
    }
  }, { path: `/api/adventures/${aid}/actions`, token: sse({ type: 'token', text: 'The words are still being written' }) })
  await openReader(page)
  const panel = await openVoice(page)
  await panel.getByRole('button', { name: 'Voice Off' }).click()
  const cases = [
    { ...complete, quality: { status: 'truncated', tail_issue: 'unfinished_sentence' } },
    { ...complete, stopped: true, status: 'stopped' },
    { ...complete, saved: false },
    { ...complete, replayed: true },
    complete, // Explicit Voice Stop retires this otherwise eligible turn.
  ]
  for (const [index, event] of cases.entries()) {
    await page.getByRole('button', { name: 'Continue', exact: true }).click()
    await expect(page.getByTestId('streaming')).toHaveText('The words are still being written')
    expect(plans).toBe(0)
    if (index === cases.length - 1) {
      await openVoice(page)
      await panel.getByRole('button', { name: 'Stop', exact: true }).click()
    }
    const text = `Saved fixture ${index}.`
    fixture.setPath([...fixture.initial, node(`${saved}-${index}`, text)])
    await page.evaluate((detail) => document.dispatchEvent(new CustomEvent('voice-fixture-done', { detail })), sse({ ...event, message_id: `${saved}-${index}` }))
    await expect(page.getByText(text, { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Continue', exact: true })).toBeVisible()
  }
  expect(plans).toBe(0)
})

test('a blocked autoplay keeps the WAV and Play resumes it without refetching', async ({ page }) => {
  await reader(page)
  let requests = 0
  await page.addInitScript(() => {
    const play = HTMLMediaElement.prototype.play
    let blocked = false
    HTMLMediaElement.prototype.play = function () {
      if (!blocked && this instanceof HTMLAudioElement) {
        blocked = true
        return Promise.reject(new DOMException('User activation required', 'NotAllowedError'))
      }
      return play.call(this)
    }
  })
  await page.route(`**${voice}**`, (route) => {
    requests++
    return route.request().url().includes('?version=')
      ? route.fulfill({ contentType: 'audio/wav', body: wav(3) })
      : route.fulfill({ json: { chunks: 1, version: 'v1' } })
  })
  await openReader(page)
  const panel = await openVoice(page)
  await panel.getByRole('button', { name: 'Replay passage' }).click()
  await expect(panel.getByRole('status')).toHaveText('Autoplay was blocked. Press Play to listen.')
  await panel.getByRole('button', { name: 'Play', exact: true }).click()
  await expect(panel.getByRole('status')).toHaveText('Playing passage…')
  expect(requests).toBe(2)
})

test('not-ready voice and passages without complete sentences never fetch a WAV', async ({ page }) => {
  await reader(page)
  let ready = false
  let plans = 0
  let chunks = 0
  await page.route('**/api/voice/status', (route) => route.fulfill({ json: { ready, preset: 'Elder Storyteller', detail: 'The local voice pack is missing.' } }))
  await page.route(`**${voice}**`, (route) => {
    if (route.request().url().includes('?version=')) { chunks++; return route.abort() }
    plans++
    return route.fulfill({ json: { chunks: 0, version: 'v1' } })
  })
  await openReader(page)
  const panel = await openVoice(page)
  await panel.getByRole('button', { name: 'Replay passage' }).click()
  await expect(panel.getByRole('status')).toHaveText('The local voice pack is missing.')
  expect(plans).toBe(0)
  ready = true
  await panel.getByRole('button', { name: 'Replay passage' }).click()
  await expect(panel.getByRole('status')).toHaveText('This passage has no complete sentences to play.', { timeout: 3000 })
  expect(plans).toBe(1)
  expect(chunks).toBe(0)
})

for (const action of ['Retry', 'Undo', 'switch adventure', 'Voice Off', 'Stop'] as const) {
  test(`${action} aborts exactly the pending prefetch and releases the playing WAV`, async ({ page }) => {
    await reader(page)
    const pending = gate()
    const release = gate()
    const failed: string[] = []
    page.on('requestfailed', (request) => { if (request.url().includes(voice)) failed.push(new URL(request.url()).pathname) })
    await page.route(`**${voice}opening`, (route) => route.fulfill({ json: { chunks: 2, version: 'v1' } }))
    await page.route(`**${voice}opening/0?version=v1`, (route) => route.fulfill({ contentType: 'audio/wav', body: wav(15) }))
    await page.route(`**${voice}opening/1?version=v1`, async (route) => {
      pending.open()
      await release.wait
      await route.fulfill({ contentType: 'audio/wav', body: wav(2) }).catch(() => {})
    })
    await page.route(`**/api/adventures/${aid}/undo`, (route) => route.fulfill({ json: { head_id: null, path: [], can_redo: true } }))
    await page.route(`**/api/adventures/${aid}/retry`, (route) => route.fulfill({ contentType: 'text/event-stream', body: sse({ ...complete, saved: false, message_id: null }) }))
    try {
      await openReader(page)
      const panel = await openVoice(page)
      if (action === 'Voice Off') await panel.getByRole('button', { name: 'Voice Off' }).click()
      await panel.getByRole('button', { name: 'Replay passage' }).click()
      await expect(panel.getByRole('status')).toHaveText('Playing passage…')
      await pending.wait
      const element = await page.locator('audio').elementHandle()
      expect(element).not.toBeNull()
      if (action === 'Voice Off') await panel.getByRole('button', { name: 'Voice On' }).click()
      else if (action === 'Stop') await panel.getByRole('button', { name: 'Stop', exact: true }).click()
      else {
        await page.keyboard.press('Escape')
        if (action === 'switch adventure') {
          await page.evaluate(() => { location.hash = '#adventure/other' })
          await expect(page.getByText('A hawk circles the cliffs.')).toBeVisible()
        } else await page.locator('.game-toolbar').getByRole('button', { name: action, exact: true }).click()
      }
      await expect.poll(() => failed).toEqual([`${voice}opening/1`])
      release.open()
      await expect.poll(() => element!.evaluate((el) => [(el as HTMLAudioElement).paused, el.getAttribute('src')])).toEqual([true, null])
    } finally { release.open() }
  })
}
