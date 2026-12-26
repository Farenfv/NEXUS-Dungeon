/** SillyTavern placeholders, same rules as the backend (cards.fill_macros):
 * {{char}} / <BOT> → the character, {{user}} / <USER> → the player
 * ("you" is capitalised at the start of a sentence). */
export function fillMacros(text: string, char: string, user: string): string {
  return text.replace(/\{\{\s*(char|user)\s*\}\}|<(BOT|USER)>/gi, (_m, a: string | undefined, b: string | undefined, offset: number) => {
    const which = (a ?? b ?? '').toLowerCase()
    if (which === 'char' || which === 'bot') return char
    if (user === 'you') {
      const before = text.slice(0, offset).replace(/[ \t*_]+$/, '')
      if (!before || /[.!?\n"“]$/.test(before)) return 'You'
    }
    return user
  })
}
