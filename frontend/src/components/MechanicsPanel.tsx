import { useCallback, useEffect, useRef, useState } from 'react'
import '../mechanics.css'
import { type MechanicsPhase, type MechanicsScript, type MechanicsTestResult, type MechanicsView, mechanicsApi } from '../api'

/** Shared helpers every template uses. The prompt (context phase) contains
 *  boundary markers like `\n[NEXUS:<turn>:<n>:assistant]\n` that must be kept. */
const PROMPT_HELPERS = `// The latest player action as the narrator reads it, e.g. "> You open the door".
function latestAction(prompt) {
  const markers = [...prompt.matchAll(/\\[NEXUS:[^\\]\\n]*:assistant\\]/g)]
  const tail = markers.length ? prompt.slice(markers[markers.length - 1].index) : prompt
  const lines = tail.replace(/\\\\n/g, '\\n').split('\\n').map((line) => line.trim())
  return lines.reverse().find((line) => line.startsWith('> ')) || ''
}
// The narrator's previous passage (empty on the first turn).
function lastNarration(prompt) {
  const parts = prompt.split(/\\[NEXUS:[^\\]\\n]*:assistant\\]/)
  if (parts.length < 2) return ''
  return parts[parts.length - 1].split(/\\[NEXUS:/)[0]
}
`

const TEMPLATES: { id: string; name: string; phase: MechanicsPhase; summary: string; sample: string; source: string }[] = [
  {
    id: 'd20', name: 'd20 check on Do actions', phase: 'context', sample: '> You force the rusted door open.',
    summary: 'Rolls a d20 whenever your turn is a Do action and tells the narrator the outcome. Your saved story is unchanged.',
    source: `// d20 skill check for "Do" actions (context phase: edits only what the narrator reads).
const DIFFICULTY = 11
${PROMPT_HELPERS}
function modifier(prompt) {
  const action = latestAction(prompt)
  // "Say" turns look like: > You say: "..."  — skip those.
  if (!action || /^> [^:"]{1,80} says?: /.test(action)) return { text: prompt }
  const roll = mechanics.roll('1d20')
  const outcome = roll === 20 ? 'critical success' : roll === 1 ? 'critical failure' : roll >= DIFFICULTY ? 'success' : 'failure'
  mechanics.notify('d20 = ' + roll + ' (' + outcome + ')')
  return { text: prompt + '\\n[Dice check: d20 = ' + roll + ' against ' + DIFFICULTY + ', ' + outcome + '. Narrate the result of the player\\'s action accordingly.]' }
}
`,
  },
  {
    id: 'hp', name: 'HP tracker', phase: 'context', sample: '> You drink a healing potion.',
    summary: 'Keeps a hit-point stat: harm in the last passage costs 1d6, potions or rest heal 1d4+1. The narrator is told your HP each turn.',
    source: `// Simple hit points (context phase). State persists per story branch.
const MAX_HP = 20
${PROMPT_HELPERS}
function modifier(prompt) {
  let hp = mechanics.getStat('hp', MAX_HP)
  const before = hp
  if (/\\b(?:hits?|strikes?|wounds?|bites?|slashes|stabs?|burns?) you\\b|\\byou (?:are|were|get) (?:hit|hurt|wounded|struck|bitten)\\b/i.test(lastNarration(prompt))) {
    hp -= mechanics.roll('1d6')
  }
  if (/\\b(?:drink|quaff|use)s? (?:a |the |my )?(?:healing )?potion\\b|\\brest\\b/i.test(latestAction(prompt))) {
    hp += mechanics.roll('1d4+1')
  }
  hp = Math.max(0, Math.min(MAX_HP, hp))
  mechanics.setStat('hp', hp)
  if (hp !== before) mechanics.notify('HP ' + before + ' → ' + hp + ' / ' + MAX_HP)
  return { text: prompt + '\\n[Player status: HP ' + hp + '/' + MAX_HP + (hp === 0 ? ', unconscious' : '') + '. Keep the narration consistent with this.]' }
}
`,
  },
  {
    id: 'inventory', name: 'Inventory counter', phase: 'context', sample: '> You pick up the brass key.',
    summary: 'Counts items you take or pick up and removes items you drop or use, then lists the inventory for the narrator.',
    source: `// Inventory counter (context phase). Items are counted per story branch.
${PROMPT_HELPERS}
function itemName(raw) {
  const name = raw.toLowerCase().split(/[.,;!?]| and | from | to | with | into /)[0].trim()
  return ['__proto__', 'constructor', 'prototype'].includes(name) ? '' : name.slice(0, 40)
}
function modifier(prompt) {
  if (!state.items || typeof state.items !== 'object') state.items = {}
  const items = state.items
  const action = latestAction(prompt)
  const take = /\\b(?:take|takes|pick up|picks up|grab|grabs|loot|loots|collect|collects) (?:the |a |an |some )?([a-z][a-z' -]{1,40})/i.exec(action)
  const lose = /\\b(?:drop|drops|use|uses|give away|throw|throws|eat|eats|drink|drinks) (?:the |a |an |my |some )?([a-z][a-z' -]{1,40})/i.exec(action)
  if (take && itemName(take[1])) {
    const name = itemName(take[1])
    items[name] = (items[name] || 0) + 1
    mechanics.notify('Added ' + name + ' (×' + items[name] + ')')
  } else if (lose && items[itemName(lose[1])]) {
    const name = itemName(lose[1])
    items[name] -= 1
    if (items[name] <= 0) delete items[name]
    mechanics.notify('Removed ' + name)
  }
  const list = Object.keys(items).map((name) => name + ' ×' + items[name]).join(', ') || 'empty'
  return { text: prompt + '\\n[Player inventory: ' + list + '.]' }
}
`,
  },
  {
    id: 'blank', name: 'Blank script', phase: 'context', sample: 'Test input.',
    summary: 'A pass-through script to write your own rule.',
    source: `// Phases: input = your action text, context = the narrator's prompt, output = the narrator's reply.
// Available: text, state (JSON object kept per branch), info, mechanics.roll('2d6+1'),
// mechanics.getStat/setStat/changeStat, mechanics.notify('shown under the passage').
function modifier(input) {
  return { text: input }
}
`,
  },
]

const PHASE_HINT: Record<MechanicsPhase, string> = {
  input: 'Your action, before the prompt is built',
  context: 'What the narrator reads (prompt)',
  output: 'The narrator’s reply (buffers streaming)',
}

function rollText(roll: { expression: string; values: number[]; total: number }) {
  return `${roll.expression}: ${roll.values.join(' + ')} = ${roll.total}`
}

export default function MechanicsPanel({ adventureId, version }: { adventureId: string; version: number }) {
  const [view, setView] = useState<MechanicsView | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [template, setTemplate] = useState(TEMPLATES[0].id)
  const [openId, setOpenId] = useState<string | null>(null)
  const epoch = useRef(0)

  const load = useCallback(async () => {
    const current = ++epoch.current
    try {
      const next = await mechanicsApi.list(adventureId)
      if (current === epoch.current) { setView(next); setError('') }
    } catch (e) { if (current === epoch.current) setError((e as Error).message) }
  }, [adventureId])
  // eslint-disable-next-line react/set-state-in-effect -- state is set after the awaited request.
  useEffect(() => { void load() }, [load, version])

  async function act(work: () => Promise<unknown>) {
    if (busy) return
    setBusy(true); setError('')
    try { await work(); await load() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }

  function create() {
    const chosen = TEMPLATES.find((t) => t.id === template)!
    void act(async () => {
      const script = await mechanicsApi.create(adventureId, { name: chosen.name, phase: chosen.phase, source: chosen.source })
      setOpenId(script.id)
    })
  }

  const chosen = TEMPLATES.find((t) => t.id === template)!
  const recent = view ? [...view.notifications.map((n) => n.text)].slice(-5).reverse() : []
  return <section className="mechanics-panel" aria-label="Adventure mechanics">
    <p className="mechanics-intro">Optional rules written as small scripts. They run in a sandbox on this PC only when enabled, can change what the narrator reads, and never edit saved passages unless you choose the output phase.</p>
    {error && <p role="alert" className="mechanics-error">{error}</p>}
    <div className="mechanics-add">
      <label className="mechanics-field">Start from a template
        <select className="field" aria-label="Script template" value={template} onChange={(e) => setTemplate(e.target.value)}>
          {TEMPLATES.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
        </select>
      </label>
      <p className="mechanics-hint">{chosen.summary}</p>
      <button className="btn" disabled={busy || !view || view.scripts.length >= 8} onClick={create}>Add script</button>
      {view && view.scripts.length >= 8 && <p className="mechanics-hint">At most eight scripts per adventure.</p>}
    </div>
    {view && view.scripts.length === 0 && <p className="mechanics-empty">No scripts yet. Turns play exactly as before.</p>}
    <ul className="mechanics-list">
      {view?.scripts.map((script) => <ScriptCard key={`${script.id}:${script.source.length}:${script.enabled}`} adventureId={adventureId} script={script}
        open={openId === script.id} busy={busy} onToggleOpen={() => setOpenId((id) => id === script.id ? null : script.id)} act={act} />)}
    </ul>
    {view && (Object.keys(view.state).length > 0 || recent.length > 0) && <details className="mechanics-state">
      <summary>Current branch state</summary>
      {recent.length > 0 && <ul>{recent.map((note, i) => <li key={i}>{note}</li>)}</ul>}
      <pre>{JSON.stringify(view.state, null, 2)}</pre>
    </details>}
    {view && <p className="mechanics-hint">{view.runtime} · {view.limits.cpu_ms} ms CPU · {Math.round(view.limits.source_bytes / 1024)} KiB source limit</p>}
  </section>
}

function ScriptCard({ adventureId, script, open, busy, onToggleOpen, act }: {
  adventureId: string; script: MechanicsScript; open: boolean; busy: boolean
  onToggleOpen: () => void; act: (work: () => Promise<unknown>) => Promise<void>
}) {
  const [name, setName] = useState(script.name)
  const [phase, setPhase] = useState<MechanicsPhase>(script.phase)
  const [source, setSource] = useState(script.source)
  const [sample, setSample] = useState(() => TEMPLATES.find((t) => t.name === script.name)?.sample ?? 'Test input.')
  const [result, setResult] = useState<MechanicsTestResult | null>(null)
  const [testError, setTestError] = useState('')
  const [testing, setTesting] = useState(false)
  const dirty = name !== script.name || phase !== script.phase || source !== script.source

  async function runTest() {
    if (testing) return
    setTesting(true); setTestError(''); setResult(null)
    try { setResult(await mechanicsApi.test(adventureId, script.id, sample)) } catch (e) { setTestError((e as Error).message) } finally { setTesting(false) }
  }
  function toggle() {
    if (!script.enabled && !confirm(`Enable “${script.name}”? It will run on every turn of this adventure (${PHASE_HINT[script.phase].toLowerCase()}).`)) return
    void act(() => mechanicsApi.update(adventureId, script.id, script.enabled ? { enabled: false } : { enabled: true, consent: true }))
  }

  return <li className={`mechanics-card ${script.enabled ? 'is-enabled' : ''}`} data-testid="mechanics-script">
    <div className="mechanics-card-head">
      <button className="mechanics-card-title" aria-expanded={open} onClick={onToggleOpen}>
        <strong>{script.name}</strong><span>{script.phase} · {script.enabled ? 'enabled' : 'off'}</span>
      </button>
      <button className={script.enabled ? 'btn' : 'btn-primary'} disabled={busy || dirty} aria-label={`${script.enabled ? 'Disable' : 'Enable'} ${script.name}`} title={dirty ? 'Save your edits first' : undefined} onClick={toggle}>
        {script.enabled ? 'Disable' : 'Enable'}
      </button>
    </div>
    {open && <div className="mechanics-card-body">
      <label className="mechanics-field">Name<input className="field" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} /></label>
      <label className="mechanics-field">Runs on
        <select className="field" value={phase} onChange={(e) => setPhase(e.target.value as MechanicsPhase)}>
          {(Object.keys(PHASE_HINT) as MechanicsPhase[]).map((p) => <option key={p} value={p}>{p}: {PHASE_HINT[p]}</option>)}
        </select>
      </label>
      <label className="mechanics-field">Script source
        <textarea className="field mechanics-source" aria-label="Script source" spellCheck={false} autoCapitalize="off" autoCorrect="off" value={source} onChange={(e) => setSource(e.target.value)} />
      </label>
      <div className="mechanics-actions">
        <button className="btn" disabled={busy || !dirty || !name.trim()} onClick={() => void act(() => mechanicsApi.update(adventureId, script.id, { name: name.trim(), phase, source }))}>Save changes</button>
        <button className="btn" disabled={busy} onClick={() => { if (confirm(`Delete “${script.name}”?`)) void act(() => mechanicsApi.remove(adventureId, script.id)) }}>Delete</button>
      </div>
      {dirty && <p className="mechanics-hint">Saving source or phase turns the script off until you enable it again. Test runs use the saved version.</p>}
      <label className="mechanics-field">Test text<textarea className="field" aria-label="Test text" rows={2} value={sample} onChange={(e) => setSample(e.target.value)} /></label>
      <button className="btn" disabled={testing} onClick={() => void runTest()}>{testing ? 'Testing…' : 'Test script'}</button>
      {testError && <p role="alert" className="mechanics-error">{testError}</p>}
      {result && <div className="mechanics-result" role="status" aria-label="Test result">
        <p className="mechanics-hint">Dry run · nothing saved</p>
        {result.notifications.length > 0 && <ul>{result.notifications.map((n, i) => <li key={i}>{n}</li>)}</ul>}
        {result.rolls.length > 0 && <p>{result.rolls.map(rollText).join(' · ')}</p>}
        <pre>{result.text}</pre>
        {Object.keys(result.state).length > 0 && <pre>{JSON.stringify(result.state)}</pre>}
      </div>}
    </div>}
  </li>
}
