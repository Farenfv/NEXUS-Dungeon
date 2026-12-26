import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { type Adventure, api } from './api'
import { usePhoneViewport } from './usePhoneViewport'
import DiscoverPage from './components/DiscoverPage'
import GameView from './components/GameView'
import Icon, { type IconName } from './components/Icons'
import Library from './components/Library'
import NewAdventure from './components/NewAdventure'
import SettingsModal from './components/SettingsModal'
import ScenarioBrowser from './components/ScenarioBrowser'
import Sidebar from './components/Sidebar'
import { readReadingPreferences, readingAttributes, saveReadingPreferences, type ReadingPreferences } from './readingPreferences'
import './phone-shell.css'
import './reading-room.css'
import './folio-surfaces.css'
import './design-system.css'
import './app-surfaces.css'

export type View = { kind: 'library' } | { kind: 'scenarios' } | { kind: 'discover' } | { kind: 'adventure'; id: string }
const NAV: { kind: 'library' | 'discover' | 'scenarios' | 'settings'; label: string; icon: IconName }[] = [
  { kind: 'library', label: 'Library', icon: 'home' }, { kind: 'discover', label: 'Discover', icon: 'compass' },
  { kind: 'scenarios', label: 'Scenarios', icon: 'layers' }, { kind: 'settings', label: 'Settings', icon: 'settings' },
]

const VIEW_KEY = 'nexus-current-view'
function readHash(): View | null {
  const hash = window.location.hash.replace(/^#\/?/, '')
  if (hash === 'library' || hash === 'scenarios' || hash === 'discover') return { kind: hash }
  if (hash.startsWith('adventure/')) {
    try { const id = decodeURIComponent(hash.slice('adventure/'.length)); return id ? { kind: 'adventure', id } : null } catch { return null }
  }
  return null
}
function savedView(): View | null {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(VIEW_KEY) ?? 'null')
    if (!saved || typeof saved !== 'object' || !('kind' in saved)) return null
    if (saved.kind === 'library' || saved.kind === 'scenarios' || saved.kind === 'discover') return { kind: saved.kind }
    if (saved.kind === 'adventure' && 'id' in saved && typeof saved.id === 'string' && saved.id) return { kind: 'adventure', id: saved.id }
  } catch { /* Navigation still works when storage is unavailable. */ }
  return null
}
function remember(view: View) {
  try { localStorage.setItem(VIEW_KEY, JSON.stringify(view)) } catch { /* Private browser storage can be unavailable. */ }
}
function hashFor(view: View) { return view.kind === 'adventure' ? `#adventure/${encodeURIComponent(view.id)}` : `#${view.kind}` }

function App() {
  const [initialView] = useState(() => readHash() ?? savedView())
  const [adventures, setAdventures] = useState<Adventure[]>([])
  const [loaded, setLoaded] = useState(false)
  const [view, setView] = useState<View>(initialView ?? { kind: 'scenarios' })
  const [navOpen, setNavOpen] = useState(false)
  const [showSettings, setShowSettings] = useState(false)
  const [settingsSection, setSettingsSection] = useState<string | undefined>(undefined)
  const [creating, setCreating] = useState(false)
  const [reading, setReading] = useState(readReadingPreferences)
  const [error, setError] = useState<string | null>(null)
  const keyboardOpen = usePhoneViewport()
  const menuRef = useRef<HTMLButtonElement>(null)
  const navRef = useRef<HTMLDivElement>(null)
  const initialChoice = useRef(!initialView)
  const refreshVersion = useRef(0)
  const mounted = useRef(false)
  const hasAdventures = useRef(false)
  const navigate = useCallback((next: View, replace = false) => {
    initialChoice.current = false
    if (window.location.hash !== hashFor(next)) window.history[replace ? 'replaceState' : 'pushState'](null, '', hashFor(next))
    remember(next); setView(next); setNavOpen(false); setShowSettings(false)
  }, [])
  const openSettings = (section?: string) => { initialChoice.current = false; setSettingsSection(section); setShowSettings(true); setNavOpen(false) }
  const openCreate = () => { initialChoice.current = false; setCreating(true); setNavOpen(false) }
  function changeReading(next: ReadingPreferences) {
    setReading(next)
    return saveReadingPreferences(next)
  }
  useLayoutEffect(() => {
    // The accent lives above the shell so body portals inherit it, too.
    const root = document.documentElement
    root.dataset.nxAccent = reading.accent
    return () => { delete root.dataset.nxAccent }
  }, [reading.accent])
  const refresh = useCallback(async () => {
    const version = ++refreshVersion.current
    try {
      const list = await api.listAdventures()
      if (!mounted.current || version !== refreshVersion.current) return
      hasAdventures.current = list.length > 0
      setAdventures(list); setLoaded(true); setError(null)
      if (initialChoice.current) navigate({ kind: list.length ? 'library' : 'scenarios' }, true)
    } catch (e) {
      if (mounted.current && version === refreshVersion.current) setError(`Can't reach the backend (${(e as Error).message}). Check that NEXUS is running on your PC.`)
    }
  }, [navigate])
  useEffect(() => {
    mounted.current = true
    if (initialView) { remember(initialView); window.history.replaceState(null, '', hashFor(initialView)) }
    // eslint-disable-next-line react/set-state-in-effect -- refresh sets state only after awaiting the initial API request.
    void refresh()
    const onHistory = () => {
      initialChoice.current = false
      const next: View = readHash() ?? { kind: hasAdventures.current ? 'library' : 'scenarios' }
      remember(next); setView(next); setNavOpen(false); setShowSettings(false)
    }
    const sequence = refreshVersion
    window.addEventListener('popstate', onHistory)
    window.addEventListener('hashchange', onHistory)
    return () => {
      mounted.current = false
      sequence.current++
      window.removeEventListener('popstate', onHistory)
      window.removeEventListener('hashchange', onHistory)
    }
  }, [initialView, navigate, refresh])
  // A delayed refresh must never undo a later navigation.
  const applyAdventure = useCallback((updated: Adventure) => {
    if (!mounted.current) return
    setAdventures((list) => list.some((story) => story.id === updated.id)
      ? list.map((story) => story.id === updated.id ? updated : story)
      : [updated, ...list])
  }, [])
  const onAdventureChanged = useCallback((updated?: Adventure) => {
    if (updated) applyAdventure(updated)
    void refresh()
  }, [applyAdventure, refresh])
  const open = useCallback((id: string, started?: Adventure) => {
    if (started) applyAdventure(started)
    navigate({ kind: 'adventure', id }); void refresh()
  }, [applyAdventure, refresh, navigate])

  useEffect(() => {
    if (!navOpen) return
    const previous = document.activeElement as HTMLElement | null
    navRef.current?.querySelector<HTMLElement>('button, input, select')?.focus({ preventScroll: true })
    function keydown(e: KeyboardEvent) {
      if (e.key === 'Escape') { e.preventDefault(); setNavOpen(false) }
      if (e.key !== 'Tab') return
      const items = Array.from(navRef.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input, select, [tabindex="0"]') ?? []).filter((el) => el.getClientRects().length)
      const first = items[0], last = items[items.length - 1]
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus() }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus() }
    }
    document.addEventListener('keydown', keydown)
    return () => { document.removeEventListener('keydown', keydown); if (previous?.isConnected) previous.focus({ preventScroll: true }) }
  }, [navOpen])

  const active = view.kind === 'adventure' ? adventures.find((a) => a.id === view.id) ?? null : null
  const title = view.kind === 'adventure' ? 'THE READING ROOM' : view.kind === 'library' ? 'YOUR ADVENTURE JOURNAL' : view.kind === 'discover' ? 'WORLDS WORTH EXPLORING' : 'FIND YOUR NEXT CHAPTER'
  return <div className={`app-shell flex h-full text-gray-200 ${keyboardOpen ? 'keyboard-open' : ''}`} data-view={view.kind} {...readingAttributes(reading)}>
    <div className="mobile-bar"><button ref={menuRef} className="nx-icon-button" aria-label={navOpen ? 'Close navigation' : 'Open navigation'} aria-expanded={navOpen} aria-controls="app-navigation" onClick={() => { initialChoice.current = false; setNavOpen((open) => !open) }}><Icon name={navOpen ? 'close' : 'menu'} /></button><div className="mobile-brand"><strong>NEXUS <span>Dungeon</span></strong><small>{title}</small></div><span className="nx-local-indicator" title="Stories and inference stay on this PC"><i />LOCAL</span></div>
    {navOpen && <button className="nav-backdrop" aria-label="Close navigation overlay" onClick={() => setNavOpen(false)} />}
    <div ref={navRef} id="app-navigation" className={`app-navigation ${navOpen ? 'is-open' : ''}`}>
      <Sidebar adventures={adventures} activeId={active?.id ?? null} onOpen={(id) => navigate({ kind: 'adventure', id })} onBrowse={() => navigate({ kind: 'scenarios' })} browsing={view.kind === 'scenarios'} onDiscover={() => navigate({ kind: 'discover' })} discovering={view.kind === 'discover'} onCreated={open} onSettings={openSettings} onLibrary={() => navigate({ kind: 'library' })} libraryActive={view.kind === 'library'} onCreate={openCreate} onDeleted={async (id) => { if (active?.id === id) navigate({ kind: 'library' }); await refresh() }} />
    </div>
    <main className="app-content flex-1 min-w-0 min-h-0 flex flex-col" inert={navOpen || showSettings || creating ? true : undefined}>
      {error && <div className="nx-connection-error" role="alert"><span>{error}</span><button className="btn" onClick={refresh}>Retry</button><button className="nx-icon-button" onClick={() => setError(null)} aria-label="Dismiss"><Icon name="close" /></button></div>}
      {view.kind === 'library' && <Library adventures={adventures} loaded={loaded} onOpen={open} onCreated={open} onBrowse={() => navigate({ kind: 'scenarios' })} onDiscover={() => navigate({ kind: 'discover' })} onCreate={openCreate} />}
      {view.kind === 'scenarios' && <ScenarioBrowser onStarted={open} />}
      {view.kind === 'discover' && <DiscoverPage adventures={adventures} onStarted={open} onOpenScenarios={() => navigate({ kind: 'scenarios' })} />}
      {view.kind === 'adventure' && active && <GameView key={active.id} adventure={active} onChanged={onAdventureChanged} onOpen={open} />}
      {view.kind === 'adventure' && !active && <div className="nx-empty" role="status"><Icon name="book" size={28} /><h3>{loaded ? 'Adventure not found' : 'Loading your adventure…'}</h3>{loaded && <p>This adventure may have been deleted or is not in this library.</p>}<button className="btn" onClick={() => navigate({ kind: 'library' })}>Back to library</button></div>}
    </main>
    <nav className="phone-nav" aria-label="Phone navigation" inert={navOpen || showSettings ? true : undefined}>{NAV.map((item) => <button key={item.kind} aria-label={item.label} aria-current={(item.kind === view.kind || item.kind === 'library' && view.kind === 'adventure') && !showSettings ? 'page' : undefined} onClick={() => item.kind === 'settings' ? openSettings() : navigate({ kind: item.kind })}><Icon name={item.icon} size={21} /><span>{item.label}</span></button>)}</nav>
    {showSettings && <SettingsModal onClose={() => setShowSettings(false)} reading={reading} onReadingChange={changeReading} initialSection={settingsSection} />}
    {creating && <NewAdventure onClose={() => setCreating(false)} onCreated={open} />}
  </div>
}
export default App
