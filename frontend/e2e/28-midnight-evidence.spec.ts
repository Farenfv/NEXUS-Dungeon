/// <reference lib="dom" />
import { devices, expect, test, type Page, type TestInfo } from '@playwright/test'
import type { ImageJob } from '../src/api.ts'
import { tempFile } from './helpers.ts'

const opening = 'At low tide, the causeway appeared a stone at a time. Mara waited beside the last lantern, watching its reflection break into pieces.\n\nBeyond the harbour, a bell rang once. Nobody on the quay moved until the echo had gone. A folded letter lay on the wall between you, its seal softened by the salt air.\n\n“The road will hold for another hour,” Mara said. “Less if the wind turns.”'
const description = 'A lantern keeper and an unopened letter on the edge of an empty harbour.'
const artwork = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 540"><rect width="960" height="540" fill="#182437"/><circle cx="702" cy="126" r="49" fill="#e1dbc7"/><path fill="#252c46" d="M0 314 208 214l170 96 220-103 214 89 148-52v296H0z"/><path fill="#151c2a" d="M0 340h960v200H0z"/><path fill="#262f47" d="M551 386h299l-109 9h-134zm-100 42h448l-116 5H500zm170 37h160l-58 8z"/><path fill="#090d16" d="m0 491 336-83 56 7L125 540H0zm296-147h9v78h-9zm-112 26h11v80h-11z"/><circle cx="300" cy="349" r="8" fill="#e8ba7e"/><circle cx="189" cy="374" r="9" fill="#e8ba7e"/></svg>`

async function shot(page: Page, info: TestInfo, name: string) {
  await page.mouse.move(0, 0)
  await page.screenshot({ path: info.outputPath(`${name}.png`), animations: 'disabled', scale: 'css' })
}

async function adventure(page: Page, title: string) {
  const response = await page.request.post('/api/adventures', { data: { title, opening, description, mode: 'adventure' } })
  expect(response.ok()).toBeTruthy()
  return (await response.json()).id as string
}

test.use({ launchOptions: { args: ['--disable-gpu', '--disable-background-networking'] } })
test.beforeEach(async ({ context, baseURL }) => {
  // Nothing outside the isolated app may load (including third-party covers).
  await context.route('**/*', (route) => new URL(route.request().url()).origin === baseURL ? route.fallback() : route.abort())
})

test('desktop gallery, lightbox, narrator voice, and import sheet', async ({ page }, info) => {
  const id = await adventure(page, 'The Last Lantern')
  const job: ImageJob = {
    id: 'noir-proof-art', adventure_id: id, kind: 'scene', message_id: null, character_id: null,
    user_prompt: '', prompt: 'Moonrise at the causeway', width: 960, height: 540, seed: 42, status: 'done',
    error: '', nsfw: false, seconds: 0, created_at: '2026-11-26T00:00:00Z',
  }
  // Local hand-authored fixture for the real gallery/lightbox; never queue a render.
  await page.route(`**/api/adventures/${id}/images`, (route) => route.fulfill({ json: [job] }))
  await page.route(`**/api/images/${job.id}/file`, (route) => route.fulfill({ contentType: 'image/svg+xml', body: artwork }))
  await page.route('**/api/voice/status', (route) => route.fulfill({ json: { ready: true, preset: 'Elder Storyteller', detail: '' } }))
  await page.route('**/api/voice/presets', (route) => route.fulfill({ json: [
    { key: 'elder', name: 'Elder Storyteller', selected: true }, { key: 'warm', name: 'Warm Narrator', selected: false },
  ] }))
  await page.goto(`/#adventure/${id}`)
  await expect(page.locator('.prose-story').first()).toContainText('Mara waited')
  const voice = page.getByRole('button', { name: 'Narrator voice' })
  await voice.click()
  const playback = page.getByRole('group', { name: 'Narrator playback' })
  await expect(playback.getByRole('combobox', { name: 'Voice' })).toHaveValue('elder')
  await expect(playback).toHaveCSS('background-color', 'rgb(17, 18, 26)')
  await shot(page, info, 'desktop-voice')
  await voice.click()
  await page.getByRole('button', { name: 'Details', exact: true }).click()
  const details = page.getByRole('complementary', { name: 'Adventure details' })
  await details.getByRole('button', { name: 'gallery', exact: true }).click()
  const thumb = details.getByRole('button', { name: `Open illustration: ${job.prompt}` })
  await expect.poll(() => thumb.locator('img').evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0)
  await expect(details.locator('.gallery-card')).toHaveCSS('background-color', 'rgb(27, 29, 39)')
  await shot(page, info, 'desktop-gallery')
  await thumb.click()
  const lightbox = page.getByRole('dialog', { name: 'Story illustration' })
  await expect(lightbox).toHaveCSS('background-color', 'rgb(8, 9, 13)')
  await expect(lightbox.getByRole('link', { name: /Save/ })).toBeVisible()
  await shot(page, info, 'desktop-lightbox')
  await page.keyboard.press('Escape')
  await expect(lightbox).toBeHidden()
  await page.getByRole('button', { name: /Your scenarios/ }).click()
  await page.getByTestId('open-aid-wizard').click()
  const wizard = page.getByTestId('aid-wizard')
  await wizard.getByTestId('aid-add-file').setInputFiles(tempFile('last-lantern.scenario.json', JSON.stringify({ title: 'The Last Lantern', description, prompt: opening })))
  await expect(wizard.getByTestId('aid-summary')).toContainText('The Last Lantern')
  await expect(wizard).toHaveCSS('background-color', 'rgb(17, 18, 26)')
  await shot(page, info, 'desktop-import')
})

test.describe('touch appearance', () => {
  const { deviceScaleFactor, hasTouch, isMobile, userAgent } = devices['Pixel 7']
  test.use({ viewport: { width: 390, height: 844 }, deviceScaleFactor, hasTouch, isMobile, userAgent })

  test('phone library, blue accent settings sheet, and cast stay within the viewport', async ({ page }, info) => {
    const title = 'A Signal Across the Harbour'
    const id = await adventure(page, title)
    expect((await page.request.post(`/api/adventures/${id}/characters`, { data: { name: 'Mara Vale', description: 'Keeps the last lantern on the causeway lit.' } })).ok()).toBeTruthy()
    await page.goto('/#library')
    await expect(page.locator('.library-list')).toContainText(title)
    const nav = page.getByRole('navigation', { name: 'Phone navigation' })
    await expect(nav.getByRole('button', { name: 'Library' })).toHaveAttribute('aria-current', 'page')
    await expect(page.getByText('Continue playing', { exact: true }).filter({ visible: true })).toHaveCount(2)
    await expect(page.getByRole('group', { name: 'Filter by experience' })).toBeVisible()
    await shot(page, info, 'phone-library')
    await nav.getByRole('button', { name: 'Settings' }).tap()
    const settings = page.getByRole('dialog', { name: 'Settings' })
    await settings.getByRole('button', { name: 'Reading', exact: true }).tap()
    await settings.getByText('Neon blue', { exact: true }).tap()
    await expect(settings.getByRole('radio', { name: 'Neon blue' })).toBeChecked()
    await expect(settings.getByRole('button', { name: 'Done' })).toHaveCSS('background-color', 'rgb(87, 155, 255)')
    await shot(page, info, 'phone-settings-blue')
    await settings.getByRole('button', { name: 'Done' }).tap()
    await page.getByRole('button', { name: `Resume ${title}` }).tap()
    await page.getByRole('button', { name: 'Details', exact: true }).tap()
    const details = page.getByRole('complementary', { name: 'Adventure details' })
    await details.getByRole('button', { name: 'characters', exact: true }).tap()
    await expect(details.getByRole('button', { name: /Mara Vale/ })).toBeVisible()
    const box = (await details.boundingBox())!
    expect(box.x).toBeGreaterThanOrEqual(0)
    expect(box.x + box.width).toBeLessThanOrEqual(390)
    expect(box.y + box.height).toBeLessThanOrEqual(844)
    await shot(page, info, 'phone-cast-blue')
  })
})
