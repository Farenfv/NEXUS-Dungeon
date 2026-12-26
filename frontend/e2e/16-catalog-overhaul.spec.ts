import { expect, test, type Page } from '@playwright/test'

// Only the throwaway fake-model server, on the configured isolated test ports.
test.beforeEach(async ({ page, baseURL }) => {
  expect(new URL(baseURL!).port).toBe(process.env.NEXUS_E2E_UI_PORT ?? '5181')
  const models = await page.request.get('/api/models')
  expect((await models.json()).models).toEqual(['fake-model'])
})

async function navigate(page: Page, section: 'Discover' | 'Scenarios') {
  await page.goto('/')
  const button = page.getByRole('button', { name: section === 'Discover' ? /^(🧭 )?Discover$/ : /^(Scenarios|.*Your scenarios.*)$/ }).first()
  if (!await button.isVisible()) await page.getByRole('button', { name: 'Open navigation', exact: true }).click()
  await button.click()
}

async function discover(page: Page) {
  const settings = await page.request.put('/api/settings', { data: { discover_online: true } })
  expect(settings.ok()).toBeTruthy()
  await navigate(page, 'Discover')
  await expect(page.getByTestId('discover-grid')).toBeVisible()
}

const card = (page: Page, title: string) => page.getByTestId('discover-card').filter({ hasText: title })

test('clicking the selected Discover tab preserves its results', async ({ page }) => {
  await discover(page)
  await expect(card(page, 'Fantasy Tale 01')).toBeVisible()
  const count = await page.getByTestId('discover-card').count()
  await page.getByRole('tab', { name: 'Adventures', exact: true }).click()
  await expect(card(page, 'Fantasy Tale 01')).toBeVisible()
  await expect(page.getByTestId('discover-card')).toHaveCount(count)
})

test('scenario list failure can be retried without reloading the app', async ({ page }) => {
  let fail = true
  await page.route('**/api/scenarios', (route) => fail && route.request().method() === 'GET'
    ? route.fulfill({ status: 503, json: { detail: 'Catalog temporarily unavailable' } })
    : route.continue())
  await navigate(page, 'Scenarios')
  await expect(page.getByRole('alert')).toContainText('Catalog temporarily unavailable')
  fail = false
  await page.getByRole('button', { name: 'Retry', exact: true }).click()
  await expect(page.getByTestId('scenario-card').first()).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('nested shared sheets keep disclosure summaries in the focus loop', async ({ page }) => {
  await page.goto('/')
  await page.addScriptTag({ type: 'module', content: `
    import React from '/node_modules/.vite/deps/react.js';
    import ReactDOM from '/node_modules/.vite/deps/react-dom_client.js';
    import { Modal } from '/src/components/ScenarioBrowser.tsx';
    const { createElement: h, useState } = React;
    const host = document.createElement('div'); document.body.append(host);
    function Fixture() {
      const [outer, setOuter] = useState(false), [inner, setInner] = useState(false);
      return h('div', null,
        h('button', { onClick: () => setOuter(true) }, 'Open catalog fixture'),
        outer && h(Modal, { title: 'Catalog fixture', onClose: () => setOuter(false) },
          h('button', { onClick: () => setInner(true) }, 'Open nested fixture'),
          inner && h(Modal, { title: 'Nested catalog fixture', onClose: () => setInner(false) },
            h('input', { 'aria-label': 'Nested field' }),
            h('details', null, h('summary', null, 'Advanced fixture'), h('input', { 'aria-label': 'Hidden field' })))));
    }
    ReactDOM.createRoot(host).render(h(Fixture));
  ` })
  const opener = page.getByRole('button', { name: 'Open catalog fixture', exact: true })
  await opener.click()
  const nestedOpener = page.getByRole('button', { name: 'Open nested fixture', exact: true })
  await nestedOpener.click()
  const inner = page.getByRole('dialog', { name: 'Nested catalog fixture', exact: true })
  await inner.getByLabel('Nested field').focus()
  await page.keyboard.press('Tab')
  await expect(inner.locator('summary')).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(inner.getByRole('button', { name: 'Close', exact: true })).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(inner).toHaveCount(0)
  await expect(nestedOpener).toBeFocused()
  expect(await page.evaluate(() => document.body.style.overflow)).toBe('hidden')
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(opener).toBeFocused()
  await expect(page.locator('.nx-sheet-backdrop')).toHaveCount(0)
})

test('catalog uses compact sans headings and landscape art without page overflow', async ({ page }, info) => {
  await discover(page)
  const heading = page.getByRole('heading', { name: 'Discover', exact: true })
  expect(await heading.evaluate((el) => getComputedStyle(el).fontFamily)).not.toMatch(/Georgia|Iowan/)
  expect(await heading.evaluate((el) => parseFloat(getComputedStyle(el).fontSize))).toBeLessThanOrEqual(30)
  const media = card(page, 'Fantasy Tale 01').locator('img')
  await expect(media).toBeVisible()
  const bounds = await media.boundingBox()
  expect(bounds!.width / bounds!.height).toBeGreaterThanOrEqual(1.4)
  await page.screenshot({ path: info.outputPath('discover-desktop.png') })
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.getByTestId('discover').evaluate((el) => el.scrollWidth <= el.clientWidth)).toBeTruthy()
  await expect(page.getByLabel('Search community libraries')).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: info.outputPath('discover-phone.png') })
})
