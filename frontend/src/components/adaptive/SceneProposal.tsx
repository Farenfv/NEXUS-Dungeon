import { useEffect, useRef, useState } from 'react'
import { requestManuscriptProposal, type ManuscriptProposalInput } from '../../api'

const SCENE_LIMIT = 6000

type Props = {
  adventureId: string
  headId: string
  sceneId: string
  savedText: string
  source: string
  dirty: boolean
  disabled: boolean
  onUse: (text: string) => void
}

export function SceneProposal({ adventureId, headId, sceneId, savedText, source, dirty, disabled, onUse }: Props) {
  const [direction, setDirection] = useState('')
  const [pending, setPending] = useState(false)
  const [result, setResult] = useState<{ text: string; source: string; direction: string } | null>(null)
  const [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])

  const tooLong = Math.max(source.length, savedText.length) > SCENE_LIMIT
  const stale = result !== null && (source !== result.source || direction !== result.direction)
  const canRequest = !disabled && !pending && !tooLong && Boolean(source.trim())

  async function propose(mode: ManuscriptProposalInput['mode']) {
    if (!canRequest || request.current) return
    const controller = new AbortController()
    request.current = controller
    setPending(true)
    setError('')
    setResult(null)
    try {
      const text = await requestManuscriptProposal(adventureId, {
        head_id: headId, scene_id: sceneId, saved_text: savedText, source, direction, mode,
      }, controller.signal)
      if (!controller.signal.aborted) setResult({ text, source, direction })
    } catch (error) {
      if (!controller.signal.aborted) setError((error as Error).message)
    } finally {
      if (request.current === controller && !controller.signal.aborted) {
        request.current = null
        setPending(false)
      }
    }
  }

  function cancel() {
    request.current?.abort()
    request.current = null
    setPending(false)
  }

  function useProposal() {
    if (!result || disabled || stale || (dirty && !window.confirm('Replace the unsaved scene text with this proposal? The saved scene will not change.'))) return
    onUse(result.text)
    setResult(null)
  }

  return <section className="manuscript-proposal" aria-label="AI writing proposal">
    <div className="manuscript-proposal-body">
      <p className="adaptive-note">Work on this scene. Proposals aren’t saved until you use them and save the scene.</p>
      <label className="manuscript-field">Writing direction (optional)
        <input className="field" value={direction} maxLength={600} placeholder="e.g. Keep the quiet mood and vary the rhythm" onChange={(event) => setDirection(event.target.value)} />
      </label>
      {tooLong && <p className="adaptive-note">Proposals support scenes up to 6,000 characters. You can still edit this scene by hand.</p>}
      <div className="manuscript-actions">
        <button className="btn" type="button" disabled={!canRequest} onClick={() => void propose('revise')}>Propose revision</button>
        <button className="btn" type="button" disabled={!canRequest} onClick={() => void propose('expand')}>Propose expansion</button>
        {pending && <button className="btn" type="button" onClick={cancel}>Cancel proposal</button>}
      </div>
      {pending && <p className="adaptive-note" role="status">Preparing proposal… You can keep editing.</p>}
      {error && <p role="alert">{error}</p>}
      {result && <>
        <label className="manuscript-field">Proposal (not saved)
          <textarea className="field" value={result.text} readOnly />
        </label>
        <p className="adaptive-note" role="status">{stale ? 'The draft or writing direction changed after this request.' : 'Review the alternate text. Using it changes this draft only; Save scene is separate.'}</p>
        <div className="manuscript-actions">
          <button className="btn" type="button" disabled={disabled || stale} onClick={useProposal}>Use as scene draft</button>
          <button className="btn" type="button" onClick={() => setResult(null)}>Discard proposal</button>
        </div>
      </>}
    </div>
  </section>
}
