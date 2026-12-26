import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { type BranchCanon, api } from '../api'
import { Modal } from './ScenarioBrowser'

export function CorrectCanonSheet({ adventureId, target, onClose, onSaved }: {
  adventureId: string
  target: { headId: string; passageId: string; selected: string; excerpt: string }
  onClose: () => void
  onSaved: () => void
}) {
  const [fact, setFact] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const busy = useRef(false)
  const fieldId = useId()
  const formId = useId()
  return (
    <Modal title="Correct canon" onClose={() => { if (!busy.current) onClose() }} footer={
      <>
        <button className="btn" disabled={saving} onClick={onClose}>Cancel</button>
        <button type="submit" form={formId} className="btn-primary" disabled={saving || !fact.trim()}>
          {saving ? 'Saving…' : 'Save correction'}
        </button>
      </>
    }>
      <form id={formId} className="space-y-3" onSubmit={async (event) => {
        event.preventDefault()
        if (!fact.trim() || busy.current) return
        busy.current = true
        setSaving(true)
        setError('')
        try {
          await api.addCanon(adventureId, { head_id: target.headId, passage_id: target.passageId,
            selected_text: target.selected, text: fact.trim() })
          onSaved()
        } catch (e) {
          setError((e as Error).message)
          busy.current = false
          setSaving(false)
        }
      }}>
        <p className="text-sm text-gray-400">Set the fact the narrator should use on this branch and its next retry. This won’t rewrite the passage.</p>
        <blockquote className="border-l border-gray-600 pl-3 text-sm text-gray-300 whitespace-pre-wrap break-words max-h-32 overflow-auto">{target.excerpt}</blockquote>
        <label className="block text-sm" htmlFor={fieldId}>What is true in this branch?</label>
        <textarea id={fieldId} className="field min-h-24" maxLength={480} value={fact}
          disabled={saving} placeholder="Ash, not Mira, is carrying the cobalt key." onChange={(e) => setFact(e.target.value)} />
        {error && <p className="text-sm text-red-400" role="alert">{error}</p>}
      </form>
    </Modal>
  )
}

export function BranchCanonPanel({ adventureId, version, onChanged }: {
  adventureId: string; version: number; onChanged: () => void
}) {
  const [loaded, setLoaded] = useState<{ version: number; canon: BranchCanon } | null>(null)
  const current = loaded?.version === version ? loaded.canon : null
  const [removing, setRemoving] = useState<string | null>(null)
  const [error, setError] = useState('')
  const epoch = useRef(0)
  const load = useCallback(async () => {
    const id = ++epoch.current
    try {
      const result = await api.canon(adventureId)
      if (id === epoch.current) {
        setLoaded({ version, canon: result })
        setError('')
      }
    } catch (e) {
      if (id === epoch.current) setError((e as Error).message)
    }
  }, [adventureId, version])
  useEffect(() => {
    const requests = epoch
    const fetchTimer = window.setTimeout(() => { void load() }, 0)
    return () => { window.clearTimeout(fetchTimer); requests.current++ }
  }, [load])

  return <section className="space-y-2" aria-label="Canon corrections">
    <h3 className="text-sm font-semibold">Canon corrections</h3>
    <p className="text-xs text-gray-400">These player-confirmed facts take priority over older narration and automatic memory. Open a passage’s actions to add one.</p>
    {error && <p role="alert" className="text-sm text-red-400">{error}</p>}
    {current?.corrections.length === 0 && <p className="text-sm text-gray-400">No corrections on this branch.</p>}
    {current && current.corrections.length > 0 && <ul className="space-y-2">
      {[...current.corrections].reverse().map((item) => <li key={item.id} className="rounded border border-gray-700 p-3 space-y-2">
        <p className="text-sm whitespace-pre-wrap break-words">{item.text}</p>
        {item.excerpt && <details className="text-xs text-gray-400"><summary>Passage excerpt</summary>
          <blockquote className="mt-1 whitespace-pre-wrap break-words">{item.excerpt}</blockquote></details>}
        <button className="btn" disabled={removing !== null} onClick={async () => {
          if (!current.head_id || !window.confirm('Remove this correction from the branch and any continuations that inherited it?')) return
          setRemoving(item.id)
          try {
            await api.removeCanon(adventureId, item.id, current.head_id)
            await load()
            onChanged()
          } catch (e) {
            setError((e as Error).message)
          } finally {
            setRemoving(null)
          }
        }}>{removing === item.id ? 'Removing…' : 'Remove correction'}</button>
      </li>)}
    </ul>}
  </section>
}
