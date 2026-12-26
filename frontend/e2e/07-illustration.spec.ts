import { test, expect } from '@playwright/test'

// Only image transport is stubbed: never dispatch GPU work from UX tests.
test('inspect and edit an existing prompt, submit direct prompt, retain failed draft', async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const job = { id: 'ux-image', adventure_id: 'fixture', kind: 'custom', message_id: null, character_id: null, user_prompt: 'A lighthouse', prompt: 'A watercolor lighthouse at sunrise', width: 1024, height: 1024, seed: 1, status: 'waiting_gpu', error: '', nsfw: false, seconds: 0, created_at: '' }
  let submitted: unknown
  await page.route('**/api/adventures/*/images', async route => {
    if (route.request().method() === 'POST') {
      submitted = route.request().postDataJSON()
      await route.fulfill({ status: 503, json: { detail: 'Illustration service unavailable' } })
    } else await route.fulfill({ json: [job] })
  })
  await page.goto('/')
  await page.getByRole('button', { name: 'Open navigation', exact: true }).click()
  await page.getByRole('button', { name: /Blank adventure/ }).click()
  await page.getByPlaceholder('Title', { exact: true }).fill('Illustration controls')
  await page.getByRole('button', { name: 'Create', exact: true }).click()
  await page.getByRole('button', { name: /Details/ }).click()
  await page.getByRole('button', { name: 'gallery', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Waiting for the GPU' })).toBeVisible()
  await page.getByText('Prompt details', { exact: true }).click()
  await expect(page.getByText(job.prompt, { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Edit as new image' }).click()
  await expect(page.getByLabel('Image prompt')).toHaveValue(job.prompt)
  await page.getByLabel('Image prompt').fill('A watercolor lighthouse under stars')
  await page.getByRole('combobox', { name: /^Workflow/ }).selectOption('fast_preview', { timeout: 4500 })
  await page.getByLabel('Image shape').selectOption('portrait')
  await page.getByRole('button', { name: 'Generate', exact: true }).click()
  await expect(page.getByRole('complementary', { name: 'Adventure details' }).getByRole('alert').filter({ hasText: 'Illustration service unavailable' })).toBeVisible()
  expect(submitted).toEqual({ kind: 'custom', prompt: 'A watercolor lighthouse under stars', size: 'portrait', profile: 'fast_preview' })
  await expect(page.getByLabel('Image prompt')).toHaveValue('A watercolor lighthouse under stars')
  await page.screenshot({ path: info.outputPath('prompt-and-error.png'), fullPage: true })
})
