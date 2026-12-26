import { expect, test, type Page } from '@playwright/test'
import { passage, tempFile } from './helpers.ts'

// Discover runs against canned provider data (NEXUS_FAKE_DISCOVER=1): the same
// URLs the real Chub/RisuRealm adapters call, answered locally.

test.describe.configure({ mode: 'serial' })

test.beforeEach(async ({ page, baseURL }) => {
  await page.route('**/*', (route) => new URL(route.request().url()).origin === baseURL ? route.continue() : route.abort())
  page.on('dialog', (d) => d.accept())
  await page.goto('/')
})

const cards = (page: Page) => page.getByTestId('discover-card')
const card = (page: Page, title: string) => cards(page).filter({ hasText: title })

async function openDiscover(page: Page) {
  await page.getByRole('button', { name: '🧭 Discover' }).click()
  const offline = page.getByTestId('discover-offline')
  if (await offline.isVisible().catch(() => false)) {
    await page.getByRole('button', { name: 'Browse online libraries' }).click()
  }
  await expect(page.getByTestId('discover-grid')).toBeVisible()
}

test('opt in, browse tabs, genres, search, and see provider attribution', async ({ page }) => {
  await page.getByRole('button', { name: '🧭 Discover' }).click()
  await expect(page.getByTestId('discover-offline')).toContainText('Online library browsing is optional')
  await page.getByRole('button', { name: 'Browse online libraries' }).click()

  // Adventures tab (default): Chub "Adventure" topic + RisuRealm keyword results, interleaved.
  await expect(card(page, 'Fantasy Tale 01')).toBeVisible()
  await expect(card(page, 'Risu Wanderer')).toBeVisible()
  await expect(card(page, 'Fantasy Tale 01')).toContainText('by tester')
  await expect(card(page, 'Risu Wanderer')).toContainText('CC BY-NC 4.0')
  await expect(card(page, 'Scenario')).toHaveCount(0) // no "Sci-Fi Tale 02" (a Scenario card) on the Adventures tab

  await page.getByRole('button', { name: 'Horror', exact: true }).click()
  await expect(card(page, 'Fantasy Tale 01')).toHaveCount(0)
  await expect(card(page, 'Horror Tale 13')).toBeVisible()
  for (const t of await cards(page).locator('.font-medium').allTextContents()) expect(t).toMatch(/Horror|Risu/)

  await page.getByRole('button', { name: 'All genres' }).click()
  await page.getByRole('tab', { name: 'Characters' }).click()
  await page.getByLabel('Search community libraries').fill('Tale 07')
  await page.getByLabel('Search community libraries').press('Enter')
  await expect(cards(page)).toHaveCount(1)
  await expect(cards(page).first()).toContainText('Sci-Fi Tale 07')

  // Fresh Discover results do not include adult-rated listings.
  await page.getByLabel('Search community libraries').fill('velvet')
  await page.getByLabel('Search community libraries').press('Enter')
  await expect(page.getByText('Nothing found', { exact: false })).toBeVisible()
  await expect(card(page, 'Velvet Night')).toHaveCount(0)
  await expect(page.getByRole('checkbox', { name: 'Include adult (18+) listings', exact: true })).not.toBeChecked()
})

test('infinite scroll loads the next page', async ({ page }) => {
  await openDiscover(page)
  await page.getByRole('tab', { name: 'Characters' }).click()
  await page.getByLabel('Provider').selectOption('chub')
  await expect(cards(page)).toHaveCount(24)
  await page.getByTestId('discover-grid').locator('article').last().scrollIntoViewIfNeeded()
  await page.mouse.wheel(0, 5000)
  await expect(cards(page)).toHaveCount(30)
  await expect(page.getByRole('button', { name: 'Load more' })).toHaveCount(0)
})

test('favorite, preview, choose a greeting, Import & Play, then see the imported badge', async ({ page }) => {
  await openDiscover(page)
  await page.getByRole('tab', { name: 'Characters' }).click()
  await page.getByLabel('Provider').selectOption('chub')
  await page.getByRole('button', { name: 'Add Mystery Tale 05 to favorites' }).click()
  await expect(page.getByRole('button', { name: 'Remove Mystery Tale 05 from favorites' })).toBeVisible()

  await card(page, 'Mystery Tale 05').getByRole('button', { name: /Mystery Tale 05/ }).last().click()
  const dlg = page.getByRole('dialog', { name: 'Mystery Tale 05' })
  await expect(dlg.getByTestId('discover-preview')).toContainText('looks up from the hearth. Welcome, you.')
  await expect(dlg).toContainText('Lorebook (1)')
  await expect(dlg.getByRole('button', { name: '♥ Favorited' })).toBeVisible()
  await dlg.getByLabel('Choose the opening').selectOption('1')
  await expect(dlg).toContainText('Rain hammers the shutters')
  await dlg.getByRole('button', { name: '▶ Import & Play' }).click()

  // Lands in the new adventure, opened with the chosen greeting.
  await expect(passage(page, 'Rain hammers the shutters')).toBeVisible()
  await expect(page.getByText('Mystery Tale 05').first()).toBeVisible()

  await openDiscover(page)
  await page.getByRole('tab', { name: 'Characters' }).click()
  await page.getByLabel('Provider').selectOption('chub')
  await expect(card(page, 'Mystery Tale 05').getByTestId('imported-badge')).toBeVisible()

  await page.getByRole('tab', { name: '♥ Saved' }).click()
  await expect(cards(page)).toHaveCount(1)
  await expect(cards(page).first()).toContainText('Mystery Tale 05')
  await page.getByTestId('discover').getByRole('button', { name: 'Recently viewed', exact: true }).click()
  await expect(card(page, 'Mystery Tale 05')).toBeVisible()
  await page.getByTestId('discover').getByRole('button', { name: 'Imported', exact: true }).click()
  await expect(card(page, 'Mystery Tale 05')).toBeVisible()

  // The imported scenario credits its source.
  await page.getByRole('button', { name: /Your scenarios/ }).click()
  await page.locator('main').getByRole('button', { name: /Mystery Tale 05/ }).first().click()
  await expect(page.getByRole('dialog')).toContainText('Imported from Chub AI · by tester')
})

test('narrator cards import as adventures; lorebooks play as worlds', async ({ page }) => {
  await openDiscover(page)
  await card(page, 'Fantasy Tale 01').getByRole('button', { name: /Fantasy Tale 01/ }).last().click()
  const dlg = page.getByRole('dialog', { name: 'Fantasy Tale 01' })
  await expect(dlg.getByRole('radio', { name: 'Adventure' })).toBeChecked() // Adventures tab default
  await dlg.getByRole('button', { name: 'Import to Scenarios' }).click()
  await expect(dlg.getByRole('status')).toContainText('Imported “Fantasy Tale 01” to your Scenarios')
  await page.keyboard.press('Escape')

  await page.getByRole('tab', { name: 'Lorebooks' }).click()
  await card(page, 'Realm of Ash 0').getByRole('button', { name: /Realm of Ash 0/ }).last().click()
  const lb = page.getByRole('dialog', { name: 'Realm of Ash 0' })
  await expect(lb).toContainText('Entries (1)')
  await lb.getByRole('button', { name: '▶ Play as world' }).click()
  await expect(page.getByTestId('discover')).toHaveCount(0) // left Discover for the new adventure
  await expect(page.locator('aside').getByText('Realm of Ash 0')).toBeVisible()
})

test('oversized RisuRealm downloads are blocked before downloading', async ({ page }) => {
  await openDiscover(page)
  await page.getByRole('tab', { name: 'Characters' }).click()
  await page.getByLabel('Provider').selectOption('risu')
  await card(page, 'Huge Expression Pack').getByRole('button', { name: /Huge Expression Pack/ }).last().click()
  const dlg = page.getByRole('dialog', { name: 'Huge Expression Pack' })
  await expect(dlg.getByRole('alert')).toContainText('300 MB')
  await expect(dlg.getByRole('button', { name: '▶ Import & Play' })).toBeDisabled()
})

test('a saved 60 MB limit updates the mounted Discover import dialog', async ({ page }) => {
  await page.request.put('/api/settings', { data: { discover_online: true, discover_max_mb: 25 } })
  // Enlarge the reported size only; the backend regression separately streams
  // a real 58 MiB archive through the Risu importer.
  let itemResponse: Promise<Record<string, unknown>> | undefined
  await page.route('**/api/discover/item?*', async (route) => {
    // StrictMode mounts the preview twice; share the fixture read so the
    // test doesn't race two first-time recently-viewed marker writes.
    itemResponse ??= page.request.get(route.request().url()).then(async (response) => {
      expect(response.ok()).toBeTruthy()
      return response.json()
    })
    await route.fulfill({ json: { ...(await itemResponse), size_bytes: 58 * 1024 * 1024 } })
  })
  await openDiscover(page)
  await page.getByRole('tab', { name: 'Characters' }).click()
  await page.getByLabel('Provider').selectOption('risu')
  const preview = () => card(page, 'Risu Wanderer').getByRole('button', { name: /Risu Wanderer/ }).last().click()
  await preview()
  const dialog = page.getByRole('dialog', { name: 'Risu Wanderer' })
  await expect(dialog.getByRole('alert')).toContainText('25 MB limit')
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: /^⚙?\s*Settings$/ }).first().click()
  const settings = page.getByRole('dialog', { name: 'Settings' })
  await settings.getByRole('button', { name: 'Discover', exact: true }).click({ timeout: 5000 })
  await settings.getByLabel('Max download size (MB)').fill('60')
  await settings.getByRole('button', { name: /^Save/ }).click()
  await expect(settings).toHaveCount(0)
  await expect.poll(async () => (await (await page.request.get('/api/discover/meta')).json()).max_mb).toBe(60)
  await preview()
  await expect(dialog.getByRole('button', { name: 'Import to Scenarios' })).toBeEnabled()
  await dialog.getByRole('button', { name: 'Import to Scenarios' }).click()
  await expect(dialog.getByRole('status')).toContainText('Imported “Risu Wanderer”')
  await page.request.put('/api/settings', { data: { discover_max_mb: 25 } })
})

test('Risu compatibility is reported only after downloading the card', async ({ page }) => {
  await page.request.put('/api/settings', { data: { discover_online: true } }).then((r) => expect(r.ok()).toBeTruthy())
  await openDiscover(page)
  await page.getByRole('tab', { name: 'Characters' }).click()
  await page.getByLabel('Provider').selectOption('risu')
  await card(page, 'Risu Wanderer').getByRole('button', { name: /Risu Wanderer/ }).last().click()
  const dialog = page.getByRole('dialog', { name: 'Risu Wanderer' })
  const report = dialog.getByRole('region', { name: 'Import compatibility' })
  await expect(report).toHaveCount(0)
  await dialog.getByRole('button', { name: '▶ Import & Play' }).click()
  await expect(report).toContainText('Unsupported', { timeout: 5500 })
  await expect(report).toContainText('NEXUS will not apply or run them.')
  await expect(dialog).not.toContainText('INERT_CLOCK_FIXTURE')
  await dialog.getByRole('button', { name: 'Open imported adventure' }).click()
  await expect(passage(page, 'Risu Wanderer looks up from the hearth.')).toBeVisible()
})

test('From files: import my own AI Dungeon adventure export and play it', async ({ page }) => {
  await page.getByRole('button', { name: '🧭 Discover' }).click()
  await page.getByRole('tab', { name: '⇪ From files' }).click()
  const adventure = {
    title: 'The Crypt',
    memory: 'You are Kara, a thief.',
    storyCards: [{ keys: 'crypt', value: 'The crypt is older than the city.', type: 'location', title: 'Crypt' }],
    actions: [
      { text: 'You stand before the crypt.', type: 'start' },
      { text: '\n> You open the door.\n', type: 'do' },
      { text: ' The door groans open.', type: 'continue' },
    ],
  }
  await page.getByTestId('discover-import-file').setInputFiles(tempFile('crypt.json', JSON.stringify(adventure)))
  await expect(page.getByRole('status')).toContainText('Imported 1 adventure')
  await page.getByRole('button', { name: /▶ The Crypt/ }).click()
  await expect(passage(page, 'You stand before the crypt.')).toBeVisible()
  await expect(passage(page, 'You open the door')).toBeVisible()
  await expect(passage(page, 'The door groans open.')).toBeVisible()
})
