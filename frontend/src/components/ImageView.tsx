import { useEffect, useRef, useState } from 'react'
import { type ImageJob, imageUrl, isPending } from '../api'
import { useSettings } from '../settingsStore'

const STATUS_TEXT: Record<string, string> = {
  queued: 'Queued…',
  prompting: 'Writing the image prompt…',
  waiting_gpu: 'Waiting for the GPU…',
  rendering: 'Rendering image…',
}

export function ImageRecipeDetails({ job }: { job: ImageJob & { steps?: number } }) {
  return <>{job.width} × {job.height}{job.steps != null ? ` · ${job.steps} steps` : ''}</>
}

/** A thumbnail for a job in any state: placeholder while pending, error
 * card on failure, blurred-until-clicked for explicit images. */
export function ImageThumb({
  job,
  className = '',
  onOpen,
}: {
  job: ImageJob
  className?: string
  onOpen?: (job: ImageJob) => void
}) {
  const blurSetting = useSettings((s) => s.settings?.blur_explicit ?? true)
  const [revealed, setRevealed] = useState(false)
  const aspect = { aspectRatio: `${job.width} / ${job.height}` }

  if (isPending(job)) {
    return (
      <div
        role="status" aria-live="polite"
        style={aspect}
        className={`illustration-thumb rounded border border-gray-800 bg-gray-900/70 flex flex-col items-center justify-center gap-2 text-xs text-gray-400 ${className}`}
      >
        <div className="image-spinner w-5 h-5 rounded-full border-2 border-purple-500 border-t-transparent animate-spin" aria-hidden="true" />
        {STATUS_TEXT[job.status] ?? job.status}
      </div>
    )
  }
  if (job.status === 'error') {
    return (
      <div role="status" style={aspect} className={`illustration-thumb image-error p-3 text-xs overflow-auto ${className}`}>
        Image failed: {job.error}
      </div>
    )
  }
  const blurred = job.nsfw && blurSetting && !revealed
  return (
    <button
      type="button"
      className={`illustration-thumb relative block overflow-hidden rounded border border-gray-800 ${className}`}
      style={aspect}
      onClick={() => (blurred ? setRevealed(true) : onOpen?.(job))}
      title={blurred ? 'Explicit image — click to reveal' : job.prompt}
      aria-label={blurred ? 'Explicit image — click to reveal' : `Open illustration: ${job.prompt || job.user_prompt || job.kind}`}
    >
      <img src={imageUrl(job.id)} alt={blurred ? 'Hidden explicit illustration' : job.prompt || job.user_prompt || 'Story illustration'} loading="lazy" className={`w-full h-full object-cover ${blurred ? 'blur-2xl scale-110' : ''}`} />
      {blurred && <span className="absolute inset-0 flex items-center justify-center text-xs text-white/90 bg-black/30">18+ · click to reveal</span>}
    </button>
  )
}

export function Lightbox({
  job,
  onClose,
  onRetry,
  onDelete,
}: {
  job: ImageJob
  onClose: () => void
  onRetry?: (newPrompt: boolean) => void | Promise<void>
  onDelete?: () => void | Promise<void>
}) {
  const dialogRef = useRef<HTMLDialogElement | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    const dialog = dialogRef.current
    const previous = document.activeElement as HTMLElement | null
    dialog?.showModal()
    return () => {
      dialog?.close()
      if (previous?.isConnected) previous.focus()
    }
  }, [])
  async function perform(action: () => void | Promise<void>) {
    setBusy(true)
    setError('')
    try { await action() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <dialog ref={dialogRef} className="illustration-lightbox" aria-labelledby="illustration-title" onCancel={(e) => { e.preventDefault(); onClose() }} onClick={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className="lightbox-frame">
        <header className="lightbox-header">
          <h2 id="illustration-title">Story illustration</h2>
          <button className="btn" onClick={onClose} autoFocus aria-label="Close illustration">Close (Esc)</button>
        </header>
        <img src={imageUrl(job.id)} alt={job.prompt || job.user_prompt || 'Story illustration'} className="lightbox-image" />
        <div className="lightbox-footer space-y-2">
          <details>
            <summary>Image prompt & details</summary>
            <p className="pb-2">{job.prompt || job.user_prompt || 'No prompt recorded.'}</p>
            <p className="pb-2"><ImageRecipeDetails job={job} /> · seed {job.seed}{job.seconds != null ? ` · ${job.seconds}s` : ''}</p>
          </details>
          {error && <p role="alert">{error}</p>}
          <div className="lightbox-actions">
            <a className="btn" href={imageUrl(job.id)} download={`nexus-${job.id}.png`}>⤓ Save</a>
            {onRetry && <>
              <button className="btn" disabled={busy} onClick={() => perform(() => onRetry(false))}>⟳ Same prompt, new seed</button>
              <button className="btn" disabled={busy} onClick={() => perform(() => onRetry(true))}>✎ New prompt from the story</button>
            </>}
            {onDelete && <button className="btn text-red-300" disabled={busy} onClick={() => perform(onDelete)}>🗑 Delete</button>}
          </div>
        </div>
      </div>
    </dialog>
  )
}
