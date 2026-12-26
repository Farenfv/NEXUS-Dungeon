// Live check of the AI Dungeon companion against the real site. Not part of the automated suite.
//
//   1. start NEXUS (backend on :8420, UI on :5173), ideally on a copy of your database
//   2. node scripts/aid-live-check.mjs [output-folder]
//
// It opens Playwright's Chromium with the unpacked `companion` extension, loads play.aidungeon.com as a
// guest, and drives NEXUS's bridge API + UI the way a user would. Prints what came back; saves screenshots.
import { chromium } from 'playwright-core'
import { mkdtempSync, mkdirSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = fileURLToPath(new URL('.', import.meta.url))
const ext = resolve(here, '..', '..', 'companion')
const out = resolve(process.argv[2] || join(tmpdir(), 'nexus-aid-live'))
mkdirSync(out, { recursive: true })
const API = 'http://127.0.0.1:8420/api'
const UI = 'http://127.0.0.1:5173/'
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

async function api(path, init) {
  const r = await fetch(API + path, init && { ...init, headers: { 'content-type': 'application/json' }, body: JSON.stringify(init.json) })
  const text = await r.text()
  if (!r.ok) throw new Error(`${path} -> ${r.status} ${text.slice(0, 300)}`)
  return JSON.parse(text)
}

const ctx = await chromium.launchPersistentContext(mkdtempSync(join(tmpdir(), 'nexus-aid-profile-')), {
  // Extensions need full Chromium (branded Chrome no longer accepts --load-extension).
  // `npx playwright install chromium`, or point CHROMIUM_PATH at an existing build.
  ...(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : { channel: 'chromium' }),
  headless: !process.env.HEADED,
  viewport: { width: 1400, height: 900 },
  args: [`--disable-extensions-except=${ext}`, `--load-extension=${ext}`],
})
try {
  const aid = ctx.pages()[0] || (await ctx.newPage())
  await aid.goto('https://play.aidungeon.com/', { waitUntil: 'domcontentloaded', timeout: 60000 })
  let status
  for (let i = 0; i < 40; i++) {
    status = await api('/aidungeon/bridge/status')
    if (status.connected) break
    await sleep(1000)
  }
  console.log('companion connected:', status.connected, '| tab:', status.page, '| ratings offered:', status.ratings.join(','))
  if (!status.connected) throw new Error('companion never connected')

  for (const [label, q] of [
    ['trending', ''],
    ['popular', '?sort=popular'],
    ['newest', '?sort=newest'],
    ['search "dragon"', '?q=dragon'],
    ['tag fantasy', '?tag=fantasy'],
    ['scripted + popular', '?scripts=true&sort=popular'],
  ]) {
    const t = Date.now()
    const r = await api('/aidungeon/bridge/search' + q)
    console.log(`\n[${label}] ${r.items.length} items in ${Date.now() - t} ms, more=${r.has_more}`)
    for (const i of r.items.slice(0, 5)) console.log(`   ${i.key}  ${i.title.slice(0, 44).padEnd(44)} by ${i.creator.padEnd(18)} ▶${i.stats.plays} ▲${i.stats.votes} ${i.stats.aid_rating}`)
  }
  const page2 = await api('/aidungeon/bridge/search?offset=24')
  console.log(`\n[trending page 2] ${page2.items.length} items, first: ${page2.items[0]?.title}`)

  const ids = (process.env.AID_IDS || '').split(',').filter(Boolean)
  for (const id of ids) {
    const t = Date.now()
    const p = await api('/aidungeon/bridge/scenario/' + id)
    const d = p.draft
    console.log(`\n[preview ${id}] "${p.item.title}" type=${p.type} in ${Date.now() - t} ms`)
    console.log(`   creator=${d.creator} rating=${d.content_rating} options=${p.options.length} needs_option=${p.needs_option}`)
    console.log(`   opening=${d.opening.length}ch plot=${d.plot_essentials.length}ch note=${d.authors_note.length}ch instructions=${d.instructions.length}ch`)
    console.log(`   story cards=${d.story_cards.length} (imported as lore: ${d.story_cards.filter((c) => c.include).length}) placeholders=${JSON.stringify(d.placeholders)}`)
    console.log(`   scripts=${d.scripts.map((s) => `${s.name}:${s.size}`).join(' ') || 'none'}`)
    for (const i of d.issues) console.log(`   note[${i.code}] ${i.message.slice(0, 150)}`)
  }

  // "Send to NEXUS" on a scenario page
  if (ids.length) {
    const id = ids[ids.length - 1]
    await aid.goto(`https://play.aidungeon.com/scenario/${id}/x`, { waitUntil: 'domcontentloaded', timeout: 60000 })
    const btn = aid.locator('#nexus-send')
    await btn.waitFor({ state: 'visible', timeout: 20000 })
    await aid.waitForTimeout(3000)
    await btn.click()
    await aid.waitForFunction(() => /Sent|⚠/.test(document.querySelector('#nexus-send').textContent), null, { timeout: 30000 })
    console.log('\n[Send to NEXUS] button says:', await btn.textContent())
    await aid.screenshot({ path: join(out, 'aid-send-button.png') })
    console.log('   inbox:', (await api('/aidungeon/bridge/status')).inbox.map((i) => i.title))
  }

  // the NEXUS UI with real data
  const ui = await ctx.newPage()
  ui.on('dialog', (d) => d.accept())
  await ui.goto(UI)
  await ui.getByRole('button', { name: '🧭 Discover' }).click()
  await ui.getByRole('tab', { name: 'AI Dungeon' }).click()
  await ui.getByTestId('aid-card').first().waitFor({ timeout: 30000 })
  await ui.waitForTimeout(4000)
  await ui.screenshot({ path: join(out, 'nexus-aid-grid.png') })
  await ui.getByTestId('aid-card').nth(1).getByRole('button').last().click()
  await ui.getByTestId('aid-preview').getByRole('button', { name: '▶ Import & Play' }).waitFor({ timeout: 30000 })
  await ui.waitForTimeout(2500)
  await ui.screenshot({ path: join(out, 'nexus-aid-preview.png') })
  await ui.setViewportSize({ width: 430, height: 860 })
  await ui.keyboard.press('Escape')
  await ui.waitForTimeout(800)
  await ui.screenshot({ path: join(out, 'nexus-aid-narrow.png') })
  console.log('\nscreenshots in', out)
  if (process.env.HOLD) await sleep(Number(process.env.HOLD) * 1000) // keep the companion up for manual API calls
} finally {
  await ctx.close()
}
