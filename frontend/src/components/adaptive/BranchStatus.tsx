import { useState } from 'react'
import type { BranchStatus, StatusField, Story } from '../../api'
import { passageLabel, useBranchStatus } from './useBranchStatus'

type StatusResource = ReturnType<typeof useBranchStatus>
type Jump = (messageId: string) => void

export function StatusRibbon({ data, open, onJournal }: { data?: BranchStatus; open: () => void; onJournal: () => void }) {
  const fields = data?.narrative.fields.filter((field) => field.visibility === 'known' && ['string', 'number', 'boolean'].includes(typeof field.value)).slice(0, 3) ?? []
  const hasScripts = Boolean(data?.scripted.snapshot_message_id)
  return <div className="adaptive-bar rpg-ribbon" aria-label="RPG tools">
    <button className="adaptive-tool rpg-journal-launch" type="button" onClick={onJournal}>Quest journal <span aria-hidden="true">↗</span></button>
    <button className="adaptive-tool" type="button" onClick={open}>Branch status <span aria-hidden="true">↗</span></button>
    {fields.length > 0 && <ul className="status-glance" aria-label="Narrative status at a glance">{fields.map((field) => <li key={field.key}><span>{field.path.at(-1)}:</span> {String(field.value)}</li>)}</ul>}
    {!fields.length && hasScripts && <span className="adaptive-bar-caption">Scripted state recorded</span>}
  </div>
}

export function Datum({ value }: { value: unknown }) {
  if (Array.isArray(value)) return value.length ? <ul className="adaptive-values">{value.map((item, i) => <li key={i}><Datum value={item} /></li>)}</ul> : <span>[]</span>
  if (value && typeof value === 'object') {
    const entries = Object.entries(value)
    return entries.length ? <dl className="adaptive-values">{entries.map(([key, nested]) => <div key={key}><dt>{key}</dt><dd><Datum value={nested} /></dd></div>)}</dl> : <span>{'{}'}</span>
  }
  return <span className="adaptive-value">{value === '' ? '“”' : String(value)}</span>
}

function StatusContent({ resource, story, onJump, onScripts, onAnchor }: { resource: StatusResource; story: Story; onJump: Jump; onScripts: () => void; onAnchor: (id: string) => void }) {
  if (resource.error) return <div role="alert" className="adaptive-note">{resource.error} <button className="btn" onClick={resource.retry}>Try again</button></div>
  const data = resource.data
  if (!data) return <p role="status" className="adaptive-note">Reading saved status…</p>
  const { narrative, scripted } = data
  const sections = new Map<string, StatusField[]>()
  for (const field of narrative.fields) {
    const rows = sections.get(field.section)
    if (rows) rows.push(field)
    else sections.set(field.section, [field])
  }
  const hasScriptState = Object.keys(scripted.state).length > 0 || scripted.rolls.length > 0 || scripted.notifications.length > 0
  const labelByKey = new Map(narrative.fields.map((field) => [field.key, field.path.join(' › ')]))
  return <div className="adaptive-sections">
    {!narrative.fields.length && !narrative.history.length && !hasScriptState && <p className="adaptive-note">No mechanics have been recorded at this point on the branch.</p>}
    {(narrative.fields.length > 0 || narrative.history.length > 0) && <section className="adaptive-section" aria-label="Narrative status">
      <h4>Narrative status</h4>
      <p className="adaptive-note">Explicitly reported by saved passages. An omitted value keeps its last report.</p>
      <div className="adaptive-status-groups">{[...sections].map(([section, fields]) => <div key={section} className="adaptive-card">
        <h5>{section.replaceAll('_', ' ')}</h5>
        <dl className="adaptive-field-grid">{fields.map((field) => <div key={field.key} className="adaptive-field" data-visibility={field.visibility}>
          <dt>{field.path.join(' › ')}</dt>
          <dd><Datum value={field.value} />
            {field.visibility !== 'known' && <small className="adaptive-note">{field.visibility === 'hidden' ? 'Marked hidden' : 'Marked unknown'}</small>}
            {field.visibility === 'known' && field.progress && <progress aria-label={field.path.join(' › ')} max={field.progress.max} value={field.progress.current} />}
            <button type="button" className="adaptive-source" onClick={() => onJump(field.message_id)}>{passageLabel(story, field.message_id)}</button>
          </dd>
        </div>)}</dl>
      </div>)}</div>
      {narrative.fields_truncated && <p className="adaptive-note">Field display limit reached. The original passages are unchanged.</p>}
      {narrative.history.length > 0 && <details className="adaptive-disclosure"><summary>Status history</summary>
        {narrative.history_truncated && <p className="adaptive-note">Showing the newest recorded entries within the display limit.</p>}
        <ol className="adaptive-records">{narrative.history.slice().reverse().map((event) => <li key={event.message_id}>
          <div className="adaptive-row"><button className="adaptive-source" onClick={() => onJump(event.message_id)}>{passageLabel(story, event.message_id)}</button>
            {event.message_id !== data.as_of_id && <button className="adaptive-source" onClick={() => onAnchor(event.message_id)}>View status here</button>}</div>
          {event.changes.length > 0 && <ul className="adaptive-values">{event.changes.map((change) => <li key={change.key}>{labelByKey.get(change.key) ?? change.key}: <Datum value={change.before} /> <span aria-label="changed to">→</span> <Datum value={change.after} /></li>)}</ul>}
          <details><summary>Original status blocks</summary>{event.blocks.map((block) => <pre key={block.start}>{block.raw}</pre>)}</details>
        </li>)}</ol>
      </details>}
    </section>}
    {(hasScriptState || scripted.snapshot_message_id) && <section className="adaptive-section" aria-label="Scripted mechanics">
      <h4>Scripted mechanics</h4>
      <p className="adaptive-note">Saved deterministic results, separate from narrative status.</p>
      {scripted.snapshot_message_id && <button className="adaptive-source" onClick={() => onJump(scripted.snapshot_message_id!)}>Snapshot · {passageLabel(story, scripted.snapshot_message_id)}</button>}
      {Object.keys(scripted.state).length > 0 && <dl className="adaptive-field-grid">{Object.entries(scripted.state).map(([key, state]) => <div className="adaptive-field" key={key}><dt>{key}</dt><dd><Datum value={state} /></dd></div>)}</dl>}
      {scripted.rolls.length > 0 && <details className="adaptive-disclosure"><summary>Saved rolls ({scripted.rolls.length})</summary><ul className="adaptive-values">{scripted.rolls.map((roll, i) => <li key={i}>{roll.expression} → {roll.total}{roll.values?.length ? ` (rolled ${roll.values.join(', ')}${roll.modifier ? `; modifier ${roll.modifier}` : ''})` : ''}</li>)}</ul></details>}
      {scripted.notifications.length > 0 && <details className="adaptive-disclosure"><summary>Saved notifications ({scripted.notifications.length})</summary><ul className="adaptive-values">{scripted.notifications.map((note, i) => <li key={i}>{note.text}</li>)}</ul></details>}
    </section>}
    <button className="btn adaptive-advanced" onClick={onScripts}>Advanced · Mechanics scripts</button>
  </div>
}

function HistoricalStatus({ id, anchor, story, ...props }: Omit<Parameters<typeof StatusContent>[0], 'resource'> & { id: string; anchor: string }) {
  const resource = useBranchStatus(id, story.head_id, anchor)
  return <StatusContent {...props} story={story} resource={resource} />
}

export function StatusSheet({ id, story, latest, onJump, onScripts }: { id: string; story: Story; latest: StatusResource; onJump: Jump; onScripts: () => void }) {
  const [anchor, setAnchor] = useState('')
  return <>
    <div className="adaptive-intro"><p className="nx-eyebrow">Branch journal</p><p>Inspect recorded values without switching branches or taking a turn.</p></div>
    {story.path.length > 1 && <label className="adaptive-control">Status at <select className="field" value={anchor} onChange={(e) => setAnchor(e.target.value)}>
      <option value="">Latest saved passage</option>
      {story.path.slice(0, -1).map((passage, index) => <option key={passage.id} value={passage.id}>{index ? `Passage ${index + 1}` : 'Opening passage'}</option>)}
    </select></label>}
    {anchor ? <HistoricalStatus key={anchor} id={id} story={story} anchor={anchor} onJump={onJump} onScripts={onScripts} onAnchor={setAnchor} /> :
      <StatusContent story={story} resource={latest} onJump={onJump} onScripts={onScripts} onAnchor={setAnchor} />}
  </>
}
