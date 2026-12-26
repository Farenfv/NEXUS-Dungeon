/// <reference lib="dom" />
import { expect, test, type Page } from '@playwright/test'

const key = 'nexus-reading-preferences-v1'
const violet = 'rgb(150, 117, 255)'
const blue = 'rgb(87, 155, 255)'
test.use({ actionTimeout: 8_000, launchOptions: { args: ['--disable-gpu', '--disable-background-networking'] } })

async function openReading(page: Page) {
  await page.getByRole('button', { name: /Settings/ }).filter({ visible: true }).first().click()
  const dialog = page.getByRole('dialog', { name: 'Settings' })
  await dialog.getByRole('button', { name: 'Reading', exact: true }).click()
  return dialog
}

test('fresh browsers render the Midnight Black palette across the library, portaled settings, and reader', async ({ page }, info) => {
  expect((await (await page.request.get('/api/models')).json()).models).toEqual(['fake-model'])
  const result = await page.request.post('/api/adventures', { data: { title: `Midnight palette ${info.repeatEachIndex}`, opening: 'A light burned at the end of the pier.' } })
  expect(result.ok()).toBeTruthy()
  const { id } = await result.json()
  await page.goto('/#library')
  const create = page.getByRole('button', { name: 'New adventure' })
  await expect(page.locator('.app-shell')).toHaveCSS('background-color', 'rgb(8, 9, 13)')
  await expect(page.locator('.nx-sidebar')).toHaveCSS('background-color', 'rgb(17, 18, 26)')
  await expect(page.getByRole('button', { name: `Continue Midnight palette ${info.repeatEachIndex}` })).toHaveCSS('background-color', violet)
  await create.focus()
  await expect(create).toHaveCSS('outline-color', blue)
  const settings = await openReading(page)
  await expect(settings).toHaveCSS('background-color', 'rgb(17, 18, 26)')
  await expect(settings.getByLabel('Page tone')).toHaveValue('midnight')
  await expect(settings.getByRole('radio', { name: 'Neon violet' })).toBeChecked()
  await expect(settings.getByRole('region', { name: 'Reading preview' })).toHaveCSS('background-color', 'rgb(8, 9, 13)')
  await settings.getByRole('button', { name: 'Done' }).click()
  await page.goto(`/#adventure/${id}`)
  await expect(page.locator('.story-scroller')).toHaveCSS('background-color', 'rgb(8, 9, 13)')
  await expect(page.locator('.prose-story').first()).toHaveCSS('color', 'rgb(233, 231, 241)')
})

test('upgrading a saved reading profile preserves its choices; accent applies across portals and survives reload', async ({ page }) => {
  const legacy = { face: 'sans', spacing: 'airy', width: 'wide', tone: 'charcoal' }
  await page.addInitScript(({ key, legacy }) => {
    if (!localStorage.getItem(key)) localStorage.setItem(key, JSON.stringify(legacy))
  }, { key, legacy })
  await page.goto('/#library')
  const settings = await openReading(page)
  await expect(settings.getByLabel('Typeface')).toHaveValue(legacy.face)
  await expect(settings.getByLabel('Line spacing')).toHaveValue(legacy.spacing)
  await expect(settings.getByLabel('Page width')).toHaveValue(legacy.width)
  await expect(settings.getByLabel('Page tone')).toHaveValue(legacy.tone)
  expect(await page.evaluate((k) => JSON.parse(localStorage.getItem(k)!), key)).toEqual(legacy)
  await settings.getByRole('radio', { name: 'Neon blue' }).check()
  await expect(settings.getByRole('button', { name: 'Done' })).toHaveCSS('background-color', blue)
  await settings.getByRole('button', { name: 'Done' }).click()
  await page.reload()
  const create = page.getByRole('button', { name: 'New adventure' })
  await expect(page.locator('html')).toHaveAttribute('data-nx-accent', 'blue')
  await create.click()
  const newAdventure = page.getByRole('dialog', { name: 'New adventure' })
  await expect(newAdventure.getByRole('button', { name: 'Start adventure' })).toHaveCSS('background-color', blue)
  await newAdventure.getByRole('button', { name: 'Cancel' }).click()
  await openReading(page)
  await expect(settings.getByRole('radio', { name: 'Neon blue' })).toBeChecked()
  await expect(settings.getByLabel('Page tone')).toHaveValue('charcoal')
  await settings.getByRole('button', { name: 'Reset reading preferences' }).click()
  await expect(settings.getByLabel('Page tone')).toHaveValue('midnight')
  await expect(settings.getByLabel('Typeface')).toHaveValue('serif')
  await expect(settings.getByRole('radio', { name: 'Neon violet' })).toBeChecked()
})

test('unknown preference fields fall back independently without losing valid legacy tone', async ({ page }) => {
  await page.addInitScript((key) => localStorage.setItem(key, JSON.stringify({ face: 'sans', spacing: null, width: 'huge', tone: 'ink', accent: 'unknown' })), key)
  await page.goto('/#library')
  const settings = await openReading(page)
  await expect(settings.getByLabel('Page tone')).toHaveValue('ink')
  await expect(settings.getByLabel('Typeface')).toHaveValue('sans')
  await expect(settings.getByLabel('Line spacing')).toHaveValue('balanced')
  await expect(settings.getByLabel('Page width')).toHaveValue('standard')
  await expect(settings.getByRole('radio', { name: 'Neon violet' })).toBeChecked()
})