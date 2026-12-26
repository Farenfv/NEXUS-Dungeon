import { expect, test } from '@playwright/test'
import { act, passage } from './helpers.ts'

// Discover → AI Dungeon through the browser companion. The backend runs with
// NEXUS_FAKE_DISCOVER=1, so a stand-in answers the companion's jobs with canned scenarios.

test.describe.configure({ mode: 'serial' })
test.skip(process.env.VITE_NEXUS_AID_COMPANION !== '1', 'Browser companion is paused in the product; opt in to test its legacy development path.')

test.beforeEach(async ({ page, baseURL }) => {
  await page.route('**/*', (route) => new URL(route.request().url()).origin === baseURL ? route.continue() : route.abort())
  page.on('dialog', (d) => d.accept())
  await page.goto('/')
  await page.getByRole('button', { name: '🧭 Discover' }).click()
  await page.getByRole('tab', { name: 'AI Dungeon' }).click()
  await expect(page.getByTestId('aid-companion')).toContainText('Companion connected')
})

const cards = (page: import('@playwright/test').Page) => page.getByTestId('aid-card')
const preview = (page: import('@playwright/test').Page) => page.getByTestId('aid-preview')

test('browse, search, filter and page through AI Dungeon scenarios', async ({ page }) => {
  await expect(cards(page).first()).toBeVisible()
  // Scrolling works whether auto-pagination has already completed or not.
  // Do not wait for a Load more button that the observer may remove mid-click.
  await cards(page).last().scrollIntoViewIfNeeded()
  await page.mouse.wheel(0, 3000)
  await expect(cards(page)).toHaveCount(4)
  await expect(cards(page).first()).toContainText('The Lantern Road')
  await expect(cards(page).first()).toContainText('by QuillSmith')
  await expect(page.getByTestId('aid-grid')).not.toContainText('After Hours') // Default search filters are Everyone + Teen.
  await page.getByLabel('Search AI Dungeon').fill('harbor')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await expect(cards(page)).toHaveCount(1)
  await expect(cards(page).first()).toContainText('Harbor of Glass')
  await page.getByLabel('Search AI Dungeon').fill('')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByRole('button', { name: 'rpg', exact: true }).click()
  await expect(cards(page)).toHaveCount(1)
  await expect(cards(page).first()).toContainText('Dice & Dragons')
  await page.getByRole('button', { name: 'rpg', exact: true }).click()
  await page.getByLabel('Sort AI Dungeon results').selectOption('popular')
  await expect(cards(page).first()).toContainText('Pick Your Path')
  const adult = page.getByRole('checkbox', { name: 'Include adult (18+) listings', exact: true })
  const mature = page.getByRole('checkbox', { name: 'Mature', exact: true })
  await expect(mature).toHaveCount(0)
  await adult.check()
  await mature.check()
  await page.getByLabel('Search AI Dungeon').fill('After Hours')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await expect(cards(page)).toHaveCount(1)
  await expect(cards(page).first()).toContainText('After Hours')
  await adult.uncheck()
  await expect(mature).toHaveCount(0)
  await expect(page.getByTestId('aid-grid')).not.toContainText('After Hours')
})

test('preview a scenario with story cards and questions, then Import & Play', async ({ page }) => {
  await cards(page).filter({ hasText: 'Harbor of Glass' }).getByRole('button', { name: /Harbor of Glass/ }).last().click()
  const p = preview(page)
  await expect(p).toContainText('by QuillSmith')
  await expect(p.getByTestId('aid-cards')).toContainText('3 story cards')
  await p.getByLabel('Your character’s name').fill('Odalys')
  await p.getByLabel('What is your trade?').fill('Glassblowing')
  await expect(p).toContainText('Glassblowing is your trade.')
  await p.getByRole('button', { name: '▶ Import & Play' }).click()
  await expect(passage(page, 'Glassblowing is your trade.')).toBeVisible()
  await act(page, 'ask Mira about the harbor')
  await expect(passage(page, /Reply|narrator|harbor/i).last()).toBeVisible()
})

test('multiple-choice scenario: pick a path down to a leaf, customize, save, imported badge', async ({ page }) => {
  await cards(page).filter({ hasText: 'Pick Your Path' }).getByRole('button', { name: /Pick Your Path/ }).last().click()
  const p = preview(page)
  await expect(p.getByRole('button', { name: '▶ Import & Play' })).toBeDisabled()
  await p.getByTestId('aid-options').getByRole('button', { name: 'fantasy' }).click()
  await expect(p.getByRole('button', { name: '▶ Import & Play' })).toBeDisabled() // not a leaf yet
  await p.getByTestId('aid-options').getByRole('button', { name: 'knight' }).click()
  await expect(p).toContainText('a knight of Larion')
  await p.getByRole('button', { name: /Customize/ }).click()
  await p.getByLabel('Title').fill('Knight of Larion')
  await p.getByRole('button', { name: 'Save scenario' }).click()
  await expect(p).toContainText('Saved to your scenarios.')
  await page.keyboard.press('Escape')
  await expect(cards(page).filter({ hasText: 'Pick Your Path' }).getByTestId('imported-badge')).toBeVisible()
  await cards(page).filter({ hasText: 'Pick Your Path' }).getByRole('button', { name: /Pick Your Path/ }).last().click()
  await preview(page).getByTestId('aid-options').getByRole('button', { name: 'fantasy' }).click()
  await preview(page).getByTestId('aid-options').getByRole('button', { name: 'wizard' }).click()
  await preview(page).getByRole('button', { name: 'Save scenario' }).click()
  await preview(page).getByRole('button', { name: 'Open Scenarios →' }).click()
  await expect(page.getByText('Knight of Larion').first()).toBeVisible()
  await expect(page.getByText('Pick Your Path — fantasy › wizard').first()).toBeVisible()
})

test('scripted scenario shows what will not run; favorites appear under Saved', async ({ page }) => {
  await page.getByLabel('Search AI Dungeon').fill('Dice & Dragons')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await cards(page).filter({ hasText: 'Dice & Dragons' }).getByRole('button', { name: /Dice & Dragons/ }).last().click()
  const p = preview(page)
  await expect(p.getByTestId('aid-notes')).toContainText('script(s) found')
  await p.getByRole('button', { name: '♡ Favorite' }).click()
  await expect(p.getByRole('button', { name: '♥ Favorited' })).toBeVisible()
  await page.keyboard.press('Escape')
  await page.getByRole('tab', { name: 'Saved' }).click()
  await expect(page.getByTestId('discover-card').filter({ hasText: 'Dice & Dragons' })).toBeVisible()
  await page.getByTestId('discover-card').filter({ hasText: 'Dice & Dragons' }).getByRole('button', { name: /Dice & Dragons/ }).last().click()
  await expect(preview(page)).toContainText('A dragon circles above.')
})
