import { expect, test } from '@playwright/test'

async function openAdventure(page: import('@playwright/test').Page, title: string) {
  const made = await page.request.post('/api/adventures', { data: { title, opening: 'A lantern waits at the harbour.' } })
  expect(made.ok()).toBeTruthy()
  const adventure = await made.json()
  await page.goto(`/#adventure/${adventure.id}`)
  await expect(page.locator('.prose-story').first()).toContainText('harbour')
  return adventure
}

test('explicit character aliases are editable without overwriting imported metadata', async ({ page }) => {
  const adventure = await openAdventure(page, `Alias editor ${Date.now()}`)
  await page.request.post(`/api/adventures/${adventure.id}/characters`, { data: {
    name: 'Maren', description: 'The lighthouse keeper.',
    card_extra: { imported: 'preserve me', extensions: { other: { untouched: true }, nexus: { aliases: ['The Keeper'], custom: 'keep' } } },
  } })
  await page.getByRole('button', { name: 'Details', exact: true }).click()
  const panel = page.getByRole('complementary', { name: 'Adventure details' })
  await panel.getByRole('button', { name: 'characters', exact: true }).click()
  await panel.getByRole('button', { name: /Maren/ }).click()
  const aliases = panel.getByLabel('Aliases (comma-separated)', { exact: true })
  await expect(aliases).toHaveValue('The Keeper')
  await aliases.fill('The Keeper, Lantern Warden')
  const savedResponse = page.waitForResponse((response) => response.request().method() === 'PUT' && response.url().includes(`/api/adventures/${adventure.id}/characters/`))
  await panel.getByRole('button', { name: 'Save', exact: true }).click()
  expect((await savedResponse).ok()).toBeTruthy()
  const saved = await (await page.request.get(`/api/adventures/${adventure.id}/characters`)).json()
  expect(saved[0].card_extra).toEqual({ imported: 'preserve me', extensions: { other: { untouched: true }, nexus: { aliases: ['The Keeper', 'Lantern Warden'], custom: 'keep' } } })
})

test('the memory inspector discloses context shortening and retrieval provenance', async ({ page }) => {
  const adventure = await openAdventure(page, `Context explanation ${Date.now()}`)
  const fixture = await (await page.request.get(`/api/adventures/${adventure.id}/memory`)).json()
  fixture.report.count_method = 'conservative_estimate'
  fixture.report.warnings = ['Plot essentials were shortened in this context copy.']
  fixture.report.adjustments = [{ section: 'Plot essentials', source_id: 'plot_essentials', action: 'shortened', original_tokens: 5000, included_tokens: 500, reason: 'Fit the input budget' }]
  fixture.report.recall_mode = 'lexical_alias_concept'
  fixture.report.recall_evidence = [{ source_message_id: fixture.state_message_id ?? 'fixture-source', reason: 'Explicit alias: The Keeper', terms: ['Maren'], historical: true }]
  await page.route(`**/api/adventures/${adventure.id}/memory`, (route) => route.fulfill({ json: fixture }))
  await page.getByRole('button', { name: 'Details', exact: true }).click()
  const panel = page.getByRole('complementary', { name: 'Adventure details' })
  await panel.getByRole('button', { name: 'memory', exact: true }).click()
  await expect(panel).toContainText('Plot essentials were shortened in this context copy.')
  await expect(panel).toContainText('conservative_estimate')
  await expect(panel).toContainText('Stored story and lore are unchanged.')
  await panel.getByText('Context selection details', { exact: true }).click()
  await expect(panel).toContainText('Fit the input budget')
  await expect(panel).toContainText('Explicit alias: The Keeper')
})

test('a retired memory request cannot overwrite a newer context report', async ({ page }) => {
  const adventure = await openAdventure(page, `Inspector ordering ${Date.now()}`)
  const base = await (await page.request.get(`/api/adventures/${adventure.id}/memory`)).json()
  let release!: () => void
  const held = new Promise<void>((resolve) => { release = resolve })
  let calls = 0
  await page.route(`**/api/adventures/${adventure.id}/memory`, async (route) => {
    const old = ++calls === 1
    if (old) await held
    await route.fulfill({ json: { ...base, pending: false, report: { ...base.report, warnings: [old ? 'Old context result' : 'New context result'] } } })
  })
  await page.addScriptTag({ type: 'module', content: `
    import React from '/node_modules/.vite/deps/react.js';
    import ReactDOM from '/node_modules/.vite/deps/react-dom_client.js';
    import MemoryTab from '/src/components/MemoryTab.tsx';
    const { createElement: h, useState } = React;
    const host = document.createElement('div');
    host.style.cssText = 'position:fixed;inset:0;z-index:999;background:#18191b;overflow:auto';
    document.body.append(host);
    function Fixture() {
      const [version, setVersion] = useState(0);
      return h('div', { 'data-testid': 'memory-fixture' },
        h('button', { onClick: () => setVersion(v => v + 1) }, 'Refresh inspector fixture'),
        h(MemoryTab, { adventureId: ${JSON.stringify(adventure.id)}, version, onJump() {} }));
    }
    ReactDOM.createRoot(host).render(h(Fixture));
  ` })
  try {
    await expect.poll(() => calls).toBe(1)
    await page.getByRole('button', { name: 'Refresh inspector fixture', exact: true }).click()
    await expect(page.getByTestId('memory-fixture')).toContainText('New context result')
    const retired = page.waitForResponse((response) => response.url().endsWith(`/api/adventures/${adventure.id}/memory`))
    release()
    await (await retired).finished()
    await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
    await expect(page.getByTestId('memory-fixture')).toContainText('New context result')
    await expect(page.getByTestId('memory-fixture')).not.toContainText('Old context result')
  } finally { release() }
})

test('a validation rejection keeps the draft editable without leaving an uncertain turn', async ({ page }) => {
  const adventure = await openAdventure(page, `Rejected input ${Date.now()}`)
  const ids: string[] = []
  await page.route(`**/api/adventures/${adventure.id}/actions`, (route) => {
    ids.push(route.request().headers()['idempotency-key'] ?? '')
    return route.fulfill({ status: 422, json: { detail: 'Synthetic context cannot fit the selected window' } })
  })
  const input = page.locator('.game-composer textarea')
  await input.fill('A long action that needs adjustment.')
  await page.getByRole('button', { name: 'Send', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Synthetic context cannot fit')
  await expect(page.getByRole('region', { name: 'Pending turn recovery', exact: true })).toHaveCount(0)
  await expect(input).toHaveValue('A long action that needs adjustment.')
  await input.fill('Look at the lantern.')
  await page.getByRole('button', { name: 'Send', exact: true }).click()
  await expect.poll(() => ids.length).toBe(2)
  expect(ids[1]).not.toBe(ids[0])
})

for (const status of ['active', 'save_failed']) {
  test(`a ${status} replay keeps the pending request reference`, async ({ page }) => {
    // Prepared during the owner's testing hold; not executed in that pass.
    const adventure = await openAdventure(page, `Nonterminal replay ${status} ${Date.now()}`)
    let calls = 0
    await page.route(`**/api/adventures/${adventure.id}/actions`, (route) => {
      calls += 1
      if (calls === 1) return route.fulfill({ status: 503, json: { detail: 'Synthetic uncertainty' } })
      const requestId = route.request().headers()['idempotency-key']
      return route.fulfill({ contentType: 'text/event-stream', body: `data: ${JSON.stringify({ type: 'done', message_id: null, stopped: false, status, saved: false, request_id: requestId, replayed: true })}\n\n` })
    })
    await page.locator('.game-composer textarea').fill('Inspect the lighthouse.')
    await page.getByRole('button', { name: 'Send', exact: true }).click()
    await expect(page.getByRole('alert')).toContainText('Synthetic uncertainty')
    await page.reload()
    await page.getByRole('button', { name: 'Retry same turn', exact: true }).click()
    await expect(page.getByRole('button', { name: /^(Send|Continue)$/ })).toBeEnabled()
    await expect(page.getByRole('region', { name: 'Pending turn recovery', exact: true })).toBeVisible()
    expect(await page.evaluate((id) => localStorage.getItem(`nexus-pending-turn:${id}`), adventure.id)).not.toBeNull()
    expect(calls).toBe(2)
  })
}

for (const recovery of ['check', 'retry']) {
  test(`a lost real save acknowledgement is reconciled by ${recovery} without a duplicate turn`, async ({ page }) => {
    // Real local API/fake provider integration; pending owner authorization to run.
    const adventure = await openAdventure(page, `Acknowledgement recovery ${recovery} ${Date.now()}`)
    await page.request.patch(`/api/adventures/${adventure.id}`, { data: { track_state: false, auto_summarize: false } })
    let drop = true
    await page.route(`**/api/adventures/${adventure.id}/actions`, async (route) => {
      if (!drop) return route.continue()
      drop = false
      const saved = await route.fetch()
      expect(saved.ok()).toBeTruthy()
      await route.abort('failed')
    })
    await page.locator('.game-composer textarea').fill('Inspect the lantern.')
    await page.getByRole('button', { name: 'Send', exact: true }).click()
    await expect(page.getByRole('region', { name: 'Pending turn recovery', exact: true })).toBeVisible()
    const before = await (await page.request.get(`/api/adventures/${adventure.id}/story`)).json()
    const record = await page.evaluate((id) => JSON.parse(localStorage.getItem(`nexus-pending-turn:${id}`)!), adventure.id)
    const turn = await (await page.request.get(`/api/adventures/${adventure.id}/turns/by-request/${record.requestId}`)).json()
    expect(turn.status).toBe('completed')
    expect(turn.message_id).toBe(before.head_id)
    await page.reload()
    await page.getByRole('button', { name: recovery === 'check' ? 'Check saved turn' : 'Retry same turn', exact: true }).click()
    await expect(page.getByRole('region', { name: 'Pending turn recovery', exact: true })).toHaveCount(0)
    const after = await (await page.request.get(`/api/adventures/${adventure.id}/story`)).json()
    expect(after).toEqual(before)
    const status = await (await page.request.get(`/api/adventures/${adventure.id}/turns`)).json()
    expect(status.latest.id).toBe(turn.id)
    expect(status.active).toBeNull()
  })
}

test('uncertain turns retain their request ID across reload and explicit retry', async ({ page }) => {
  const adventure = await openAdventure(page, `Idempotent reader ${Date.now()}`)
  const ids: string[] = []
  await page.route(`**/api/adventures/${adventure.id}/actions`, async (route) => {
    ids.push(route.request().headers()['idempotency-key'] ?? '')
    await route.fulfill({ status: 503, json: { detail: 'Synthetic connection uncertainty' } })
  })
  await page.locator('.game-composer textarea').fill('Look at the lighthouse.')
  await page.getByRole('button', { name: 'Send', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Synthetic connection uncertainty')
  expect(ids[0]).toMatch(/^[a-zA-Z0-9-]{16,128}$/)
  await page.reload()
  await expect(page.getByRole('region', { name: 'Pending turn recovery', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Retry same turn', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Synthetic connection uncertainty')
  expect(ids).toHaveLength(2)
  expect(ids[1]).toBe(ids[0])
})
