import { useEffect, useState } from 'react'
import { type Adventure, type Mode, api } from '../api'
import { useSettings } from '../settingsStore'
import FileButton from './FileButton'
import { MODE_LABEL, MODES } from './modes'
import Icon, { type IconName } from './Icons'
import { EXPERIENCES, effectiveExperience } from './adaptive/experiences'
import { GeneratedCover } from './catalogUi'
import { friendlyModelName } from './catalogFormat'

type Props = {
  adventures: Adventure[]
  activeId: string | null
  browsing: boolean
  discovering: boolean
  onDiscover: () => void
  onOpen: (id: string) => void
  onBrowse: () => void
  onCreated: (id: string) => void
  onDeleted: (id: string) => void
  onSettings: (section?: string) => void
  onLibrary: () => void
  libraryActive: boolean
  onCreate?: () => void
}

const RAIL_KEY = 'nexus-rail-collapsed'
function readCollapsed() { try { return localStorage.getItem(RAIL_KEY) === '1' } catch { return false } }

/* Accessible names keep the long-standing labels ("Your library", "🧭 Discover",
   "⚙ Settings") that keyboard users and the browser tests rely on; the visible
   label is the short form. */
function RailItem({ icon, label, name, active, onClick }: { icon: IconName; label: string; name: string; active?: boolean; onClick: () => void }) {
  return <button type="button" className="rail-item" aria-label={name} title={label} aria-current={active ? 'page' : undefined} onClick={onClick}>
    <Icon name={icon} size={19} /><span className="rail-label">{label}</span>
  </button>
}

export default function Sidebar({ adventures, activeId, browsing, discovering, onDiscover, onOpen, onBrowse, onCreated, onDeleted, onSettings, onLibrary, libraryActive, onCreate }: Props) {
  const [showNew, setShowNew] = useState(false)
  const [title, setTitle] = useState('')
  const [mode, setMode] = useState<Mode>('adventure')
  const [opening, setOpening] = useState('')
  const [models, setModels] = useState<{ available: boolean; models: string[] } | null>(null)
  const [collapsed, setCollapsed] = useState(readCollapsed)
  const [importMsg, setImportMsg] = useState<string | null>(null)
  const { settings, load } = useSettings()
  const defaultModel = settings?.default_model ?? ''

  useEffect(() => {
    api.models().then((m) => setModels({ available: m.available, models: m.models })).catch(() => setModels({ available: false, models: [] }))
    load()
  }, [load])

  function toggleCollapsed(next = !collapsed) {
    setCollapsed(next)
    try { localStorage.setItem(RAIL_KEY, next ? '1' : '0') } catch { /* storage unavailable: the choice lasts for this session */ }
  }

  async function create() {
    const adv = await api.createAdventure({ title: title.trim() || 'Untitled Adventure', mode, opening })
    setTitle('')
    setOpening('')
    setShowNew(false)
    onCreated(adv.id)
  }

  async function remove(a: Adventure) {
    if (!confirm(`Delete "${a.title}" and its whole story? This can't be undone.`)) return
    await api.deleteAdventure(a.id)
    onDeleted(a.id)
  }

  const installed = models?.models ?? []
  const narrator = defaultModel || installed[0] || ''
  const missingDefault = Boolean(defaultModel) && !installed.includes(defaultModel)
  const narratorState = !models ? 'off' : !models.available || !installed.length || missingDefault ? 'warn' : 'ok'
  const narratorText = !models ? 'Checking models…' : !models.available ? 'Model service offline' : !installed.length ? 'No models installed' : missingDefault ? 'Default model missing' : friendlyModelName(narrator)
  const recent = [...adventures].sort((a, b) => b.updated_at.localeCompare(a.updated_at))

  return (
    <aside className={`nx-sidebar nx-rail ${collapsed ? 'is-collapsed' : ''}`} aria-label="Adventure navigation">
      <div className="rail-head">
        <div className="sidebar-brand"><span className="rail-mark"><Icon name="compass" size={19} /></span><h1>NEXUS <span>Dungeon</span></h1></div>
        <button type="button" className="nx-icon-button rail-collapse" aria-label={collapsed ? 'Expand navigation' : 'Collapse navigation'} aria-expanded={!collapsed} title={collapsed ? 'Expand navigation' : 'Collapse navigation'} onClick={() => toggleCollapsed()}>
          <Icon name={collapsed ? 'expand' : 'collapse'} size={18} />
        </button>
      </div>

      <div className="rail-scroll">
        <div className="rail-group sidebar-shortcuts">
          <RailItem icon="home" label="Library" name="Your library" active={libraryActive} onClick={onLibrary} />
          <RailItem icon="compass" label="Discover" name="🧭 Discover" active={discovering} onClick={onDiscover} />
          <RailItem icon="layers" label="Scenarios" name="Your scenarios" active={browsing} onClick={onBrowse} />
        </div>

        <div className="rail-group">
          <p className="rail-heading">Create</p>
          {onCreate && <RailItem icon="sparkle" label="New adventure…" name="Create adventure" onClick={onCreate} />}
          <button type="button" className="rail-item" aria-expanded={showNew} title="Blank adventure" onClick={() => { if (collapsed) toggleCollapsed(false); setShowNew((s) => !s) }}>
            <Icon name={showNew ? 'close' : 'plus'} size={19} /><span className="rail-label">{showNew ? '− Cancel' : 'Blank adventure'}</span>
          </button>
          {showNew && (
            <form className="rail-quick-create" onSubmit={(e) => { e.preventDefault(); void create() }}>
              <input className="field" placeholder="Title" aria-label="Blank adventure title" value={title} onChange={(e) => setTitle(e.target.value)} />
              <select className="field" aria-label="Blank adventure play style" value={mode} onChange={(e) => setMode(e.target.value as Mode)}>
                {MODES.map((m) => <option key={m} value={m}>{MODE_LABEL[m]}</option>)}
              </select>
              <textarea className="field" rows={3} placeholder="Opening passage (optional — leave empty and the AI begins)" aria-label="Blank adventure opening passage" value={opening} onChange={(e) => setOpening(e.target.value)} />
              <button type="submit" className="btn-primary">Create</button>
            </form>
          )}
          <FileButton
            label="Import adventure"
            accept=".zip,.json,application/zip,application/json"
            title="Import a .nexus.zip (or .json) exported from NEXUS Dungeon"
            className="rail-item"
            testId="import-adventure"
            icon={<Icon name="upload" size={19} />}
            labelClassName="rail-label"
            onFile={async (f) => {
              setImportMsg(null)
              try {
                const adv = await api.importAdventure(f)
                onCreated(adv.id)
              } catch (e) {
                setImportMsg((e as Error).message)
              }
            }}
          />
          {importMsg && <p className="rail-error" role="alert">{importMsg}</p>}
        </div>

        <div className="rail-group rail-recent">
          <div className="sidebar-section-label rail-heading">Recent <span>{adventures.length}</span></div>
          <nav aria-label="Saved adventures" className="rail-adventures">
            {recent.map((a) => {
              const exp = effectiveExperience(a)
              return (
                <div
                  key={a.id}
                  className="sidebar-adventure group"
                  onClick={() => onOpen(a.id)}
                  role="button" tabIndex={0} aria-label={`Open ${a.title}`}
                  aria-current={a.id === activeId ? 'page' : undefined}
                  onKeyDown={(e) => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); onOpen(a.id) } }}
                >
                  <GeneratedCover title={a.title} experience={exp} compact />
                  <div className="sidebar-adventure-copy">
                    <div className="sidebar-adventure-title">{a.title}</div>
                    <div className="sidebar-adventure-meta" data-experience={exp}>{EXPERIENCES[exp].label}</div>
                  </div>
                  <button
                    type="button"
                    className="sidebar-adventure-delete"
                    aria-label={`Delete ${a.title}`}
                    title="Delete adventure"
                    onClick={(e) => { e.stopPropagation(); void remove(a) }}
                  >
                    <Icon name="close" size={14} />
                  </button>
                </div>
              )
            })}
            {adventures.length === 0 && <div className="rail-empty">No adventures yet — pick a scenario to start.</div>}
          </nav>
        </div>
      </div>

      <div className="rail-foot">
        <button type="button" className="rail-narrator" onClick={() => onSettings('Models')} aria-label={`Narrator model: ${narratorText}. Open model settings`} title={narrator || narratorText}>
          <span className="nx-status-dot" data-state={narratorState} />
          <span className="rail-label"><small>Narrator</small><strong>{narratorText}</strong></span>
        </button>
        <RailItem icon="settings" label="Settings" name="⚙ Settings" onClick={() => onSettings()} />
      </div>
    </aside>
  )
}
