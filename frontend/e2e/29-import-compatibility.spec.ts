import { expect, test } from '@playwright/test'

const fixture = {
  title: 'Compatibility fixture',
  prompt: 'An intact opening.',
  memory: 'An intact premise.',
  instructions: 'Keep the story in present tense.',
  modules: [{ name: 'Clock', script: 'INERT_MODULE_SOURCE' }],
  gameCodeOnInput: 'Math.random()',
  options: [{ title: 'First', prompt: 'Option one.' }, { title: 'Second', prompt: 'Option two.' }],
}

test('wizard distinguishes imported, mapped, partial and inert data', async ({ page, baseURL }) => {
  const origin = new URL(baseURL!).origin
  await page.route('**/*', route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort())
  await page.goto('/')
  await page.getByRole('button', { name: /Your scenarios/ }).click()
  await page.getByTestId('open-aid-wizard').click()
  const wizard = page.getByTestId('aid-wizard')
  await wizard.getByTestId('aid-add-file').setInputFiles({
    name: 'fixture.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(fixture)),
  })
  await expect(wizard.getByTestId('aid-summary')).toContainText(fixture.title)
  await wizard.getByRole('button', { name: 'Next →' }).click()
  const report = wizard.getByTestId('aid-issues')
  await expect(report.getByText('Supported', { exact: true })).toBeVisible()
  await expect(report.getByText('Translated', { exact: true })).toBeVisible()
  await expect(report.getByText('Partially supported', { exact: true })).toBeVisible()
  await expect(report.getByText('Unsupported', { exact: true }).first()).toBeVisible()
  await expect(report).toContainText('kept as inert metadata')
  await expect(wizard).not.toContainText('INERT_MODULE_SOURCE')
})
