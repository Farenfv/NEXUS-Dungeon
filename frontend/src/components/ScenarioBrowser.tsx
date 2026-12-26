import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import '../phone-browse.css'
import './adaptive/adaptive.css'
import ReactMarkdown from 'react-markdown'
import { type Adventure, type Experience, type Scenario, type ScenarioIn, api, coverUrl, findPlaceholders } from '../api'
import { fillMacros } from '../macros'
import { fillPlaceholders, placeholderLabel } from '../placeholders'
import AidWizard from './AidWizard'
import FileButton from './FileButton'
import ExperienceSelect from './adaptive/ExperienceSelect'
import Icon from './Icons'
import { ExperienceBadge, GeneratedCover } from './catalogUi'
import { EXPERIENCES, effectiveExperience, type ExperienceChoice } from './adaptive/experiences'

const EMPTY: ScenarioIn = {
  title: '',
  description: '',
  tags: '',
  opening: '',
  system_prompt: '',
  plot_essentials: '',
  authors_note: '',
  characters: [],
  world_entries: [],
}

export default function ScenarioBrowser({ onStarted }: { onStarted: (adventureId: string, adventure?: Adventure) => void }) {
  const [showAid, setShowAid] = useState(false)
  const [scenarios, setScenarios] = useState<Scenario[]>([])
  const [query, setQuery] = useState('')
  const [mode, setMode] = useState<Experience | 'all'>('all')
  const [selected, setSelected] = useState<Scenario | null>(null)
  const [editing, setEditing] = useState<{ id: string | null; data: ScenarioIn } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)

  async function load() {
    setLoading(true)
    setError(null)
    try {
      setScenarios(await api.scenarios())
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setLoading(false)
    }
  }
  useEffect(() => {
    let alive = true
    api
      .scenarios()
      .then((list) => alive && setScenarios(list))
      .catch((e) => alive && setError((e as Error).message))
      .finally(() => alive && setLoading(false))
    return () => {
      alive = false
    }
  }, [])

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase()
    return scenarios.filter(
      (s) =>
        (mode === 'all' || effectiveExperience(s) === mode) &&
        (!q || `${s.title} ${s.description} ${s.tags}`.toLowerCase().includes(q)),
    )
  }, [scenarios, query, mode])

  async function save() {
    if (!editing || saving) return
    setSaving(true)
    setError(null)
    try {
      if (editing.id) await api.updateScenario(editing.id, editing.data)
      else await api.createScenario(editing.data)
      setEditing(null)
      setSelected(null)
      await load()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setSaving(false)
    }
  }

  const counts = useMemo(() => {
    const out: Partial<Record<Experience, number>> = {}
    for (const s of scenarios) { const e = effectiveExperience(s); out[e] = (out[e] ?? 0) + 1 }
    return out
  }, [scenarios])

  return (
    <div className="nx-browse" data-testid="scenario-browser">
      <div className="nx-catalog">
        <header className="nx-catalog-heading catalog-heading-row">
          <div>
            <p className="nx-eyebrow">Your next chapter</p>
            <h2>Scenarios</h2>
            <p>Every story needs a beginning. Pick one to preview and play, or write your own.</p>
            <span className="nx-count" data-testid="scenario-count" aria-live="polite">{loading ? 'Loading scenarios…' : `${shown.length} scenario${shown.length === 1 ? '' : 's'}${shown.length !== scenarios.length ? ` of ${scenarios.length}` : ''}`}</span>
          </div>
          <div className="nx-catalog-actions">
            <FileButton
              label="Import character card"
              icon={<Icon name="upload" size={16} />}
              accept=".png,.json,image/png,application/json"
              title="Turn a SillyTavern character card (PNG or JSON, V1–V3) into a roleplay scenario"
              testId="import-card-scenario"
              onFile={async (f) => {
                setError(null)
                try {
                  const sc = await api.importCardScenario(f)
                  await load()
                  setSelected(sc)
                } catch (e) {
                  setError((e as Error).message)
                }
              }}
            />
            <button className="btn" onClick={() => setShowAid(true)} data-testid="open-aid-wizard">
              <Icon name="upload" size={16} />AI Dungeon scenario
            </button>
            <button className="btn-primary" onClick={() => { setError(null); setEditing({ id: null, data: { ...EMPTY } }) }}>
              <Icon name="plus" size={17} /><span className="sr-only">+ </span>New scenario
            </button>
          </div>
        </header>
        <div className="nx-search-controls catalog-toolbar" role="search" aria-label="Scenario catalog">
          <label className="nx-search"><Icon name="search" size={17} /><input className="field" type="search" placeholder="Search stories, settings, tags…" aria-label="Search scenarios" value={query} onChange={(e) => setQuery(e.target.value)} /></label>
        </div>
        <div className="catalog-chips" role="group" aria-label="Filter by experience">
          <button type="button" className="nx-chip" aria-pressed={mode === 'all'} onClick={() => setMode('all')}>All <span>{scenarios.length}</span></button>
          {(Object.keys(EXPERIENCES) as Experience[]).map((m) => (
            <button type="button" key={m} className="nx-chip home-chip" data-experience={m} aria-pressed={mode === m} onClick={() => setMode(m)}><i />{EXPERIENCES[m].label} <span>{counts[m] ?? 0}</span></button>
          ))}
        </div>
        {error && !editing && <div role="alert" className="nx-alert nx-feedback nx-feedback-error" data-tone="danger"><Icon name="alert" size={18} /><div className="nx-alert-body"><strong>Scenarios couldn’t load</strong>{error}</div><button className="btn btn-sm" disabled={loading} onClick={() => void load()}>Retry</button></div>}

        <div className="nx-scenario-grid" aria-busy={loading}>
          {shown.map((s) => {
            const exp = effectiveExperience(s)
            const tags = s.tags.split(',').map((t) => t.trim()).filter(Boolean)
            return (
              <button
                key={s.id}
                className={`nx-scenario-card ${s.has_cover ? 'has-cover' : ''}`}
                data-testid="scenario-card"
                data-experience={exp}
                onClick={() => setSelected(s)}
              >
                {s.has_cover ? <img src={coverUrl(s.id)} alt="" loading="lazy" className="scenario-card-cover" /> : <GeneratedCover title={s.title} experience={exp} className="scenario-card-cover" />}
                <span className="scenario-card-body">
                  <span className="scenario-card-badges"><ExperienceBadge experience={exp} />{!s.builtin && <span className="nx-badge" data-tone="success">Yours</span>}</span>
                  <h3 className="nx-card-title">{s.title}</h3>
                  <span className="scenario-card-text">{s.description || s.opening}</span>
                  {tags.length > 0 && <span className="scenario-card-tags">{tags.slice(0, 4).map((t) => <span key={t}>{t}</span>)}</span>}
                  <span className="nx-card-link">Preview & play <Icon name="arrow" size={14} /></span>
                </span>
              </button>
            )
          })}
          {loading && scenarios.length === 0 && Array.from({ length: 6 }).map((_, i) => <div key={i} className="nx-scenario-card scenario-skeleton" aria-hidden="true"><div className="nx-skeleton scenario-card-cover" /><div className="scenario-card-body"><div className="nx-skeleton" style={{ height: 14, width: '40%' }} /><div className="nx-skeleton" style={{ height: 18, width: '75%' }} /><div className="nx-skeleton" style={{ height: 12, width: '90%' }} /></div></div>)}
          {!loading && shown.length === 0 && <div className="nx-empty"><Icon name="layers" size={28} /><h3>{scenarios.length ? 'No scenarios match' : 'No scenarios yet'}</h3><p>{scenarios.length ? 'Try a different search or experience, or create your own beginning.' : 'Create your own beginning, import a character card, or find one in Discover.'}</p></div>}
        </div>
      </div>

      {selected && !editing && (
        <ScenarioDetail
          scenario={selected}
          onClose={() => setSelected(null)}
          onStart={async (title, values, experience) => {
            const adv = await api.startScenario(selected.id, title, values, experience)
            onStarted(adv.id, adv)
          }}
          onEdit={() => {
            const { id, builtin, created_at, has_cover, source, mode, effective_experience, recommended_experience, ...data } = selected
            void builtin
            void created_at
            void has_cover
            void source
            void effective_experience
            void recommended_experience
            setEditing({ id: selected.builtin ? null : id, data: selected.builtin ? { ...data, mode, title: `${data.title} (copy)` } : data })
          }}
          onDelete={async () => {
            if (!confirm(`Delete scenario "${selected.title}"?`)) return
            await api.deleteScenario(selected.id)
            setSelected(null)
            await load()
          }}
        />
      )}

      {showAid && (
        <AidWizard
          onClose={() => setShowAid(false)}
          onStarted={onStarted}
          onSaved={() => {
            void load()
          }}
        />
      )}

      {editing && (
        <Modal onClose={() => setEditing(null)} title={editing.id ? 'Edit scenario' : 'New scenario'} footer={
          <div className="nx-sheet-actions">
            <button className="btn" onClick={() => setEditing(null)}>
              Cancel
            </button>
            <button className="btn-primary" disabled={saving || !editing.data.title.trim()} onClick={save}>
              {saving ? 'Saving…' : 'Save scenario'}
            </button>
          </div>
        }>
          {error && <p role="alert" className="text-red-400 mb-3">{error}</p>}
          <ScenarioForm value={editing.data} recommendation={selected?.recommended_experience} onChange={(data) => setEditing({ ...editing, data })} />
        </Modal>
      )}
    </div>
  )
}

function ScenarioDetail({
  scenario,
  onClose,
  onStart,
  onEdit,
  onDelete,
}: {
  scenario: Scenario
  onClose: () => void
  onStart: (title?: string, values?: Record<string, string>, experience?: Experience | null) => Promise<void>
  onEdit: () => void
  onDelete: () => void
}) {
  const [title, setTitle] = useState(scenario.title)
  const [experience, setExperience] = useState<ExperienceChoice>('inherit')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [values, setValues] = useState<Record<string, string>>({})
  const placeholders = findPlaceholders(scenario.opening, scenario.plot_essentials, scenario.authors_note, scenario.system_prompt,
    ...scenario.world_entries.map((w) => w.content))
  // Preview the opening the way it will start: card placeholders filled in.
  const npc = scenario.characters.find((c) => !c.is_player && c.name.trim())?.name.trim() ?? 'the narrator'
  const player = scenario.characters.find((c) => c.is_player && c.name.trim())?.name.trim() ?? 'you'
  const opening = fillMacros(fillPlaceholders(scenario.opening, values), npc, player)
  return (
    <Modal onClose={onClose} title={scenario.title} wide className="scenario-detail-sheet" footer={
      <div className="nx-sheet-actions">
        {!scenario.builtin && (
          <button className="btn-danger" onClick={() => { void Promise.resolve(onDelete()).catch((e) => setError((e as Error).message)) }}>
            Delete
          </button>
        )}
        <button className="btn" onClick={onEdit}>
          {scenario.builtin ? 'Duplicate & edit' : 'Edit'}
        </button>
        <button
          className="btn-primary"
          disabled={busy}
          onClick={async () => {
            setBusy(true)
            try {
              await onStart(title, values, experience === 'inherit' ? undefined : experience === 'auto' ? null : experience)
            } catch (e) {
              setError((e as Error).message)
            } finally {
              setBusy(false)
            }
          }}
        >
          ▶ Play
        </button>
      </div>
    }>
      <div className="scenario-detail" data-experience={effectiveExperience(scenario)}>
        <aside className="scenario-detail-side">
          {scenario.has_cover ? <img src={coverUrl(scenario.id)} alt="" className="scenario-detail-cover" /> : <GeneratedCover title={scenario.title} experience={effectiveExperience(scenario)} className="scenario-detail-cover" caption />}
          <ExperienceBadge experience={effectiveExperience(scenario)} />
          {scenario.source?.url && (
            <p className="nx-help">
              Imported from{' '}
              <a className="text-purple-300 hover:underline" href={scenario.source.url} target="_blank" rel="noopener noreferrer">
                {scenario.source.provider === 'chub' ? 'Chub AI' : scenario.source.provider === 'risu' ? 'RisuRealm' : scenario.source.provider}
              </a>
              {scenario.source.creator && <> · by {scenario.source.creator}</>}
              {scenario.source.license && <> · {scenario.source.license}</>}
            </p>
          )}
          {scenario.source?.provider === 'aidungeon' && (
            <p className="nx-help">
              AI Dungeon scenario{scenario.source.creator && <> by {scenario.source.creator}</>}
              {scenario.source.license && <> · {scenario.source.license}</>}
              {scenario.source.url && (
                <>
                  {' · '}
                  <a className="text-purple-300 hover:underline" href={scenario.source.url} target="_blank" rel="noopener noreferrer">
                    original ↗
                  </a>
                </>
              )}
              {(scenario.source.scripts_ignored?.length ?? 0) > 0 && (
                <span className="block text-amber-300/80">{scenario.source.scripts_ignored!.length} script(s) from the original are not run in NEXUS.</span>
              )}
            </p>
          )}
          {scenario.characters.length > 0 && <div className="scenario-detail-list"><span className="label">Characters</span><p>{scenario.characters.map((c) => c.name).join(', ')}</p></div>}
          {scenario.world_entries.length > 0 && <div className="scenario-detail-list"><span className="label">World</span><p>{scenario.world_entries.map((w) => w.name).join(', ')}</p></div>}
        </aside>
        <div className="scenario-detail-main">
          {scenario.description && <p className="scenario-detail-description">{scenario.description}</p>}
          {opening && (
            <section className="scenario-detail-opening">
              <span className="label">Opening</span>
              <div className="prose-story [&_p]:mb-2 [&_p:last-child]:mb-0">
                <ReactMarkdown>{opening}</ReactMarkdown>
              </div>
            </section>
          )}
          {placeholders.length > 0 && (
            <div className="scenario-detail-start" data-testid="scenario-placeholders">
              <h4 className="label">Your character</h4>
              {placeholders.map((k) => (
                <div key={k}>
                  <label className="label normal-case tracking-normal text-gray-400">{placeholderLabel(k)}</label>
                  <input
                    className="field"
                    aria-label={placeholderLabel(k)}
                    value={values[k] ?? ''}
                    onChange={(e) => setValues((v) => ({ ...v, [k]: e.target.value }))}
                  />
                </div>
              ))}
            </div>
          )}
          <div className="scenario-detail-start">
            <ExperienceSelect label="Starting experience" inherit value={experience} onChange={setExperience} effective={effectiveExperience(scenario)} recommendation={scenario.recommended_experience} disabled={busy} />
            <div>
              <label className="label">Adventure title</label>
              <input className="field" aria-label="Adventure title" value={title} onChange={(e) => setTitle(e.target.value)} />
            </div>
          </div>
          {error && <div role="alert" className="nx-alert" data-tone="danger"><div className="nx-alert-body">{error}</div></div>}
        </div>
      </div>
    </Modal>
  )
}

function ScenarioForm({ value, onChange, recommendation }: { value: ScenarioIn; onChange: (v: ScenarioIn) => void; recommendation?: Experience | null }) {
  const set = <K extends keyof ScenarioIn>(k: K, v: ScenarioIn[K]) => onChange({ ...value, [k]: v })
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-3">
        <div>
          <label className="label">Title</label>
          <input className="field" aria-label="Title" value={value.title} onChange={(e) => set('title', e.target.value)} />
        </div>
        <ExperienceSelect value={value.experience ?? 'auto'} recommendation={recommendation} onChange={(choice) => set('experience', choice === 'auto' || choice === 'inherit' ? null : choice)} />
      </div>
      <div>
        <label className="label">Description</label>
        <input className="field" aria-label="Description" value={value.description} onChange={(e) => set('description', e.target.value)} />
      </div>
      <div>
        <label className="label">Tags (comma-separated)</label>
        <input className="field" aria-label="Tags (comma-separated)" value={value.tags} onChange={(e) => set('tags', e.target.value)} />
      </div>
      <div>
        <label className="label">Opening passage</label>
        <textarea className="field h-32" aria-label="Opening passage" value={value.opening} onChange={(e) => set('opening', e.target.value)} />
      </div>
      <div>
        <label className="label">Plot essentials (always remembered)</label>
        <textarea className="field h-20" aria-label="Plot essentials (always remembered)" value={value.plot_essentials} onChange={(e) => set('plot_essentials', e.target.value)} />
      </div>
      <div>
        <label className="label">Author's note (style guidance)</label>
        <input className="field" aria-label="Author's note (style guidance)" value={value.authors_note} onChange={(e) => set('authors_note', e.target.value)} />
      </div>
      <details className="nx-advanced">
        <summary>Advanced instructions</summary>
        <label className="label" htmlFor="scenario-instructions">System prompt</label>
        <textarea id="scenario-instructions" className="field h-32" value={value.system_prompt} onChange={(e) => set('system_prompt', e.target.value)} />
      </details>
      {(value.characters.length > 0 || value.world_entries.length > 0) && (
        <p className="text-xs text-gray-500">
          Includes {value.characters.length} character(s) and {value.world_entries.length} world entr
          {value.world_entries.length === 1 ? 'y' : 'ies'}. Edit those inside an adventure, then use “Save as scenario”.
        </p>
      )}
    </div>
  )
}

// One stack for all shared sheets, including consumers such as Settings.
const modalStack: HTMLElement[] = []
let previousBodyOverflow = ''
function syncSheets() {
  modalStack.forEach((element, index) => {
    const behind = index !== modalStack.length - 1
    element.inert = behind
    element.setAttribute('aria-hidden', String(behind))
    element.style.zIndex = String(100 + index)
  })
}

export function Modal({ title, onClose, children, wide = false, footer, testId, className = '' }: {
  title: string
  onClose: () => void
  children: React.ReactNode
  wide?: boolean
  footer?: React.ReactNode
  testId?: string
  /** Extra class on the dialog panel (e.g. a larger settings layout). */
  className?: string
}) {
  const root = useRef<HTMLDivElement>(null)
  const dialog = useRef<HTMLDivElement>(null)
  const restoreTo = useRef(document.activeElement instanceof HTMLElement ? document.activeElement : null)
  const close = useRef(onClose)
  const heading = useId()
  useEffect(() => { close.current = onClose }, [onClose])
  useEffect(() => {
    const layer = root.current!
    const panel = dialog.current!
    const before = restoreTo.current
    if (!modalStack.length) {
      previousBodyOverflow = document.body.style.overflow
      document.body.style.overflow = 'hidden'
    }
    modalStack.push(layer)
    syncSheets()
    const top = () => modalStack[modalStack.length - 1] === layer
    const focusables = () => Array.from(panel.querySelectorAll<HTMLElement>(
      'button:not(:disabled), a[href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), summary, [tabindex]:not([tabindex="-1"])',
    )).filter((el) => el.tabIndex >= 0 && el.checkVisibility({ visibilityProperty: true }) && !el.closest('[inert]'))
    const focusFirst = () => (focusables()[0] ?? panel).focus({ preventScroll: true })
    const initial = requestAnimationFrame(() => { if (top() && !panel.contains(document.activeElement)) focusFirst() })
    const onKey = (event: KeyboardEvent) => {
      if (!top()) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopImmediatePropagation()
        close.current()
      } else if (event.key === 'Tab') {
        const list = focusables()
        const first = list[0]
        const last = list[list.length - 1]
        if (!first || (event.shiftKey && (document.activeElement === first || document.activeElement === panel)) || (!event.shiftKey && document.activeElement === last)) {
          event.preventDefault()
          ;(event.shiftKey ? last ?? panel : first ?? panel).focus()
        }
      }
    }
    const onFocus = (event: FocusEvent) => {
      if (top() && !panel.contains(event.target as Node)) focusFirst()
    }
    document.addEventListener('keydown', onKey, true)
    document.addEventListener('focusin', onFocus)
    return () => {
      cancelAnimationFrame(initial)
      const wasTop = top()
      modalStack.splice(modalStack.indexOf(layer), 1)
      syncSheets()
      if (!modalStack.length) document.body.style.overflow = previousBodyOverflow
      document.removeEventListener('keydown', onKey, true)
      document.removeEventListener('focusin', onFocus)
      if (wasTop) requestAnimationFrame(() => {
        const activeLayer = modalStack[modalStack.length - 1]
        if (before?.isConnected && (!activeLayer || activeLayer.contains(before))) before.focus({ preventScroll: true })
        else activeLayer?.querySelector<HTMLElement>('button')?.focus({ preventScroll: true })
      })
    }
  }, [])
  return createPortal(
    <div ref={root} className="nx-sheet-backdrop" onClick={(event) => {
      if (event.target === event.currentTarget && modalStack[modalStack.length - 1] === event.currentTarget) close.current()
    }}>
      <div ref={dialog} data-testid={testId} role="dialog" aria-modal="true" aria-label={title} aria-labelledby={heading} tabIndex={-1} className={`nx-sheet ${wide ? 'nx-sheet-wide' : ''} ${className}`}>
        <header className="nx-sheet-header">
          <h3 id={heading}>{title}</h3>
          <button className="nx-sheet-close" onClick={onClose} aria-label="Close"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true" focusable="false"><path d="m6 6 12 12M6 18 18 6" /></svg></button>
        </header>
        <div className="nx-sheet-body">{children}</div>
        {footer && <footer className="nx-sheet-footer">{footer}</footer>}
      </div>
    </div>, document.body,
  )
}
