import { writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { crc32, deflateSync } from 'node:zlib'
import { type Page, expect } from '@playwright/test'

/** Character Card V2 used by the tests. */
export function cardV2(name = 'Maren') {
  return {
    spec: 'chara_card_v2',
    spec_version: '2.0',
    data: {
      name,
      description: `${name} keeps the lighthouse. {{char}} distrusts {{user}}.`,
      personality: 'Gruff, loyal',
      scenario: '{{user}} washes ashore.',
      first_mes: `*{{char}} raises the lantern.* Who are you?`,
      mes_example: '<START>\n{{user}}: Hello?\n{{char}}: Go away.',
      creator_notes: 'A stormy roleplay.',
      tags: ['sea'],
      alternate_greetings: [],
      extensions: {},
      character_book: { entries: [{ keys: ['lamp'], content: 'The lamp never goes out.', enabled: true, name: 'The Lamp' }] },
    },
  }
}

function chunk(type: string, data: Buffer) {
  const len = Buffer.alloc(4)
  len.writeUInt32BE(data.length)
  const td = Buffer.concat([Buffer.from(type, 'latin1'), data])
  const crc = Buffer.alloc(4)
  crc.writeUInt32BE(crc32(td) >>> 0)
  return Buffer.concat([len, td, crc])
}

/** A small PNG carrying a `chara` text chunk, like SillyTavern writes. */
export function cardPng(card: object, w = 64, h = 96): Buffer {
  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(w, 0)
  ihdr.writeUInt32BE(h, 4)
  ihdr.set([8, 2, 0, 0, 0], 8)
  const row = Buffer.concat([Buffer.from([0]), Buffer.alloc(w * 3, 0x55)])
  const raw = Buffer.concat(Array.from({ length: h }, () => row))
  const text = Buffer.concat([Buffer.from('chara\0', 'latin1'), Buffer.from(Buffer.from(JSON.stringify(card)).toString('base64'), 'latin1')])
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', ihdr),
    chunk('tEXt', text),
    chunk('IDAT', deflateSync(raw)),
    chunk('IEND', Buffer.alloc(0)),
  ])
}

export function tempFile(name: string, content: Buffer | string): string {
  const p = join(tmpdir(), `nexus-e2e-${Date.now()}-${name}`)
  writeFileSync(p, content)
  return p
}

/** The input box for player actions. */
export const actionInput = (page: Page) => page.getByPlaceholder(/What do you do\?|What do you say\?|Write what happens next/)

/** Phones open the composer from the turn bar; wide screens always show it. */
export async function takeTurn(page: Page) {
  const open = page.getByRole('button', { name: 'Take a turn', exact: true })
  const entry = page.locator('.game-composer textarea')
  await expect(open.or(entry).first()).toBeVisible()
  if (await open.isVisible()) await open.click()
  await expect(entry).toBeVisible()
}

/** In the phone reader the app sections live in the menu drawer. */
export async function drawer(page: Page, name: string | RegExp) {
  await page.getByRole('button', { name: 'Open navigation', exact: true }).click()
  await page.locator('#app-navigation').getByRole('button', { name }).first().click()
}

/** Wait until no reply is streaming (the Send/Continue button is enabled again). */
export async function waitIdle(page: Page) {
  await expect(page.getByRole('button', { name: /■ Stop/ })).toHaveCount(0, { timeout: 20_000 })
  await expect(page.getByRole('button', { name: /^(Send|Continue)$/ })).toBeEnabled()
}

export async function startScenario(page: Page, title: string, advTitle?: string) {
  await page.getByRole('button', { name: /Your scenarios/ }).click()
  await page.locator('button', { hasText: title }).first().click()
  const dialog = page.getByRole('dialog', { name: title })
  if (advTitle) await dialog.locator('input').last().fill(advTitle)
  await dialog.getByRole('button', { name: /Play/ }).click()
  await expect(page.locator('.game-toolbar')).toContainText(advTitle ?? title)
}

export async function act(page: Page, text: string) {
  await actionInput(page).fill(text)
  await actionInput(page).press('Enter')
  await waitIdle(page)
}

/** A story passage (message) containing `text`. */
export const passage = (page: Page, text: string | RegExp) => page.locator('[id^="msg-"]', { hasText: text })
