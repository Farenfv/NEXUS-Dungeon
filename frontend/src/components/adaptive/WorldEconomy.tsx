import { useCallback, useRef, useState, type FormEvent } from 'react'
import { ApiError, api, type Story } from '../../api'
import { useSavedResource } from './useSavedResource'
import './world-economy.css'

const MAX_STOCK = 1_000_000_000
const MAX_RATE = 1_000_000
const MAX_HOURS = 168

export type SimulationMutation = (operation: () => Promise<Story>) => Promise<void>
type Resource = { name: string; quantity: number; per_hour: number }
type History = { message_id: string; hours: number; elapsed_hours: number; changes: { name: string; before: number; after: number }[] }
type Economy = {
  head_id: string | null; revision: string; availability: 'available' | 'configured' | 'authored' | 'not_world'
  resources: Resource[]; elapsed_hours: number; history: History[]
}
type Operation = { operation: 'configure'; confirm_rules: true; resources: Resource[] } | { operation: 'advance'; hours: number }

async function request<T>(id: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api/adventures/${encodeURIComponent(id)}/world/simulation`, init)
  if (response.ok) return response.json() as Promise<T>
  const data = await response.json().catch(() => null)
  const detail = data?.detail
  throw new ApiError(response.status, typeof detail === 'string' ? detail : 'Could not save or read the world simulation.')
}

export function useWorldEconomy(id: string, head: string | null, version: number, write?: SimulationMutation) {
  const scope = JSON.stringify([id, head, version])
  const load = useCallback(async (signal: AbortSignal) => ({ scope, economy: await request<Economy>(id, { signal }) }), [id, scope])
  const resource = useSavedResource(load)
  const current = resource.data?.scope === scope ? resource.data.economy : undefined
  const economy = current?.head_id === head ? current : undefined
  const [problem, setProblem] = useState<{ id: string; message: string; refresh: boolean }>()
  const [busy, setBusy] = useState(false)
  const locked = useRef(false)

  async function run(operation: () => Promise<Story>) {
    if (!write || locked.current) return false
    locked.current = true
    setBusy(true)
    setProblem(undefined)
    let accepted = false
    try {
      await write(async () => {
        const story = await operation()
        accepted = true
        return story
      })
      if (!accepted) setProblem({ id, message: 'Finish the current story operation and try again.', refresh: false })
      return accepted
    } catch (error) {
      setProblem({ id, message: (error as Error).message, refresh: !(error instanceof ApiError) || error.status === 409 })
      return false
    } finally {
      locked.current = false
      setBusy(false)
    }
  }

  async function save(operation: Operation) {
    if (!economy || (problem?.id === id && problem.refresh)) return false
    return run(async () => (await request<{ story: Story }>(id, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...operation, expected_head: economy.head_id, expected_revision: economy.revision }),
    })).story)
  }

  return {
    economy, busy, problem: problem?.id === id ? problem : undefined,
    writable: Boolean(write), mismatch: current !== undefined && economy === undefined,
    loadError: resource.error, retry: resource.retry, save,
    refresh: () => run(() => api.story(id)),
  }
}

type Model = ReturnType<typeof useWorldEconomy>

function wholeNumber(value: string, min: number, max: number) {
  const n = Number(value)
  return value.trim() && Number.isSafeInteger(n) && n >= min && n <= max ? n : null
}

export function EconomyNotice({ model, disabled }: { model: Model; disabled: boolean }) {
  if (model.problem) return <div className="world-economy-notice">
    <p role="alert">{model.problem.message}</p>
    {model.problem.refresh && <button className="btn" type="button" disabled={disabled || model.busy} onClick={() => { void model.refresh() }}>Refresh branch</button>}
  </div>
  if (model.mismatch) return <div className="world-economy-notice">
    <p role="alert">The current story and simulation are on different branches.</p>
    <button className="btn" type="button" disabled={disabled || model.busy || !model.writable} onClick={() => { void model.refresh() }}>Refresh branch</button>
  </div>
  if (model.loadError) return <div className="world-economy-notice"><p role="alert">{model.loadError}</p><button className="btn" type="button" onClick={model.retry}>Retry simulation data</button></div>
  return null
}

type Draft = { id: number; name: string; quantity: string; rate: string }
const fresh = (id: number): Draft => ({ id, name: '', quantity: '', rate: '' })

export function EconomyResources({ model, disabled }: { model: Model; disabled: boolean }) {
  const [draft, setDraft] = useState<Draft[]>([fresh(1)])
  const next = useRef(2)
  const [confirmed, setConfirmed] = useState(false)
  const economy = model.economy
  const inaccessible = disabled || model.busy || !model.writable || Boolean(model.problem?.refresh)
  const values = draft.map(row => ({ name: row.name.trim(), quantity: wholeNumber(row.quantity, 0, MAX_STOCK), per_hour: wholeNumber(row.rate, -MAX_RATE, MAX_RATE) }))
  const complete = values.every((row): row is Resource => Boolean(row.name) && row.quantity !== null && row.per_hour !== null)
  function change(id: number, key: 'name' | 'quantity' | 'rate', value: string) {
    setDraft(rows => rows.map(row => row.id === id ? { ...row, [key]: value } : row))
  }
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (inaccessible || !confirmed || !complete || economy?.availability !== 'available') return
    if (await model.save({ operation: 'configure', confirm_rules: true, resources: values })) {
      setDraft([fresh(next.current++)])
      setConfirmed(false)
    }
  }
  return <section className="world-economy" aria-label="Saved simulation resources">
    <h3>Simulation resource rules</h3>
    <p className="xp-footnote">These player-configured stocks and hourly changes are saved on this branch. They are separate from setting reference and narrator-tracked observations.</p>
    {!economy && !model.loadError && !model.mismatch && <p role="status">Loading simulation resources…</p>}
    {economy?.availability === 'authored' && <p className="xp-footnote">Authored mechanics take precedence. The simulation resource ledger is read-only.</p>}
    {economy?.availability === 'not_world' && <p className="xp-footnote">World Simulation is not the active experience.</p>}
    {economy && economy.resources.length > 0 && <>
      <p>{economy.elapsed_hours} h elapsed since setup</p>
      <ul className="wd-cards">{economy.resources.map(row => <li className="wd-card" key={row.name}>
        <p className="wd-card-name">{row.name}</p><p>{row.quantity} in stock</p><p className="xp-footnote">{row.per_hour > 0 ? '+' : ''}{row.per_hour} per hour</p>
      </li>)}</ul>
      <p className="xp-footnote">Undo restores the previous simulation state. To replace saved rules, return to before setup and start a new branch.</p>
    </>}
    {economy?.availability === 'available' && <form className="world-order-form" onSubmit={(event) => { void submit(event) }}>
      <p className="xp-footnote">Enter each resource’s starting stock and a signed net change per hour. Use 0 for an unchanged resource. No values are inferred from your story.</p>
      {draft.map((row, index) => <fieldset className="world-resource-fields" key={row.id} disabled={inaccessible}>
        <legend>Resource {index + 1}</legend>
        <label>Resource name<input className="field" required maxLength={80} value={row.name} onChange={e => change(row.id, 'name', e.target.value)} /></label>
        <label>Starting stock<input className="field" required type="number" step={1} min={0} max={MAX_STOCK} value={row.quantity} onChange={e => change(row.id, 'quantity', e.target.value)} /></label>
        <label>Net change per hour<input className="field" required type="number" step={1} min={-MAX_RATE} max={MAX_RATE} value={row.rate} onChange={e => change(row.id, 'rate', e.target.value)} /></label>
        {draft.length > 1 && <button type="button" className="btn" onClick={() => setDraft(rows => rows.filter(item => item.id !== row.id))}>Remove resource {index + 1}</button>}
      </fieldset>)}
      <button type="button" className="btn" disabled={inaccessible || draft.length === 12} onClick={() => { const row = fresh(next.current++); setDraft(rows => [...rows, row]) }}>Add resource</button>
      <label className="world-economy-confirm"><input type="checkbox" checked={confirmed} disabled={inaccessible} onChange={e => setConfirmed(e.target.checked)} />I confirm these rules agree with the saved setting.</label>
      <button type="submit" className="btn-primary" disabled={inaccessible || !complete || !confirmed}>Save resource rules</button>
    </form>}
  </section>
}

export function AdvanceEconomy({ model, disabled, onCancel }: { model: Model; disabled: boolean; onCancel: () => void }) {
  const [hours, setHours] = useState('1')
  const amount = wholeNumber(hours, 1, MAX_HOURS)
  const economy = model.economy
  if (economy?.availability !== 'configured') return null
  const invalid = amount !== null && economy.resources.some(row => {
    const next = row.quantity + row.per_hour * amount
    return next < 0 || next > MAX_STOCK
  })
  const unavailable = disabled || model.busy || !model.writable || Boolean(model.problem?.refresh)
  return <form className="world-order-form world-economy" aria-label="Advance the simulation clock" onSubmit={(event) => {
    event.preventDefault()
    if (!unavailable && amount !== null && !invalid) void model.save({ operation: 'advance', hours: amount }).then(saved => { if (saved) onCancel() })
  }}>
    <label>Simulation hours<input type="number" className="field" step={1} min={1} max={MAX_HOURS} required value={hours} onChange={event => setHours(event.target.value)} disabled={unavailable} /></label>
    <p className="xp-footnote">Each hour applies the saved net changes. This records stocks and simulation time without asking the narrator or changing tracked story time.</p>
    {invalid && <p role="status">A resource would go outside the supported stock range. Choose fewer hours.</p>}
    <button className="btn-primary" type="submit" disabled={unavailable || amount === null || invalid}>Apply {amount === 1 ? '1 hour' : amount !== null ? `${amount} hours` : 'hours'}</button>
    <button className="btn" type="button" onClick={onCancel} disabled={model.busy}>Cancel simulation advance</button>
  </form>
}

export function EconomyHistory({ economy }: { economy: Economy | undefined }) {
  return <section className="world-economy" aria-label="Simulation history">
    <h3>Simulation history</h3>
    {!economy?.history.length ? <p className="xp-footnote">No simulation turns saved on this branch.</p> :
      <ol className="wd-timeline">{[...economy.history].reverse().map(record => <li className="wd-event" key={record.message_id}>
        <h4>{record.hours} h advanced · {record.elapsed_hours} h since setup</h4>
        {record.changes.length ? <ul>{record.changes.map(delta => <li key={delta.name}>{delta.name}: {delta.before} → {delta.after}</li>)}</ul> : <p>No resource stock changed.</p>}
      </li>)}</ol>}
  </section>
}
