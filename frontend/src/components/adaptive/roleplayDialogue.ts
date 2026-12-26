// The Say parser already treats brackets, parentheses, and asterisks at the
// start as delivery cues. Store the addressee in one of those cues, rather than
// as spoken words or adventure-wide character metadata.
const cuePatterns = [/^(\[to ([^[\]\r\n]+)\]) ([\s\S]+)$/, /^(\(to ([^()\r\n]+)\)) ([\s\S]+)$/, /^(\*to ([^*\r\n]+)\*) ([\s\S]+)$/]

export function addressCue(name: string) {
  const target = name.trim()
  // The existing Say parser bounds delivery cues at 80 characters. Quotes in
  // an addressee would also be interpreted as spoken dialogue by that parser.
  if (!target || [...target].length > 77 || /["“”\r\n\u2028\u2029]/.test(target)) return null
  if (!/[[\]]/.test(target)) return `[to ${target}]`
  if (!/[()]/.test(target)) return `(to ${target})`
  if (!target.includes('*')) return `*to ${target}*`
  return null
}

export function readAddressedSay(content: string) {
  for (const pattern of cuePatterns) {
    const [, cue, target, words] = pattern.exec(content) ?? []
    if (target && addressCue(target) === cue && words.trim()) {
      return { target, words }
    }
  }
  return null
}

export type Speaker = { name: string; portraitId: string | null }

const VERBS = 'says|said|asks|asked|replies|replied|answers|answered|whispers|whispered|murmurs|murmured|mutters|muttered|calls|called|shouts|shouted|snaps|snapped|adds|added|continues|continued|admits|admitted|insists|insisted|laughs|laughed|sighs|sighed|warns|warned|tells|told|offers|offered|explains|explained|agrees|agreed|repeats|repeated|breathes|breathed|growls|growled'
const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
const cache = new WeakMap<Speaker[], { speaker: Speaker; before: RegExp[]; after: RegExp[] }[]>()

function matchers(speakers: Speaker[]) {
  let built = cache.get(speakers)
  if (built) return built
  const firsts = new Map<string, number>()
  for (const { name } of speakers) { const first = name.trim().split(/\s+/)[0]; firsts.set(first, (firsts.get(first) ?? 0) + 1) }
  built = speakers.map((speaker) => {
    const full = speaker.name.trim()
    const first = full.split(/\s+/)[0]
    // A first name stands in only when no other cast member shares it.
    const names = [full, ...(first !== full && firsts.get(first) === 1 && first.length > 2 ? [first] : [])].map(escape)
    const namedVerb = (n: string) => `${n}(?:,[^,.!?]{1,40},)?\\s+(?:${VERBS})(?![\\p{L}])`
    return { speaker,
      before: names.flatMap((n) => [
        new RegExp(`(?:^|[.!?;]\\s+)${n}\\s*:\\s*$`, 'u'),
        new RegExp(`(?:^|[.!?;]\\s+)${namedVerb(n)}[^.!?]{0,48}[,:]\\s*$`, 'u'),
      ]),
      after: names.flatMap((n) => [
        new RegExp(`^[,\\s]*${namedVerb(n)}`, 'u'),
        new RegExp(`^[,\\s]*(?:${VERBS})\\s+${n}(?![\\p{L}])`, 'u'),
      ]),
    }
  })
  cache.set(speakers, built)
  return built
}

/** Attribute a paragraph only when it quotes speech and exactly one cast member is
 * named with a speech verb ("…,” Mara says / says Mara / Mara: “…”). Pronouns,
 * several candidates or no quotation leave the paragraph as narration. The saved
 * text is never rewritten; this only decides how the view frames it. */
export function speakerOf(text: string, speakers: Speaker[]): Speaker | null {
  if (!speakers.length || text.length > 2400 || !/[“"]/.test(text)) return null
  const quotes = [...text.matchAll(/“[^”\n]+”|"[^"\n]+"/g)]
  const hits = new Set<Speaker>()
  for (const [i, quote] of quotes.entries()) {
    const prev = quotes[i - 1]
    const start = quote.index + quote[0].length
    const lead = text.slice(prev ? prev.index + prev[0].length : 0, quote.index).trimStart()
    const tail = text.slice(start, quotes[i + 1]?.index)
    for (const { speaker, before, after } of matchers(speakers)) {
      if (before.some((pattern) => pattern.test(lead)) || after.some((pattern) => pattern.test(tail))) hits.add(speaker)
    }
  }
  return hits.size === 1 ? [...hits][0] : null
}
