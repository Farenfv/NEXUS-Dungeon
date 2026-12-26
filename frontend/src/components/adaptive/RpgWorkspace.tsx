import { useMemo, useState } from 'react'
import type { Adventure, BranchStatus, Character, RpgChange, StatusField, Story } from '../../api'
import { Modal } from '../ScenarioBrowser'
import { Datum, StatusSheet } from './BranchStatus'
import { Avatar, Dock, Empty, Meter, Rail, Section, Tabs } from './Rail'
import { passageLabel, useBranchStatus } from './useBranchStatus'
import { nameKey, useBranchState, useCast, type BranchStateResource } from './useBranchState'
import { clip } from './xpText'
import { RpgResource } from './RpgResource'
import './rpg-workspace.css'

const ATTEMPT_HEADER = '[RPG quest attempt]'
const HISTORY_LIMIT = 20
// List members are literal strings; unlike labeled fields they have no visibility flag.
const UNDISCLOSED = /^(?:\?{1,3}|\[?(?:unknown|undisclosed|hidden|redacted|classified)\]?)$/i
const singleLine = (text: string) => text.trim().replace(/\s+/g, ' ')
type Lead = { id: string; title: string; cue: 'Quest' | 'Objective'; detail?: StatusField['value']; source: string }

function questLeads(fields: StatusField[]): Lead[] {
  return fields.flatMap((field) => {
    if ((field.section !== 'quests' && field.section !== 'objectives') || field.visibility !== 'known' || field.value === null) return []
    const cue = field.section === 'quests' ? 'Quest' : 'Objective'
    const title = field.path.join(' › ')
    const makeLead = (name: string, id: string, detail?: StatusField['value']): Lead[] => {
      const label = singleLine(name)
      return label && !UNDISCLOSED.test(label) ? [{ id, title: label, cue, detail, source: field.message_id }] : []
    }
    if (title.toLowerCase() === field.section && Array.isArray(field.value)) {
      return field.value.flatMap((item, index) => typeof item === 'string' ? makeLead(item, JSON.stringify([field.key, index])) : [])
    }
    return makeLead(title, field.key, field.value)
  })
}

function savedAttempt(content: string) {
  const match = /^\[RPG quest attempt\]\r?\n(?:Quest|Objective): ([^\r\n]+)\r?\nAttempt: ([\s\S]+)$/.exec(content)
  return match ? { title: match[1], attempt: match[2] } : null
}

function attemptsOn(story: Story) {
  return story.path.flatMap((node, i) => {
    const move = node.role === 'user' && node.action_type === 'do' ? savedAttempt(node.content) : null
    if (!move) return []
    const next = story.path[i + 1]
    return [{ ...move, id: node.id, reply: next?.role === 'ai' && next.parent_id === node.id ? next : null }]
  })
}

function QuestHistory({ story, jump }: { story: Story; jump: (id: string) => void }) {
  const history = attemptsOn(story)
  return <section className="adaptive-section rpg-history" aria-label="Saved quest attempts">
    <h4>Saved quest attempts</h4>
    <p className="adaptive-note">Only attempts and narrator responses on the selected branch appear here.</p>
    {history.length > HISTORY_LIMIT && <p className="adaptive-note">Showing the {HISTORY_LIMIT} newest attempts.</p>}
    {history.length ? <ol className="adaptive-records">{history.slice(-HISTORY_LIMIT).reverse().map(({ id, title, attempt, reply }) => <li key={id}>
      <h5>{title}</h5>
      <p className="rpg-attempt-text">{attempt}</p>
      {reply ? <p className="adaptive-note">{singleLine(reply.content).slice(0, 240)}{singleLine(reply.content).length > 240 ? '…' : ''}</p> : <p className="adaptive-note">No narrator response is saved for this attempt.</p>}
      <div className="rpg-links">
        <button className="adaptive-source" type="button" onClick={() => jump(id)}>Read attempt · {passageLabel(story, id)}</button>
        {reply && <button className="adaptive-source" type="button" onClick={() => jump(reply.id)}>Read narrator response · {passageLabel(story, reply.id)}</button>}
      </div>
    </li>)}</ol> : <p className="adaptive-note">No quest attempts are saved on this branch.</p>}
  </section>
}

// ---- character sheet projection: only explicit saved status, never inferred numbers ----
const SHEET = new Set(['stats', 'status', 'character_sheet', 'resources', 'progression'])
const IDENTITY = /^(name|class|race|species|level|lvl|title|rank|role|archetype|background|job|path)$/i
type Row = { key: string; label: string; value: StatusField['value']; visibility: StatusField['visibility'] }
type Sheet = {
  identity: Row[]; meters: (Row & { current: number; max: number })[]; stats: Row[]; complex: Row[]
  inventory: Row[]; equipment: Row[]; skills: Row[]; effects: Row[]; combat: Row[]
}

function sheetOf(status?: BranchStatus): Sheet {
  const sheet: Sheet = { identity: [], meters: [], stats: [], complex: [], inventory: [], equipment: [], skills: [], effects: [], combat: [] }
  for (const field of status?.narrative.fields ?? []) {
    const label = field.path.join(' › ')
    const row: Row = { key: field.key, label, value: field.value, visibility: field.visibility }
    const scalar = field.value === null || ['string', 'number', 'boolean'].includes(typeof field.value)
    if (SHEET.has(field.section)) {
      if (field.progress && field.visibility === 'known') sheet.meters.push({ ...row, ...field.progress })
      else if (scalar && IDENTITY.test(field.path.at(-1) ?? '')) sheet.identity.push(row)
      else if (scalar) sheet.stats.push(row)
      else sheet.complex.push(row)
    } else if (field.section === 'inventory') sheet.inventory.push(row)
    else if (field.section === 'equipment') sheet.equipment.push(row)
    else if (['skills', 'abilities', 'achievements'].includes(field.section)) sheet.skills.push(row)
    else if (field.section === 'effects' || field.section === 'notifications') sheet.effects.push(row)
    else if (field.section === 'combat') sheet.combat.push(row)
  }
  return sheet
}

/** A section's own list (e.g. `inventory: [...]`) shows as items; labelled rows as label: value. */
function Rows({ rows }: { rows: Row[] }) {
  if (!rows.length) return null
  return <ul className="xp-list">{rows.flatMap((row) => {
    const own = row.label.toLowerCase() === row.key.split(':')[0]
    if (own && Array.isArray(row.value)) {
      return row.value.map((item, i) => <li key={`${row.key}:${i}`} className="xp-item"><Datum value={item} /></li>)
    }
    return [<li key={row.key} className="xp-item">
      {!own && <span className="xp-item-label">{row.label}</span>}
      {row.visibility === 'known' ? <Datum value={row.value} /> : <span className="xp-muted">{row.visibility === 'hidden' ? 'Hidden' : 'Unknown'}</span>}
    </li>]
  })}</ul>
}

function TextItems({ items }: { items: string[] }) {
  return <ul className="xp-list">{items.map((item, i) => <li key={i} className="xp-item">{item}</li>)}</ul>
}

function CharacterSheet({ story, status, statusError, retry, tracked, player, castLoaded, onJump, onCharacters }: {
  story: Story; status?: BranchStatus; statusError?: string; retry: () => void; tracked: BranchStateResource; player?: Character; castLoaded: boolean
  onJump: (id: string) => void; onCharacters: () => void
}) {
  const sheet = useMemo(() => sheetOf(status), [status])
  const scripted = status ? Object.entries(status.scripted.state) : []
  const reportedName = sheet.identity.find((row) => /^name$/i.test(row.label) && row.visibility === 'known')?.value
  const name = player?.name || (typeof reportedName === 'string' ? reportedName : '')
  const identity = sheet.identity.filter((row) => !/^name$/i.test(row.label))
  const state = tracked.state
  const scene = ([['Location', state?.location], ['Time', state?.time]] as [string, string | undefined][]).filter(([, value]) => value) as [string, string][]
  const snapshot = status?.scripted.snapshot_message_id
  return <>
    <div className="rpg-hero">
      <Avatar name={name || '?'} portraitId={player?.portrait_id} size="xl" tone="rpg" />
      <div className="rpg-hero-text">
        <p className="rpg-hero-name">{name || 'Unnamed hero'}</p>
        {identity.length > 0 ? <p className="rpg-hero-class">{identity.map((row) => row.visibility === 'known' ? `${row.label} ${String(row.value)}`.replace(/^(class|race|species|title|role|archetype|background|job|path) /i, '') : `${row.label}: ${row.visibility}`).join(' · ')}</p>
          : <p className="rpg-hero-class xp-muted">No class or level reported yet</p>}
        {!player && castLoaded && <button type="button" className="xp-link" onClick={onCharacters}>Add a player character profile</button>}
      </div>
    </div>
    {statusError ? <p className="xp-source is-error">Can’t read branch status: {statusError} <button type="button" className="xp-link" onClick={retry}>Try again</button></p>
      : !status ? <p className="xp-source">Reading saved status…</p>
        : status.as_of_id && sheet.meters.length + sheet.stats.length + sheet.identity.length > 0 && <p className="xp-source">Reported by saved passages up to <button type="button" className="xp-link" onClick={() => onJump(status.as_of_id!)}>{passageLabel(story, status.as_of_id)}</button></p>}
    {sheet.meters.length > 0 && <div className="xp-meters">{sheet.meters.map((m) => <Meter key={m.key} label={m.label} current={m.current} max={m.max} />)}</div>}
    {sheet.stats.length > 0 && <dl className="xp-stat-grid">{sheet.stats.map((row) => <div key={row.key} className="xp-stat">
      <dt>{row.label}</dt><dd>{row.visibility === 'known' ? <Datum value={row.value} /> : <span className="xp-muted">{row.visibility === 'hidden' ? 'Hidden' : 'Unknown'}</span>}</dd>
    </div>)}</dl>}
    {status && !sheet.meters.length && !sheet.stats.length && !identity.length && <Empty>No stats recorded yet. Values appear here when a saved passage reports them in a status block.</Empty>}
    {sheet.complex.length > 0 && <Section title="Other recorded values"><Rows rows={sheet.complex} /></Section>}
    {(sheet.effects.length > 0 || sheet.combat.length > 0) && <Section title="Combat & effects" count={sheet.effects.length + sheet.combat.length}>
      <Rows rows={sheet.combat} />
      <Rows rows={sheet.effects} />
    </Section>}
    {scripted.length > 0 && <Section title="Scripted ledger" aside={snapshot ? <button type="button" className="xp-link" onClick={() => onJump(snapshot)}>{passageLabel(story, snapshot)}</button> : undefined}>
      <dl className="xp-stat-grid">{scripted.flatMap(([script, value]) => value && typeof value === 'object' && !Array.isArray(value)
        ? Object.entries(value as Record<string, unknown>).map(([k, v]) => <div key={`${script}:${k}`} className="xp-stat is-ledger"><dt>{k}</dt><dd><Datum value={v} /></dd></div>)
        : [<div key={script} className="xp-stat is-ledger"><dt>{script}</dt><dd><Datum value={value} /></dd></div>])}</dl>
    </Section>}
    {scene.length > 0 && <Section title="Where you are"><dl className="xp-stat-grid">{scene.map(([label, value]) => <div key={label} className="xp-stat"><dt>{label}</dt><dd>{value}</dd></div>)}</dl></Section>}
  </>
}

function Journal({ story, leads, sheet, tracked, attempts, cast, onPursue, onJump }: {
  story: Story; leads: Lead[]; sheet: Sheet; tracked: BranchStateResource; attempts: number; cast: Character[]
  onPursue: (lead: Lead) => void; onJump: (id: string) => void
}) {
  const state = tracked.state
  const trackedQuests = (state?.quests ?? []).filter((quest) => !leads.some((lead) => nameKey(lead.title) === nameKey(quest)))
  const bag = state?.inventory ?? []
  const party = state?.party ?? []
  const relationships = Object.entries(state?.relationships ?? {})
  const npcs = Object.entries(state?.npcs ?? {}).filter(([name]) => !relationships.some(([other]) => nameKey(other) === nameKey(name)))
  const portraits = new Map(cast.map((c) => [nameKey(c.name), c.portrait_id]))
  const inventoryCount = sheet.inventory.length + sheet.equipment.length + bag.length
  return <Tabs label="Adventure journal" tabs={[
    { id: 'quests', label: 'Quests', count: leads.length + trackedQuests.length },
    { id: 'items', label: 'Inventory', count: inventoryCount },
    { id: 'skills', label: 'Skills', count: sheet.skills.length },
    { id: 'party', label: 'Party', count: party.length + relationships.length + npcs.length },
  ]}>{(tab) => {
    if (tab === 'quests') return <>
      {leads.length > 0 && <ul className="xp-quests">{leads.map((lead) => <li key={lead.id} className="xp-quest">
        <span className="xp-quest-cue">{lead.cue}</span>
        <p className="xp-quest-title">{lead.title}</p>
        {lead.detail !== undefined && lead.detail !== null && typeof lead.detail !== 'object' && <p className="xp-quest-detail">{String(lead.detail)}</p>}
        <div className="xp-quest-actions">
          <button type="button" className="xp-chip-btn" onClick={() => onPursue(lead)}>Plan attempt</button>
          <button type="button" className="xp-link" onClick={() => onJump(lead.source)}>{passageLabel(story, lead.source)}</button>
        </div>
      </li>)}</ul>}
      {trackedQuests.length > 0 && <Section title="Tracked objectives"><TextItems items={trackedQuests} /></Section>}
      {!leads.length && !trackedQuests.length && <Empty>No quests recorded yet. Quests appear when a saved passage lists them.</Empty>}
      <p className="xp-footnote">{attempts ? `${attempts} quest ${attempts === 1 ? 'attempt is' : 'attempts are'} saved on this branch.` : 'No quest attempts saved on this branch yet.'} Labels don’t imply a quest is open or complete.</p>
    </>
    if (tab === 'items') return <>
      {sheet.equipment.length > 0 && <Section title="Equipment"><Rows rows={sheet.equipment} /></Section>}
      {sheet.inventory.length > 0 && <Section title="Reported inventory"><Rows rows={sheet.inventory} /></Section>}
      {bag.length > 0 && <Section title="Tracked belongings"><TextItems items={bag} /></Section>}
      {!inventoryCount && <Empty>No items recorded yet.</Empty>}
    </>
    if (tab === 'skills') return sheet.skills.length ? <Rows rows={sheet.skills} /> : <Empty>No skills or abilities recorded yet.</Empty>
    return <>
      {party.length > 0 && <Section title="Party"><ul className="xp-people">{party.map((name) => <li key={name}><Avatar name={name} portraitId={portraits.get(nameKey(name))} size="sm" /><span>{name}</span></li>)}</ul></Section>}
      {relationships.length > 0 && <Section title="Relationships"><ul className="xp-relations">{relationships.map(([name, note]) => <li key={name}>
        <Avatar name={name} portraitId={portraits.get(nameKey(name))} size="sm" /><div><p className="xp-relation-name">{name}</p><p className="xp-relation-note">{clip(note, 160)}</p></div>
      </li>)}</ul></Section>}
      {npcs.length > 0 && <Section title="People met"><ul className="xp-relations">{npcs.slice(0, 12).map(([name, note]) => <li key={name}>
        <Avatar name={name} portraitId={portraits.get(nameKey(name))} size="sm" /><div><p className="xp-relation-name">{name}</p><p className="xp-relation-note">{clip(note, 120)}</p></div>
      </li>)}</ul></Section>}
      {!party.length && !relationships.length && !npcs.length && <Empty>No companions or relationships tracked on this branch yet.</Empty>}
    </>
  }}</Tabs>
}

type Props = {
  adventureId: string; story: Story; version: number; disabled: boolean; error: string | null; open: boolean
  adventure: Adventure; onResourceChange: (change: RpgChange) => Promise<void>; onRefresh: () => Promise<void>
  onOpen: () => void; onClose: () => void; onJump: (id: string) => void; onScripts: () => void; onCharacters: () => void
  onAttempt: (head: string, content: string, onAccepted: () => void) => boolean
}

export function RpgWorkspace({ adventureId, story, version, disabled, error, open, onOpen, onClose, onJump, onScripts, onCharacters, onAttempt, adventure, onResourceChange, onRefresh }: Props) {
  const [view, setView] = useState<'status' | 'journal'>('journal')
  const [draft, setDraft] = useState('')
  const [selection, select] = useState<{ id: string; version: number } | null>(null)
  const [submitted, setSubmitted] = useState(false)
  const head = story.head_id
  const latest = useBranchStatus(adventureId, head, head, version)
  const tracked = useBranchState(adventureId, story, version)
  const cast = useCast(adventureId, version)
  const active = selection?.version === version
  const allLeads = useMemo(() => {
    const result = questLeads(latest.data?.narrative.fields ?? [])
    const seen = new Set(result.map((lead) => nameKey(lead.title)))
    if (tracked.source) for (const quest of tracked.state?.quests ?? []) {
      const title = singleLine(quest)
      const key = nameKey(title)
      if (!title || UNDISCLOSED.test(title) || seen.has(key)) continue
      seen.add(key)
      result.push({ id: JSON.stringify(['quest', tracked.source, key]), title, source: tracked.source, cue: 'Quest' })
    }
    return result
  }, [latest.data, tracked.source, tracked.state?.quests])
  const leads = view === 'journal' && open ? allLeads : []
  const sheet = useMemo(() => sheetOf(latest.data), [latest.data])
  const attempts = useMemo(() => attemptsOn(story).length, [story])
  const player = cast.data?.find((c) => c.is_player)
  const target = active ? allLeads.find((lead) => lead.id === selection.id) : undefined
  const canSend = Boolean(target && head && draft.trim() && !disabled)
  function finish() {
    select(null)
    setDraft('')
    setSubmitted(false)
    onClose()
  }
  function leave(action?: () => void) {
    if (draft.trim() && !window.confirm('Discard your unsent quest attempt?')) return
    finish()
    action?.()
  }
  const jump = (id: string) => leave(() => onJump(id))
  const openJournal = () => { setView('journal'); onOpen() }
  const openStatus = () => { setView('status'); onOpen() }
  const tools = <>
    <button className="xp-tool rpg-journal-launch" type="button" onClick={openJournal}>Quest journal</button>
    <button className="xp-tool" type="button" onClick={openStatus}>Branch status</button>
  </>
  return <>
    <div className="xp-rails">
    <Rail side="left" label="Character sheet" eyebrow="RPG Adventure" title="Character" className="rpg-rail">
      <CharacterSheet story={story} status={latest.data} statusError={latest.error} retry={latest.retry} tracked={tracked} player={player}
        castLoaded={Boolean(cast.data)} onJump={onJump} onCharacters={onCharacters} />
      <RpgResource key={`${adventureId}:${head}:${version}`} adventure={adventure} story={story} disabled={disabled} onChange={onResourceChange} onRefresh={onRefresh} />
    </Rail>
    <Rail side="right" label="Adventure journal" eyebrow="Journal" title="Quests & gear" actions={tools} className="rpg-rail">
      {allLeads.length > 0 && <section className="rpg-objective" aria-labelledby="rpg-objective-title">
        <h3 id="rpg-objective-title">Active objective</h3>
        <strong>{(target ?? allLeads[0]).title}</strong>
        <button className="xp-link" type="button" onClick={() => {
          const lead = target ?? allLeads[0]
          select({ id: lead.id, version }); setSubmitted(false)
        }}>Choose objective</button>
        {target && <form className="rpg-inline-attempt" onSubmit={(event) => {
          event.preventDefault()
          if (head && canSend && onAttempt(head, `${ATTEMPT_HEADER}\n${target.cue}: ${target.title}\nAttempt: ${draft.trim()}`, finish)) setSubmitted(true)
        }}>
          <label>Your plan<textarea className="field" rows={2} value={draft} maxLength={2000} onChange={(event) => { setDraft(event.target.value); setSubmitted(false) }} /></label>
          <button className="btn-primary" type="submit" disabled={!canSend || submitted}>Take action</button>
        </form>}
      </section>}
      <Journal story={story} leads={allLeads} sheet={sheet} tracked={tracked} attempts={attempts} cast={cast.data ?? []}
        onPursue={(lead) => { select({ id: lead.id, version }); setSubmitted(false) }} onJump={onJump} />
    </Rail>
    </div>
    <Dock label="RPG tools">{tools}
      {sheet.meters.slice(0, 2).map((m) => <span key={m.key} className="xp-dock-stat">{m.label} {m.current}/{m.max}</span>)}
    </Dock>
    {open && (view === 'status' ? <Modal title="Branch status" onClose={finish} wide>
      <StatusSheet key={`${version}:${head ?? ''}`} id={adventureId} story={story} latest={latest} onJump={jump} onScripts={() => leave(onScripts)} />
    </Modal> : <Modal title="Quest journal" onClose={() => leave()} wide>
      <div className="rpg-journal">
        <header className="rpg-journal-intro">
          <p className="nx-eyebrow">RPG Adventure · Branch journal</p>
          <p>Choose a recorded quest or objective, then decide what to try.</p>
          <p className="adaptive-note">Sending takes one Do turn. An attempt does not complete the quest, spend resources or grant rewards by itself. Scripted state stays in Branch status.</p>
        </header>
        <div className="rpg-journal-grid">
          <section className="adaptive-section" aria-label="Recorded quests and objectives">
            <h4>Recorded quests and objectives</h4>
            <p className="adaptive-note">From saved passages on this branch. The labels do not imply a quest is open or complete.</p>
            {latest.error ? <p role="alert">{latest.error} <button type="button" className="adaptive-source" onClick={latest.retry}>Try again</button></p> : !latest.data ? <p role="status">Reading saved quests…</p> : !leads.length ? <p>No named quests or objectives are available here. You can still take any action in the story composer.</p> :
              <ul className="adaptive-records">{leads.map((lead) => <li className="rpg-lead" key={lead.id}>
                <small>{lead.cue}</small><h5>{lead.title}</h5>
                {lead.detail !== undefined && <Datum value={lead.detail} />}
                <div className="rpg-links">
                  <button className="btn" type="button" disabled={disabled || !head} aria-pressed={target?.id === lead.id} onClick={() => { select({ id: lead.id, version }); setSubmitted(false) }}>Pursue {lead.title}</button>
                  <button className="adaptive-source" type="button" onClick={() => jump(lead.source)}>Read source · {passageLabel(story, lead.source)}</button>
                </div>
              </li>)}</ul>}
          </section>
          <section className="adaptive-section" aria-label="Quest attempt">
            <h4>Plan an attempt</h4>
            <p className="rpg-active-lead">{target ? `${target.cue}: ${target.title}` : 'Choose a quest or objective before sending.'}</p>
            {selection && !active && <p role="status">The saved story changed. Your attempt is kept; choose a quest or objective again.</p>}
            <form onSubmit={(event) => {
              event.preventDefault()
              if (target && head && canSend && onAttempt(head, `${ATTEMPT_HEADER}\n${target.cue}: ${target.title}\nAttempt: ${draft.trim()}`, finish)) setSubmitted(true)
            }}>
              <label className="adaptive-control">Your attempt<textarea className="field" rows={4} maxLength={4000} readOnly={disabled} value={draft} onChange={(event) => setDraft(event.target.value)} /></label>
              <div className="rpg-links">
                <button className="btn-primary" type="submit" disabled={!canSend}>Send quest attempt</button>
                {draft && <button className="adaptive-source" type="button" disabled={disabled} onClick={() => setDraft('')}>Clear attempt draft</button>}
              </div>
            </form>
            {disabled && <p className="adaptive-note">Finish or check the current turn in the reader before sending.</p>}
            {submitted && error && <p role="alert">{error}</p>}
          </section>
        </div>
        <QuestHistory story={story} jump={jump} />
      </div>
    </Modal>)}
  </>
}
