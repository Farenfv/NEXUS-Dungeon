const PROVIDER_NAME: Record<string, string> = { chub: 'Chub AI', risu: 'RisuRealm', aidungeon: 'AI Dungeon' }

/** Display name for a Discover provider id. */
export const providerName = (id: string) => PROVIDER_NAME[id] ?? id
