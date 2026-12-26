import { useCallback, useRef, useState } from 'react'
import { api, isPending, type Character, type ImageJob, type ImageProfile, type ImageSize } from '../api'
import { ImageRecipeDetails, ImageThumb } from './ImageView'
import { useSavedResource } from './adaptive/useSavedResource'

type Props = {
  images: ImageJob[]
  onCreate: (prompt: string, size?: ImageSize, profile?: ImageProfile) => Promise<void>
  onOpen: (job: ImageJob) => void
  /** Regenerated jobs are new saved images; the list reloads from the server. */
  onChanged?: () => unknown
  onJump?: (messageId: string) => void
  adventureId?: string
}

type Filter = 'all' | ImageJob['kind']
const KIND_LABEL: Record<ImageJob['kind'], string> = { portrait: 'Portrait', scene: 'Scene', custom: 'Direct prompt' }
const FILTERS: { id: Filter; label: string }[] = [{ id: 'all', label: 'All' }, { id: 'portrait', label: 'Portraits' }, { id: 'scene', label: 'Scenes' }, { id: 'custom', label: 'Direct prompts' }]
const STATUS_LABEL: Record<ImageJob['status'], string> = { queued: 'Queued', prompting: 'Writing prompt', waiting_gpu: 'Waiting for GPU', rendering: 'Rendering', done: 'Ready', error: 'Failed' }

export default function GalleryTab({ images, onCreate, onOpen, onChanged, onJump, adventureId }: Props) {
  const { data: catalog } = useSavedResource(api.imageProfiles)
  const id = adventureId ?? images[0]?.adventure_id
  const loadCast = useCallback((signal: AbortSignal) => id ? api.characters(id, signal) : Promise.resolve([] as Character[]), [id])
  const { data: cast } = useSavedResource(loadCast)
  const names = new Map((cast ?? []).map((c) => [c.id, c.name]))
  const [filter, setFilter] = useState<Filter>('all')
  const [regenerating, setRegenerating] = useState<string | null>(null)
  const counts = { all: images.length, portrait: 0, scene: 0, custom: 0 } as Record<Filter, number>
  for (const job of images) counts[job.kind] += 1
  const shown = filter === 'all' ? images : images.filter((job) => job.kind === filter)
  const pending = images.filter(isPending).length
  async function regenerate(job: ImageJob, newPrompt: boolean) {
    if (regenerating) return
    setRegenerating(job.id)
    setError('')
    try {
      await api.retryImage(job.id, newPrompt)
      await onChanged?.()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setRegenerating(null)
    }
  }
  const [prompt, setPrompt] = useState('')
  const [size, setSize] = useState<ImageSize | ''>('')
  const [profile, setProfile] = useState<ImageProfile>('auto')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const promptRef = useRef<HTMLTextAreaElement | null>(null)
  return (
    <div className="space-y-4">
      <section className="gallery-prompt space-y-2" aria-labelledby="gallery-prompt-heading">
        <h3 id="gallery-prompt-heading" className="gallery-heading">Picture your world</h3>
        <label className="label" htmlFor="gallery-prompt">Direct image prompt</label>
        <p className="text-xs text-gray-400">Describe a landscape, character, object or scene. This skips story-model prompt writing; your configured art style is appended. Rendering uses the PC GPU and may pause narration.</p>
        {error && <p role="alert" className="text-sm text-red-300">{error}</p>}
        <textarea
          ref={promptRef}
          id="gallery-prompt"
          aria-label="Image prompt"
          className="field h-20"
          placeholder="Describe any image — or leave empty and use 🖼 Illustrate in the story to picture the current scene."
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
        />
        {catalog && <label className="block">
          <span className="label">Workflow</span>
          <select aria-label="Workflow" className="field" value={profile} onChange={(e) => setProfile(e.target.value as ImageProfile)}>
            <option value="auto">Auto (Standard for direct prompts)</option>
            {catalog.profiles.map((option) => <option key={option.id} value={option.id}>{option.label}</option>)}
          </select>
          <span className="text-xs text-gray-400">{catalog.profiles.find((option) => option.id === profile)?.description}</span>
        </label>}
        <div className="flex gap-2 items-end">
          <label className="block min-w-0"><span className="label">Image shape</span>
          <select aria-label="Image shape" className="field w-36" value={catalog ? size : size || 'landscape'} onChange={(e) => setSize(e.target.value as ImageSize | '')}>
            {catalog && <option value="">Workflow default</option>}
            <option value="landscape">Landscape</option>
            <option value="portrait">Portrait</option>
            <option value="square">Square</option>
          </select>
          </label>
          <button
            className="btn-primary text-xs ml-auto"
            disabled={busy || !prompt.trim()}
            onClick={async () => {
              setBusy(true)
              setError('')
              try {
                await onCreate(prompt, size || undefined, catalog && profile !== 'auto' ? profile : undefined)
                setPrompt('')
              } catch (e) {
                setError((e as Error).message)
              } finally {
                setBusy(false)
              }
            }}
          >
            {busy ? 'Requesting…' : 'Generate'}
          </button>
        </div>
      </section>
      <section aria-labelledby="gallery-heading" className="gallery-collection">
        <div className="gallery-collection-head">
          <h3 id="gallery-heading" className="gallery-heading">Gallery <span className="text-sm text-gray-500">({images.length})</span></h3>
          {pending > 0 && <span className="gallery-pending">{pending} in progress</span>}
        </div>
        {images.length > 0 && <div className="gallery-filters" role="group" aria-label="Show images">
          {FILTERS.filter((f) => f.id === 'all' || counts[f.id]).map((f) => <button key={f.id} type="button" aria-pressed={filter === f.id} onClick={() => setFilter(f.id)}>
            {f.label}<span>{counts[f.id]}</span>
          </button>)}
        </div>}
        {images.length === 0 && <div className="gallery-empty"><p>No images yet.</p><p className="text-xs mt-2">Illustrate a passage, create a character portrait, or write your own prompt above.</p></div>}
        <div className="gallery-grid">
          {shown.map((j) => (
            <div key={j.id} className="gallery-card space-y-1" data-kind={j.kind}>
              <ImageThumb job={j} onOpen={onOpen} className="w-full" />
              <div className="gallery-card-meta">
                <span className="gallery-kind">{KIND_LABEL[j.kind]}</span>
                <span className="gallery-status" data-status={j.status}>{STATUS_LABEL[j.status] ?? j.status}</span>
              </div>
              {j.kind === 'portrait' && j.character_id && names.get(j.character_id) && <p className="gallery-subject">{names.get(j.character_id)}</p>}
              {j.message_id && onJump && <button type="button" className="gallery-link" onClick={() => onJump(j.message_id!)}>Show its passage</button>}
              <details className="text-xs text-gray-400 break-words">
                <summary className="cursor-pointer flex items-center">Prompt details</summary>
                <p className="whitespace-pre-wrap py-2">{j.prompt || j.user_prompt || 'The generated prompt will appear after prompt writing.'}</p>
                {(j.prompt || j.user_prompt) && <button className="btn whitespace-normal" onClick={() => { setPrompt(j.prompt || j.user_prompt); setSize(j.width === j.height ? 'square' : j.width > j.height ? 'landscape' : 'portrait'); setError(''); promptRef.current?.focus(); promptRef.current?.scrollIntoView({ block: 'center' }) }}>Edit as new image</button>}
                {!isPending(j) && <div className="gallery-regenerate">
                  <button type="button" className="btn whitespace-normal" disabled={Boolean(regenerating)} title="Render again with the same prompt and a new seed (uses the GPU)" onClick={() => { void regenerate(j, false) }}>{regenerating === j.id ? 'Requesting…' : 'Render again'}</button>
                  {j.kind !== 'custom' && <button type="button" className="btn whitespace-normal" disabled={Boolean(regenerating)} title="Write a fresh prompt from the story, then render (uses the story model and GPU)" onClick={() => { void regenerate(j, true) }}>Fresh prompt from story</button>}
                </div>}
                <p className="py-1"><ImageRecipeDetails job={j} /> · {j.status}</p>
              </details>
            </div>
          ))}
        </div>
      </section>
    </div>
  )
}
