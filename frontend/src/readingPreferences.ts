export const READING_OPTIONS = {
  face: [['serif', 'Book serif'], ['sans', 'Humanist sans']],
  spacing: [['compact', 'Compact'], ['balanced', 'Balanced'], ['airy', 'Airy']],
  width: [['narrow', 'Narrow'], ['standard', 'Standard'], ['wide', 'Wide']],
  tone: [['midnight', 'Midnight Black'], ['charcoal', 'Charcoal'], ['ink', 'Cool ink'], ['dusk', 'Warm dusk']],
  accent: [['violet', 'Neon violet'], ['blue', 'Neon blue']],
} as const

type ReadingOption = keyof typeof READING_OPTIONS
export type ReadingPreferences = { [K in ReadingOption]: (typeof READING_OPTIONS)[K][number][0] }

export const DEFAULT_READING: ReadingPreferences = { face: 'serif', spacing: 'balanced', width: 'standard', tone: 'midnight', accent: 'violet' }
// Additive on the existing key: keep every valid legacy tone and text setting.
// Do not write anything until the reader actually changes a preference.
const STORAGE_KEY = 'nexus-reading-preferences-v1'

function pick<K extends ReadingOption>(key: K, value: unknown): ReadingPreferences[K] {
  return (READING_OPTIONS[key].find(([id]) => id === value)?.[0] ?? DEFAULT_READING[key]) as ReadingPreferences[K]
}

export function readReadingPreferences(): ReadingPreferences {
  try {
    const data: Partial<Record<ReadingOption, unknown>> | null = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? 'null')
    return { face: pick('face', data?.face), spacing: pick('spacing', data?.spacing), width: pick('width', data?.width), tone: pick('tone', data?.tone), accent: pick('accent', data?.accent) }
  } catch {
    return DEFAULT_READING
  }
}

export function saveReadingPreferences(preferences: ReadingPreferences): boolean {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(preferences))
    return true
  } catch {
    return false
  }
}

export function readingAttributes(preferences: ReadingPreferences) {
  return { 'data-reading-face': preferences.face, 'data-reading-spacing': preferences.spacing, 'data-reading-width': preferences.width, 'data-reading-tone': preferences.tone }
}