import { readFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'
import { act, cardPng, cardV2, passage, startScenario, tempFile } from './helpers.ts'

test.describe.configure({ mode: 'serial' })

test.beforeEach(async ({ page }) => {
  page.on('dialog', (d) => d.accept())
  await page.goto('/')
})

test('export an adventure as archive, HTML and Markdown, then import the archive', async ({ page }) => {
  await startScenario(page, 'The Iron Marches', 'E2E Export <&>')
  await page.getByRole('button', { name: 'Read story', exact: true }).click()
  await act(page, 'raise the banner')

  await page.getByText('⇩ Export').click()
  const [zip] = await Promise.all([page.waitForEvent('download'), page.getByRole('menuitem', { name: /Full archive/ }).click()])
  expect(zip.suggestedFilename()).toMatch(/\.nexus\.zip$/)
  const zipPath = await zip.path()

  await page.getByText('⇩ Export').click()
  const [html] = await Promise.all([page.waitForEvent('download'), page.getByRole('menuitem', { name: /Readable page/ }).click()])
  const htmlText = readFileSync(await html.path(), 'utf-8')
  expect(htmlText).toContain('<title>E2E Export &lt;&amp;&gt;</title>')
  expect(htmlText).toContain('You raise the banner')

  await page.getByText('⇩ Export').click()
  const [md] = await Promise.all([page.waitForEvent('download'), page.getByRole('menuitem', { name: /Plain text/ }).click()])
  expect(readFileSync(await md.path(), 'utf-8')).toContain('# E2E Export <&>')

  // Import the archive: a new, independent copy opens.
  await page.getByTestId('import-adventure').setInputFiles(zipPath)
  await expect(page.locator('.game-toolbar')).toContainText('E2E Export <&> (imported)')
  await page.getByRole('button', { name: 'Read story', exact: true }).click()
  await expect(passage(page, 'You raise the banner')).toBeVisible()
  await expect(passage(page, '[Reply')).toBeVisible()
})

test('a bad import file shows a readable error', async ({ page }) => {
  await page.getByTestId('import-adventure').setInputFiles(tempFile('bad.json', '{"format": "something-else"}'))
  await expect(page.getByRole('alert')).toContainText('Not a NEXUS Dungeon adventure export')
})

test('import a character card as a scenario, play it, export the card', async ({ page }) => {
  await page.getByRole('button', { name: /Your scenarios/ }).click()
  await page.getByTestId('import-card-scenario').setInputFiles(tempFile('maren.png', cardPng(cardV2('Maren'))))
  const dialog = page.getByRole('dialog', { name: 'Maren' })
  await expect(dialog).toBeVisible()
  await expect(dialog.locator('img')).toBeVisible() // cover art from the card
  await expect(dialog).toContainText('Maren raises the lantern') // greeting with {{char}} filled in
  await dialog.getByRole('button', { name: /Play/ }).click()
  await expect(passage(page, 'Maren raises the lantern')).toBeVisible()

  await page.getByRole('button', { name: /Details/ }).click()
  const panel = page.getByRole('complementary', { name: 'Adventure details' })
  await panel.getByRole('button', { name: 'characters', exact: true }).click()
  await expect(panel.getByText('Maren', { exact: true })).toBeVisible()
  await expect(panel.locator('img').first()).toBeVisible() // portrait = card art

  const [png] = await Promise.all([page.waitForEvent('download'), panel.getByRole('link', { name: '⇩ PNG' }).click()])
  expect(png.suggestedFilename()).toBe('Maren.png')
  const bytes = readFileSync(await png.path())
  expect(bytes.subarray(1, 4).toString()).toBe('PNG')
  expect(bytes.includes(Buffer.from('ccv3'))).toBe(true)

  // Import a second card (JSON) straight into this adventure; its lorebook lands in World.
  await panel.getByTestId('import-card').setInputFiles(tempFile('ash.json', JSON.stringify(cardV2('Ash'))))
  await expect(panel.getByRole('status').filter({ hasText: 'Imported Ash.' })).toBeVisible()
  await panel.getByRole('button', { name: 'world', exact: true }).click()
  await expect(panel.getByRole('button', { name: /^The Lamp\b/ })).toBeVisible()
})

test('back up, verify, change settings, and restore from the Settings window', async ({ page, request }) => {
  const retained = await request.post('/api/adventures', { data: { title: 'Present before the backup' } })
  expect(retained.ok()).toBeTruthy()
  await page.reload()
  await expect(page.getByRole('button', { name: 'Open Present before the backup', exact: true })).toBeVisible()
  await page.getByRole('button', { name: /⚙ Settings/ }).click()
  const settings = page.getByRole('dialog', { name: 'Settings' })
  await settings.getByRole('button', { name: 'Backups', exact: true }).click()
  await settings.getByRole('button', { name: /Back up now/ }).click()
  await expect(settings.getByRole('status')).toContainText('Backed up')
  const list = settings.getByTestId('backup-list')
  await expect(list).toContainText('manual')

  await list.getByRole('button', { name: 'Verify' }).first().click()
  await expect(settings.getByRole('status')).toContainText('intact')

  await settings.getByLabel('Automatic backups to keep').fill('7')
  await settings.getByRole('button', { name: 'Save settings' }).click()
  await expect(settings).toHaveCount(0)
  await page.getByRole('button', { name: /⚙ Settings/ }).click()
  await page.getByRole('dialog', { name: 'Settings' }).getByRole('button', { name: 'Backups', exact: true }).click()
  await expect(page.getByRole('dialog', { name: 'Settings' }).getByLabel('Automatic backups to keep')).toHaveValue('7')

  // Something created after the backup disappears when the backup is restored.
  const r = await request.post('/api/adventures', { data: { title: 'Made after the backup' } })
  expect(r.ok()).toBeTruthy()
  await page.reload()
  await expect(page.getByRole('button', { name: 'Open Made after the backup', exact: true })).toBeVisible()

  await page.getByRole('button', { name: /⚙ Settings/ }).click()
  const s2 = page.getByRole('dialog', { name: 'Settings' })
  await s2.getByRole('button', { name: 'Backups', exact: true }).click()
  const manualRow = s2.getByTestId('backup-list').locator('div.flex', { hasText: 'manual' }).first()
  await manualRow.getByRole('button', { name: 'Restore' }).click()
  await expect(s2.getByRole('status')).toContainText('Restored')
  await page.waitForLoadState('load')
  await expect(page.getByText('Made after the backup')).toHaveCount(0, { timeout: 15_000 })
  await expect(page.getByRole('button', { name: 'Open Present before the backup', exact: true })).toBeVisible()
})
