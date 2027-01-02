import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { type Memory, type SearchHit, type StoryState, type SummaryInfo, ApiError, api } from '../api'
import { rememberApi, type RememberItem, type RememberList } from '../rememberApi'
import { BranchCanonPanel } from './CanonControls'
import { readBranchState } from './adaptive/useBranchState'
import '../remember.css'

const SECTION_COLORS: Record<string, string> = {
  Instructions: 'bg-slate-500',
  'Plot essentials': 'bg-amber-500',
  'Player-confirmed canon': 'bg-lime-500',
  Characters: 'bg-pink-500',
  "Author's note": 'bg-orange-400',
  World: 'bg-emerald-500',
  State: 'bg-cyan-500',
  Summaries: 'bg-violet-500',
  Recalled: 'bg-yellow-300',
  'Recent story': 'bg-blue-500',
}

type Props = {
  adventureId: string
  version: number // bump to refetch (story changed)
  onJump: (messageId: string, onPath: boolean) => void
  remember?: RememberReviewScope
}

export type RememberReviewScope = { headId: string | null; disabled?: boolean }

const SECTION_HELP: Record<string, string> = {
  Instructions: 'How the narrator should write: your story mode, response length and craft rules.',
  'Plot essentials': 'Facts you marked as always true.',
  Characters: 'Character cards and tracked profiles of people in this story.',
  Summaries: 'Condensed earlier chapters that no longer fit word for word.',
  'Recent story': 'The latest passages, exactly as written.',
  State: 'What the narrator tracks right now: place, who is present, items, promises, goals, rumours.',
  'Characters in focus': 'Profiles and memories of the people in the current scene.',
  'Recent decisions': 'Recent quoted agreements and refusals, so they are not forgotten.',
  World: 'Lore entries whose name or keyword appeared recently.',
  Recalled: 'Older passages found because they match what is happening now.',
  'Player-confirmed canon': 'Corrections you confirmed on this branch; they outrank everything automatic.',
  Pacing: 'A short note about the current kind of scene.',
  "Author's note": 'Your style guidance for the narrator.',
  'Formatting & chat template': 'Overhead of the model chat format.',
}

function plainSummary(r: Memory['report']): string {
  const percent = r.budget ? Math.round((r.used / r.budget) * 100) : 0
  const summaries = r.sections.some((s) => s.name === 'Summaries') ? ' plus earlier summaries' : ''
  return `${r.total_messages.toLocaleString()} passages saved on this branch. The next turn includes ${r.recent_messages.toLocaleString()} recent passages${summaries}, using about ${percent}% of the memory window.`
}

export default function MemoryTab({ adventureId, version, onJump, remember }: Props) {
  const [mem, setMem] = useState<Memory | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [refreshId, setRefreshId] = useState(0)
  const [progress, setProgress] = useState<[number, number]>()
  const loadGeneration = useRef(0)

  const load = useCallback(async () => {
    const generation = ++loadGeneration.current
    try {
      const m = await api.memory(adventureId)
      if (generation !== loadGeneration.current) return null
      setMem(m)
      setError(null)
      return m
    } catch (e) {
      if (generation !== loadGeneration.current) return null
      setError((e as Error).message)
      return null
    }
  }, [adventureId])

  // Poll the light state endpoint. Rebuild the full prompt only when the
  // branch changes, a new summary batch lands, or the update finishes.
  useEffect(() => {
    const abort = new AbortController()
    let timer: number | undefined
    let lastCursor: number | undefined
    async function tick(first = false) {
      try {
        if (!first) {
          const next = await readBranchState(adventureId, abort.signal)
          if (abort.signal.aborted) return
          setProgress(next.history_progress)
          if (next.pending && next.history_progress?.[0] === lastCursor) {
            setMem((prev) => prev && ({ ...prev, state: next.state, state_message_id: next.state_message_id, state_source: next.state_source }))
            timer = window.setTimeout(tick, next.state ? 4500 : 1500)
            return
          }
          lastCursor = next.history_progress?.[0]
        } else setProgress(undefined)
        const m = await load()
        if (!abort.signal.aborted && m?.pending) timer = window.setTimeout(tick, 1500)
      } catch {
        if (!abort.signal.aborted) timer = window.setTimeout(() => tick(true), 5000)
      }
    }
    void tick(true)
    return () => {
      abort.abort()
      loadGeneration.current += 1
      window.clearTimeout(timer)
    }
  }, [load, version, adventureId, refreshId])

  async function refresh() {
    setBusy(true)
    try {
      await api.refreshMemory(adventureId)
      setRefreshId((value) => value + 1)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const canon = <BranchCanonPanel adventureId={adventureId} version={version} onChanged={() => { void load() }} />
  const intro = <header className="details-section-intro"><h3>Branch memory</h3><p>Find earlier passages, review what the narrator knows, and correct details for this branch.</p></header>
  // Keep the correction list mounted while the independent context report
  // loads; moving it to a different child slot closes native disclosures.
  const memoryError = error && <div className="text-xs text-red-400" role="alert">{error}</div>
  const search = <Search adventureId={adventureId} onJump={onJump} />
  const remembered = <Remembered key={JSON.stringify([adventureId, version, remember?.headId])} adventureId={adventureId}
    expectedHead={remember?.headId} disabled={remember?.disabled} onJump={onJump} onRemoved={() => { void load() }} />
  if (!mem) return <div className="memory-dossier">
    {intro}{memoryError}{search}{remembered}{canon}
    {!error && <p role="status">Loading memory…</p>}
  </div>
  const r = mem.report

  return (
    <div className="memory-dossier">
      {intro}
      {memoryError}
      {search}
      {remembered}
      {canon}
      <BranchKnowledge mem={mem} onJump={onJump} />

      {/* Budget */}
      <section className="memory-context">
        <h4>Next turn's context</h4>
        <p className="text-xs text-gray-400 mb-2">
          {plainSummary(r)}
        </p>
        <div className="flex items-baseline justify-between mb-1">
          <span className="label mb-0">Estimated usage</span>
          <span className="text-xs text-gray-400">
            ~{r.used.toLocaleString()} / {r.budget.toLocaleString()} tokens
          </span>
        </div>
        <div className="flex h-3 rounded overflow-hidden bg-gray-800" role="img" aria-label="Context budget usage by section">
          {r.sections.map((s) => (
            <div
              key={s.name}
              className={SECTION_COLORS[s.name] ?? 'bg-gray-500'}
              style={{ width: `${Math.max(0.5, (s.tokens / r.budget) * 100)}%` }}
              title={`${s.name}: ~${s.tokens} tokens`}
            />
          ))}
        </div>
        <ul className="mt-2 space-y-0.5 text-xs">
          {r.sections.map((s) => (
            <li key={s.name} className="flex gap-2 items-start">
              <span className={`mt-1 w-2 h-2 rounded-sm shrink-0 ${SECTION_COLORS[s.name] ?? 'bg-gray-500'}`} />
              <span className="context-section-name text-gray-300" title={SECTION_HELP[s.name]}>{s.name}</span>
              <span className="context-section-tokens text-gray-500 tabular-nums">{s.tokens.toLocaleString()}</span>
              {s.detail && <span className="context-section-detail text-gray-500">{s.detail}</span>}
            </li>
          ))}
        </ul>
        <p className="text-[11px] text-gray-500 mt-2">
          Model context {r.context_tokens.toLocaleString()} tokens, {r.reserve} reserved for output and completion overhead.
          {' '}Counting: {r.count_method ?? 'character_estimate'}. Counts are estimates unless the method explicitly reports native tokenization.
        </p>
        {(r.warnings?.length || r.adjustments?.length) ? <div className="mt-2 space-y-1 text-xs text-amber-200" role="status">
          {r.warnings?.map((warning, index) => <p key={index}>{warning}</p>)}
          <p>Stored story and lore are unchanged. Only the model's context copy is shortened or selected.</p>
        </div> : null}
        {(r.adjustments?.length || r.recall_evidence?.length) ? <details className="mt-3 rounded border border-gray-800 p-2 text-xs">
          <summary className="cursor-pointer">Context selection details</summary>
          <div className="max-h-72 overflow-auto space-y-3 pt-2">
            {r.adjustments?.length ? <div><h5 className="label">Context adjustments</h5>{r.adjustments.map((adjustment, index) => <pre key={index} className="whitespace-pre-wrap break-words text-gray-400">{JSON.stringify(adjustment, null, 2)}</pre>)}</div> : null}
            {r.recall_evidence?.length ? <div><h5 className="label">Historical recall — {r.recall_mode ?? 'lexical_alias_concept'}</h5><p className="text-gray-500">Earlier passages are historical evidence, not a replacement for current state or your plot essentials.</p>{r.recall_evidence.map((evidence, index) => <pre key={index} className="whitespace-pre-wrap break-words text-gray-400">{JSON.stringify(evidence, null, 2)}</pre>)}</div> : null}
          </div>
        </details> : null}
        {r.dropped_messages > 0 && (
          <p className="text-xs text-amber-400 mt-1">
            {r.dropped_messages.toLocaleString()} older passages are outside this prompt and its summaries. They’re still saved.
            {!mem.pending && ' Use “Update memory now” to catch up.'}
          </p>
        )}
        <div className="flex items-center gap-2 mt-3">
          <button className="btn" disabled={busy || mem.pending} onClick={refresh}>
            {busy || mem.pending ? '⏳ Updating memory…' : '⟳ Update memory now'}
          </button>
          {mem.pending && progress && <span className="text-xs text-gray-400" role="status">
            Earlier passages read · {progress[0].toLocaleString()} / {progress[1].toLocaleString()}
          </span>}
        </div>
      </section>

      <details className="memory-fold">
        <summary>Story state <span>{mem.state ? (mem.state_source === 'user' ? 'Your edit' : 'Auto-tracked') : 'Not yet tracked'}</span></summary>
        <StateEditor adventureId={adventureId} mem={mem} onSaved={load} />
      </details>
      <details className="memory-fold">
        <summary>Summaries of earlier story <span>{mem.summaries.length}</span></summary>
        <Summaries adventureId={adventureId} items={mem.summaries} onChanged={load} />
      </details>

      <details className="memory-fold">
        <summary>Raw prompt preview <span>{mem.prompt.length} messages</span></summary>
        <div className="p-2 space-y-2 max-h-96 overflow-y-auto">
          {mem.prompt.map((m, i) => (
            <div key={i}>
              <div className="text-[10px] uppercase text-purple-300">{m.role}</div>
              <pre className="whitespace-pre-wrap text-[11px] text-gray-400 font-mono">{m.content}</pre>
            </div>
          ))}
        </div>
      </details>
    </div>
  )
}

function Remembered({ adventureId, expectedHead, disabled, onJump, onRemoved }: {
  adventureId: string
  expectedHead?: string | null
  disabled?: boolean
  onJump: Props['onJump']
  onRemoved: () => void
}) {
  const title = useId()
  const [list, setList] = useState<RememberList | null>(null)
  const [error, setError] = useState('')
  const [status, setStatus] = useState('')
  const [removing, setRemoving] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const alive = useRef(false)
  const write = useRef(false)

  useLayoutEffect(() => {
    alive.current = true
    return () => { alive.current = false }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    rememberApi.list(adventureId, controller.signal).then((result) => {
      if (controller.signal.aborted) return
      if (expectedHead !== undefined && result.head_id !== expectedHead) {
        setError('The active branch and reader do not match. Reload the story and try again.')
      } else {
        setList(result)
      }
    }).catch((failure: Error) => {
      if (!controller.signal.aborted) setError(failure.message)
    })
    return () => controller.abort()
  }, [adventureId, expectedHead, attempt])

  async function remove(item: RememberItem) {
    const headId = list?.head_id
    if (!headId || disabled || write.current) return
    const inherited = item.anchor_id !== headId
    if (!window.confirm(inherited
      ? 'Remove this inherited bookmark? It will also be removed from other continuations that share its anchor.'
      : 'Remove this bookmark? Its source stays unchanged.')) return
    write.current = true
    setRemoving(item.id)
    setError('')
    setStatus('')
    try {
      await rememberApi.remove(adventureId, item.id, headId)
      if (!alive.current) return
      setList((current) => current && { ...current, items: current.items.filter(({ id }) => id !== item.id) })
      setStatus('Bookmark removed.')
      onRemoved()
    } catch (failure) {
      if (alive.current) {
        if (failure instanceof ApiError && (failure.status === 409 || failure.status === 404)) setList(null)
        setError((failure as Error).message)
      }
    } finally {
      write.current = false
      if (alive.current) setRemoving(null)
    }
  }

  return <section aria-labelledby={title} className="remember-review">
    <h4 id={title}>Remembered on this branch</h4>
    <p className="remember-help">Bookmarks give relevant passages and saved Ask observations priority in recall. They do not change the story or canon.</p>
    {status && <p role="status">{status}</p>}
    {error && <div className="remember-feedback">
      <p role="alert">{error}</p>
      <button type="button" className="btn" onClick={() => { setList(null); setError(''); setAttempt((v) => v + 1) }}>Reload bookmarks</button>
    </div>}
    {!list && !error && <p role="status">Loading bookmarks…</p>}
    {list && list.items.length === 0 && <p className="remember-help">Nothing remembered on this branch yet.</p>}
    {!!list?.items.length && <ul className="remember-list">
      {list.items.map((item) => <li key={item.id}>
        <p className="remember-kind">{item.kind === 'observation' ? 'Saved Ask observation' : item.selected ? 'Historical reference · selection' : 'Historical reference · passage preview'}</p>
        <p className="remember-excerpt">{item.text}</p>
        <div className="remember-actions">
          <button type="button" className="btn" onClick={() => onJump(item.passage_id, true)}>Jump to source</button>
          <button type="button" className="btn" disabled={disabled || !!removing} onClick={() => { void remove(item) }}>
            {removing === item.id ? 'Removing…' : 'Remove bookmark'}
          </button>
        </div>
      </li>)}
    </ul>}
  </section>
}

// ---------------------------------------------------------------- branch knowledge

type Person = { name: string; status?: string; relationship?: string; memories: string[]; present: boolean }
type KnowledgeView = 'all' | 'people' | 'facts' | 'commitments'
const keyOf = (name: string) => name.trim().toLowerCase()

function Highlight({ text, query }: { text: string; query: string }) {
  if (!query) return <>{text}</>
  const at = text.toLowerCase().indexOf(query)
  if (at < 0) return <>{text}</>
  return <>{text.slice(0, at)}<mark>{text.slice(at, at + query.length)}</mark>{text.slice(at + query.length)}</>
}

/** What the narrator tracks on this branch, as a filterable dossier (read-only; edit under Story state). */
function BranchKnowledge({ mem, onJump }: { mem: Memory; onJump: Props['onJump'] }) {
  const [query, setQuery] = useState('')
  const [view, setView] = useState<KnowledgeView>('all')
  const state = mem.state ? { ...EMPTY_STATE, ...mem.state } : null
  const q = query.trim().toLowerCase()
  const people = new Map<string, Person>()
  const person = (name: string) => {
    const k = keyOf(name)
    let entry = people.get(k)
    if (!entry) { entry = { name: name.trim(), memories: [], present: false }; people.set(k, entry) }
    return entry
  }
  if (state) {
    for (const [name, status] of Object.entries(state.npcs)) person(name).status = status
    for (const [name, place] of Object.entries(state.whereabouts ?? {})) person(name).status = place
    for (const [name, relation] of Object.entries(state.relationships)) person(name).relationship = relation
    for (const [name, memories] of Object.entries(state.character_memories)) person(name).memories.push(...memories)
    for (const name of state.present) person(name).present = true
  }
  const matches = (...texts: (string | undefined)[]) => !q || texts.some((t) => t?.toLowerCase().includes(q))
  const shownPeople = [...people.values()].filter((p) => matches(p.name, p.status, p.relationship, ...p.memories))
  const groups: { title: string; view: KnowledgeView; items: string[] }[] = state ? [
    { title: 'Established facts', view: 'facts', items: state.facts },
    { title: 'Key events', view: 'facts', items: state.events },
    { title: 'Promises, deals and debts', view: 'commitments', items: state.promises },
    { title: 'Unresolved plotlines', view: 'commitments', items: state.threads },
    { title: 'Goals and quests', view: 'commitments', items: state.quests },
    { title: 'Inventory', view: 'facts', items: state.inventory },
  ] : []
  const visibleGroups = groups.filter((g) => view === 'all' || view === g.view).map((g) => ({ ...g, items: g.items.filter((item) => matches(item)) })).filter((g) => g.items.length)
  const total = people.size + groups.reduce((n, g) => n + g.items.length, 0)
  return <section className="knowledge" aria-label="Branch knowledge">
    <div className="knowledge-head">
      <h4>What the narrator knows</h4>
      <span className="knowledge-source">{state ? <>Tracked on this branch {mem.state_message_id && <button type="button" className="underline" onClick={() => onJump(mem.state_message_id!, true)}>· source passage</button>}{mem.state_source === 'user' ? ' · includes your edit' : ''}</> : mem.pending ? 'Tracking is updating…' : 'Nothing tracked on this branch yet.'}</span>
    </div>
    {state && total > 0 && <>
      <input className="field" type="search" aria-label="Filter what the narrator knows" placeholder="Filter people, facts and promises…" value={query} onChange={(e) => setQuery(e.target.value)} />
      <div className="knowledge-filter" role="group" aria-label="Knowledge type">
        {([['all', 'Everything'], ['people', `People · ${people.size}`], ['facts', 'Facts & events'], ['commitments', 'Promises & threads']] as [KnowledgeView, string][]).map(([id, label]) =>
          <button key={id} type="button" aria-pressed={view === id} onClick={() => setView(id)}>{label}</button>)}
      </div>
      {(view === 'all' || view === 'people') && shownPeople.length > 0 && <div className="knowledge-group">
        <h5>People</h5>
        <div className="knowledge-people">{shownPeople.map((p) => <article key={p.name} className="knowledge-person" aria-label={p.name}>
          <span className="knowledge-person-name"><Highlight text={p.name} query={q} />{p.present && <span className="text-[10px] uppercase tracking-wide text-gray-500">in scene</span>}</span>
          {p.status && <p><Highlight text={p.status} query={q} /></p>}
          {p.relationship && <p><strong>Relationship:</strong> <Highlight text={p.relationship} query={q} /></p>}
          {p.memories.length > 0 && <ul>{p.memories.map((m, i) => <li key={i}><Highlight text={m} query={q} /></li>)}</ul>}
        </article>)}</div>
      </div>}
      {view !== 'people' && visibleGroups.map((g) => <div key={g.title} className="knowledge-group">
        <h5>{g.title}</h5>
        <ul className="knowledge-items">{g.items.map((item, i) => <li key={i}><Highlight text={item} query={q} /></li>)}</ul>
      </div>)}
      {q && !shownPeople.length && !visibleGroups.length && <p className="knowledge-empty">Nothing tracked matches “{query.trim()}”. Search the whole story above to find passages.</p>}
    </>}
    {state && total === 0 && <p className="knowledge-empty">The tracked state is empty. It fills in as the story establishes people, facts and promises.</p>}
    <p className="text-xs text-gray-500">Branch-specific and automatic unless you edit it. Correct a wrong detail with Correct canon on its passage, or edit Story state below.</p>
  </section>
}

// ---------------------------------------------------------------- state

const EMPTY_STATE: StoryState = {
  location: '', time: '', scene: '', present: [], positions: {}, mood: '', pacing: '', inventory: [], party: [], quests: [],
  threads: [], promises: [], relationships: {}, npcs: {}, events: [], facts: [], character_memories: {},
}
const PACING = ['', 'conversation', 'exploration', 'rising tension', 'action', 'aftermath', 'quiet']

const lines = (a: string[]) => a.join('\n')
const unlines = (s: string) =>
  s
    .split('\n')
    .map((x) => x.trim())
    .filter(Boolean)

function StateEditor({ adventureId, mem, onSaved }: { adventureId: string; mem: Memory; onSaved: () => void }) {
  const base = { ...EMPTY_STATE, ...(mem.state ?? {}) }
  const [draft, setDraft] = useState(() => toDraft(base))
  const [status, setStatus] = useState<string | null>(null)
  const baseKey = JSON.stringify(base)
  const [lastBase, setLastBase] = useState(baseKey)
  if (baseKey !== lastBase) {
    // New state arrived from the server (e.g. after a turn) — reset the form.
    setLastBase(baseKey)
    setDraft(toDraft(base))
  }
  const dirty = JSON.stringify(fromDraft(draft)) !== JSON.stringify(fromDraft(toDraft(base)))

  async function save() {
    try {
      await api.putState(adventureId, { ...base, ...fromDraft(draft) })
      setStatus('Saved ✓')
      onSaved()
      setTimeout(() => setStatus(null), 1500)
    } catch (e) {
      setStatus((e as Error).message)
    }
  }

  const field = (key: keyof typeof draft, label: string, rows = 1, placeholder = '') => (
    <label className="block">
      <span className="label">{label}</span>
      {rows === 1 ? (
        <input className="field" value={draft[key]} placeholder={placeholder} onChange={(e) => setDraft({ ...draft, [key]: e.target.value })} />
      ) : (
        <textarea
          className="field"
          rows={rows}
          value={draft[key]}
          placeholder={placeholder}
          onChange={(e) => setDraft({ ...draft, [key]: e.target.value })}
        />
      )}
    </label>
  )

  return (
    <section className="space-y-2">
      <p className="text-xs text-gray-500">
        Updated after every turn and always given to the narrator. Open promises and unresolved plotlines stay until
        the story resolves them. Edit anything; your version becomes the state from this point on.
      </p>
      <div className="grid grid-cols-2 gap-2">
        {field('location', 'Location')}
        {field('time', 'Time')}
      </div>
      {field('scene', 'Scene right now', 2)}
      {field('present', 'Present in the scene (one per line)', 2)}
      {field('positions', 'Where everyone is (Name: position / what they hold, one per line)', 3)}
      <div className="grid grid-cols-2 gap-2">
        {field('mood', 'Mood / tension')}
        <label>
          <span className="label">Pacing</span>
          <select className="field" value={draft.pacing} onChange={(e) => setDraft({ ...draft, pacing: e.target.value })}>
            {[...new Set([...PACING, draft.pacing])].map((p) => <option key={p} value={p}>{p || '—'}</option>)}
          </select>
        </label>
      </div>
      {field('promises', 'Promises, deals and debts (one per line)', 3)}
      {field('threads', 'Unresolved plotlines (one per line)', 3)}
      {field('quests', 'Goals / quests (one per line)', 3)}
      {field('relationships', 'Relationships (Name: how they relate to you, one per line)', 3)}
      {field('npcs', 'Characters (Name: status, one per line)', 3)}
      {field('inventory', 'Inventory (one per line)', 3)}
      {field('party', 'Companions (one per line)', 2)}
      {field('events', 'Key events (oldest first, one per line)', 4)}
      {field('facts', 'Established facts (one per line)', 4)}
      {field('character_memories', 'Character memories on this branch (Name: memory, one per line)', 4)}
      <div className="flex items-center gap-3">
        <button className="btn-primary text-xs" disabled={!dirty} onClick={save}>
          Save state
        </button>
        {status && <span className="text-xs text-gray-400">{status}</span>}
      </div>
    </section>
  )
}

const mapLines = (m: Record<string, string>) =>
  Object.entries(m)
    .map(([k, v]) => (v ? `${k}: ${v}` : k))
    .join('\n')
function unmapLines(s: string): Record<string, string> {
  const out: Record<string, string> = {}
  for (const l of unlines(s)) {
    const i = l.indexOf(':')
    if (i > 0) out[l.slice(0, i).trim()] = l.slice(i + 1).trim()
    else out[l] = ''
  }
  return out
}

function toDraft(raw: StoryState) {
  const s = { ...EMPTY_STATE, ...raw }
  return {
    location: s.location,
    time: s.time,
    scene: s.scene,
    present: lines(s.present),
    positions: mapLines(s.positions),
    mood: s.mood,
    pacing: s.pacing,
    inventory: lines(s.inventory),
    party: lines(s.party),
    quests: lines(s.quests),
    threads: lines(s.threads),
    promises: lines(s.promises),
    relationships: mapLines(s.relationships),
    npcs: mapLines(s.npcs),
    events: lines(s.events),
    facts: lines(s.facts),
    character_memories: Object.entries(s.character_memories)
      .flatMap(([k, v]) => v.map((m) => `${k}: ${m}`))
      .join('\n'),
  }
}

function fromDraft(d: ReturnType<typeof toDraft>): StoryState {
  return {
    location: d.location.trim(),
    time: d.time.trim(),
    scene: d.scene.trim(),
    present: unlines(d.present),
    positions: unmapLines(d.positions),
    mood: d.mood.trim(),
    pacing: d.pacing.trim(),
    inventory: unlines(d.inventory),
    party: unlines(d.party),
    quests: unlines(d.quests),
    threads: unlines(d.threads),
    promises: unlines(d.promises),
    relationships: unmapLines(d.relationships),
    npcs: unmapLines(d.npcs),
    events: unlines(d.events),
    facts: unlines(d.facts),
    character_memories: unlines(d.character_memories).reduce<Record<string, string[]>>((acc, l) => {
      const i = l.indexOf(':')
      if (i > 0) (acc[l.slice(0, i).trim()] ??= []).push(l.slice(i + 1).trim())
      return acc
    }, {}),
  }
}

// ---------------------------------------------------------------- summaries

function Summaries({ adventureId, items, onChanged }: { adventureId: string; items: SummaryInfo[]; onChanged: () => void }) {
  return (
    <section className="space-y-2">
      {items.length === 0 && (
        <p className="text-xs text-gray-500">None yet. Older story is summarised automatically once it no longer fits in the context.</p>
      )}
      {items.map((s) => (
        <SummaryCard key={s.id} adventureId={adventureId} s={s} onChanged={onChanged} />
      ))}
    </section>
  )
}

function SummaryCard({ adventureId, s, onChanged }: { adventureId: string; s: SummaryInfo; onChanged: () => void }) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(s.content)
  return (
    <div className="rounded border border-gray-800 bg-gray-900/50 p-2 text-xs">
      <div className="flex items-center gap-2 text-[10px] uppercase tracking-wide text-gray-500 mb-1">
        <span className={s.in_context ? 'text-violet-300' : ''}>{s.in_context ? '● in context' : '○ not in context'}</span>
        <span>{s.covered_count} msgs</span>
        {s.level > 0 && <span>merged ×{s.level}</span>}
        {s.edited && <span className="text-emerald-400">edited</span>}
        <span className="ml-auto flex gap-1 normal-case">
          {!editing && (
            <button className="btn" aria-label="Edit summary" onClick={() => (setDraft(s.content), setEditing(true))}>
              ✎
            </button>
          )}
          <button
            className="btn hover:text-red-300"
            aria-label="Delete summary"
            onClick={async () => {
              if (!confirm('Delete this summary? It will be regenerated on the next memory update.')) return
              await api.deleteSummary(adventureId, s.id)
              onChanged()
            }}
          >
            🗑
          </button>
        </span>
      </div>
      {editing ? (
        <div className="space-y-1">
          <textarea className="field text-xs" aria-label="Summary text" rows={5} value={draft} onChange={(e) => setDraft(e.target.value)} />
          <div className="flex gap-2">
            <button
              className="btn-primary text-xs"
              onClick={async () => {
                await api.editSummary(adventureId, s.id, draft)
                setEditing(false)
                onChanged()
              }}
            >
              Save
            </button>
            <button className="btn" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <p className="text-gray-300 whitespace-pre-wrap">{s.content}</p>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- search

function Search({ adventureId, onJump }: { adventureId: string; onJump: Props['onJump'] }) {
  const [q, setQ] = useState('')
  const [hits, setHits] = useState<SearchHit[] | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function run() {
    if (busy) return
    setError('')
    setHits(null)
    if (!q.trim()) return
    setBusy(true)
    try { setHits(await api.search(adventureId, q.trim())) }
    catch (e) { setError((e as Error).message) }
    finally { setBusy(false) }
  }
  return (
    <section className="memory-search space-y-2">
      <h4>Search the whole story</h4>
      <form
        className="flex gap-2"
        onSubmit={(e) => {
          e.preventDefault()
          run()
        }}
      >
        <input className="field" type="search" aria-label="Search the whole story" placeholder="Try a name or place" value={q} onChange={(e) => setQ(e.target.value)} />
        <button className="btn" disabled={busy}>{busy ? 'Searching…' : 'Search'}</button>
      </form>
      {error && <p role="alert">{error}</p>}
      {hits && hits.length === 0 && <p className="text-xs text-gray-500" role="status">No matches.</p>}
      {hits?.map((h) => (
        <button
          key={h.message_id}
          className="memory-hit"
          onClick={() => onJump(h.message_id, h.on_path)}
        >
          <span className="text-[10px] uppercase text-gray-500 mr-2">{h.on_path ? 'this branch' : 'other branch'}</span>
          <span className="text-gray-300">
            {h.snippet.split(/(«[^»]*»)/).map((part, i) =>
              part.startsWith('«') ? (
                <mark key={i} className="bg-purple-800/60 text-purple-100 rounded px-0.5">
                  {part.slice(1, -1)}
                </mark>
              ) : (
                part
              ),
            )}
          </span>
        </button>
      ))}
    </section>
  )
}
