import { useEffect, useMemo, useState } from 'react'
import { type Adventure, type Experience, type Scenario, api, coverUrl, findPlaceholders } from '../api'
import { fillMacros } from '../macros'
import { fillPlaceholders, placeholderLabel } from '../placeholders'
import Icon from './Icons'
import { Modal } from './ScenarioBrowser'
import { EXPERIENCES, effectiveExperience } from './adaptive/experiences'
import { ExperienceBadge, GeneratedCover } from './catalogUi'
import { friendlyModelName } from './catalogFormat'

const EXPERIENCE_KEYS = Object.keys(EXPERIENCES) as Experience[]
type Choice = Experience | 'default'

/** Guided start: beginning → experience → narrator → name, using the existing
 *  create/start endpoints only (the narrator choice is the adventure's model_name). */
export default function NewAdventure({ onClose, onCreated }: { onClose: () => void; onCreated: (id: string, adventure?: Adventure) => void }) {
  const [scenarios, setScenarios] = useState<Scenario[] | null>(null)
  const [scenarioError, setScenarioError] = useState<string | null>(null)
  const [scenarioId, setScenarioId] = useState<string>('')
  const [query, setQuery] = useState('')
  const [experience, setExperience] = useState<Choice>('default')
  const [models, setModels] = useState<{ available: boolean; models: string[] } | null>(null)
  const [model, setModel] = useState('')
  const [title, setTitle] = useState('')
  const [titleTouched, setTitleTouched] = useState(false)
  const [opening, setOpening] = useState('')
  const [values, setValues] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)

  useEffect(() => {
    let alive = true
    api.scenarios().then((list) => { if (alive) { setScenarios(list); setScenarioError(null) } }).catch((e) => { if (alive) setScenarioError((e as Error).message) })
    return () => { alive = false }
  }, [reload])
  useEffect(() => {
    let alive = true
    api.models().then((m) => alive && setModels({ available: m.available, models: m.models })).catch(() => alive && setModels({ available: false, models: [] }))
    return () => { alive = false }
  }, [])

  const scenario = scenarios?.find((s) => s.id === scenarioId) ?? null
  const shownScenarios = useMemo(() => {
    const q = query.trim().toLocaleLowerCase()
    return (scenarios ?? []).filter((s) => !q || `${s.title} ${s.description} ${s.tags}`.toLocaleLowerCase().includes(q))
  }, [scenarios, query])
  const placeholders = scenario ? findPlaceholders(scenario.opening, scenario.plot_essentials, scenario.authors_note, scenario.system_prompt, ...scenario.world_entries.map((w) => w.content)) : []
  const npc = scenario?.characters.find((c) => !c.is_player && c.name.trim())?.name.trim() ?? 'the narrator'
  const player = scenario?.characters.find((c) => c.is_player && c.name.trim())?.name.trim() ?? 'you'
  const scenarioOpening = scenario ? fillMacros(fillPlaceholders(scenario.opening, values), npc, player) : ''
  const inherited = scenario ? effectiveExperience(scenario) : null

  function chooseScenario(id: string) {
    setScenarioId(id)
    setValues({})
    const next = scenarios?.find((s) => s.id === id)
    if (!titleTouched) setTitle(next?.title ?? '')
  }

  async function start() {
    if (busy) return
    setBusy(true); setError('')
    const choice = experience === 'default' ? undefined : experience
    try {
      let adventure: Adventure
      if (scenario) {
        adventure = await api.startScenario(scenario.id, title.trim() || scenario.title, values, choice)
        if (model) adventure = await api.updateAdventure(adventure.id, { model_name: model })
      } else {
        adventure = await api.createAdventure({ title: title.trim() || 'Untitled Adventure', opening, model_name: model, ...(choice ? { experience: choice } : {}) })
      }
      onCreated(adventure.id, adventure)
      onClose()
    } catch (e) { setError((e as Error).message); setBusy(false) }
  }

  const installed = models?.models ?? []
  const summary = [scenario ? scenario.title : 'Blank page', experience === 'default' ? (inherited ? `${EXPERIENCES[inherited].label} (scenario)` : 'Automatic experience') : EXPERIENCES[experience].label, model ? friendlyModelName(model) : 'App default narrator']

  return <Modal title="New adventure" onClose={onClose} wide className="nx-create-sheet" footer={
    <div className="nx-sheet-actions create-actions">
      <p className="create-summary" aria-live="polite">{summary.join(' · ')}</p>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="submit" form="nx-create-form" className="btn-primary" disabled={busy}>{busy ? 'Starting…' : 'Start adventure'}<Icon name="arrow" size={18} /></button>
    </div>
  }>
    <form id="nx-create-form" className="create-flow" onSubmit={(e) => { e.preventDefault(); void start() }}>
      <p className="nx-form-intro">Choose how your story begins, how you want to play it, and who narrates. Everything stays on this PC.</p>
      <ol className="create-steps" aria-hidden="true"><li>Beginning</li><li>Experience</li><li>Narrator</li><li>Name</li></ol>

      <fieldset className="create-step">
        <legend><span className="create-step-n">1</span>Choose a beginning</legend>
        {(scenarios?.length ?? 0) > 6 && <label className="nx-search create-search"><Icon name="search" size={16} /><input className="field" type="search" aria-label="Search scenarios to start from" placeholder="Search scenarios…" value={query} onChange={(e) => setQuery(e.target.value)} /></label>}
        <div className="create-options create-beginnings">
          <label className="create-option" data-checked={!scenarioId || undefined}>
            <input type="radio" className="sr-only" name="beginning" checked={!scenarioId} onChange={() => chooseScenario('')} />
            <span className="create-option-art create-blank-art" aria-hidden="true"><Icon name="feather" size={22} /></span>
            <span className="create-option-copy"><strong>Blank page</strong><span>Write your own opening, or let the narrator begin.</span></span>
          </label>
          {shownScenarios.map((s) => (
            <label className="create-option" key={s.id} data-checked={scenarioId === s.id || undefined}>
              <input type="radio" className="sr-only" name="beginning" checked={scenarioId === s.id} onChange={() => chooseScenario(s.id)} />
              {s.has_cover ? <img className="create-option-art" src={coverUrl(s.id)} alt="" loading="lazy" /> : <GeneratedCover className="create-option-art" title={s.title} experience={effectiveExperience(s)} compact />}
              <span className="create-option-copy"><strong>{s.title}</strong><span>{s.description || s.opening}</span><ExperienceBadge experience={effectiveExperience(s)} /></span>
            </label>
          ))}
          {!scenarios && !scenarioError && Array.from({ length: 3 }).map((_, i) => <div key={i} className="create-option nx-skeleton" aria-hidden="true" />)}
        </div>
        {scenarioError && <div className="nx-alert" data-tone="warning" role="alert"><Icon name="alert" size={18} /><div className="nx-alert-body"><strong>Scenarios couldn’t load</strong>{scenarioError} You can still start from a blank page.</div><button type="button" className="btn btn-sm" onClick={() => setReload((n) => n + 1)}>Retry</button></div>}
      </fieldset>

      <fieldset className="create-step">
        <legend><span className="create-step-n">2</span>Choose an experience</legend>
        <div className="create-options create-experiences">
          <label className="create-option create-experience" data-checked={experience === 'default' || undefined}>
            <input type="radio" className="sr-only" name="experience" checked={experience === 'default'} onChange={() => setExperience('default')} />
            <span className="create-option-copy"><strong>{inherited ? `Scenario’s choice · ${EXPERIENCES[inherited].label}` : 'Automatic'}</strong><span>{inherited ? 'Use the experience saved with this scenario.' : 'NEXUS suggests an experience from your setup; you can change it later.'}</span></span>
          </label>
          {EXPERIENCE_KEYS.map((key) => (
            <label className="create-option create-experience" key={key} data-experience={key} data-checked={experience === key || undefined}>
              <input type="radio" className="sr-only" name="experience" checked={experience === key} onChange={() => setExperience(key)} />
              <span className="create-option-copy"><strong><i className="create-exp-dot" />{EXPERIENCES[key].label}</strong><span>{EXPERIENCES[key].description}</span></span>
            </label>
          ))}
        </div>
      </fieldset>

      <fieldset className="create-step">
        <legend><span className="create-step-n">3</span>Choose the narrator</legend>
        <label className="nx-form-field">Narrator model
          <select className="field" value={model} onChange={(e) => setModel(e.target.value)}>
            <option value="">App default (Settings → Story)</option>
            {installed.map((m) => <option key={m} value={m}>{friendlyModelName(m)} — {m}</option>)}
          </select>
        </label>
        {models && !models.available && <div className="nx-alert" data-tone="warning"><Icon name="alert" size={18} /><div className="nx-alert-body"><strong>The local model service isn’t reachable</strong>You can still create the adventure; start your model service before playing.</div></div>}
        {models?.available && !installed.length && <div className="nx-alert" data-tone="warning"><Icon name="alert" size={18} /><div className="nx-alert-body"><strong>No story models are installed</strong>Install a model in your local model service, then choose it here or in Settings → Models.</div></div>}
      </fieldset>

      <fieldset className="create-step">
        <legend><span className="create-step-n">4</span>Name your adventure</legend>
        <label className="nx-form-field">Adventure title<input className="field" placeholder={scenario?.title ?? 'Name your adventure'} value={title} onChange={(e) => { setTitle(e.target.value); setTitleTouched(true) }} /></label>
        {!scenario && <label className="nx-form-field">Opening passage<textarea className="field" rows={4} placeholder="Set the scene, or leave this blank and let the narrator begin." value={opening} onChange={(e) => setOpening(e.target.value)} /></label>}
        {scenario && placeholders.length > 0 && <div className="create-placeholders" data-testid="create-placeholders">
          {placeholders.map((k) => <label className="nx-form-field" key={k}>{placeholderLabel(k)}<input className="field" value={values[k] ?? ''} onChange={(e) => setValues((v) => ({ ...v, [k]: e.target.value }))} /></label>)}
        </div>}
        {scenario && scenarioOpening && <div className="create-opening-preview"><span className="label">Opening</span><p className="prose-story">{scenarioOpening.length > 600 ? `${scenarioOpening.slice(0, 600).trimEnd()}…` : scenarioOpening}</p></div>}
      </fieldset>
      {error && <div className="nx-alert" data-tone="danger" role="alert"><Icon name="alert" size={18} /><div className="nx-alert-body"><strong>The adventure didn’t start</strong>{error}</div></div>}
    </form>
  </Modal>
}
