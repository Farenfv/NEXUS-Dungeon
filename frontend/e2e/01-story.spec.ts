import { expect, test } from '@playwright/test'
import { act, actionInput, passage, startScenario, waitIdle } from './helpers.ts'

// One adventure, played through every story control in order.
test.describe.configure({ mode: 'serial' })

test.beforeEach(async ({ page }) => {
  page.on('dialog', (d) => d.accept()) // confirm() prompts (erase, delete…)
  await page.goto('/')
})

test('play, retry, switch branch, undo/redo, edit, erase, stop', async ({ page }) => {
  await startScenario(page, 'The Sunken Lantern', 'E2E Lantern')

  // A turn streams in and persists.
  await act(page, 'look around')
  await expect(passage(page, 'You look around')).toBeVisible()
  await expect(passage(page, '[Reply 1]')).toBeVisible()

  // Retry → a second version, kept as a branch.
  await page.getByRole('button', { name: /Retry/ }).click()
  await waitIdle(page)
  await expect(passage(page, '[Reply 2]')).toBeVisible()
  await expect(page.getByText('2/2')).toBeVisible()

  // Switch back to the first version.
  await page.getByRole('button', { name: 'Previous version' }).click()
  await expect(passage(page, '[Reply 1]')).toBeVisible()
  await expect(page.getByText('1/2')).toBeVisible()

  // Undo removes the whole turn (player action + reply); one Redo brings the turn back.
  await page.getByRole('button', { name: /Undo/ }).click()
  await expect(passage(page, 'You look around')).toHaveCount(0)
  await page.getByRole('button', { name: /Redo/ }).click()
  await expect(passage(page, 'You look around')).toBeVisible()
  await expect(passage(page, /\[Reply [12]\]/)).toBeVisible()
  await expect(page.getByRole('button', { name: /Redo/ })).toBeDisabled()

  // Inline edit of the AI passage (Ctrl+Enter saves).
  const reply = passage(page, /\[Reply [12]\]/)
  await reply.hover()
  await reply.getByRole('button', { name: /Edit/ }).click()
  const editor = page.locator('[id^="msg-"] textarea')
  await editor.fill('The tide rushes in, edited by hand.')
  await editor.press('Control+Enter')
  await expect(passage(page, 'edited by hand')).toBeVisible()

  // Reload: the edit persisted.
  await page.reload()
  await page.getByText('E2E Lantern').first().click()
  await expect(passage(page, 'edited by hand')).toBeVisible()

  // Erase from here removes that passage and everything after it.
  const edited = passage(page, 'edited by hand')
  await edited.hover()
  await edited.getByRole('button', { name: /Erase from here/ }).click()
  await expect(passage(page, 'edited by hand')).toHaveCount(0)
  await expect(passage(page, 'You look around')).toBeVisible()

  // Stop mid-reply keeps the partial text.
  await actionInput(page).fill('wait and listen')
  await actionInput(page).press('Enter')
  const stop = page.getByRole('button', { name: /■ Stop/ })
  await expect(stop).toBeVisible()
  await expect(page.getByTestId('streaming')).toContainText('[Reply') // first words have arrived
  await stop.click()
  await waitIdle(page)
  // The stopped reply is saved right after the action that prompted it, and is
  // much shorter than a complete fake reply (~45 words streamed at 0.1 s each).
  const last = page.locator('[id^="msg-"]').last()
  await expect(last).toContainText('[Reply')
  const text = (await last.locator('.prose-story').innerText()).trim()
  expect(text.split(/\s+/).length).toBeLessThan(30)
  await expect(page.locator('[id^="msg-"]').nth(-2)).toContainText('You wait and listen')
})

test('fork and save-as-scenario, then edit that scenario', async ({ page }) => {
  await page.getByText('E2E Lantern').first().click()
  await page.getByRole('button', { name: /Details/ }).click()
  const panel = page.getByRole('complementary', { name: 'Adventure details' })
  await panel.getByRole('button', { name: 'settings', exact: true }).click()

  await panel.getByRole('button', { name: /Save setup as scenario/ }).click()
  await expect(panel.getByText(/Saved as scenario/)).toBeVisible()

  await panel.getByRole('button', { name: /Fork into a new adventure/ }).click()
  await expect(page.locator('.game-toolbar')).toContainText('E2E Lantern (fork)')
  await expect(passage(page, 'You look around')).toBeVisible()

  // The saved scenario is in the browser, marked as yours, and editable.
  await page.getByRole('button', { name: /Your scenarios/ }).click()
  const card = page.locator('button', { hasText: 'E2E Lantern' }).filter({ hasText: 'yours' })
  await expect(card).toBeVisible()
  await card.click()
  await page.getByRole('dialog').getByRole('button', { name: 'Edit', exact: true }).click()
  const form = page.getByRole('dialog', { name: 'Edit scenario' })
  await form.locator('label:has-text("Description") + input').fill('Edited in the browser test')
  await form.getByRole('button', { name: 'Save scenario' }).click()
  await expect(page.locator('button', { hasText: 'Edited in the browser test' })).toBeVisible()
})

test('keyboard shortcuts: Alt+R retries, Alt+Z undoes', async ({ page }) => {
  await startScenario(page, 'Last Train to Vesper', 'E2E Shortcuts')
  await page.getByRole('button', { name: 'Read story', exact: true }).click()
  await act(page, 'check my ticket')
  await page.keyboard.press('Alt+r')
  await waitIdle(page)
  await expect(page.getByText(/^2\/2$/)).toBeVisible()
  await page.keyboard.press('Alt+z')
  await expect(passage(page, 'You check my ticket')).toHaveCount(0)
})
