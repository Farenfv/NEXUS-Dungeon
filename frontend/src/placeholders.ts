/** Same rules as the backend: answers fill in; unanswered name questions -> "you"; other questions stay visible. */
export function fillPlaceholders(text: string, values: Record<string, string>): string {
  return (text || '').replace(/\$\{([^{}]{1,120})\}/g, (_, raw: string) => {
    const k = raw.trim()
    const v = (values[k] ?? '').trim()
    if (v) return v
    return /\bname\b/i.test(k) ? 'you' : `[${k}]`
  })
}

/** Friendly form label for an AI Dungeon placeholder. */
export function placeholderLabel(k: string): string {
  if (/^character\.name$/i.test(k)) return 'Your character’s name'
  if (/^character\./i.test(k)) return `Your character’s ${k.split('.')[1]}`
  return k
}
