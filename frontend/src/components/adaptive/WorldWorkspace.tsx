import { useCallback, useMemo, useState } from 'react'
import { api, type Adventure, type Story, type StoryState, type WorldEntry } from '../../api'
import { Modal } from '../ScenarioBrowser'
import { MemorySource, TextList } from './ReadingWorkspaces'
import { Dock, Empty, Rail, Section, SourceNote } from './Rail'
import { nameKey, useBranchState, useWorldEntries, type BranchStateResource } from './useBranchState'
import { clip } from './xpText'
import { useBranchMemory } from './useBranchMemory'
import { passageLabel } from './useBranchStatus'
import { useSavedResource } from './useSavedResource'
import { AdvanceEconomy, EconomyHistory, EconomyNotice, EconomyResources } from './WorldEconomy'
import { useWorldEconomy, type SimulationMutation } from './useWorldEconomy'
import './world-workspace.css'

const DURATIONS = ['1 hour', '1 day', '1 week'] as const
type Duration = typeof DURATIONS[number]
const TIME_ORDER = '[World order: Advance time]'
const INTERVENTION = '[World order: Intervention]'
const timeInstruction = (duration: Duration) => `Advance the world by ${duration}.`
const FOCUS = 'Focus: '
const TARGET = 'Target: '
const ATTEMPT = 'Attempt: '
const NO_TARGET = '(no specific entry)'
const oneLine = (text: string) => text.trim().replace(/\s+/g, ' ')
const entryLabel = (entry: WorldEntry) => `${oneLine(entry.name)} · ${entry.kind}`

function timeOrder(duration: Duration, focus: string) {
  const subject = oneLine(focus)
  return [TIME_ORDER, timeInstruction(duration), subject && `${FOCUS}${subject}`,
    'Use the established setting and this branch’s events. Narrate concrete consequences, including what independent actors do when it follows from the situation. Do not invent a change just to fill the report. Do not advance beyond the requested time. Do not decide or speak for the player.',
  ].filter(Boolean).join('\n')
}

function interventionOrder(attempt: string, target?: WorldEntry) {
  return [INTERVENTION, `${TARGET}${target ? entryLabel(target) : NO_TARGET}`, `${ATTEMPT}${oneLine(attempt)}`,
    'Resolve this as an attempt in the established setting; do not assume success. Describe how the affected people or institutions respond and what concretely changes, if anything. Do not skip ahead in story time or decide or speak for the player.',
  ].join('\n')
}

function recordedOrder(content: string) {
  const [header, order, detail] = content.split('\n', 3)
  if (header === TIME_ORDER) {
    const duration = DURATIONS.find((value) => order === timeInstruction(value))
    if (duration) return { title: `Advance time · ${duration}`, detail: detail?.startsWith(FOCUS) ? detail.slice(FOCUS.length) : '' }
  }
  if (header === INTERVENTION && order?.startsWith(TARGET) && detail?.startsWith(ATTEMPT)) {
    const target = order.slice(TARGET.length)
    return { title: target === NO_TARGET ? 'Intervention' : `Intervention · ${target}`, detail: detail.slice(ATTEMPT.length) }
  }
  return null
}

function developmentExcerpt(content: string) {
  const text = oneLine(content)
  return text.length > 240 ? `${text.slice(0, 240)}…` : text
}

// These optional maps come from the existing branch snapshot; older servers
// may omit them. They are not derived from the adventure-wide world catalog.
type WorldState = StoryState & Partial<Record<'factions' | 'places' | 'schedules', Record<string, string>>>

function TrackedWorldRecords({ state }: { state: WorldState }) {
  const groups = [
    { title: 'Factions & settlements', entries: Object.entries(state.factions ?? {}) },
    { title: 'Places', entries: Object.entries(state.places ?? {}) },
    { title: 'Schedules & deadlines', entries: Object.entries(state.schedules ?? {}) },
  ].filter(({ entries }) => entries.length)
  if (!groups.length && !state.promises.length) return null
  return <section className="world-tracked-records" aria-label="Tracked world records">
    {groups.map(({ title, entries }) => <div className="adaptive-section" key={title}>
      <h4>{title}</h4>
      <dl className="adaptive-field-grid">{entries.map(([name, value]) => <div className="adaptive-field" key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
    </div>)}
    <TextList title="Agreements & obligations" items={state.promises} />
  </section>
}

function BranchTimeline({ adventureId, story, onJump }: { adventureId: string; story: Story; onJump: (id: string) => void }) {
  const memory = useBranchMemory(adventureId, story)
  const state = memory.state
  const orders = ordersOn(story)
  return <section className="adaptive-section world-timeline" aria-label="Branch timeline">
    <h4>Branch timeline</h4>
    <p className="adaptive-note">Only saved orders and passages on the selected branch appear here.</p>
    {orders.length ? <>
      {orders.length > 20 && <p className="adaptive-note">Showing the 20 newest orders.</p>}
      <ol className="adaptive-records world-orders">{orders.slice(-20).reverse().map(({ id, title, detail, development }) => <li key={id}>
        <h5>{title}</h5>
        {detail && <p>{detail}</p>}
        {development ? <p className="world-development">{developmentExcerpt(development.content)}</p> : <p className="adaptive-note">No following narration is saved.</p>}
        <div className="world-source-links">
          <button className="adaptive-source" type="button" onClick={() => onJump(id)}>Read order · {passageLabel(story, id)}</button>
          {development && <button className="adaptive-source" type="button" onClick={() => onJump(development.id)}>Read development · {passageLabel(story, development.id)}</button>}
        </div>
      </li>)}</ol>
    </> : <p className="adaptive-note world-empty">No world orders are saved on this branch yet.</p>}
    <div className="world-tracking">
      <h5>Tracked world state</h5>
      <MemorySource memory={memory} story={story} onJump={onJump} />
      {state && (state.time || state.location || state.scene) && <dl className="adaptive-field-grid">{[['Recorded time', state.time], ['Location', state.location], ['Scene', state.scene]].filter(([, value]) => value).map(([label, value]) => <div className="adaptive-field" key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>}
      <TextList title="Established developments" items={state?.events} />
      <TextList title="Recorded objectives" items={state?.quests} />
      <TextList title="Ongoing threads" items={state?.threads} />
      <TextList title="Established facts" items={state?.facts} />
      {state && <TrackedWorldRecords state={state} />}
    </div>
  </section>
}

type Props = {
  adventure: Adventure; story: Story; version: number; disabled: boolean; open: boolean
  onOpen: () => void; onClose: () => void; onJump: (id: string) => void; onWorld: () => void
  onOrder: (content: string) => void
}

function ordersOn(story: Story) {
  return story.path.flatMap((node, i) => {
    const order = node.role === 'user' && node.action_type === 'do' ? recordedOrder(node.content) : null
    if (!order) return []
    const next = story.path[i + 1]
    const development = next?.parent_id === node.id && next.role === 'ai' ? next : null
    return [{ ...order, id: node.id, development }]
  })
}

function Records({ entries, empty }: { entries: [string, string][]; empty?: string }) {
  if (!entries.length) return empty ? <Empty>{empty}</Empty> : null
  return <ul className="wd-cards">{entries.map(([name, value]) => <li key={name} className="wd-card"><p className="wd-card-name">{name}</p><p className="wd-card-text">{clip(value, 220)}</p></li>)}</ul>
}

function WorldState({ story, tracked, entries, onJump, onWorld }: { story: Story; tracked: BranchStateResource; entries: WorldEntry[] | undefined; onJump: (id: string) => void; onWorld: () => void }) {
  const state = tracked.state
  const clock = ([['Time', state?.time], ['Location', state?.location], ['Scene', state?.scene]] as [string, string | undefined][]).filter(([, v]) => v) as [string, string][]
  const factions = Object.entries(state?.factions ?? {})
  const places = Object.entries(state?.places ?? {})
  const schedules = Object.entries(state?.schedules ?? {})
  const promises = state?.promises ?? []
  const resources = (entries ?? []).filter((e) => e.kind === 'item' && e.name.trim())
  const settingFactions = (entries ?? []).filter((e) => e.kind === 'faction' && e.name.trim() && !factions.some(([name]) => nameKey(name) === nameKey(e.name)))
  return <>
    <SourceNote story={story} source={tracked.source} pending={tracked.pending} error={tracked.error} loaded={tracked.loaded} onJump={onJump} retry={tracked.retry} />
    {clock.length > 0 ? <dl className="wd-clock">{clock.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
      : tracked.loaded && <Empty>No time or place tracked on this branch yet.</Empty>}
    <Section title="Factions & settlements" count={factions.length}><Records entries={factions} empty={settingFactions.length ? undefined : 'No faction stances tracked yet.'} />
      {settingFactions.length > 0 && <ul className="wd-tags" aria-label="Factions in the setting reference">{settingFactions.map((e) => <li key={e.id}>{e.name}</li>)}</ul>}
    </Section>
    <Section title="Agreements & obligations" count={promises.length}>{promises.length ? <ul className="xp-list">{promises.map((p, i) => <li key={i} className="xp-item">{p}</li>)}</ul> : <Empty>No agreements recorded.</Empty>}</Section>
    {places.length > 0 && <Section title="Places" count={places.length}><Records entries={places} /></Section>}
    {schedules.length > 0 && <Section title="Schedules & deadlines" count={schedules.length}><Records entries={schedules} /></Section>}
    <Section title="Resources" count={resources.length} aside={<button type="button" className="xp-link" onClick={onWorld}>World entries</button>}>
      {resources.length ? <ul className="wd-cards">{resources.map((e) => <li key={e.id} className="wd-card"><p className="wd-card-name">{e.name}</p><p className="wd-card-text">{clip(e.content, 160)}</p></li>)}</ul>
        : <Empty>No resources saved in the setting.</Empty>}
      <p className="xp-footnote">Resources are shared setting reference, not branch outcomes.</p>
    </Section>
  </>
}

function QuickOrders({ entries, disabled, onOrder }: { entries: WorldEntry[]; disabled: boolean; onOrder: (content: string) => void }) {
  const [mode, setMode] = useState<'time' | 'intervene'>('time')
  const [duration, setDuration] = useState<Duration>('1 day')
  const [focus, setFocus] = useState('')
  const [targetId, setTargetId] = useState('')
  const [attempt, setAttempt] = useState('')
  const target = entries.find((entry) => entry.id === targetId)
  const canIntervene = !disabled && Boolean(attempt.trim()) && (!targetId || Boolean(target))
  return <div className="wd-orders">
    <div className="wd-order-switch" role="group" aria-label="Order type">
      <button type="button" aria-pressed={mode === 'time'} onClick={() => setMode('time')}>Advance time</button>
      <button type="button" aria-pressed={mode === 'intervene'} onClick={() => setMode('intervene')}>Intervene</button>
    </div>
    {mode === 'time' ? <form className="wd-order-form" onSubmit={(event) => { event.preventDefault(); if (!disabled) { onOrder(timeOrder(duration, focus)); setFocus('') } }}>
      <div className="wd-durations" role="radiogroup" aria-label="Elapsed time">{DURATIONS.map((value) => <label key={value} className="wd-duration">
        <input type="radio" name="wd-duration" value={value} checked={duration === value} onChange={() => setDuration(value)} /><span>{value}</span>
      </label>)}</div>
      <input className="field" aria-label="Focus for this interval (optional)" placeholder="Focus (optional) — e.g. the harbor guilds" maxLength={500} value={focus} onChange={(event) => setFocus(event.target.value)} />
      <button className="btn-primary" type="submit" disabled={disabled}>Advance the world {duration}</button>
    </form> : <form className="wd-order-form" onSubmit={(event) => { event.preventDefault(); if (canIntervene) { onOrder(interventionOrder(attempt, target)); setAttempt('') } }}>
      <select className="field" aria-label="Intervention target (optional)" value={targetId} onChange={(event) => setTargetId(event.target.value)}>
        <option value="">No specific entry</option>
        {entries.filter((entry) => entry.name.trim()).map((entry) => <option key={entry.id} value={entry.id}>{entryLabel(entry)}</option>)}
      </select>
      <textarea className="field" aria-label="Intervention to attempt" placeholder="What do you attempt? The narrator resolves it; success isn’t assumed." rows={3} maxLength={500} value={attempt} onChange={(event) => setAttempt(event.target.value)} />
      <button className="btn-primary" type="submit" disabled={!canIntervene}>Attempt intervention</button>
    </form>}
    {disabled && <p className="xp-footnote">Finish or check the current story turn before issuing another order.</p>}
  </div>
}

function Timeline({ story, onJump }: { story: Story; onJump: (id: string) => void }) {
  const orders = useMemo(() => ordersOn(story).slice(-12).reverse(), [story])
  if (!orders.length) return <Empty>No world orders saved on this branch yet. Advance time or intervene to start the chronicle.</Empty>
  return <ol className="wd-timeline">{orders.map(({ id, title, detail, development }) => <li key={id} className="wd-event">
    <button type="button" className="wd-event-title" onClick={() => onJump(id)}>{title}</button>
    {detail && <p className="wd-event-detail">{clip(detail, 140)}</p>}
    {development ? <button type="button" className="wd-event-outcome" onClick={() => onJump(development.id)}>{clip(development.content, 200)}</button>
      : <p className="xp-footnote">No following narration saved.</p>}
  </li>)}</ol>
}

const WORLD_VIEWS = ['Overview', 'Factions', 'Locations', 'Diplomacy', 'Resources', 'Schedule', 'Timeline'] as const

export function WorldWorkspace({ adventure, story, version, disabled, open, onOpen, onClose, onJump, onWorld, onOrder, onSimulationMutate, primary, progress, streamed }: Props & {
  primary: boolean; progress: string | null; streamed: string; onSimulationMutate?: SimulationMutation
}) {
  const tracked = useBranchState(adventure.id, story, version)
  const entries = useWorldEntries(adventure.id, version)
  const model = useWorldEconomy(adventure.id, story.head_id, version, onSimulationMutate)
  const [view, setView] = useState<(typeof WORLD_VIEWS)[number]>('Overview')
  const [plan, setPlan] = useState<'time' | 'intervention' | 'simulation' | null>(null)
  const state = tracked.state
  const catalog = entries.data ?? []
  const kind = view === 'Factions' ? 'faction' : view === 'Locations' ? 'location' : view === 'Resources' ? 'item' : null
  const current = view === 'Factions' ? state?.factions : view === 'Locations' ? state?.places : view === 'Schedule' ? state?.schedules : undefined
  const setting = kind ? catalog.filter((entry) => entry.kind === kind && !Object.keys(current ?? {}).some((name) => nameKey(name) === nameKey(entry.name))) : []
  const latestProse = story.path.findLast((node) => node.role === 'ai')
  const orders = ordersOn(story)
  const tools = <button className="xp-tool" type="button" onClick={onOpen}>Chronicle</button>
  return <>
    {primary && <section className="world-dashboard" aria-label="World dashboard">
      <header className="world-command-bar">
        <div><p className="xp-eyebrow">Narrator-tracked time</p><strong>{state?.time || 'Time not established'}{state?.location ? ` · ${state.location}` : ''}</strong>
          {model.economy?.resources.length ? <p className="xp-footnote">Simulation: {model.economy.elapsed_hours} h since setup</p> : null}
        </div>
        <div className="world-command-actions">
          <button type="button" className="btn-primary" aria-expanded={plan === 'simulation' && model.economy?.availability === 'configured'} disabled={disabled || model.busy}
            onClick={() => { setView('Resources'); setPlan(plan !== 'simulation' && model.economy?.availability === 'configured' ? 'simulation' : null) }}>Advance simulation</button>
          <button type="button" className="btn" aria-expanded={plan === 'time'} disabled={disabled || model.busy} onClick={() => setPlan(plan === 'time' ? null : 'time')}>Narrator time order</button>
          <button type="button" className="btn" aria-expanded={plan === 'intervention'} disabled={disabled || model.busy} onClick={() => setPlan(plan === 'intervention' ? null : 'intervention')}>Issue intervention</button>
        </div>
      </header>
      {plan && (plan !== 'simulation' || model.economy?.availability === 'configured') && <div className="world-command-inline">
        {plan === 'simulation' ? <AdvanceEconomy model={model} disabled={disabled} onCancel={() => setPlan(null)} />
          : plan === 'time' ? <TimeForm disabled={disabled} onCancel={() => setPlan(null)} onOrder={(content) => { onOrder(content); setPlan(null); setView('Overview') }} />
          : <InterventionForm entries={catalog} disabled={disabled} onCancel={() => setPlan(null)} onOrder={(content) => { onOrder(content); setPlan(null); setView('Overview') }} />}
      </div>}
      <div className="world-dashboard-grid">
        <nav aria-label="World sections" className="world-dashboard-nav"><p className="xp-eyebrow">World</p>
          {WORLD_VIEWS.map((item) => <button key={item} type="button" aria-current={view === item ? 'true' : undefined} onClick={() => setView(item)}>{item}</button>)}
          <button className="xp-link" type="button" onClick={onWorld}>Manage world entries</button>
        </nav>
        <section className="world-dashboard-center" aria-labelledby="world-view-heading">
          <h2 id="world-view-heading">{view === 'Overview' ? 'World developments' : view}</h2>
          {progress && <p role="status" className="world-pending">{progress}</p>}
          {streamed && <p className="world-live">{streamed}</p>}
          <EconomyNotice model={model} disabled={disabled} />
          {view === 'Overview' && <>
            {state?.events?.length ? <ol className="wd-timeline">{state.events.slice(-20).reverse().map((event, idx) => <li className="wd-event" key={idx}>{event}</li>)}</ol> : null}
            {orders.length > 0 ? <Timeline story={story} onJump={onJump} /> : latestProse && <article className="wd-event"><h3>Latest passage</h3><p>{developmentExcerpt(latestProse.content)}</p><button className="xp-link" type="button" onClick={() => onJump(latestProse.id)}>Read passage</button></article>}
            {!latestProse && !state?.events?.length && !orders.length && <Empty>Start with an intervention or let time pass.</Empty>}
          </>}
          {view === 'Timeline' && <>
            <EconomyHistory economy={model.economy} />
            <Section title="Narrator orders"><Timeline story={story} onJump={onJump} /></Section>
          </>}
          {view === 'Resources' && <EconomyResources key={adventure.id} model={model} disabled={disabled} />}
          {view === 'Diplomacy' && <TextList title="Agreements & obligations" items={state?.promises} />}
          {view !== 'Overview' && view !== 'Timeline' && <>
            {current && <Records entries={Object.entries(current)} />}
            {setting.length > 0 && <Section title="Setting reference"><Records entries={setting.map(({ name, content }) => [name, content])} /></Section>}
            {view !== 'Resources' && !Object.keys(current ?? {}).length && !setting.length && (view !== 'Diplomacy' || !state?.promises?.length) && <Empty>Nothing established here yet.</Empty>}
          </>}
        </section>
        <aside className="world-dashboard-known" aria-label="Known world state"><h3>Known world state</h3><p className="xp-footnote">Narrator-tracked observations</p>
          <dl>{([['Location', state?.location], ['Current situation', state?.scene], ['Time', state?.time]] as const).filter(([, value]) => value).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
          {!state?.location && !state?.scene && !state?.time && <p className="xp-footnote">No time or location has been established.</p>}
          {tracked.error && <button type="button" className="xp-link" onClick={tracked.retry}>Reload world state</button>}
          <button className="xp-link" type="button" onClick={onOpen}>Chronicle</button>
        </aside>
      </div>
    </section>}
    {!primary && <><div className="xp-rails">
    <Rail side="left" label="World state" eyebrow="World Simulation" title="The world now" className="wd-rail">
      <WorldState story={story} tracked={tracked} entries={entries.data} onJump={onJump} onWorld={onWorld} />
    </Rail>
    <Rail side="right" label="World orders and timeline" eyebrow="Orders" title="Direct the world" actions={tools} className="wd-rail">
      <QuickOrders entries={entries.data ?? []} disabled={disabled} onOrder={onOrder} />
      <Section title="Timeline"><Timeline story={story} onJump={onJump} /></Section>
    </Rail>
    </div>
    <Dock label="World Simulation tools">{tools}{tracked.state?.time && <span className="xp-dock-stat">{tracked.state.time}</span>}</Dock></>}
    {open && <Modal title="Chronicle" onClose={onClose} wide>
      <WorldDesk key={story.head_id ?? ''} adventure={adventure} story={story} version={version} disabled={disabled} onJump={onJump} onWorld={onWorld} onOrder={onOrder} />
    </Modal>}
  </>
}

function WorldDesk({ adventure, story, version, disabled, onJump, onWorld, onOrder }: Omit<Props, 'open' | 'onOpen' | 'onClose'>) {
  const load = useCallback((signal: AbortSignal) => api.world(adventure.id, signal), [adventure.id])
  const world = useSavedResource(load)
  const [plan, setPlan] = useState<'time' | 'intervention' | null>(null)
  const cancel = () => setPlan(null)
  return <div className="world-desk">
    <div className="world-desk-banner">
      <p className="nx-eyebrow">World desk</p>
      <p className="world-lede">Direct the world. Read what follows.</p>
      <p className="adaptive-note">Nothing advances while you read. An order takes one story turn on the selected branch.</p>
    </div>
    <div className="world-desk-grid">
      <section className="adaptive-section world-command" aria-label="World orders">
        <h4>World orders</h4>
        {!plan && <div className="world-order-choices">
          <div><button className="btn" type="button" disabled={disabled} onClick={() => setPlan('time')}>Advance time</button><p className="adaptive-note">Let factions and settlements act during an interval you choose.</p></div>
          <div><button className="btn" type="button" disabled={disabled} onClick={() => setPlan('intervention')}>Plan intervention</button><p className="adaptive-note">Attempt a policy, negotiation or other move in the established setting.</p></div>
        </div>}
        {plan === 'time' && <TimeForm disabled={disabled} onOrder={onOrder} onCancel={cancel} />}
        {plan === 'intervention' && <InterventionForm entries={world.data ?? []} disabled={disabled} onOrder={onOrder} onCancel={cancel} />}
        {disabled && <p className="adaptive-note">Finish or check the current story turn before issuing another order.</p>}
      </section>
      <BranchTimeline key={version} adventureId={adventure.id} story={story} onJump={onJump} />
    </div>
    <section className="adaptive-section world-setting" aria-label="Setting reference">
      <div className="adaptive-row"><h4>World entries</h4><button className="adaptive-source" type="button" onClick={onWorld}>Manage world entries</button></div>
      <p className="adaptive-note">Saved setting reference shared by this story’s branches, not branch outcomes.</p>
      {world.error ? <p role="alert">{world.error} <button className="adaptive-source" type="button" onClick={world.retry}>Try again</button></p> : !world.data ? <p role="status">Reading world entries…</p> :
        !world.data.length ? <p className="adaptive-note world-empty">No world entries have been saved.</p> : <ul className="adaptive-cards">{world.data.map((entry) => <li key={entry.id} className="adaptive-card"><h5>{entry.name}<small> · {entry.kind}</small></h5><p>{entry.content}</p></li>)}</ul>}
    </section>
  </div>
}

type FormProps = { disabled: boolean; onOrder: (content: string) => void; onCancel: () => void }

function TimeForm({ disabled, onOrder, onCancel }: FormProps) {
  const [duration, setDuration] = useState<Duration>('1 hour')
  const [focus, setFocus] = useState('')
  return <form className="world-order-form" onSubmit={(event) => { event.preventDefault(); if (!disabled) onOrder(timeOrder(duration, focus)) }}>
    <label>Elapsed story time<select className="field" value={duration} onChange={(event) => setDuration(event.target.value as Duration)}>
      {DURATIONS.map((value) => <option key={value}>{value}</option>)}
    </select></label>
    <label>Focus (optional)<textarea className="field" value={focus} rows={2} maxLength={500} onChange={(event) => setFocus(event.target.value)} /></label>
    <button className="btn-primary" type="submit" disabled={disabled}>Advance world</button>
    <button className="adaptive-source" type="button" onClick={onCancel}>Cancel order</button>
  </form>
}

function InterventionForm({ entries, disabled, onOrder, onCancel }: FormProps & { entries: WorldEntry[] }) {
  const [targetId, setTargetId] = useState('')
  const [attempt, setAttempt] = useState('')
  const target = entries.find((entry) => entry.id === targetId)
  const canSubmit = !disabled && Boolean(attempt.trim()) && (!targetId || Boolean(target))
  return <form className="world-order-form" onSubmit={(event) => { event.preventDefault(); if (canSubmit) onOrder(interventionOrder(attempt, target)) }}>
    <label>World entry (optional)<select className="field" value={targetId} onChange={(event) => setTargetId(event.target.value)}>
      <option value="">No specific entry</option>
      {entries.filter((entry) => entry.name.trim()).map((entry) => <option key={entry.id} value={entry.id}>{entryLabel(entry)}</option>)}
    </select></label>
    {target && <p className="adaptive-note world-order-reference">{target.content}</p>}
    <label>What do you want to attempt?<textarea className="field" value={attempt} rows={3} maxLength={500} onChange={(event) => setAttempt(event.target.value)} /></label>
    <p className="adaptive-note">The narrator resolves the attempt. Selecting a target does not edit its world entry.</p>
    <button className="btn-primary" type="submit" disabled={!canSubmit}>Issue order</button>
    <button className="adaptive-source" type="button" onClick={onCancel}>Cancel order</button>
  </form>
}
