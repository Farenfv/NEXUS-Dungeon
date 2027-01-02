import { crc32 } from 'node:zlib'
import { expect, test, type Page } from '@playwright/test'
import { passage, tempFile } from './helpers.ts'

test.describe.configure({ mode: 'serial' })

test.beforeEach(async ({ page }) => {
  page.on('dialog', (d) => d.accept())
  await page.goto('/')
})

/** Minimal "stored" (uncompressed) zip writer for fixtures. */
function storeZip(entries: Record<string, string>): Buffer {
  const files: Buffer[] = []
  const central: Buffer[] = []
  let offset = 0
  for (const [name, text] of Object.entries(entries)) {
    const data = Buffer.from(text, 'utf-8')
    const nameBuf = Buffer.from(name, 'utf-8')
    const crc = crc32(data) >>> 0
    const local = Buffer.alloc(30)
    local.writeUInt32LE(0x04034b50, 0)
    local.writeUInt16LE(20, 4)
    local.writeUInt32LE(crc, 14)
    local.writeUInt32LE(data.length, 18)
    local.writeUInt32LE(data.length, 22)
    local.writeUInt16LE(nameBuf.length, 26)
    files.push(local, nameBuf, data)
    const c = Buffer.alloc(46)
    c.writeUInt32LE(0x02014b50, 0)
    c.writeUInt16LE(20, 4)
    c.writeUInt16LE(20, 6)
    c.writeUInt32LE(crc, 16)
    c.writeUInt32LE(data.length, 20)
    c.writeUInt32LE(data.length, 24)
    c.writeUInt16LE(nameBuf.length, 28)
    c.writeUInt32LE(offset, 42)
    central.push(c, nameBuf)
    offset += 30 + nameBuf.length + data.length
  }
  const cd = Buffer.concat(central)
  const end = Buffer.alloc(22)
  end.writeUInt32LE(0x06054b50, 0)
  end.writeUInt16LE(Object.keys(entries).length, 8)
  end.writeUInt16LE(Object.keys(entries).length, 10)
  end.writeUInt32LE(cd.length, 12)
  end.writeUInt32LE(offset, 16)
  return Buffer.concat([...files, cd, end])
}

const SCENARIO = {
  title: 'The Sunken Crown',
  description: 'A drowned kingdom.',
  prompt: 'You are ${character.name}, a diver from ${Where are you from?}. The water is black.',
  memory: 'The crown is cursed.',
  authorsNote: 'Eerie, slow dread.',
  instructions: 'Narrate in present tense.',
  gameCodeOnInput: "const modifier = (text) => { if (Math.random() < 0.5) addStoryCard('x'); return { text } }",
  user: { username: 'WanderingQuill' },
}
const CARDS = [
  { keys: 'crown', value: 'The crown whispers.', type: 'item', title: 'Crown', description: 'creator note', useForCharacterCreation: false },
  { keys: 'Vell', value: 'Port Vell is a fishing town.', type: 'location', title: 'Port Vell' },
]

const wizard = (page: Page) => page.getByTestId('aid-wizard')
const next = (page: Page) => wizard(page).getByRole('button', { name: 'Next →' })

async function openWizardFromScenarios(page: Page) {
  await page.getByRole('button', { name: /Your scenarios/ }).click()
  await page.getByTestId('open-aid-wizard').click()
  await expect(wizard(page)).toBeVisible()
}

test('combine a scenario export and story cards, review limits, customize the character, Import & Play', async ({ page }) => {
  await openWizardFromScenarios(page)
  await page.getByTestId('aid-add-file').setInputFiles(tempFile('crown.scenario.json', JSON.stringify(SCENARIO)))
  await expect(page.getByTestId('aid-summary')).toContainText('“The Sunken Crown”')
  await page.getByTestId('aid-add-file').setInputFiles(tempFile('crown-cards.json', JSON.stringify(CARDS)))
  await expect(page.getByTestId('aid-summary')).toContainText('2 story cards')
  await expect(page.getByTestId('aid-summary')).toContainText('1 scripts (won’t run)')
  await next(page).click()

  // Review: everything visible and editable; scripts explained, never run.
  const review = page.getByTestId('aid-review')
  await expect(review.getByTestId('aid-issues')).toContainText('NEXUS never runs scenario scripts')
  await expect(review.getByTestId('aid-issues')).toContainText('random rolls / dice')
  await expect(review.getByTestId('aid-issues')).toContainText('2 placeholder(s) will be asked')
  await expect(review.getByRole('textbox', { name: 'Plot essentials (always in the AI’s context)', exact: true })).toHaveValue('The crown is cursed.')
  await expect(review.getByRole('textbox', { name: 'AI instructions', exact: true })).toHaveValue('Narrate in present tense.')
  await review.getByRole('textbox', { name: 'Title', exact: true }).fill('The Sunken Crown (local)')
  await review.getByLabel('Include story card Port Vell').uncheck()
  await expect(review).toContainText('1 of 2 included')
  await next(page).click()

  // v1.1.2: no separate Source & permission step; credit is optional on the Play step.
  const perm = page.getByTestId('aid-permission')
  await perm.locator('summary').click()
  await expect(perm.getByRole('textbox', { name: 'Creator', exact: true })).toHaveValue('WanderingQuill')
  await perm.getByRole('textbox', { name: 'Original link', exact: true }).fill('https://play.aidungeon.com/scenario/AbC123/the-sunken-crown')
  await perm.getByRole('textbox', { name: 'License', exact: true }).fill('CC BY-NC 4.0')
  await perm.getByLabel(/written permission/).check()

  // Player customization form + live preview.
  const play = page.getByTestId('aid-play')
  await play.getByLabel('Your character’s name').fill('Mira')
  await play.getByLabel('Where are you from?').fill('Port Vell')
  await expect(play.getByTestId('aid-opening-preview')).toContainText('You are Mira, a diver from Port Vell.')
  await wizard(page).getByRole('button', { name: '▶ Import & Play' }).click()

  await expect(passage(page, 'You are Mira, a diver from Port Vell. The water is black.')).toBeVisible()
  await expect(page.locator('aside').getByText('The Sunken Crown (local)')).toBeVisible()

  // The saved scenario keeps its placeholders and its credits.
  await page.getByRole('button', { name: /Your scenarios/ }).click()
  await page.locator('main').getByRole('button', { name: /The Sunken Crown \(local\)/ }).first().click()
  const dlg = page.getByRole('dialog', { name: 'The Sunken Crown (local)' })
  await expect(dlg).toContainText('AI Dungeon scenario by WanderingQuill · CC BY-NC 4.0')
  await expect(dlg).toContainText('1 script(s) from the original are not run in NEXUS.')
  await expect(dlg.getByTestId('scenario-placeholders')).toBeVisible()
  await dlg.getByLabel('Your character’s name').fill('Tamsin')
  await dlg.getByLabel('Where are you from?').fill('the Reach')
  await dlg.getByRole('button', { name: '▶ Play' }).click()
  await expect(passage(page, 'You are Tamsin, a diver from the Reach.')).toBeVisible()
})

test('multiple-choice scenario: pick an option, save without playing', async ({ page }) => {
  await openWizardFromScenarios(page)
  const multi = {
    title: 'Pick a Path',
    prompt: 'Choose your path.',
    memory: 'A medieval kingdom.',
    options: [
      { title: 'Knight', prompt: 'You are a knight sworn to the crown.' },
      { title: 'Thief', prompt: 'You are a thief in the slums.' },
    ],
  }
  await page.getByTestId('aid-add-file').setInputFiles(tempFile('path.json', JSON.stringify(multi)))
  await next(page).click()
  await expect(next(page)).toBeDisabled() // must choose an option
  await wizard(page).getByLabel(/Thief/).check()
  await next(page).click()
  await wizard(page).getByRole('button', { name: 'Save scenario' }).click()
  await expect(wizard(page).getByRole('status')).toContainText('Saved “Pick a Path — Thief”')
  await page.keyboard.press('Escape')
  await expect(page.locator('main').getByRole('button', { name: /Pick a Path — Thief/ })).toBeVisible()
})

test('numbered adventure with cards continues at the end of the last part', async ({ page }) => {
  await openWizardFromScenarios(page)
  const zip = storeZip({
    'part-04.md': 'The ship reaches port.',
    'part-01.md': 'The harbor is quiet.\n> You board the ship.',
    'part-03.md': 'A gull calls.\n> You lower the sail.',
    'part-02.md': 'The sails rise.\n> You steer north.',
  })
  await page.getByTestId('aid-add-file').setInputFiles(tempFile('voyage.zip', zip))
  await expect(page.getByTestId('aid-summary')).toContainText('7 story turns')
  await page.getByTestId('aid-add-file').setInputFiles(tempFile('cards.json', JSON.stringify(CARDS)))
  await expect(page.getByTestId('aid-summary')).toContainText('2 story cards')
  await expect(page.getByTestId('aid-summary')).toContainText('7 story turns')
  await next(page).click()
  await wizard(page).getByRole('textbox', { name: 'Title', exact: true }).fill('Four chapters')
  await next(page).click()
  await wizard(page).getByLabel('Story model').selectOption('fake-model')
  await wizard(page).getByRole('button', { name: '▶ Import & Play' }).click()
  await expect(passage(page, 'The ship reaches port.')).toBeVisible()
  await expect(passage(page, 'The harbor is quiet.')).toBeVisible()
})

test('continue an exported adventure from a zip, with the chosen model', async ({ page }) => {
  await openWizardFromScenarios(page)
  const zip = storeZip({
    'The_Gate/Main_Story/Raw.txt': 'You stand at the gate.\n> You knock.\nA slot opens.\n',
    'The_Gate/Context/Memory.txt': 'You are Kara, a thief.',
    'The_Gate/Story_Cards/1_Gate.txt': 'Title: Gate\nType: location\nTriggers: gate\n\nAn iron gate.',
  })
  await page.getByTestId('aid-add-file').setInputFiles(tempFile('the-gate.zip', zip))
  await expect(page.getByTestId('aid-summary')).toContainText('3 story turns')
  await next(page).click()
  await wizard(page).getByRole('textbox', { name: 'Title', exact: true }).fill('The Gate')
  await next(page).click()
  await expect(wizard(page).getByLabel(/Continue where the exported adventure left off/)).toBeChecked()
  await wizard(page).getByLabel('Story model').selectOption('fake-model')
  await wizard(page).getByRole('button', { name: '▶ Import & Play' }).click()
  await expect(passage(page, 'You stand at the gate.')).toBeVisible()
  await expect(passage(page, 'You knock')).toBeVisible()
  await expect(passage(page, 'A slot opens.')).toBeVisible()
})

test('Discover → AI Dungeon: links only, saved locally, wizard prefilled', async ({ page }) => {
  const bridgeRequests: string[] = []
  page.on('request', (r) => { if (r.url().includes('/aidungeon/bridge/')) bridgeRequests.push(r.url()) })
  await page.getByRole('button', { name: '🧭 Discover' }).click()
  await page.getByRole('tab', { name: 'AI Dungeon' }).click()
  const panel = page.getByTestId('discover-aidungeon')
  await expect(panel).toContainText('Links & your own exports')
  if (process.env.VITE_NEXUS_AID_COMPANION !== '1') {
    await expect(panel).toContainText('Automatic browsing is paused')
    await expect(panel.getByTestId('aid-companion')).toHaveCount(0)
  }
  await panel.getByLabel('AI Dungeon link').fill('https://example.com/scenario/abc')
  await expect(panel).toContainText('doesn’t look like an AI Dungeon')
  await expect(panel.getByRole('button', { name: '☆ Save link' })).toBeDisabled()
  const link = 'https://play.aidungeon.com/scenario/Xy9Q2/the-last-lighthouse'
  await panel.getByLabel('AI Dungeon link').fill(link)
  await expect(panel.getByRole('link', { name: 'Open on AI Dungeon ↗' })).toHaveAttribute('href', link)
  await panel.getByRole('button', { name: '☆ Save link' }).click()
  await expect(panel.getByTestId('aid-links')).toContainText('The Last Lighthouse')
  await panel.getByTestId('aid-links').getByRole('button', { name: 'Import its export…' }).click()
  await wizard(page).getByRole('button', { name: 'Skip — I’ll paste the text' }).click()
  await wizard(page).getByRole('textbox', { name: 'Opening prompt', exact: true }).fill('The lighthouse lamp is dark.')
  await next(page).click()
  await wizard(page).getByTestId('aid-permission').locator('summary').click()
  await expect(wizard(page).getByRole('textbox', { name: 'Original link', exact: true })).toHaveValue(link)
  await page.keyboard.press('Escape')
  await panel.getByRole('button', { name: 'Remove The Last Lighthouse' }).click()
  await expect(panel.getByTestId('aid-links')).not.toContainText('The Last Lighthouse')
  if (process.env.VITE_NEXUS_AID_COMPANION !== '1') expect(bridgeRequests).toEqual([])
})
