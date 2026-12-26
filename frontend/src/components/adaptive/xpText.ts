export function initials(name: string) {
  return name.trim().split(/\s+/).slice(0, 2).map((word) => [...word][0] ?? '').join('').toUpperCase() || '?'
}

const METER_TONES: [RegExp, string][] = [
  [/\b(hp|health|life|vitality|hit ?points?)\b/i, 'health'],
  [/\b(mp|mana|magic|focus|spirit|aether|ether)\b/i, 'mana'],
  [/\b(sp|stamina|energy|fatigue|endurance)\b/i, 'stamina'],
  [/\b(xp|exp|experience)\b/i, 'xp'],
]
export const meterTone = (label: string) => METER_TONES.find(([pattern]) => pattern.test(label))?.[1] ?? 'other'

export const oneLine = (text: string) => text.trim().replace(/\s+/g, ' ')
export const clip = (text: string, length = 180) => { const line = oneLine(text); return line.length > length ? `${line.slice(0, length).trimEnd()}…` : line }
export const wordCount = (text: string) => (text.match(/[\p{L}\p{N}][\p{L}\p{N}'’-]*/gu) ?? []).length
