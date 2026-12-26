import { useCallback, useRef, useState } from 'react'
import { ApiError, api, type Adventure, type RpgChange, type RpgSetupField, type Story } from '../../api'
import { useSavedResource } from './useSavedResource'

const SETUP: Record<RpgSetupField, string> = {
  description: 'Adventure description', plot_essentials: 'Plot essentials', system_prompt: 'Scenario instructions', authors_note: 'Author’s note',
}
type DraftChange = Omit<Extract<RpgChange, { operation: 'initialize' }>, 'expected_head' | 'expected_revision'> | { operation: 'spend'; amount: number }
type Props = {
  adventure: Adventure; story: Story; disabled: boolean
  onChange: (change: RpgChange) => Promise<void>; onRefresh: () => Promise<void>
}

export function RpgResource({ adventure, story, disabled, onChange, onRefresh }: Props) {
  const load = useCallback((signal: AbortSignal) => api.rpg(adventure.id, signal), [adventure.id])
  const { data, error, retry } = useSavedResource(load)
  const [open, setOpen] = useState(false)
  const [sourceId, chooseSource] = useState('')
  const [quote, setQuote] = useState('')
  const [name, setName] = useState('')
  const [quantity, setQuantity] = useState('')
  const [amount, setAmount] = useState('')
  const [failure, setFailure] = useState<{ text: string; stale: boolean } | null>(null)
  const [pending, setPending] = useState(false)
  const busy = useRef(false)
  const passages = story.path.filter((node) => (node.role === 'ai' || node.action_type === 'story') && node.content.trim())
  const sources = [
    ...passages.map((node, i) => ({ key: `story:${node.id}`, label: i === 0 ? 'Opening passage' : `Passage ${i + 1}`, text: node.content, source: { kind: 'passage' as const, message_id: node.id } })),
    ...(Object.keys(SETUP) as RpgSetupField[]).filter((field) => adventure[field]?.trim()).map((field) => ({ key: `setup:${field}`, label: SETUP[field], text: adventure[field], source: { kind: 'setup' as const, field } })),
  ]
  const source = sources.find((item) => item.key === sourceId) ?? sources[0]
  const stale = Boolean(data && data.head_id !== story.head_id) || Boolean(failure?.stale)
  const blocked = disabled || pending || stale
  const balance = data?.resource

  async function submit(change: DraftChange) {
    if (!data || blocked || busy.current) return
    busy.current = true
    setPending(true)
    setFailure(null)
    try { await onChange({ ...change, expected_head: data.head_id, expected_revision: data.revision }) }
    catch (err) { setFailure({ text: (err as Error).message, stale: err instanceof ApiError && err.status === 409 }) }
    finally { busy.current = false; setPending(false) }
  }

  if (error) return <div className="rpg-resource"><p role="alert">{error}</p><button className="xp-link" type="button" onClick={retry}>Reload resources</button></div>
  if (!data || data.availability === 'not_rpg' || (data.availability === 'authored' && !balance && !stale)) return null
  return <section className="rpg-resource" aria-label="RPG resources">
    <h3>Resources</h3>
    {stale ? <>
      <p role="alert">{failure?.text ?? 'This adventure changed in another window.'}</p>
      <button className="btn" type="button" disabled={disabled || pending} onClick={() => {
        void onRefresh().catch((err: Error) => setFailure({ text: err.message, stale: true }))
      }}>Reload adventure</button>
    </> : balance ? <>
      <p className="rpg-resource-balance">{balance.quantity} {balance.name}</p>
      {data.availability === 'authored' ? <p className="xp-footnote">The scenario’s own rules are in use. This balance is read-only.</p> : balance.quantity > 0 &&
        <form className="rpg-inline-attempt" onSubmit={(event) => { event.preventDefault(); void submit({ operation: 'spend', amount: Number(amount) }) }}>
          <label>Amount to spend<input className="field" type="number" min={1} max={balance.quantity} step={1} value={amount} onChange={(event) => setAmount(event.target.value)} required disabled={blocked} /></label>
          <button className="btn" type="submit" disabled={blocked || !amount}>Spend</button>
        </form>}
    </> : data.availability === 'available' && (open && source ?
      <form className="rpg-inline-attempt" onSubmit={(event) => {
        event.preventDefault()
        void submit({ operation: 'initialize', name: name.trim(), quantity: Number(quantity), source: { ...source.source, quote } })
      }}>
        <p className="xp-footnote">Choose one resource mentioned in the story. You decide its starting amount.</p>
        <label>Source<select className="field" value={source.key} onChange={(event) => { chooseSource(event.target.value); setQuote('') }} disabled={blocked}>{sources.map((item) => <option value={item.key} key={item.key}>{item.label}</option>)}</select></label>
        <details><summary>Read source</summary><div className="rpg-source-text" tabIndex={0}>{source.text}</div></details>
        <label>Quote from story<textarea className="field" value={quote} onChange={(event) => setQuote(event.target.value)} maxLength={600} rows={2} required disabled={blocked} /></label>
        <label>Resource name<input className="field" value={name} onChange={(event) => setName(event.target.value)} maxLength={80} required disabled={blocked} /></label>
        <label>Starting amount<input className="field" type="number" min={0} max={1_000_000} step={1} value={quantity} onChange={(event) => setQuantity(event.target.value)} required disabled={blocked} /></label>
        <button className="btn-primary" type="submit" disabled={blocked || !name.trim() || !quote.trim() || !quantity}>Confirm starting amount</button>
        <button className="xp-link" type="button" onClick={() => { setOpen(false); setFailure(null) }} disabled={pending}>Cancel</button>
      </form> : sources.length > 0 ? <button className="btn" type="button" disabled={blocked} onClick={() => setOpen(true)}>Set up a resource</button> : <p className="xp-footnote">Add a passage or description that names a resource first.</p>)}
    {!stale && failure && <p role="alert">{failure.text}</p>}
  </section>
}
