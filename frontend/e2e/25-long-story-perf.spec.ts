import { expect, test } from '@playwright/test'

// v1.1.1 responsiveness probe: typing and scrolling in a 2,000-passage story.
test('typing stays responsive in a very long story', async ({ page, request }) => {
  test.setTimeout(240_000)
  const made = await request.post('/api/adventures', { data: { title: `Long story ${Date.now()}`, opening: 'The road begins.' } })
  const { id } = await made.json()
  const bundle = await (await request.get(`/api/adventures/${id}/export?format=json`)).json()
  const opening = bundle.messages[0]
  const messages = [opening]
  let parent = opening.id
  for (let i = 1; i < 2000; i++) {
    const user = i % 2 === 1
    const mid = `m-${i}-${Math.random().toString(36).slice(2, 8)}`
    messages.push({ ...opening, id: mid, parent_id: parent, seq: i, role: user ? 'user' : 'ai', action_type: user ? 'do' : 'continue',
      content: user ? `look around ${i}` : `Passage ${i}. The **lantern** sways as rain needles the shutters; *somewhere* a bell answers.\n\nMira says, "Not yet." She counts ${i} coins.` })
    parent = mid
  }
  bundle.messages = messages
  bundle.adventure.head_id = parent
  bundle.adventure.title = `Long story import ${Date.now()}`
  const imported = await request.post('/api/adventures/import', {
    multipart: { file: { name: 'long.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(bundle)) } },
  })
  expect(imported.ok(), await imported.text()).toBeTruthy()
  const adv = await imported.json()
  await page.goto(`/#adventure/${adv.id}`)
  await expect(page.locator('[id^="msg-"]').last()).toContainText('look around 1999', { timeout: 60_000 })
  const takeTurn = page.getByRole('button', { name: 'Take a turn', exact: true })
  if (await takeTurn.isVisible()) await takeTurn.click()
  const box = page.getByLabel('Your action')
  await box.click()
  await page.evaluate(() => {
    const w = window as unknown as { __events: number[] }
    w.__events = []
    new PerformanceObserver((list) => { for (const e of list.getEntries()) w.__events.push(e.duration) })
      .observe({ type: 'event', buffered: false, durationThreshold: 16 } as PerformanceObserverInit)
  })
  const text = 'I step carefully through the doorway and listen'
  const t0 = Date.now()
  for (const ch of text) await page.keyboard.type(ch)
  const typingMs = Date.now() - t0
  await expect(box).toHaveValue(text)
  const scroll = await page.evaluate(async () => {
    const el = document.querySelector('.story-scroller') as HTMLElement
    const frames: number[] = []
    let last = performance.now()
    for (let i = 0; i < 40; i++) {
      el.scrollTop -= 600
      await new Promise(requestAnimationFrame)
      const now = performance.now(); frames.push(now - last); last = now
    }
    return { maxFrameMs: Math.round(Math.max(...frames)), meanFrameMs: Math.round(frames.reduce((a, b) => a + b, 0) / frames.length) }
  })
  const events = await page.evaluate(() => (window as unknown as { __events: number[] }).__events)
  const result = { passages: 2000, keystrokes: text.length, typingMs, perKeyMs: Math.round(typingMs / text.length),
    slowInputEvents: events.length, worstInputEventMs: Math.round(Math.max(0, ...events)), ...scroll }
  console.log('PERF ' + JSON.stringify(result))
  expect(result.worstInputEventMs).toBeLessThan(100) // browser-side cost; wall time includes Playwright round trips
})
