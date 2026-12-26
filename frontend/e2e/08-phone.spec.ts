/// <reference lib="dom" />
import { mkdirSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { devices, expect, test } from '@playwright/test'
import { takeTurn } from './helpers.ts'

// Real Chrome mobile/touch emulation, not just a desktop browser resized.
// Viewport reductions below simulate keyboard space; no real OS keyboard opens.
test.use({ ...devices['Pixel 7'], viewport: { width: 390, height: 844 } })

test('touch phone: scenarios, details, multiline Send, streamed persistence and rotation', async ({ page, baseURL }, info) => {
  test.setTimeout(90_000)
  // Never let this regression create data in the ordinary app's database.
  expect(baseURL).toBe(`http://127.0.0.1:${process.env.NEXUS_E2E_UI_PORT ?? 5181}`)
  const models = await page.request.get('/api/models')
  expect(models.ok()).toBeTruthy()
  expect((await models.json()).models).toEqual(['fake-model'])

  const evidenceDir = info.outputPath('phone-check')
  mkdirSync(evidenceDir, { recursive: true })
  const geometry: unknown[] = []
  let actionRequests = 0
  page.on('request', (request) => {
    if (request.method() === 'POST' && /\/api\/adventures\/[^/]+\/actions$/.test(request.url())) actionRequests++
  })
  // A harmless ordinary story, created only in Playwright's isolated fake DB.
  const title = `Phone regression - the garden trail ${info.repeatEachIndex}`
  const opening = 'A lantern lights a garden trail. A friendly robin waits beside a wooden bridge.'
  const created = await page.request.post('/api/scenarios', {
    data: {
      title, description: 'Synthetic phone usability check.', mode: 'adventure', tags: 'synthetic',
      opening, system_prompt: '', plot_essentials: '', authors_note: '', characters: [], world_entries: [],
    },
  })
  expect(created.ok()).toBeTruthy()
  const scenario = await created.json()

  await page.goto('/')
  expect(await page.evaluate(() => ({
    coarse: matchMedia('(pointer: coarse)').matches,
    touchPoints: navigator.maxTouchPoints,
    mobileUA: /Android.*Mobile/.test(navigator.userAgent),
  }))).toEqual({ coarse: true, touchPoints: 1, mobileUA: true })

  // Navigation and scenario preview are operated with touch events.
  await page.getByRole('button', { name: 'Open navigation', exact: true }).tap()
  await expect(page.getByRole('button', { name: 'Close navigation', exact: true })).toHaveAttribute('aria-expanded', 'true')
  await page.getByRole('button', { name: /Your scenarios/ }).tap()
  await expect(page.getByRole('heading', { name: 'Scenarios', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open navigation', exact: true })).toHaveAttribute('aria-expanded', 'false')
  await page.getByLabel('Search scenarios').fill(title)
  await page.getByRole('button').filter({ hasText: title }).tap()
  const preview = page.getByRole('dialog', { name: title, exact: true })
  await expect(preview).toContainText(opening)
  const startResponse = page.waitForResponse((response) => response.request().method() === 'POST' && response.url().endsWith(`/api/scenarios/${scenario.id}/start`))
  await preview.getByRole('button', { name: /Play/ }).tap()
  const started = await startResponse
  expect(started.ok()).toBeTruthy()
  const adventure = await started.json()
  await expect(page.locator('.prose-story').first()).toContainText(opening)

  const input = page.getByPlaceholder(/Write what happens next/)
  const send = page.getByRole('button', { name: 'Send', exact: true })

  async function checkViewport(label: string) {
    // Measure BEFORE interaction: Playwright auto-scrolling must not conceal a clipped composer.
    const measured = await page.evaluate(() => {
      const rect = (element: Element | null) => {
        if (!element) return null
        const r = element.getBoundingClientRect()
        return { x: r.x, y: r.y, width: r.width, height: r.height, right: r.right, bottom: r.bottom }
      }
      const composer = document.querySelector('.game-composer')
      return {
        viewport: { width: innerWidth, height: innerHeight, visualWidth: visualViewport?.width, visualHeight: visualViewport?.height },
        bodyScrollWidth: document.body.scrollWidth, rootScrollWidth: document.documentElement.scrollWidth,
        toolbar: rect(document.querySelector('.game-toolbar')),
        composer: rect(composer), input: rect(composer?.querySelector('textarea') ?? null),
        send: rect(composer?.querySelector('.composer-submit') ?? null),
      }
    })
    geometry.push({ label, ...measured })
    writeFileSync(resolve(evidenceDir, 'geometry.json'), JSON.stringify(geometry, null, 2))
    await page.screenshot({ path: resolve(evidenceDir, `${label}.png`) })
    expect.soft(measured.viewport.width, `${label}: correct layout width`).toBe(page.viewportSize()!.width)
    expect.soft(measured.bodyScrollWidth, `${label}: body horizontal overflow`).toBeLessThanOrEqual(measured.viewport.width)
    expect.soft(measured.rootScrollWidth, `${label}: root horizontal overflow`).toBeLessThanOrEqual(measured.viewport.width)
    for (const name of ['composer', 'input', 'send'] as const) {
      const box = measured[name]
      expect.soft(box, `${label}: ${name} exists`).not.toBeNull()
      if (!box) continue
      expect.soft(box.width, `${label}: ${name} has width`).toBeGreaterThan(0)
      expect.soft(box.height, `${label}: ${name} has height`).toBeGreaterThan(0)
      expect.soft(box.x, `${label}: ${name} left`).toBeGreaterThanOrEqual(0)
      expect.soft(box.y, `${label}: ${name} top`).toBeGreaterThanOrEqual(0)
      expect.soft(box.right, `${label}: ${name} right`).toBeLessThanOrEqual(measured.viewport.width + 1)
      expect.soft(box.bottom, `${label}: ${name} bottom`).toBeLessThanOrEqual(measured.viewport.height + 1)
    }
  }

  async function checkDetails() {
    await page.getByRole('button', { name: /Details/ }).tap()
    const panel = page.getByRole('complementary', { name: 'Adventure details' })
    await expect(panel).toBeInViewport({ ratio: 1 })
    await panel.getByRole('button', { name: 'Close panel', exact: true }).tap()
    await expect(panel).toHaveCount(0)
  }

  await checkDetails()
  await takeTurn(page)
  await page.getByRole('radio', { name: 'Story', exact: true }).tap()
  await input.tap()
  await input.fill('I greet the robin.')
  await checkViewport('portrait-390x844')
  await page.setViewportSize({ width: 390, height: 480 })
  await expect(input).toBeFocused()
  await checkViewport('portrait-keyboard-space-simulation-390x480')

  // Enter from a coarse pointer must add a newline, not start a model request.
  await input.press('End')
  await input.press('Enter')
  await input.pressSequentially('We cross the bridge together.')
  const multiline = 'I greet the robin.\nWe cross the bridge together.'
  await expect(input).toHaveValue(multiline)
  expect(actionRequests, 'Enter must not submit on a touch phone').toBe(0)
  const beforeSend = await page.request.get(`/api/adventures/${adventure.id}/story`)
  expect(beforeSend.ok()).toBeTruthy()
  expect((await beforeSend.json()).path).toHaveLength(1)
  await expect(send).toBeEnabled()
  await send.tap()
  await expect(page.getByTestId('streaming')).toContainText('[Reply')
  await expect(page.getByRole('button', { name: /■ Stop/ })).toHaveCount(0, { timeout: 20_000 })
  expect(actionRequests).toBe(1)
  const reply = page.locator('[id^="msg-"]').last().locator('.prose-story')
  await expect(reply).toContainText(/\[Reply \d+\]/)
  const replyText = (await reply.innerText()).trim()
  const persisted = await page.request.get(`/api/adventures/${adventure.id}/story`)
  expect(persisted.ok()).toBeTruthy()
  const saved = (await persisted.json()).path
  expect(saved).toHaveLength(3)
  expect(saved[1].content).toBe(multiline)
  expect(saved[2].role).toBe('ai')
  expect(saved[2].content.trim()).toBe(replyText)

  // Keep the taller multiline composer while rotating to a short landscape.
  await takeTurn(page)
  await input.fill('The garden is peaceful.')
  await page.setViewportSize({ width: 844, height: 390 })
  await checkViewport('landscape-844x390')
  await checkDetails()
  await input.tap()
  await page.setViewportSize({ width: 844, height: 250 })
  await expect(input).toBeFocused()
  await checkViewport('landscape-keyboard-space-simulation-844x250')

  await page.setViewportSize({ width: 390, height: 844 })
  await page.reload()
  await page.getByRole('button', { name: 'Open navigation', exact: true }).tap()
  await page.locator('#app-navigation nav').getByText(title, { exact: true }).tap()
  await expect(page.locator('[id^="msg-"]').last().locator('.prose-story')).toHaveText(replyText)
  await info.attach('phone-geometry', { path: resolve(evidenceDir, 'geometry.json'), contentType: 'application/json' })
})
