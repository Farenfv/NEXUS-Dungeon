import type { Mode } from '../api'

export const MODES: Mode[] = ['adventure', 'story', 'roleplay', 'world']

export const MODE_LABEL: Record<Mode, string> = {
  adventure: 'Adventure',
  story: 'Story co-writing',
  roleplay: 'Character roleplay',
  world: 'World simulation',
}

export const MODE_BLURB: Record<Mode, string> = {
  adventure: 'Second-person text adventure — you act, the narrator responds.',
  story: 'Write a story together; your text becomes canon.',
  roleplay: 'Talk with characters who stay in character.',
  world: 'A living world with factions that act on their own.',
}
