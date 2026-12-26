/// <reference lib="dom" />
import { devices, expect, test, type Page } from '@playwright/test'

test.use({ ...devices['Pixel 7'], viewport: { width: 390, height: 844 } })

// Only the isolated Playwright fake database/services may be used here.
test.beforeEach(async ({ page, baseURL }) => {
  expect(baseURL).toBe(`http://127.0.0.1:${Number(process.env.NEXUS_E2E_UI_PORT ?? 5181)}`)
  const response = await page.request.get('/api/models')
  expect((await response.json()).models).toEqual(['fake-model'])
  await page.goto('/')
})

async function navigate(page: Page, section: 'Scenarios' | 'Discover') {
  const button = page.getByRole('button', { name: section === 'Scenarios' ? /^(Scenarios|.*Your scenarios.*)$/ : /^(🧭 )?Discover$/ }).first()
  if (!await button.isVisible()) await page.getByRole('button', { name: 'Open navigation', exact: true }).click()
  await button.click()
}

test('phone catalog: search, create, edit, preview, sheet focus and start', async ({ page }) => {
  await navigate(page, 'Scenarios')
  await expect(page.getByTestId('scenario-count')).toContainText(/\d+ scenarios?/)
  const create = page.getByRole('button', { name: '+ New scenario', exact: true })
  await create.click()
  let sheet = page.getByRole('dialog', { name: 'New scenario', exact: true })
  await sheet.getByLabel('Title', { exact: true }).fill('Phone garden journal')
  await sheet.getByLabel('Description', { exact: true }).fill('A safe synthetic browsing test.')
  await sheet.getByLabel('Opening passage').fill('A robin waits beside a quiet garden gate.\n\n'.repeat(40))
  const footer = sheet.locator('.nx-sheet-footer')
  await expect(footer.getByRole('button', { name: 'Save scenario' })).toBeInViewport({ ratio: 1 })
  // Header/footer stay visible while the long editor body moves independently.
  await sheet.locator('.nx-sheet-body').evaluate((el) => { el.scrollTop = el.scrollHeight })
  await expect(sheet.getByRole('button', { name: 'Close', exact: true })).toBeInViewport({ ratio: 1 })
  await footer.getByRole('button', { name: 'Save scenario' }).click()
  await expect(sheet).toHaveCount(0)
  await page.getByLabel('Search scenarios').fill('Phone garden journal')
  const card = page.getByTestId('scenario-card').filter({ hasText: 'Phone garden journal' })
  await expect(card).toHaveCount(1)
  await card.click()
  sheet = page.getByRole('dialog', { name: 'Phone garden journal', exact: true })
  await expect(sheet.getByRole('button', { name: '▶ Play', exact: true })).toBeInViewport({ ratio: 1 })
  await sheet.getByRole('button', { name: 'Close', exact: true }).focus()
  await page.keyboard.press('Shift+Tab')
  expect(await sheet.evaluate((el) => el.contains(document.activeElement))).toBeTruthy()
  await page.keyboard.press('Escape')
  await expect(sheet).toHaveCount(0)
  await expect(card).toBeFocused()
  await card.click()
  await page.getByRole('dialog').getByRole('button', { name: 'Edit', exact: true }).click()
  sheet = page.getByRole('dialog', { name: 'Edit scenario', exact: true })
  await sheet.getByLabel('Title', { exact: true }).fill('Phone garden journal revised')
  await sheet.getByRole('button', { name: 'Save scenario' }).click()
  await page.getByTestId('scenario-card').filter({ hasText: 'Phone garden journal revised' }).click()
  await page.getByRole('dialog').getByRole('button', { name: '▶ Play', exact: true }).click()
  await expect(page.locator('.prose-story').first()).toContainText('A robin waits')
})

test('phone Discover: consent, horizontal tabs, filters, favorites and visible import', async ({ page }) => {
  // Explicit consent changes only the isolated fake DB, never the live app.
  const offline = await page.request.put('/api/settings', { data: { discover_online: false } })
  expect(offline.ok()).toBeTruthy()
  await page.reload()
  await navigate(page, 'Discover')
  await expect(page.getByTestId('discover-offline')).toBeVisible()
  await page.getByRole('button', { name: 'Browse online libraries', exact: true }).click()
  const rail = page.getByRole('tablist', { name: 'Discover sections' })
  expect(await rail.evaluate((el) => el.scrollWidth > el.clientWidth)).toBeTruthy()
  await rail.getByRole('tab', { name: 'Characters', exact: true }).click()
  await page.getByLabel('Provider', { exact: true }).selectOption('chub')
  await page.getByLabel('Search community libraries').fill('Tale 07')
  await page.getByLabel('Search community libraries').press('Enter')
  await expect(page.getByTestId('discover-card')).toHaveCount(1)
  await expect(page.getByTestId('discover-count')).toContainText('1 loaded')
  const card = page.getByTestId('discover-card')
  await card.getByRole('button', { name: /Add .* to favorites/ }).click()
  await expect(card.getByRole('button', { name: /Remove .* from favorites/ })).toHaveAttribute('aria-pressed', 'true')
  await card.getByRole('button', { name: /Sci-Fi Tale 07/ }).last().click()
  const sheet = page.getByRole('dialog', { name: 'Sci-Fi Tale 07', exact: true })
  const play = sheet.getByRole('button', { name: '▶ Import & Play', exact: true })
  await expect(play).toBeEnabled()
  await expect(play).toBeInViewport({ ratio: 1 })
  await sheet.locator('.nx-sheet-body').evaluate((el) => { el.scrollTop = el.scrollHeight })
  await expect(play).toBeInViewport({ ratio: 1 })
  await page.setViewportSize({ width: 844, height: 250 })
  await expect(play).toBeInViewport({ ratio: 1 })
  await play.click()
  await expect(page.getByTestId('discover')).toHaveCount(0)
  await expect(page.locator('.prose-story').first()).toBeVisible()
})

test('phone imports remain available offline and sheet backdrop closes', async ({ page }) => {
  await navigate(page, 'Scenarios')
  const wizard = page.getByTestId('open-aid-wizard')
  await wizard.click()
  await expect(page.getByTestId('aid-wizard')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(wizard).toBeFocused()
  await page.getByRole('button', { name: '+ New scenario', exact: true }).click()
  await page.locator('.nx-sheet-backdrop').click({ position: { x: 2, y: 2 } })
  await expect(page.getByRole('dialog')).toHaveCount(0)
})


test('shared sheets: only the top nested sheet closes and focus returns through both levels', async ({ page }) => {
  // Mount the real shared Modal with a synthetic fixture, not a second implementation.
  // These are Vite's already-installed optimized React modules; no CDN or package install.
  await page.addScriptTag({ type: 'module', content: `
    import React from '/node_modules/.vite/deps/react.js';
    import ReactDOM from '/node_modules/.vite/deps/react-dom_client.js';
    const { createElement: h, useState } = React;
    const { createRoot } = ReactDOM;
    import { Modal } from '/src/components/ScenarioBrowser.tsx';
    const host = document.createElement('div');
    document.body.append(host);
    function Fixture() {
      const [outer, setOuter] = useState(false);
      const [inner, setInner] = useState(false);
      return h('div', null,
        h('button', { onClick: () => setOuter(true) }, 'Open test sheet'),
        outer && h(Modal, { title: 'Outer test sheet', onClose: () => setOuter(false) },
          h('button', { onClick: () => setInner(true) }, 'Open nested test sheet'),
          inner && h(Modal, { title: 'Inner test sheet', onClose: () => setInner(false) },
            h('input', { 'aria-label': 'Nested input' }))),
      );
    }
    createRoot(host).render(h(Fixture));
  ` })
  const opener = page.getByRole('button', { name: 'Open test sheet', exact: true })
  await opener.click()
  const outer = page.getByRole('dialog', { name: 'Outer test sheet', exact: true })
  const nestedOpener = outer.getByRole('button', { name: 'Open nested test sheet', exact: true })
  await nestedOpener.click()
  const inner = page.getByRole('dialog', { name: 'Inner test sheet', exact: true })
  await expect(inner).toBeVisible()
  await inner.getByLabel('Nested input').focus()
  await page.keyboard.press('Tab')
  await expect(inner.getByRole('button', { name: 'Close', exact: true })).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(inner).toHaveCount(0)
  await expect(outer).toBeVisible()
  await expect(nestedOpener).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(outer).toHaveCount(0)
  await expect(opener).toBeFocused()
})

test('phone character-card file import opens a playable local scenario preview', async ({ page }) => {
  await navigate(page, 'Scenarios')
  const imported = page.waitForResponse((r) => r.request().method() === 'POST' && r.url().includes('/import-card'))
  await page.getByTestId('import-card-scenario').setInputFiles({
    name: 'garden-guide.json', mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify({
      name: 'Phone garden guide', description: 'A friendly garden guide.', first_mes: 'Welcome to the quiet garden.',
    })),
  })
  const response = await imported
  expect(response.ok()).toBeTruthy()
  const scenario = await response.json()
  const preview = page.getByRole('dialog', { name: scenario.title, exact: true })
  await expect(preview).toContainText('Welcome to the quiet garden.')
  await expect(preview.getByRole('button', { name: '▶ Play', exact: true })).toBeEnabled()
  await expect(preview.getByRole('button', { name: '▶ Play', exact: true })).toBeInViewport({ ratio: 1 })
})
