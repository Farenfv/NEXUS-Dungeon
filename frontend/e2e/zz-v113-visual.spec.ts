import { expect, test } from '@playwright/test'

// v1.1.3 visual evidence (before/after). Isolated fake-model server and synthetic text only.
// Run: NEXUS_SHOTS=<dir> npx playwright test e2e/zz-v113-visual.spec.ts --project=chrome
const dir = process.env.NEXUS_SHOTS ?? 'shots-v113'
const opening = 'Rain needles the harbor lanterns of Saltreach. Mara Vell, the ferrywoman, coils a wet rope and studies you. "You missed the last crossing," she says. "But I might take you, for the right story." Behind her, the Lantern Guild\'s tower blinks twice.'
const experiences = ['standard_adventure', 'rpg_adventure', 'character_roleplay', 'story_cowriting', 'world_simulation'] as const

async function seed(page: import('@playwright/test').Page, title: string, experience: string) {
  const res = await page.request.post('/api/adventures', { data: { title, opening, model_name: 'fake-model', experience } })
  expect(res.ok(), await res.text()).toBeTruthy()
  const a = await res.json()
  await page.request.patch(`/api/adventures/${a.id}`, { data: { track_state: false, auto_summarize: false } })
  return a as { id: string }
}

test('v1.1.3 visual evidence: shell, catalog, settings and five experiences', async ({ page }) => {
  test.setTimeout(240_000)
  const stamp = Date.now()
  const ids: Record<string, string> = {}
  for (const e of experiences) ids[e] = (await seed(page, `Saltreach ${e.replace('_', ' ')} ${stamp}`, e)).id
  for (const [w, h, tag] of [[1920, 1080, '1080p'], [1280, 720, '720p']] as const) {
    await page.setViewportSize({ width: w, height: h })
    await page.goto('/#library')
    await page.waitForTimeout(800)
    await page.screenshot({ path: `${dir}/${tag}-library.png` })
    await page.goto('/#scenarios')
    await page.waitForTimeout(800)
    await page.screenshot({ path: `${dir}/${tag}-scenarios.png` })
    await page.goto('/#discover')
    await page.waitForTimeout(1000)
    await page.screenshot({ path: `${dir}/${tag}-discover.png` })
    for (const e of experiences) {
      await page.goto(`/#adventure/${ids[e]}`)
      await expect(page.getByRole('region', { name: 'Story passages' })).toContainText('Saltreach', { timeout: 15_000 })
      await page.waitForTimeout(600)
      await page.screenshot({ path: `${dir}/${tag}-exp-${e}.png` })
    }
  }
  await page.setViewportSize({ width: 1920, height: 1080 })
  await page.goto('/#library')
  const settings = page.getByRole('button', { name: /Settings/ }).first()
  if (await settings.count()) {
    await settings.click()
    await page.waitForTimeout(600)
    await page.screenshot({ path: `${dir}/1080p-settings.png` })
  }
})

// Shell/catalog evidence: settings categories, guided creation and wide/narrow desktop sizes.
test('v1.1.3 visual evidence: settings categories, guided creation and responsive shell', async ({ page }) => {
  test.setTimeout(180_000)
  const overflow = async () => page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth || document.body.scrollWidth > window.innerWidth)
  for (const [w, h, tag] of [[1280, 720, '720p'], [1366, 768, '768p'], [1920, 1080, '1080p'], [2560, 1440, '1440p']] as const) {
    await page.setViewportSize({ width: w, height: h })
    await page.goto('/#library')
    await expect(page.getByRole('heading', { name: 'Your library', exact: true })).toBeVisible()
    await page.waitForTimeout(500)
    expect(await overflow(), `${tag} library has no horizontal scroll`).toBe(false)
    await page.screenshot({ path: `${dir}/${tag}-home.png` })
    for (const section of ['Models', 'About', 'Discover']) {
      await page.getByRole('button', { name: /^⚙?\s*Settings$/ }).first().click()
      const settings = page.getByRole('dialog', { name: 'Settings', exact: true })
      await settings.getByRole('button', { name: section, exact: true }).click()
      await page.waitForTimeout(500)
      if (tag === '720p' || tag === '1080p') await page.screenshot({ path: `${dir}/${tag}-settings-${section.toLowerCase()}.png` })
      await page.keyboard.press('Escape')
      await expect(settings).toHaveCount(0)
    }
    if (tag === '720p' || tag === '1080p') {
      await page.getByRole('button', { name: 'New adventure', exact: true }).click()
      const create = page.getByRole('dialog', { name: 'New adventure', exact: true })
      await expect(create.getByText('Choose an experience')).toBeVisible()
      await page.waitForTimeout(400)
      await page.screenshot({ path: `${dir}/${tag}-create.png` })
      await create.getByRole('button', { name: 'Cancel', exact: true }).click()
    }
  }
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.goto('/#library')
  await page.getByRole('button', { name: 'Collapse navigation', exact: true }).click()
  await page.waitForTimeout(400)
  await page.screenshot({ path: `${dir}/720p-home-collapsed.png` })
  await page.getByRole('button', { name: 'Expand navigation', exact: true }).click()
  // Discover with the opt-in on (canned NEXUS_FAKE_DISCOVER data) and a scenario detail sheet.
  expect((await page.request.put('/api/settings', { data: { discover_online: true } })).ok()).toBeTruthy()
  for (const [w, h, tag] of [[1280, 720, '720p'], [1920, 1080, '1080p']] as const) {
    await page.setViewportSize({ width: w, height: h })
    await page.goto('/#discover')
    await page.reload() // the settings store was loaded before the opt-in was saved through the API
    await expect(page.getByTestId('discover-card').first()).toBeVisible()
    await page.waitForTimeout(700)
    expect(await overflow(), `${tag} discover has no horizontal scroll`).toBe(false)
    await page.screenshot({ path: `${dir}/${tag}-discover-online.png` })
    await page.goto('/#scenarios')
    await page.getByTestId('scenario-card').filter({ hasText: 'The Sunken Lantern' }).click()
    await page.waitForTimeout(400)
    await page.screenshot({ path: `${dir}/${tag}-scenario-detail.png` })
    await page.keyboard.press('Escape')
  }
  expect((await page.request.put('/api/settings', { data: { discover_online: false } })).ok()).toBeTruthy()
})

// Experience evidence with SYNTHETIC seeded state (fake model; nothing here is live inference).
// State arrives only through the real APIs the app reads: status blocks in saved passages,
// PUT /state (tracked snapshot), characters, world entries, plot notes and fake-model turns.
type Seeded = { id: string; url: string }
async function seedExperience(page: import('@playwright/test').Page, experience: string, stamp: number): Promise<Seeded> {
  const openings: Record<string, string> = {
    standard_adventure: 'Rain needles the harbor lanterns of Saltreach. Mara Vell, the ferrywoman, coils a wet rope and studies you from beneath a hood gone dark with spray.\n\n“You missed the last crossing,” she says. “But I might take you, for the right story.”\n\nBehind her, the Lantern Guild’s tower blinks twice, then goes still. Somewhere below the pier, a bell answers it.',
    rpg_adventure: 'The tide-gate of Saltreach groans open. Your lantern catches the wet stones of the Drowned Stair.\n\n<stats>\nName: Ilsa Marr\nClass: Tidewarden\nLevel: 3\nHP: 14/20\nMana: 6/10\nEXP: 120/300\nGold: 12\nArmor: 4\n</stats>\n\n<inventory>\n- Brass lantern\n- Tide chart\n- Rope (30 ft)\n</inventory>\n\n<equipment>\n- Weapon: Harpoon spear\n- Armor: Oilskin coat\n</equipment>\n\n<skills>\n- Read the tides\n- Lantern ward\n</skills>\n\n<quests>\n- Find the beacon keeper\n- Recover the guild seal\n</quests>\n\n<effects>\n- Soaked (−1 Agility)\n</effects>',
    character_roleplay: 'The ferry office smells of tar and wet wool. Mara Vell leans on the counter while Orin sorts ticket stubs into a tin.\n\n“The tide turns at dusk,” Mara says. “If you want across, you decide before then.”\n\n“She means it,” Orin says, not looking up. “Last week she left a magistrate on the pier.”\n\nRain ticks against the shutters.',
    story_cowriting: '## Chapter One: The Last Crossing\n\nRain needled the harbor lanterns of Saltreach. Mara Vell coiled a wet rope and studied the stranger at the end of the pier, the one who had arrived without luggage and without a name.\n\nShe had seen many people miss the last crossing. She had never seen one look relieved.',
    world_simulation: 'Saltreach wakes under a grey sky. The Lantern Guild has closed the north harbor after the night’s storm, and the Salt Council meets at noon to decide who pays for the broken sea wall.',
  }
  const res = await page.request.post('/api/adventures', { data: { title: `Saltreach — ${experience.replace('_', ' ')} (synthetic) ${stamp}`, opening: openings[experience], model_name: 'fake-model', experience } })
  expect(res.ok(), await res.text()).toBeTruthy()
  const a = await res.json() as { id: string }
  const url = `/api/adventures/${a.id}`
  const ok = async (r: Promise<import('@playwright/test').APIResponse>) => { const x = await r; expect(x.ok(), await x.text()).toBeTruthy(); return x }
  await ok(page.request.patch(url, { data: { track_state: false, auto_summarize: false } }))
  const act = (data: Record<string, unknown>) => ok(page.request.post(`${url}/actions`, { data }))
  if (experience === 'standard_adventure') {
    await act({ action_type: 'do', content: 'step onto the ferry and offer her the story of the drowned bell' })
  } else if (experience === 'rpg_adventure') {
    await ok(page.request.post(`${url}/characters`, { data: { name: 'Ilsa Marr', description: 'A tidewarden of Saltreach.', is_player: true } }))
    await act({ action_type: 'do', content: '[RPG quest attempt]\nQuest: Find the beacon keeper\nAttempt: I follow the wet footprints up the Drowned Stair, lantern low.' })
    await ok(page.request.put(`${url}/state`, { data: { location: 'The Drowned Stair', time: 'Second night, high tide', party: ['Ilsa Marr', 'Brother Coil'], relationships: { 'Brother Coil': 'Owes you his life since the wreck; loyal but frightened.', 'Mara Vell': 'Wary trade partner; expects payment in stories.' }, quests: ['Return Brother Coil’s prayer book'] } }))
  } else if (experience === 'character_roleplay') {
    for (const c of [
      { name: 'Mara Vell', description: 'Saltreach’s last ferrywoman, sharp-eyed and unhurried.', personality: 'Patient, blunt, quietly curious about strangers.', speech_style: 'Short sentences; never raises her voice.', story_role: 'Ferrywoman' },
      { name: 'Orin', description: 'The ticket clerk who knows every rumour on the quay.', personality: 'Gossipy, anxious, kind.', story_role: 'Ticket clerk' },
      { name: 'Kit', description: 'A stranger who arrived without luggage.', is_player: true },
    ]) await ok(page.request.post(`${url}/characters`, { data: c }))
    await act({ action_type: 'say', content: '[to Mara Vell] What would a story have to be worth, to buy a crossing tonight?' })
    await ok(page.request.put(`${url}/state`, { data: { location: 'Ferry office', present: ['Mara Vell', 'Orin'], relationships: { 'Mara Vell': 'Intrigued by Kit; has not agreed to anything.' }, character_memories: { 'Mara Vell': ['Left a magistrate on the pier last week.', 'Kit asked the price of a crossing in stories.'] } } }))
  } else if (experience === 'story_cowriting') {
    await ok(page.request.patch(url, { data: { plot_essentials: 'Mara is the narrator’s mother, though neither knows it yet. The crossing is the spine of the book.', authors_note: 'Quiet, rain-soaked prose. Close third person on Mara. Short chapters.' } }))
    await act({ action_type: 'story', content: '## Chapter Two: Salt and Ledger\n\nThe ferry office kept two ledgers: one for fares, one for debts that could not be paid in coin. Mara opened the second.' })
    await ok(page.request.put(`${url}/state`, { data: { threads: ['Who is the stranger, and why were they relieved?', 'What debt is written in Mara’s second ledger?'], promises: ['Mara promised to take the stranger across before dawn.'] } }))
  } else if (experience === 'world_simulation') {
    for (const w of [
      { name: 'Salt Council', kind: 'faction', content: 'Three pier-wardens who govern Saltreach by vote.' },
      { name: 'Lantern Guild', kind: 'faction', content: 'Keepers of the harbor lights; answer to no council.' },
      { name: 'Copper stores', kind: 'item', content: 'Forty crates reserved for sea-wall repairs.' },
      { name: 'Grain reserve', kind: 'item', content: 'Enough for two weeks if the north harbor stays shut.' },
    ]) await ok(page.request.post(`${url}/world`, { data: w }))
    await act({ action_type: 'do', content: '[World order: Advance time]\nAdvance the world by 1 day.\nFocus: The Salt Council’s vote on the sea wall\nUse the established setting and this branch’s events. Narrate concrete consequences, including what independent actors do when it follows from the situation. Do not invent a change just to fill the report. Do not advance beyond the requested time. Do not decide or speak for the player.' })
    await ok(page.request.put(`${url}/state`, { data: { time: 'Day 2, noon', location: 'Saltreach harbor', factions: { 'Salt Council': 'Split two to one on taxing the guild for the sea wall.', 'Lantern Guild': 'Keeps the north harbor closed; demands a seat on the council.' }, places: { 'North harbor': 'Closed since the storm; ships wait outside the bar.' }, schedules: { 'Council vote': 'Tomorrow at the noon bell.' }, promises: ['The Guild will reopen the harbor if granted a council seat.'], events: ['The storm broke the sea wall.'] } }))
  }
  return { id: a.id, url }
}

test('v1.1.3 visual evidence: five experiences with seeded synthetic state', async ({ page }) => {
  test.setTimeout(240_000)
  const stamp = Date.now()
  const seeded: Record<string, Seeded> = {}
  for (const e of experiences) seeded[e] = await seedExperience(page, e, stamp)
  for (const [w, h, tag] of [[1920, 1080, '1080p'], [1280, 720, '720p'], [390, 844, 'phone']] as const) {
    await page.setViewportSize({ width: w, height: h })
    for (const e of experiences) {
      await page.goto(`/#adventure/${seeded[e].id}`)
      await expect(page.getByRole('region', { name: 'Story passages' })).toContainText(/Saltreach|ferry|tide/, { timeout: 15_000 })
      await page.waitForTimeout(900)
      await page.screenshot({ path: `${dir}/${tag}-xp-${e}.png` })
    }
  }
  // Details: branch knowledge (memory) and gallery for the roleplay story.
  await page.setViewportSize({ width: 1920, height: 1080 })
  await page.goto(`/#adventure/${seeded.character_roleplay.id}`)
  await page.locator('.game-toolbar').getByRole('button', { name: 'Details', exact: true }).click()
  const details = page.getByRole('complementary', { name: 'Adventure details' })
  await details.getByRole('button', { name: 'memory', exact: true }).click()
  await expect(details.getByRole('region', { name: 'Branch knowledge' })).toContainText('Mara Vell')
  await page.waitForTimeout(500)
  await page.screenshot({ path: `${dir}/1080p-xp-memory.png` })
  await details.getByRole('button', { name: 'gallery', exact: true }).click()
  await page.waitForTimeout(500)
  await page.screenshot({ path: `${dir}/1080p-xp-gallery.png` })
})
