import { useEffect, useState } from 'react'
import { type AppSettings, type ImageBackendStatus, type VoicePreset, api } from '../api'
import { useSettings } from '../settingsStore'
import { DEFAULT_READING, READING_OPTIONS, readingAttributes, type ReadingPreferences } from '../readingPreferences'
import BackupsSection from './BackupsSection'
import Icon, { type IconName } from './Icons'
import { Modal } from './ScenarioBrowser'
import { friendlyModelName, fullDate } from './catalogFormat'

const READING_CONTROLS = { tone: 'Page tone', face: 'Typeface', spacing: 'Line spacing', width: 'Page width' } as const

/** Category list: label (also the button's accessible name), icon and one-line purpose. */
const SETTINGS_SECTIONS: { id: string; icon: IconName; hint: string }[] = [
  { id: 'Reading', icon: 'book', hint: 'Page tone, typeface and accent' },
  { id: 'Story', icon: 'feather', hint: 'Default narrator and reasoning' },
  { id: 'Models', icon: 'cpu', hint: 'Installed story models' },
  { id: 'Images', icon: 'image', hint: 'ComfyUI illustrations' },
  { id: 'Voice', icon: 'mic', hint: 'Offline narration voice' },
  ...('nexusDesktopPhoneLink' in window ? [{ id: 'Mobile', icon: 'phone' as const, hint: 'Play over your home Wi-Fi' }] : []),
  { id: 'Content', icon: 'shield', hint: 'Content availability' },
  { id: 'Discover', icon: 'globe', hint: 'Online libraries (opt-in)' },
  { id: 'Backups', icon: 'archive', hint: 'Automatic and manual backups' },
  { id: 'About', icon: 'info', hint: 'Version, build and diagnostics' },
]
const SAVE_FREE = new Set(['Reading', 'Voice', 'Mobile', 'About'])
const CONTEXT_CHOICES = [8192, 16384, 32768, 65536, 122880, 131072, 163840, 196608, 262144]

type BuildInfo = { version: string | null; build_id: string | null; source_revision: string | null; source_digest: string | null; built_at: string | null; channel: string | null }
type VoiceStatus = { ready: boolean; preset: string; preset_key: string; detail: string }
type ModelList = { adapter: string; available: boolean; models: string[] }

async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(path, { headers: { Accept: 'application/json' } })
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`.trim())
  return response.json() as Promise<T>
}

function SectionHeader({ title, children }: { title: string; children: React.ReactNode }) {
  return <header className="settings-intro"><h4>{title}</h4><p>{children}</p></header>
}

function ReadingSettings({ reading, onChange }: { reading: ReadingPreferences; onChange: (value: ReadingPreferences) => boolean }) {
  const [stored, setStored] = useState(true)
  function update(next: ReadingPreferences) { setStored(onChange(next)) }
  return <section className="reading-settings settings-section">
    <SectionHeader title="Reading & appearance">Page settings apply to every adventure in this browser. The accent also follows you through the library and dialogs. Text size is in the reader’s story tools.</SectionHeader>
    <div className="reading-settings-grid">
      {(Object.keys(READING_CONTROLS) as (keyof typeof READING_CONTROLS)[]).map((key) => (
        <label className="nx-form-field" key={key}>{READING_CONTROLS[key]}
          <select className="field" value={reading[key]} onChange={(e) => {
            const selected = READING_OPTIONS[key].find(([id]) => id === e.target.value)
            if (selected) update({ ...reading, [key]: selected[0] })
          }}>{READING_OPTIONS[key].map(([id, label]) => <option value={id} key={id}>{label}</option>)}</select>
        </label>
      ))}
    </div>
    <fieldset className="reading-accents">
      <legend>Interface accent</legend>
      <div className="reading-accents-options">
        {READING_OPTIONS.accent.map(([id, label]) => (
          <label key={id} className="reading-accent-option" data-swatch={id}>
            <input type="radio" name="reading-accent" value={id} checked={reading.accent === id} onChange={() => update({ ...reading, accent: id })} />
            {label}
          </label>
        ))}
      </div>
    </fieldset>
    <div className="reading-preview" role="region" aria-label="Reading preview" {...readingAttributes(reading)}>
      <div className="reading-preview-paper"><span className="nx-eyebrow" aria-hidden="true">Sample passage</span><p className="prose-story">The rain had stopped. Across the square, a single light still burned in the bookshop window.</p></div>
    </div>
    <div><button type="button" className="btn" onClick={() => update(DEFAULT_READING)}>Reset reading preferences</button></div>
    {!stored && <p role="status" className="nx-help">Browser storage is unavailable. Changes will last until you reload.</p>}
  </section>
}

function ModelsSettings({ list, error, draft, set, onRetry }: { list: ModelList | null; error: string | null; draft: AppSettings; set: <K extends keyof AppSettings>(k: K, v: AppSettings[K]) => void; onRetry: () => void }) {
  const installed = list?.models ?? []
  const effective = draft.default_model || installed[0] || ''
  const missing = draft.default_model && list && !installed.includes(draft.default_model)
  return <section className="settings-section models-settings">
    <SectionHeader title="Models">The local story models NEXUS can use. Choose which one narrates adventures set to “Default”; each adventure can override it in Details → Settings.</SectionHeader>
    <div className="settings-status-card">
      <span className="nx-status-dot" data-state={!list ? 'off' : list.available ? 'ok' : 'warn'} />
      <div><strong>{!list ? (error ? 'Model service status unavailable' : 'Checking the model service…') : list.available ? 'Model service connected' : 'Model service not reachable'}</strong>
        <span>{list ? <>Provider: <span className="nx-mono">{list.adapter}</span> · {installed.length} model{installed.length === 1 ? '' : 's'} installed</> : error ?? 'Asking the local model service which models are installed.'}</span></div>
      {(error || (list && !list.available)) && <button type="button" className="btn btn-sm" onClick={onRetry}>Check again</button>}
    </div>
    {list && !list.available && <div className="nx-alert" data-tone="warning"><Icon name="alert" size={18} /><div className="nx-alert-body"><strong>Start your local model service</strong>NEXUS couldn’t reach it on this PC. Start it, then choose “Check again”. Your stories are safe and still readable.</div></div>}
    {list?.available && !installed.length && <div className="nx-alert" data-tone="info"><Icon name="info" size={18} /><div className="nx-alert-body"><strong>No story models installed yet</strong>Install a story model in your local model service, then choose “Check again”. NEXUS never downloads models on its own.</div></div>}
    {missing && <div className="nx-alert" data-tone="warning"><Icon name="alert" size={18} /><div className="nx-alert-body"><strong>Default model not installed</strong><span className="nx-mono">{draft.default_model}</span> isn’t in the installed list. Pick an installed model below, or reinstall it.</div></div>}
    {installed.length > 0 && <ul className="model-list" aria-label="Installed models">
      {installed.map((id) => {
        const isDefault = id === effective
        return <li key={id} className="model-row" data-default={isDefault || undefined}>
          <span className="model-icon" aria-hidden="true"><Icon name="cpu" size={18} /></span>
          <div className="model-copy">
            <strong>{friendlyModelName(id)}</strong>
            <span className="nx-mono" title="Exact model identifier">{id}</span>
            <span className="model-badges"><span className="nx-badge" data-tone="success"><i />Installed</span>{isDefault && <span className="nx-badge" data-tone="accent">{draft.default_model ? 'Default narrator' : 'Default · first installed'}</span>}</span>
          </div>
          {!isDefault || !draft.default_model ? <button type="button" className="btn btn-sm" onClick={() => set('default_model', id)} aria-label={`Use ${id} as the default narrator`}>Use as default</button> : <span className="model-current">Selected</span>}
        </li>
      })}
    </ul>}
    {draft.default_model && <button type="button" className="btn-ghost btn-sm" onClick={() => set('default_model', '')}>Use the first installed model instead</button>}
    <div className="settings-subsection">
      <h5>Memory window (context)</h5>
      <p className="nx-help">Set per adventure in Details → Settings. New adventures start with the app default; existing adventures keep their saved window.</p>
      <div className="context-chips" aria-label="Available context sizes">{CONTEXT_CHOICES.map((n) => <span key={n} className="nx-badge" data-tone={n === 122880 ? 'accent' : undefined}>{Math.round(n / 1024)}K{n === 122880 ? ' · default' : n === 262144 ? ' · maximum' : ''}</span>)}</div>
    </div>
    <p className="nx-help">Storage size and quantization details aren’t reported by the model service interface NEXUS uses, so they aren’t shown here.</p>
  </section>
}

function VoiceSettings() {
  const save = useSettings((state) => state.save)
  const [status, setStatus] = useState<VoiceStatus | null>(null)
  const [presets, setPresets] = useState<VoicePreset[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    getJson<VoiceStatus>('/api/voice/status').then((s) => alive && setStatus(s)).catch((e) => alive && setError((e as Error).message))
    api.voicePresets().then((p) => alive && setPresets(p)).catch(() => alive && setPresets([]))
    return () => { alive = false }
  }, [])
  async function choose(key: string) {
    setSaved(null); setError(null)
    try {
      await save({ voice_preset: key })
      setPresets((list) => list?.map((p) => ({ ...p, selected: p.key === key })) ?? list)
      setSaved('Voice saved ✓')
    } catch (e) { setError((e as Error).message) }
  }
  return <section className="settings-section voice-settings">
    <SectionHeader title="Voice">Offline narration reads passages aloud on this PC. Playback controls live in the reader; choose the narrator voice here.</SectionHeader>
    <div className="settings-status-card">
      <span className="nx-status-dot" data-state={!status ? 'off' : status.ready ? 'ok' : 'warn'} />
      <div><strong>{!status ? (error ? 'Voice status unavailable' : 'Checking offline voice…') : status.ready ? 'Offline voice is ready' : 'Offline voice isn’t installed'}</strong><span>{status?.detail ?? error ?? ''}</span></div>
    </div>
    {presets && presets.length > 0 && <fieldset className="voice-presets"><legend className="label">Narrator voice</legend>
      {presets.map((p) => <label key={p.key} className="voice-preset" data-checked={p.selected || undefined}>
        <input type="radio" name="voice-preset" checked={p.selected} onChange={() => void choose(p.key)} />
        <span><strong>{p.name}</strong><small>{p.description}</small></span>
      </label>)}
    </fieldset>}
    {saved && <p className="nx-help" role="status">{saved}</p>}
    {error && status && <p className="nx-help" role="alert">{error}</p>}
  </section>
}

function AboutSettings({ models, settings }: { models: ModelList | null; settings: AppSettings | null }) {
  const [build, setBuild] = useState<BuildInfo | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [copied, setCopied] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    getJson<BuildInfo>('/api/build-info').then((b) => alive && setBuild(b)).catch((e) => alive && setError((e as Error).message))
    return () => { alive = false }
  }, [])
  const rows: [string, string | null | undefined][] = [
    ['Version', build?.version], ['Channel', build?.channel], ['Build ID', build?.build_id], ['Source revision', build?.source_revision],
    ['Source digest', build?.source_digest], ['Built at', build?.built_at ? `${fullDate(build.built_at)} (${build.built_at})` : build ? 'Not recorded (development checkout)' : null],
  ]
  async function copy() {
    const lines = [
      'NEXUS Dungeon diagnostics',
      `Generated: ${new Date().toISOString()}`,
      ...rows.map(([k, v]) => `${k}: ${v ?? 'unavailable'}`),
      `Model service: ${models ? `${models.adapter} (${models.available ? 'connected' : 'not reachable'}), ${models.models.length} installed` : 'unknown'}`,
      `Default model: ${settings?.default_model || 'first installed'}`,
      `Window: ${window.innerWidth}x${window.innerHeight} @${window.devicePixelRatio}x`,
      `Browser: ${navigator.userAgent}`,
    ]
    const text = lines.join('\n')
    try {
      await navigator.clipboard.writeText(text)
      setCopied('Diagnostics copied to your clipboard ✓')
    } catch {
      const area = document.createElement('textarea')
      area.value = text; area.setAttribute('readonly', ''); area.style.position = 'fixed'; area.style.opacity = '0'
      document.body.append(area); area.select()
      const ok = document.execCommand('copy'); area.remove()
      setCopied(ok ? 'Diagnostics copied to your clipboard ✓' : 'Copy failed — your browser blocked clipboard access.')
    }
  }
  return <section className="settings-section about-settings">
    <div className="about-brand"><span className="rail-mark" aria-hidden="true"><Icon name="compass" size={22} /></span><div><h4>NEXUS Dungeon</h4><p>Local-first interactive fiction. Stories and inference stay on this PC.</p></div></div>
    {error && <div className="nx-alert" data-tone="warning" role="alert"><Icon name="alert" size={18} /><div className="nx-alert-body"><strong>Build information unavailable</strong>{error}</div></div>}
    <dl className="about-facts" aria-busy={!build && !error}>
      {rows.map(([k, v]) => <div key={k}><dt>{k}</dt><dd className={k === 'Version' || k === 'Channel' || !v ? '' : 'nx-mono'}>{build ? (v ?? 'Not recorded') : error ? '—' : <span className="nx-skeleton about-skel" />}</dd></div>)}
    </dl>
    <div className="about-actions">
      <button type="button" className="btn" onClick={() => void copy()}><Icon name="copy" size={16} />Copy diagnostics</button>
      {copied && <span role="status" className="nx-help">{copied}</span>}
    </div>
    <p className="nx-help">Diagnostics contain build identifiers, model service status and browser details — never story text. They are copied to this PC’s clipboard only; nothing is sent anywhere.</p>
  </section>
}

export default function SettingsModal({ onClose, reading, onReadingChange, initialSection }: { onClose: () => void; reading: ReadingPreferences; onReadingChange: (value: ReadingPreferences) => boolean; initialSection?: string }) {
  const { settings, save, load } = useSettings()
  const [draft, setDraft] = useState<AppSettings | null>(settings)
  const [modelList, setModelList] = useState<ModelList | null>(null)
  const [modelError, setModelError] = useState<string | null>(null)
  const [modelTick, setModelTick] = useState(0)
  const [status, setStatus] = useState<ImageBackendStatus | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [tab, setTab] = useState(() => SETTINGS_SECTIONS.some((s) => s.id === initialSection) ? initialSection! : 'Story')
  const [loading, setLoading] = useState(true)
  const models = modelList?.models ?? []

  useEffect(() => {
    let active = true
    void load().finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [load])
  const needsModels = tab === 'Story' || tab === 'Models' || tab === 'About'
  useEffect(() => {
    if (!needsModels) return
    let active = true
    api.models().then((m) => { if (active) { setModelList(m); setModelError(null) } }).catch((e) => { if (active) setModelError((e as Error).message) })
    return () => { active = false }
  }, [modelTick, needsModels])

  useEffect(() => {
    if (tab !== 'Images') return
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    async function refresh() {
      try {
        const next = await api.imageStatus()
        if (active) setStatus(next)
      } catch {
        // Keep the last status during a transient backend/network failure.
      } finally {
        if (active) timer = setTimeout(refresh, 3_000)
      }
    }
    void refresh()
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [tab])
  // First render after settings arrive: seed the draft (state adjusted during render, not in an effect).
  if (settings && !draft) setDraft(settings)

  const set = <K extends keyof AppSettings>(k: K, v: AppSettings[K]) => setDraft((current) => current ? { ...current, [k]: v } : current)

  async function saveAll() {
    if (!draft) return
    setBusy(true)
    setMsg(null)
    try {
      await save({
        default_model: draft.default_model,
        comfy_url: draft.comfy_url,
        comfy_dir: draft.comfy_dir,
        image_steps: draft.image_steps,
        image_style: draft.image_style,
        backups_enabled: draft.backups_enabled,
        backup_interval_hours: draft.backup_interval_hours,
        backup_keep: draft.backup_keep,
        discover_online: draft.discover_online,
        discover_providers: draft.discover_providers,
        discover_max_mb: draft.discover_max_mb,
        thinking_mode: draft.thinking_mode,
      })
      setMsg('Saved ✓')
      setTimeout(onClose, 500)
    } catch (e) {
      setMsg((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  async function startComfy() {
    setBusy(true)
    setMsg('Starting ComfyUI… (first start can take ~15 s)')
    try {
      const r = await api.startComfy()
      setMsg(r.missing.length ? `ComfyUI is up, but these model files are missing: ${r.missing.join(', ')}` : 'ComfyUI is up and the image models are present ✓')
      setStatus(await api.imageStatus())
    } catch (e) {
      setMsg((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const needsDraft = !SAVE_FREE.has(tab)
  const current = SETTINGS_SECTIONS.find((s) => s.id === tab)
  return (
    <Modal title="Settings" onClose={onClose} testId="app-settings" wide className="nx-settings-sheet" footer={
      <div className="settings-actions nx-sheet-actions">
        <span className="settings-footer-note">{current?.hint}</span>
        {!needsDraft || !draft ? <button className="btn-primary" onClick={onClose}>Done</button> : <>
          {msg && <span className="settings-message" role="status">{msg}</span>}
          <button className="btn" onClick={onClose}>Cancel</button>
          <button className="btn-primary" disabled={busy} onClick={saveAll}>Save settings</button>
        </>}
      </div>
    }>
      <div className="settings-layout">
        <nav className="settings-tabs" aria-label="Settings sections">{SETTINGS_SECTIONS.map(({ id, icon }) => <button type="button" key={id} aria-pressed={tab === id} onClick={() => { setTab(id); setMsg(null) }}><Icon name={icon} size={17} />{id}</button>)}</nav>
        <div className="settings-panel">
          {tab === 'Reading' && <ReadingSettings reading={reading} onChange={onReadingChange} />}
          {tab === 'Voice' && <VoiceSettings />}
          {tab === 'Mobile' && <section className="settings-section">
            <SectionHeader title="Connect to mobile">Play on your phone while this PC runs the narrator. Both devices need to be on the same trusted home network.</SectionHeader>
            <div className="mobile-pairing">
              <Icon name="phone" size={28} />
              <div>
                <strong>Pair over Wi-Fi</strong>
                <p>Open Phone Link here. In the NEXUS app on your phone, choose <b>Play from PC</b> and enter the PC address and pairing code shown in the window.</p>
                <a className="btn-primary" href="/__nexus_connect_mobile">Connect to mobile</a>
              </div>
            </div>
            <p className="nx-help">Keep the reader and Phone Link open while playing. The code gives access to your reader. Keep it private and close Phone Link to disconnect.</p>
          </section>}
          {tab === 'About' && <AboutSettings models={modelList} settings={settings} />}
          {!draft && needsDraft && <div className="settings-section"><div className="nx-alert" data-tone={loading ? 'info' : 'warning'} role="status"><Icon name={loading ? 'clock' : 'alert'} size={18} /><div className="nx-alert-body nx-form-intro">{loading ? 'Loading app settings…' : 'App settings are unavailable. Check that NEXUS is running on this PC. Reading preferences are still available.'}</div></div></div>}
          {draft && <>
          <section className="settings-section" hidden={tab !== 'Story'}>
            <SectionHeader title="Story & narrator">Defaults for how the narrator writes. Each adventure can override its model in Details → Settings.</SectionHeader>
            <div className="settings-field">
              <label className="label" htmlFor="settings-story-model">Story model</label>
              <select id="settings-story-model" className="field" value={draft.default_model} onChange={(e) => set('default_model', e.target.value)}>
                <option value="">First installed</option>
                {models.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
              <p className="nx-help">Used by adventures whose model is “Default”. {draft.default_model ? <>Shown as <strong>{friendlyModelName(draft.default_model)}</strong>. </> : null}See Models for installation status.</p>
            </div>
            <div className="settings-field">
              <label className="label" htmlFor="settings-thinking">Narrator reasoning</label>
              <select id="settings-thinking" className="field" value={draft.thinking_mode ?? 'auto'} onChange={(e) => set('thinking_mode', e.target.value as AppSettings['thinking_mode'])}>
                <option value="auto">Auto — fast story turns; reasoning for complex Ask questions and memory merges</option>
                <option value="on">Thinking on — reason before every reply (slower)</option>
                <option value="off">Thinking off — never reason</option>
              </select>
              <p className="nx-help">Applies to models that support thinking (MeroMero, Orion). Reasoning is never shown or saved, and it does not use your response length.</p>
            </div>
          </section>

          <section className="settings-section" hidden={tab !== 'Models'}>
            <ModelsSettings list={modelList} error={modelError} draft={draft} set={set} onRetry={() => setModelTick((n) => n + 1)} />
          </section>

          <section className="settings-section" hidden={tab !== 'Images'}>
            <SectionHeader title="Images">Illustrations render locally through ComfyUI. Rendering can unload the story model, so the next reply may take longer while it reloads.</SectionHeader>
            <div className="settings-service-status settings-status-card">
              <span className="nx-status-dot" data-state={status?.comfy_up ? 'ok' : status ? 'off' : 'off'} />
              <div><strong>{status ? (status.comfy_up ? 'ComfyUI running' : 'ComfyUI not running — starts automatically on the first image') : 'Checking…'}</strong>
                {status?.comfy_up && status.missing.length > 0 && <span className="text-amber-400">Missing: {status.missing.join(', ')}</span>}</div>
              <button className="btn btn-sm" disabled={busy} onClick={startComfy}>
                Start / test ComfyUI
              </button>
            </div>
            <div className="settings-grid-2">
              <div className="settings-field">
                <label className="label" htmlFor="settings-comfy-folder">ComfyUI folder</label>
                <input id="settings-comfy-folder" className="field" value={draft.comfy_dir} onChange={(e) => set('comfy_dir', e.target.value)} />
              </div>
              <div className="settings-field">
                <label className="label" htmlFor="settings-comfy-address">ComfyUI address</label>
                <input id="settings-comfy-address" className="field" value={draft.comfy_url} onChange={(e) => set('comfy_url', e.target.value)} />
              </div>
            </div>
            <div className="settings-field">
              <label className="label" htmlFor="settings-image-quality">Quality (steps): {draft.image_steps}</label>
              <input
                id="settings-image-quality"
                type="range"
                min={8}
                max={40}
                step={1}
                value={draft.image_steps}
                onChange={(e) => set('image_steps', Number(e.target.value))}
                className="w-full"
              />
              <p className="nx-help">25 is the validated quality preset (~30–50 s per image). Fewer steps = faster, rougher.</p>
            </div>
            <div className="settings-field">
              <label className="label" htmlFor="settings-image-style">Default art style</label>
              <input id="settings-image-style" className="field" value={draft.image_style} onChange={(e) => set('image_style', e.target.value)} />
              <p className="nx-help">Each adventure can override this in Details → Story.</p>
            </div>
          </section>

          <section className="settings-section" hidden={tab !== 'Content'}>
            <SectionHeader title="Content">How NEXUS handles mature material in your local stories.</SectionHeader>
            <div className="settings-status-card"><span className="nx-status-dot" data-state="ok" /><div><strong>Adult content is available. Rating caps and image blurring are removed.</strong><span>Built-in validation remains active.</span></div></div>
          </section>

          <section className="settings-section" hidden={tab !== 'Discover'}>
            <SectionHeader title="Discover">Online library browsing is the only feature that goes online, and it stays off until you turn it on.</SectionHeader>
            <label className="settings-toggle">
              <input
                type="checkbox"
                checked={draft.discover_online}
                onChange={(e) => set('discover_online', e.target.checked)}
              />
              <span>
                Browse online libraries (Chub AI, RisuRealm)
                <small>
                  The only feature that goes online. Searches and downloads are anonymous; your stories never leave this PC.
                </small>
              </span>
            </label>
            <fieldset className="settings-providers">
              <legend className="label">Providers</legend>
              {[
                ['chub', 'Chub AI'],
                ['risu', 'RisuRealm'],
              ].map(([id, label]) => (
                <label key={id} className="settings-provider">
                  <input
                    type="checkbox"
                    checked={draft.discover_providers.includes(id)}
                    onChange={(e) =>
                      set(
                        'discover_providers',
                        e.target.checked ? [...draft.discover_providers, id] : draft.discover_providers.filter((p) => p !== id),
                      )
                    }
                  />
                  {label}
                </label>
              ))}
            </fieldset>
            <div className="settings-field settings-narrow">
              <label className="label" htmlFor="discover-max-mb">
                Max download size (MB)
              </label>
              <input
                id="discover-max-mb"
                type="number"
                min={1}
                max={200}
                className="field"
                value={draft.discover_max_mb}
                onChange={(e) => set('discover_max_mb', Math.max(1, Math.min(200, Number(e.target.value) || 25)))}
              />
              <p className="nx-help">Some RisuRealm cards bundle hundreds of MB of expression art.</p>
            </div>
            <p className="nx-help">Adult (18+) listings are a separate opt-in on the Discover page itself and stay off by default.</p>
          </section>

          <section className="settings-section" hidden={tab !== 'Backups'}>
            <SectionHeader title="Backups">Your library is backed up to a folder on this PC. Verify or restore any backup here.</SectionHeader>
            <BackupsSection draft={draft} set={set} />
          </section>
          </>}
        </div>
      </div>
    </Modal>
  )
}
