import { expect, test } from '@playwright/test'

// All writes go to Playwright's disposable fake-model backend, never production.
test('saved stories open in the library; reading survives reload and browser history', async ({ page, request }) => {
  const created = await request.post('/api/adventures', { data: { title: 'Shell lifecycle story', mode: 'adventure', opening: 'A letter waits on the quiet station platform.' } })
  expect(created.ok()).toBeTruthy()
  const adventure = await created.json()
  try {
    await page.goto('/')
    await expect(page.getByRole('heading', { name: 'Your library', exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Resume Shell lifecycle story', exact: true }).click()
    await expect(page.locator('.prose-story').first()).toContainText('quiet station platform')
    await expect(page).toHaveURL(new RegExp(`#adventure/${adventure.id}$`))
    await page.reload()
    await expect(page.locator('.prose-story').first()).toContainText('quiet station platform')
    await page.getByRole('button', { name: /Your scenarios/ }).click()
    await expect(page).toHaveURL(/#scenarios$/)
    await page.goBack()
    await expect(page.locator('.prose-story').first()).toContainText('quiet station platform')
    await page.goForward()
    await expect(page.getByRole('heading', { name: 'Scenarios', exact: true })).toBeVisible()
    // With no explicit URL, restore the last selected view, not just the adventure.
    await page.goto('/')
    await expect(page).toHaveURL(/#scenarios$/)
    await page.goto(`/#adventure/${adventure.id}`)
    await expect(page.locator('.prose-story').first()).toContainText('quiet station platform')
    await request.delete(`/api/adventures/${adventure.id}`)
    await page.reload()
    await expect(page.getByText('Adventure not found', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Back to library', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'Your library', exact: true })).toBeVisible()
  } finally {
    await request.delete(`/api/adventures/${adventure.id}`)
  }
})

test('library search, mode and title sorting use saved story data', async ({ page, request }, info) => {
  const ids: string[] = []
  try {
    for (const data of [
      { title: 'Shell catalog Zinc', mode: 'adventure', description: 'A journey along the northern coast.' },
      { title: 'Shell catalog Amber', mode: 'story', description: 'A courier searches for a missing letter.' },
    ]) {
      const response = await request.post('/api/adventures', { data: { ...data, opening: 'The next chapter begins.' } })
      expect(response.ok()).toBeTruthy()
      ids.push((await response.json()).id)
    }
    await page.goto('/#library')
    await page.getByLabel('Search adventures').fill('Shell catalog')
    await expect(page.getByLabel('Sort adventures')).toBeVisible()
    await page.getByLabel('Sort adventures').selectOption('title')
    const entries = page.locator('.library-list .library-entry')
    await expect(entries).toHaveCount(2)
    await expect(entries.first()).toContainText('Shell catalog Amber')
    await expect(entries.first()).toContainText('missing letter')
    await page.getByRole('group', { name: 'Filter by experience' }).getByRole('button', { name: /^Story Co-writing/ }).click()
    await expect(entries).toHaveCount(1)
    await page.getByLabel('Search adventures').fill('not a saved title')
    await expect(page.getByRole('heading', { name: 'No matching adventures', exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Clear filters', exact: true }).click()
    const allAdventures = await (await request.get('/api/adventures')).json()
    await expect(entries).toHaveCount(allAdventures.length)
    await expect(page.getByRole('region', { name: 'Continue reading' })).toBeVisible()
    await page.screenshot({ path: info.outputPath('desktop-library.png') })
  } finally {
    for (const id of ids) await request.delete(`/api/adventures/${id}`)
  }
})
