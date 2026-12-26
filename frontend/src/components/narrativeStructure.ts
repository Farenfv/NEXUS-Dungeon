import type { Element, ElementContent, Properties } from 'hast'
import type { Paragraph, Root } from 'mdast'

export type NarrativeStat = { label: string; value: string | string[] | NarrativeStat[]; progress?: { value: number; max: number } }

const FIELD = /^([^<>[\]`:#*]{1,64}):[ \t]*(.*)$/
const PROGRESS_LABEL = /\b(?:exp|xp|experience|health|hp|mana|mp|stamina|charge|energy|progress|shield)\b/i

function field(label: string, value: string): NarrativeStat {
  if (/^\[\s*(?:"|\d|\])/.test(value) && value.length <= 4000) {
    try {
      const list: unknown = JSON.parse(value)
      if (Array.isArray(list) && list.length <= 40 && list.every((item) => typeof item === 'string' || Number.isSafeInteger(item))) {
        return { label, value: list.map(String) }
      }
    } catch { /* Ambiguous list syntax stays visible verbatim. */ }
  }
  const ratio = /^(\d{1,12})\s*\/\s*(\d{1,12})$/.exec(value)
  if (ratio && PROGRESS_LABEL.test(label) && Number(ratio[2]) > 0 && Number(ratio[1]) <= Number(ratio[2])) {
    return { label, value, progress: { value: Number(ratio[1]), max: Number(ratio[2]) } }
  }
  return { label, value }
}

/** Recognize only whole explicitly marked blocks. On any ambiguous row, leave
 * the source with the Markdown renderer instead of dropping or guessing fields. */
export function parseNarrativeStatus(source: string, allowTrailingLegacy: boolean): NarrativeStat[] | null {
  if (source.length > 8000) return null
  const lines = source.trimEnd().split(/\r?\n/)
  if (!/^ {0,3}<stats>\s*$/i.test(lines.shift() ?? '')) return null
  const closed = /^ {0,3}<\/stats>\s*$/i.test(lines.at(-1) ?? '')
  if (closed) lines.pop()
  else if (!allowTrailingLegacy) return null
  if (!lines.length || lines.length > 80 || lines.some((line) => !line.trim() || /^ *\t/.test(line))) return null

  let cursor = 0
  const indent = () => /^ */.exec(lines[cursor] ?? '')![0].length
  function fields(at: number, depth: number): NarrativeStat[] | null {
    if (depth > 3) return null
    const rows: NarrativeStat[] = []
    while (cursor < lines.length && indent() === at) {
      const match = FIELD.exec(lines[cursor++].slice(at))
      if (!match || !match[1].trim()) return null
      const label = match[1].trim()
      const value = match[2].trim()
      if (value) rows.push(field(label, value))
      else if (cursor < lines.length && indent() > at) {
        const nested = indent()
        if (/^[-*] +\S/.test(lines[cursor].slice(nested))) {
          const items: string[] = []
          while (cursor < lines.length && indent() === nested) {
            const bullet = /^[-*] +(\S.*)$/.exec(lines[cursor++].slice(nested))
            if (!bullet) return null
            items.push(bullet[1].trimEnd())
          }
          rows.push({ label, value: items })
        } else {
          const group = fields(nested, depth + 1)
          if (!group?.length) return null
          rows.push({ label, value: group })
        }
      } else return null
    }
    return rows
  }
  const rows = fields(indent(), 0)
  return cursor === lines.length && rows?.length ? rows : null
}

const LABELS = {
  dialogue: 'Dialogue', thought: 'Thought', system: 'System', reward: 'Reward', discovery: 'Discovery',
  warning: 'Warning', effect: 'Status effect', item: 'Item', mystery: 'Mystery',
} as const
type Kind = keyof typeof LABELS
const OPEN = /^<([a-z]+)>$/i
function kindForTag(tag: string): Kind | undefined {
  const kind = OPEN.exec(tag)?.[1].toLowerCase()
  return kind && Object.hasOwn(LABELS, kind) ? kind as Kind : undefined
}
const text = (value: string): ElementContent => ({ type: 'text', value })
const element = (tagName: string, children: ElementContent[] = [], properties: Properties = {}): Element => ({ type: 'element', tagName, properties, children })

function statsList(rows: NarrativeStat[]): Element {
  return element('dl', rows.map(({ label, value, progress }) => {
    const children = typeof value === 'string' ? [text(value)] : !value.length ? [text('[]')]
      : typeof value[0] === 'string' ? [element('ul', (value as string[]).map((item) => element('li', [text(item)])))]
        : [statsList(value as NarrativeStat[])]
    if (progress) children.push(element('progress', [], { value: String(progress.value), max: String(progress.max), ariaLabel: label }))
    return element('div', [element('dt', [text(label)]), element('dd', children)], { className: ['narrative-stat'] })
  }), { className: ['narrative-stat-grid'] })
}

function classes(kind: Kind): Properties {
  return { className: ['narrative-mark', `narrative-${kind}`], 'data-narrative': kind }
}

/** Only visit top-level Markdown blocks, never fenced/inline code, blockquotes,
 * list contents, HTML containers or arbitrary nested markup. ReactMarkdown
 * escapes raw HTML; promoted tags become fixed elements with plain text values. */
export function remarkNarrativeStructure() {
  return (root: Root) => {
    root.children = root.children.map((block, index) => {
      if (block.type === 'html') {
        if (/^ {0,3}<stats>\s*(?:\r?\n|$)/i.test(block.value)) {
          const rows = parseNarrativeStatus(block.value, index === root.children.length - 1)
          if (rows) {
            return { type: 'paragraph', children: [], data: { hName: 'details', hProperties: { className: ['narrative-status'] }, hChildren: [
              element('summary', [element('span', [text('Status')], { className: ['narrative-status-title'] }), element('span', [text(`${rows.length} ${rows.length === 1 ? 'field' : 'fields'}`)], { className: ['narrative-status-count'] })]),
              statsList(rows),
            ] } }
          }
        }
        const section = sectionBlock(block.value)
        if (section) return section
        // CommonMark's HTML-block form for standalone opening/closing lines.
        const multiline = /^ {0,3}<([a-z]+)>\s*\r?\n([^]+?)\r?\n {0,3}<\/\1>\s*$/i.exec(block.value)
        const kind = multiline ? kindForTag(`<${multiline[1]}>`) : undefined
        if (kind && multiline && !/[<>]/.test(multiline[2]) && multiline[2].trim()) {
          return decorate({ type: 'paragraph', children: [{ type: 'text', value: multiline[2] }] }, kind)
        }
      }
      if (block.type !== 'paragraph') return block
      const start = block.children[0]
      const end = block.children.at(-1)
      const kind = start?.type === 'html' ? kindForTag(start.value) : undefined
      if (kind && end?.type === 'html' && end.value.toLowerCase() === `</${kind}>` && block.children.length >= 3 && !block.children.slice(1, -1).some((child) => child.type === 'html')) {
        return decorate({ ...block, children: block.children.slice(1, -1) }, kind)
      }
      // A complete leading quotation, not merely an apostrophe or a mid-prose quote.
      if (start?.type === 'text' && /^(?:“[^”\n]+”|"[^"\n]+")/.test(start.value)) return decorate(block, 'dialogue', false)
      return block
    })
  }
}

const SECTION_BLOCK = /^ {0,3}<(inventory|equipment|skills|abilities|quests|objectives|achievements|effects|resources|progression|combat|status|character_sheet|notifications)>[ \t]*\r?\n([^]*?)\r?\n {0,3}<\/\1>[ \t]*$/i
const SECTION_TITLES: Record<string, string> = { character_sheet: 'Character sheet', effects: 'Status effects' }

/** Whole, explicitly tagged status sections (as read by the branch status
 * projection) display as a collapsed card: bullets as a list, labelled rows as
 * fields. Anything ambiguous stays with the default renderer. */
function sectionBlock(value: string): Paragraph | null {
  if (value.length > 8000) return null
  const match = SECTION_BLOCK.exec(value)
  if (!match) return null
  const name = match[1].toLowerCase()
  const lines = match[2].split(/\r?\n/).filter((line) => line.trim())
  if (!lines.length || lines.length > 80 || lines.some((line) => /[<>]/.test(line))) return null
  let body: Element | null = null
  let count = 0
  if (lines.every((line) => /^ {0,3}[-*+] +\S/.test(line))) {
    const items = lines.map((line) => line.replace(/^ {0,3}[-*+] +/, '').trim())
    body = element('ul', items.map((item) => element('li', [text(item)])), { className: ['narrative-section-list'] })
    count = items.length
  } else {
    const rows = parseNarrativeStatus(`<stats>\n${match[2]}\n</stats>`, false)
    if (rows) { body = statsList(rows); count = rows.length }
  }
  if (!body) return null
  const title = SECTION_TITLES[name] ?? name.charAt(0).toUpperCase() + name.slice(1)
  return { type: 'paragraph', children: [], data: { hName: 'details', hProperties: { className: ['narrative-status', 'narrative-section'], 'data-section': name }, hChildren: [
    element('summary', [element('span', [text(title)], { className: ['narrative-status-title'] }), element('span', [text(`${count} ${count === 1 ? 'entry' : 'entries'}`)], { className: ['narrative-status-count'] })]),
    body,
  ] } }
}

function decorate(block: Paragraph, kind: Kind, labelled = kind !== 'dialogue' && kind !== 'thought'): Paragraph {
  if (!labelled) return { ...block, data: { hProperties: classes(kind) } }
  return {
    ...block, data: { hName: 'div', hProperties: classes(kind) },
    children: [
      { type: 'strong', children: [{ type: 'text', value: LABELS[kind] }], data: { hName: 'span', hProperties: { className: ['narrative-kicker'] } } },
      ...block.children,
    ],
  }
}
