import { useEffect, useMemo, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { type AidAuthorization, type AidDraft, EMPTY_AID_DRAFT, api, findPlaceholders } from '../api'
import { fillPlaceholders, placeholderLabel } from '../placeholders'
import { useSettings } from '../settingsStore'
import FileButton from './FileButton'
import { Modal } from './ScenarioBrowser'
import AidDiagnostics from './AidDiagnostics'

type Step = 'sources' | 'review' | 'play'
const STEPS: { id: Step; label: string }[] = [
  { id: 'sources', label: '1 · Files' },
  { id: 'review', label: '2 · Review' },
  { id: 'play', label: '3 · Play' },
]
const AUTH_LABEL: Record<AidAuthorization, string> = {
  own: 'This is my own scenario or adventure (I exported it from my account).',
  creator: 'The creator distributed it for use outside AI Dungeon (package, license or public statement).',
  permission: 'I have the creator’s written permission.',
}



type Props = {
  onClose: () => void
  onStarted: (adventureId: string) => void
  onSaved?: () => void
  initialSourceUrl?: string
}

export default function AidWizard({ onClose, onStarted, onSaved, initialSourceUrl = '' }: Props) {
  const [step, setStep] = useState<Step>('sources')
  const [draft, setDraft] = useState<AidDraft>({ ...EMPTY_AID_DRAFT, source_url: initialSourceUrl })
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [auth, setAuth] = useState<AidAuthorization | null>('own') // personal imports: no separate permission step
  const [option, setOption] = useState<number | null>(null)
  const [values, setValues] = useState<Record<string, string>>({})
  const [keepHistory, setKeepHistory] = useState(true)
  const [instrMode, setInstrMode] = useState<'add' | 'replace'>('add')
  const [models, setModels] = useState<string[]>([])
  const [model, setModel] = useState('')
  const [saved, setSaved] = useState<string | null>(null)
  const [openCard, setOpenCard] = useState<number | null>(null)
  const { settings } = useSettings()

  useEffect(() => {
    let alive = true
    api
      .models()
      .then((m) => alive && setModels(m.models))
      .catch(() => alive && setModels([]))
    return () => {
      alive = false
    }
  }, [])

  const set = <K extends keyof AidDraft>(k: K, v: AidDraft[K]) => setDraft((d) => ({ ...d, [k]: v }))
  const blocked = draft.issues.find((i) => i.severity === 'blocked')
  const placeholders = useMemo(
    () =>
      findPlaceholders(
        option !== null && draft.options[option] ? draft.options[option].prompt : draft.opening,
        draft.plot_essentials,
        draft.authors_note,
        draft.instructions,
        ...draft.story_cards.filter((c) => c.include).map((c) => `${c.title} ${c.keys} ${c.value}`),
      ),
    [draft, option],
  )
  const hasContent = Boolean(draft.opening.trim() || draft.plot_essentials.trim() || draft.story_cards.length || draft.options.length || draft.history.length)
  const usingHistory = keepHistory && draft.history.length > 0 && draft.options.length === 0
  const openingPreview = fillPlaceholders(option !== null && draft.options[option] ? draft.options[option].prompt : draft.opening, values)
  const defaultModel = settings?.default_model || ''

  async function addFile(f: File) {
    setBusy('parse')
    setError(null)
    try {
      const d = await api.aidParse(f, draft)
      setDraft(d)
      if (d.external_use && !auth) setAuth('creator')
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  async function go(next: Step) {
    setError(null)
    if (step === 'review' || step === 'sources') {
      try {
        setDraft(await api.aidReview(draft))
      } catch (e) {
        setError((e as Error).message)
        return
      }
    }
    setStep(next)
  }

  async function save(play: boolean) {
    if (!auth) return
    setBusy(play ? 'play' : 'save')
    setError(null)
    try {
      const r = await api.aidSave({
        draft,
        authorization: auth,
        option_index: option,
        play,
        values,
        keep_history: keepHistory,
        instructions_mode: instrMode,
        model: model || defaultModel,
      })
      onSaved?.()
      if (r.adventure) onStarted(r.adventure.id)
      else setSaved(r.scenario.title)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const canNext: Record<Step, boolean> = {
    sources: hasContent || Boolean(draft.files.length),
    review: hasContent && !blocked && (draft.options.length === 0 || option !== null),
    play: true,
  }
  const order = STEPS.map((s) => s.id)
  const idx = order.indexOf(step)

  return (
    <Modal testId="aid-wizard" title="AI Dungeon scenario import" onClose={onClose} wide footer={
        <div className="nx-sheet-actions">
          {idx > 0 && (
            <button className="btn" onClick={() => setStep(order[idx - 1])}>
              ← Back
            </button>
          )}
          <span className="flex-1" />
          {step !== 'play' ? (
            <button className="btn-primary" disabled={!canNext[step] || Boolean(busy)} onClick={() => go(order[idx + 1])}>
              Next →
            </button>
          ) : (
            <>
              <button className="btn" disabled={Boolean(busy) || !auth} onClick={() => save(false)}>
                {busy === 'save' ? 'Saving…' : 'Save scenario'}
              </button>
              <button className="btn-primary" disabled={Boolean(busy) || !auth} onClick={() => save(true)}>
                {busy === 'play' ? 'Starting…' : '▶ Import & Play'}
              </button>
            </>
          )}
        </div>
    }>
      <div className="space-y-4 text-sm">
        <nav aria-label="Wizard steps" className="flex flex-wrap gap-1">
          {STEPS.map((s, i) => (
            <button
              key={s.id}
              className={`rounded px-2.5 py-1 text-xs ${step === s.id ? 'bg-purple-800 text-white' : i < idx ? 'bg-gray-800 text-gray-300' : 'text-gray-500'}`}
              aria-current={step === s.id ? 'step' : undefined}
              disabled={i > idx}
              onClick={() => setStep(s.id)}
            >
              {s.label}
            </button>
          ))}
        </nav>

        {step === 'sources' && (
          <section className="space-y-3">
            <p className="text-gray-300">
              Add the parts of the scenario you have — any mix, one file at a time. Everything stays on this PC; nothing is fetched from AI Dungeon.
            </p>
            <ul className="text-xs text-gray-400 list-disc pl-5 space-y-1">
              <li>
                <b className="text-gray-300">Story Cards JSON</b> — AI Dungeon: Scenario/Adventure editor → Details → Export Story Cards.
              </li>
              <li>
                <b className="text-gray-300">Adventure .zip</b> — AI Dungeon’s “Download Adventure”, or an AIDungeon_Exporter folder zipped up.
              </li>
              <li>
                <b className="text-gray-300">Scenario / adventure JSON</b> from your own exports, or a creator’s <b className="text-gray-300">NEXUS scenario package</b>{' '}
                (.zip with manifest.json).
              </li>
              <li>
                <b className="text-gray-300">Text files</b> (prompt, plot essentials, author’s note, instructions) — or skip files and paste them in the next step.
              </li>
            </ul>
            <div className="flex flex-wrap items-center gap-2">
              <FileButton
                label={busy === 'parse' ? 'Reading…' : '⇪ Add file…'}
                accept=".zip,.json,.txt,.md,.js,.png,.jpg,.jpeg,.webp"
                className="btn-primary"
                testId="aid-add-file"
                onFile={addFile}
              />
              <button className="btn" onClick={() => go('review')}>
                Skip — I’ll paste the text
              </button>
            </div>
            {draft.files.length > 0 && (
              <div className="rounded border border-gray-800 p-3 space-y-1" data-testid="aid-summary">
                <div className="text-xs text-gray-500">Read so far: {draft.files.join(', ')}</div>
                <div className="text-xs text-gray-300">
                  {[
                    draft.title && `“${draft.title}”`,
                    draft.opening && 'opening prompt',
                    draft.plot_essentials && 'plot essentials',
                    draft.authors_note && 'author’s note',
                    draft.instructions && 'AI instructions',
                    draft.story_cards.length && `${draft.story_cards.length} story cards`,
                    draft.options.length && `${draft.options.length} options`,
                    draft.history.length && `${draft.history.length} story turns`,
                    draft.scripts.length && `${draft.scripts.length} scripts (won’t run)`,
                    draft.cover_b64 && 'cover image',
                  ]
                    .filter(Boolean)
                    .join(' · ')}
                </div>
              </div>
            )}
          </section>
        )}

        {step === 'review' && (
          <section className="space-y-4" data-testid="aid-review">
            <AidDiagnostics issues={draft.issues} testId="aid-issues" />
            {draft.scripts.length > 0 && (
              <div className="rounded border border-gray-800 p-3">
                <h4 className="label">Scripts found — never executed</h4>
                <p className="mb-1 text-xs text-gray-400">Text hints only; they do not show what the script actually does.</p>
                <table className="w-full text-xs">
                  <tbody>
                    {draft.scripts.map((s) => (
                      <tr key={s.name} className="border-t border-gray-800">
                        <td className="py-1 pr-2 font-mono text-gray-300">{s.name}</td>
                        <td className="py-1 pr-2 text-gray-500 whitespace-nowrap">{s.size.toLocaleString()} chars</td>
                        <td className="py-1 text-gray-400">{s.features.join(', ') || 'purpose unclear'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <div className="grid gap-3 md:grid-cols-[1fr_160px]">
              <div className="space-y-2">
                <Field label="Title">
                  <input className="field" value={draft.title} onChange={(e) => set('title', e.target.value)} />
                </Field>
                <Field label="Description (shown in your scenario list)">
                  <input className="field" value={draft.description} onChange={(e) => set('description', e.target.value)} />
                </Field>
              </div>
              {draft.cover_b64 && <img src={`data:image/png;base64,${draft.cover_b64}`} alt="Cover" className="w-40 rounded border border-gray-800" />}
            </div>
            {draft.options.length > 0 && (
              <fieldset className="rounded border border-purple-900 p-3 space-y-1">
                <legend className="label px-1">Choose an option (multiple-choice scenario)</legend>
                {draft.options.map((o, i) => (
                  <label key={i} className="flex items-start gap-2 text-xs text-gray-300">
                    <input type="radio" name="aid-option" className="accent-purple-500 mt-0.5" checked={option === i} onChange={() => setOption(i)} />
                    <span>
                      <b>{o.title || `Option ${i + 1}`}</b> <span className="text-gray-500">— {o.prompt.slice(0, 140)}</span>
                    </span>
                  </label>
                ))}
              </fieldset>
            )}
            <Field label="Opening prompt">
              <textarea className="field h-28 font-serif" value={draft.opening} onChange={(e) => set('opening', e.target.value)} />
            </Field>
            <Field label="Plot essentials (always in the AI’s context)">
              <textarea className="field h-20" value={draft.plot_essentials} onChange={(e) => set('plot_essentials', e.target.value)} />
            </Field>
            <Field label="Author’s note (style and tone)">
              <textarea className="field h-14" value={draft.authors_note} onChange={(e) => set('authors_note', e.target.value)} />
            </Field>
            <Field label="AI instructions">
              <textarea className="field h-20" value={draft.instructions} onChange={(e) => set('instructions', e.target.value)} />
            </Field>
            <div className="-mt-1">
              {draft.instructions.trim() && (
                <div className="flex gap-4 text-xs text-gray-400 mt-1">
                  <label className="flex items-center gap-1">
                    <input type="radio" className="accent-purple-500" checked={instrMode === 'add'} onChange={() => setInstrMode('add')} />
                    Add to NEXUS’s narrator instructions (recommended for local models)
                  </label>
                  <label className="flex items-center gap-1">
                    <input type="radio" className="accent-purple-500" checked={instrMode === 'replace'} onChange={() => setInstrMode('replace')} />
                    Replace them
                  </label>
                </div>
              )}
              <p className="text-[11px] text-gray-500 mt-1">NEXUS’s content rules are always added, whatever these instructions say.</p>
            </div>
            <Field label="Tags">
              <input className="field" value={draft.tags} onChange={(e) => set('tags', e.target.value)} />
            </Field>
            <div>
              <h4 className="label">
                Story cards ({draft.story_cards.filter((c) => c.include).length} of {draft.story_cards.length} included)
              </h4>
              {draft.story_cards.length === 0 && <p className="text-xs text-gray-500">None — add a Story Cards JSON in step 1 if the scenario has them.</p>}
              <ul className="space-y-1 max-h-72 overflow-y-auto">
                {draft.story_cards.map((c, i) => (
                  <li key={i} className={`rounded border border-gray-800 px-2 py-1.5 ${c.include ? '' : 'opacity-50'}`}>
                    <div className="flex items-center gap-2 text-xs">
                      <input
                        type="checkbox"
                        className="accent-purple-500"
                        aria-label={`Include story card ${c.title || c.keys}`}
                        checked={c.include}
                        onChange={(e) => set('story_cards', draft.story_cards.map((x, j) => (j === i ? { ...x, include: e.target.checked } : x)))}
                      />
                      <span className="font-medium text-gray-200">{c.title || c.keys.split(',')[0]}</span>
                      {c.type && <span className="rounded bg-gray-800 px-1 text-[10px] text-gray-400">{c.type}</span>}
                      <span className="text-gray-500 truncate">triggers: {c.keys || '—'}</span>
                      <button className="ml-auto text-gray-500 hover:text-gray-200" onClick={() => setOpenCard(openCard === i ? null : i)}>
                        {openCard === i ? 'close' : 'edit'}
                      </button>
                    </div>
                    {openCard === i && (
                      <div className="mt-2 space-y-1">
                        <input
                          className="field text-xs"
                          aria-label="Triggers"
                          value={c.keys}
                          onChange={(e) => set('story_cards', draft.story_cards.map((x, j) => (j === i ? { ...x, keys: e.target.value } : x)))}
                        />
                        <textarea
                          className="field h-20 text-xs"
                          aria-label="Entry"
                          value={c.value}
                          onChange={(e) => set('story_cards', draft.story_cards.map((x, j) => (j === i ? { ...x, value: e.target.value } : x)))}
                        />
                        {c.description && <p className="text-[11px] text-gray-500">Creator’s notes (not sent to the AI): {c.description}</p>}
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            </div>
            {draft.history.length > 0 && (
              <p className="text-xs text-gray-400">
                This export includes {draft.history.length} story turns — you can continue where it left off in step 4.
              </p>
            )}
          </section>
        )}

        {step === 'play' && (
          <details className="rounded border border-gray-800 p-2 text-sm" data-testid="aid-permission">
            <summary className="cursor-pointer text-gray-300">Source and credit (optional — defaults to “my own adventure”)</summary>
          <section className="space-y-3 pt-2">
            <p className="text-gray-300">Credit the creator if this isn’t your own adventure. This is saved with the scenario.</p>
            <div className="grid gap-2 md:grid-cols-2">
              <Field label="Creator">
                <input className="field" value={draft.creator} onChange={(e) => set('creator', e.target.value)} />
              </Field>
              <Field label="License">
                <input className="field" placeholder="e.g. CC BY-NC 4.0, or “personal use”" value={draft.license} onChange={(e) => set('license', e.target.value)} />
              </Field>
            </div>
            <Field label="Original link">
              <input
                className="field"
                placeholder="https://play.aidungeon.com/scenario/…"
                value={draft.source_url}
                onChange={(e) => set('source_url', e.target.value)}
              />
            </Field>
            <Field label="Permission note (where or how the creator allowed it)">
              <input className="field" value={draft.permission_note} onChange={(e) => set('permission_note', e.target.value)} />
            </Field>
            {draft.external_use && <p className="text-xs text-emerald-300">The package manifest says the creator allows external use.</p>}
            <fieldset className="space-y-1.5" aria-label="Authorization">
              <legend className="label">Authorization (required)</legend>
              {(Object.keys(AUTH_LABEL) as AidAuthorization[]).map((a) => (
                <label key={a} className="flex items-start gap-2 text-xs text-gray-300">
                  <input type="radio" name="aid-auth" className="accent-purple-500 mt-0.5" checked={auth === a} onChange={() => setAuth(a)} />
                  {AUTH_LABEL[a]}
                </label>
              ))}
            </fieldset>
            <p className="text-[11px] text-gray-500">
              Not sure? Don’t import it. Most published AI Dungeon scenarios are only licensed for play on AI Dungeon.
            </p>
          </section>
          </details>
        )}

        {step === 'play' && (
          <section className="space-y-3" data-testid="aid-play">
            {placeholders.length > 0 ? (
              <div className="space-y-2">
                <h4 className="label">Your character</h4>
                {placeholders.map((k) => (
                  <Field key={k} label={placeholderLabel(k)}>
                    <input
                      className="field"
                      aria-label={placeholderLabel(k)}
                      value={values[k] ?? ''}
                      onChange={(e) => setValues((v) => ({ ...v, [k]: e.target.value }))}
                    />
                  </Field>
                ))}
                <p className="text-[11px] text-gray-500">The saved scenario keeps the placeholders, so it asks again next time you play it.</p>
              </div>
            ) : (
              <p className="text-xs text-gray-500">No placeholders to fill in.</p>
            )}
            {draft.history.length > 0 && draft.options.length === 0 && (
              <label className="flex items-center gap-2 text-xs text-gray-300">
                <input type="checkbox" className="accent-purple-500" checked={keepHistory} onChange={(e) => setKeepHistory(e.target.checked)} />
                Continue where the exported adventure left off ({draft.history.length} turns)
              </label>
            )}
            <Field label="Story model">
              <select className="field w-72" value={model} onChange={(e) => setModel(e.target.value)} aria-label="Story model">
                <option value="">Default{defaultModel ? ` (${defaultModel})` : ''}</option>
                {models.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </Field>
            {!usingHistory && openingPreview && (
              <div>
                <h4 className="label">Opening preview</h4>
                <div className="prose-story text-gray-300 border-l-2 border-purple-800 pl-3 max-h-48 overflow-y-auto [&_p]:mb-2" data-testid="aid-opening-preview">
                  <ReactMarkdown>{openingPreview}</ReactMarkdown>
                </div>
              </div>
            )}
            {saved && (
              <p className="text-emerald-300 text-sm" role="status">
                Saved “{saved}” to your Scenarios.
              </p>
            )}
          </section>
        )}

        {error && (
          <div role="alert" className="text-sm text-red-400">
            {error}
          </div>
        )}


      </div>
    </Modal>
  )
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="label">{label}</span>
      {children}
    </label>
  )
}
