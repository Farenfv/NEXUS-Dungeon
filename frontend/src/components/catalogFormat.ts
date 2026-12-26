/** Catalog formatting helpers derived only from saved data (titles, timestamps, identifiers). */

export function coverHash(text: string) {
  let h = 2166136261
  for (let i = 0; i < text.length; i++) { h ^= text.charCodeAt(i); h = Math.imul(h, 16777619) }
  return h >>> 0
}

const SMALL_WORDS = new Set(['the', 'a', 'an', 'of', 'and', 'to', 'in', 'at', 'on', 'for'])
export function initials(title: string) {
  const words = title.replace(/[^\p{L}\p{N}\s]/gu, ' ').split(/\s+/).filter(Boolean)
  const strong = words.filter((w) => !SMALL_WORDS.has(w.toLocaleLowerCase()) && !/^\d+$/.test(w))
  const pick = (strong.length ? strong : words).slice(0, 2)
  return pick.map((w) => w[0]!.toLocaleUpperCase()).join('') || '·'
}

/** Saved timestamps are UTC; SQLite returns them without a zone suffix. */
export function parseSaved(value: string) {
  const zoned = /[zZ]$|[+-]\d\d:?\d\d$/.test(value) || !/T\d\d:\d\d/.test(value) ? value : `${value}Z`
  return new Date(zoned).getTime()
}

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [['year', 31536000], ['month', 2592000], ['week', 604800], ['day', 86400], ['hour', 3600], ['minute', 60]]
export function relativeTime(value: string, now = Date.now()) {
  const time = parseSaved(value)
  if (Number.isNaN(time)) return 'date unavailable'
  const seconds = Math.round((time - now) / 1000)
  const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' })
  for (const [unit, size] of UNITS) if (Math.abs(seconds) >= size) return rtf.format(Math.round(seconds / size), unit)
  return 'just now'
}
export function fullDate(value: string) {
  const date = new Date(parseSaved(value))
  return Number.isNaN(date.getTime()) ? 'date unavailable' : new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(date)
}

/** A readable label derived from the exact model identifier (the identifier is always shown too). */
export function friendlyModelName(id: string) {
  if (!id) return 'First installed model'
  if (id.toLocaleLowerCase() === 'nexus-orion-story:latest') return 'Orion Story (NEXUS narrator)'
  let name = id.replace(/^hf\.co\/[^/]+\//i, '').replace(/^[^/]+\//, '')
  let tag = ''
  const colon = name.lastIndexOf(':')
  if (colon > 0) { tag = name.slice(colon + 1); name = name.slice(0, colon) }
  name = name.replace(/[-_]gguf$/i, '').replace(/^TheDrummer[_-]/i, '')
  const words = name.split(/[-_\s]+/).filter(Boolean).map((w) => /\d/.test(w) || w.length <= 3 && w === w.toUpperCase() ? w : w[0]!.toUpperCase() + w.slice(1))
  const label = words.join(' ') || id
  return tag && tag !== 'latest' ? `${label} · ${tag}` : label
}
export function shortDate(value: string) {
  const date = new Date(parseSaved(value))
  return Number.isNaN(date.getTime()) ? 'date unavailable' : new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' }).format(date)
}
