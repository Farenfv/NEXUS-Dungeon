import { join } from 'node:path'
import { type Page, expect, test } from '@playwright/test'
import { actionInput, takeTurn, waitIdle } from './helpers.ts'

const shots = join(import.meta.dirname, '..', '..', 'docs', 'evidence', 'mechanics-ui')

async function openAdventure(page: Page, title: string) {
  const made = await page.request.post('/api/adventures', { data: { title, opening: 'A rusted door blocks the vault.', model_name: 'fake-model', track_state: false, auto_summarize: false } })
  expect(made.ok()).toBeTruthy()
  const adventure = await made.json()
  await page.goto(`/#adventure/${adventure.id}`)
  await expect(page.locator('.prose-story').first()).toContainText('rusted door')
  return adventure as { id: string }
}

async function detailsTab(page: Page, tab: string) {
  await page.getByRole('button', { name: 'Details', exact: true }).click()
  const panel = page.getByRole('complementary', { name: 'Adventure details' })
  await panel.getByRole('button', { name: tab, exact: true }).click()
  return panel
}

test('a d20 script is created from a template, tested, enabled and reported on a fake-model turn', async ({ page }) => {
  const adventure = await openAdventure(page, `Dice rules ${Date.now()}`)
  const panel = await detailsTab(page, 'mechanics')
  await expect(panel.getByText('No scripts yet.')).toBeVisible()
  await panel.getByLabel('Script template').selectOption({ label: 'd20 check on Do actions' })
  await panel.getByRole('button', { name: 'Add script', exact: true }).click()
  const card = panel.getByTestId('mechanics-script')
  await expect(card).toContainText('context · off')
  await expect(card.getByLabel('Script source')).toHaveValue(/mechanics\.roll\('1d20'\)/)

  // Dry run with the saved source; nothing is committed.
  await card.getByRole('button', { name: 'Test script', exact: true }).click()
  const result = card.getByRole('status', { name: 'Test result' })
  await expect(result).toContainText(/d20 = \d+ \((critical )?(success|failure)\)/)
  await expect(result).toContainText(/\[Dice check: d20 = \d+ against 11/)
  await expect(result).toContainText('nothing saved')

  // Enabling needs explicit consent.
  page.once('dialog', (dialog) => dialog.accept())
  await card.getByRole('button', { name: /^Enable / }).click()
  await expect(card).toContainText('context · enabled')
  const listed = await (await page.request.get(`/api/adventures/${adventure.id}/mechanics`)).json()
  expect(listed.scripts).toHaveLength(1)
  expect(listed.scripts[0].enabled).toBe(true)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.screenshot({ path: join(shots, 'mechanics-panel-phone.png') })
  await page.setViewportSize({ width: 1400, height: 900 })
  await panel.getByRole('button', { name: 'Close panel', exact: true }).click()
  await expect(panel).toHaveCount(0)

  await takeTurn(page)
  await actionInput(page).fill('force the rusted door open')
  await actionInput(page).press('Enter')
  await waitIdle(page)
  const note = page.getByTestId('mechanics-note')
  await expect(note).toBeVisible()
  await expect(note).toContainText(/d20 = \d+ \((critical )?(success|failure)\)/)
  await expect(page.locator('[id^="msg-"]', { hasText: '[Reply' }).last()).not.toContainText('Dice check')

  // The committed per-branch result carries the same roll.
  const after = await (await page.request.get(`/api/adventures/${adventure.id}/mechanics`)).json()
  expect(after.rolls.length).toBeGreaterThanOrEqual(1)
  expect(after.rolls.at(-1).expression).toBe('1d20')
  await expect(note).toContainText(`d20 = ${after.rolls.at(-1).total}`)

  await page.setViewportSize({ width: 390, height: 844 })
  await expect(note).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  await page.screenshot({ path: join(shots, 'mechanics-turn-note-phone.png') })
})
