import type { Experience, Mode } from '../../api'

export const EXPERIENCES = {
  standard_adventure: { label: 'Standard Adventure', description: 'An uncluttered reader for playing and exploring through prose.' },
  rpg_adventure: { label: 'RPG Adventure', description: 'Inspect established stats, inventory, objectives, and scripted results on your branch.' },
  character_roleplay: { label: 'Character Roleplay', description: 'Address a character, revisit branch-specific exchanges, and review the cast’s recorded relationships and memories.' },
  story_cowriting: { label: 'Story Co-writing', description: 'Navigate the draft, review its outline and threads, and export a manuscript.' },
  world_simulation: { label: 'World Simulation', description: 'Issue world orders, advance story time by choice, and trace the results in your chronicle.' },
} satisfies Record<Experience, { label: string; description: string }>

const LEGACY: Record<Mode, Experience> = { adventure: 'standard_adventure', roleplay: 'character_roleplay', story: 'story_cowriting', world: 'world_simulation' }
export function effectiveExperience(item: { effective_experience?: Experience; mode?: Mode }): Experience {
  return item.effective_experience ?? LEGACY[item.mode ?? 'adventure']
}

export type ExperienceChoice = Experience | 'auto' | 'inherit'
