// View-only parsing of the structured Do turns written by the RPG quest journal
// and the World Simulation desk. The saved text is unchanged (Edit shows it).
export type CommandView = { kind: string; title: string; detail: string }

export function commandView(content: string): CommandView | null {
  const lines = content.split(/\r?\n/)
  const header = lines[0]?.trim()
  if (header === '[RPG quest attempt]') {
    const target = /^(Quest|Objective): (.+)$/.exec(lines[1] ?? '')
    const attempt = /^Attempt: ([\s\S]+)$/.exec(lines.slice(2).join('\n'))
    if (target && attempt) return { kind: `Quest attempt · ${target[1]}`, title: target[2], detail: attempt[1] }
  }
  if (header === '[World order: Advance time]') {
    const span = /^Advance the world by (.+)\.$/.exec(lines[1] ?? '')
    const focus = lines.find((line) => line.startsWith('Focus: '))?.slice('Focus: '.length) ?? ''
    if (span) return { kind: 'World order · Advance time', title: `Let ${span[1]} pass`, detail: focus ? `Focus: ${focus}` : '' }
  }
  if (header === '[World order: Intervention]') {
    const target = /^Target: (.+)$/.exec(lines[1] ?? '')
    const attempt = /^Attempt: (.+)$/.exec(lines[2] ?? '')
    if (target && attempt) return { kind: 'World order · Intervention', title: attempt[1], detail: target[1] === '(no specific entry)' ? '' : `Target: ${target[1]}` }
  }
  return null
}
