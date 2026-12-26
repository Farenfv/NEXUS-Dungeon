import { useEffect, useMemo, useState } from 'react'
import { type Adventure, type Experience, api, imageUrl } from '../api'
import FileButton from './FileButton'
import Icon from './Icons'
import { EXPERIENCES, effectiveExperience } from './adaptive/experiences'
import { ExperienceBadge, GeneratedCover } from './catalogUi'
import { friendlyModelName, fullDate, relativeTime, shortDate } from './catalogFormat'

const EXPERIENCE_KEYS = Object.keys(EXPERIENCES) as Experience[]

/** The hero shows a real character portrait when this adventure already has a
 *  finished one; otherwise a typographic cover generated from the title. */
function HeroCover({ adventure }: { adventure: Adventure }) {
  const [portrait, setPortrait] = useState<{ id: string; src: string } | null>(null)
  const [broken, setBroken] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    api.characters(adventure.id, controller.signal)
      .then((cast) => { const withArt = cast.find((c) => c.portrait_id); setPortrait(withArt?.portrait_id ? { id: adventure.id, src: imageUrl(withArt.portrait_id) } : null) })
      .catch(() => { /* No cast or offline: keep the generated cover. */ })
    return () => controller.abort()
  }, [adventure.id])
  const src = portrait?.id === adventure.id ? portrait.src : ''
  return <div className="home-hero-art">
    {src && broken !== src ? <img src={src} alt="" onError={() => setBroken(src)} /> : <GeneratedCover title={adventure.title} experience={effectiveExperience(adventure)} caption />}
  </div>
}

type Props = {
  adventures: Adventure[]
  loaded?: boolean
  onOpen: (id: string) => void
  onCreated: (id: string, adventure?: Adventure) => void
  onBrowse: () => void
  onDiscover?: () => void
  onCreate: () => void
}

export default function Library({ adventures, loaded = true, onOpen, onCreated, onBrowse, onDiscover, onCreate }: Props) {
  const [query, setQuery] = useState('')
  const [experience, setExperience] = useState<Experience | 'all'>('all')
  const [sort, setSort] = useState('updated')
  const [importError, setImportError] = useState<string | null>(null)
  const recent = useMemo(() => [...adventures].sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0], [adventures])
  const counts = useMemo(() => {
    const out: Partial<Record<Experience, number>> = {}
    for (const a of adventures) { const e = effectiveExperience(a); out[e] = (out[e] ?? 0) + 1 }
    return out
  }, [adventures])
  const shown = useMemo(() => adventures
    .filter((a) => (experience === 'all' || effectiveExperience(a) === experience) && `${a.title} ${a.description}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()))
    .sort((a, b) => sort === 'title' ? a.title.localeCompare(b.title) : sort === 'created' ? b.created_at.localeCompare(a.created_at) : b.updated_at.localeCompare(a.updated_at)), [adventures, experience, query, sort])
  const filtered = Boolean(query.trim()) || experience !== 'all'
  function clearFilters() { setQuery(''); setExperience('all') }

  async function importFile(file: File) {
    setImportError(null)
    try { const adv = await api.importAdventure(file); onCreated(adv.id, adv) } catch (e) { setImportError((e as Error).message) }
  }

  return <div className="library-page nx-page home-page">
    <div className="nx-page-inner home-inner">
      <header className="nx-page-heading home-heading">
        <div>
          <p className="nx-eyebrow">Home</p>
          <h2>Your library</h2>
          <p>{!loaded ? 'Opening your library…' : adventures.length ? `${adventures.length} adventure${adventures.length === 1 ? '' : 's'} saved on this PC. Pick up where you left off.` : 'Stories you start are saved here, on this PC.'}</p>
        </div>
        <div className="library-heading-actions">
          <FileButton label="Import" title="Import a .nexus.zip (or .json) exported from NEXUS Dungeon" accept=".zip,.json,application/zip,application/json" className="btn" icon={<Icon name="upload" size={17} />} onFile={importFile} />
          <button className="btn-primary" onClick={onCreate}><Icon name="plus" size={17} />New adventure</button>
        </div>
      </header>
      {importError && <div className="nx-alert home-alert" data-tone="danger" role="alert"><Icon name="alert" size={18} /><div className="nx-alert-body"><strong>That file couldn’t be imported</strong>{importError}</div><button className="btn btn-sm" onClick={() => setImportError(null)}>Dismiss</button></div>}

      {!loaded && <div className="home-top" aria-hidden="true"><div className="home-hero nx-skeleton home-skeleton" /><div className="home-start nx-skeleton home-skeleton" /></div>}

      {loaded && <div className={`home-top ${recent ? '' : 'is-solo'}`}>
        {recent && <section className="library-resume home-hero" aria-label="Continue reading" data-experience={effectiveExperience(recent)}>
          <HeroCover adventure={recent} />
          <div className="library-resume-copy home-hero-copy">
            <p className="nx-eyebrow">Continue playing</p>
            <h3>{recent.title}</h3>
            <div className="home-hero-tags"><ExperienceBadge experience={effectiveExperience(recent)} /><span className="home-meta" title={fullDate(recent.updated_at)}><Icon name="clock" size={14} />Updated {relativeTime(recent.updated_at)}</span></div>
            {recent.description && <p className="library-resume-description">{recent.description}</p>}
            <dl className="home-hero-facts">
              <div><dt>Narrator</dt><dd title={recent.model_name || undefined}>{recent.model_name ? friendlyModelName(recent.model_name) : 'App default'}</dd></div>
              <div><dt>Memory window</dt><dd>{Math.round(recent.context_tokens / 1024)}K tokens</dd></div>
              <div><dt>Started</dt><dd title={fullDate(recent.created_at)}>{shortDate(recent.created_at)}</dd></div>
            </dl>
            <button className="btn-primary btn-lg" aria-label={`Continue ${recent.title}`} onClick={() => onOpen(recent.id)}><Icon name="play" size={17} /><span>Continue playing</span></button>
          </div>
        </section>}
        {!adventures.length && <section className="home-welcome" aria-labelledby="home-welcome-title">
          <span className="home-welcome-mark" aria-hidden="true"><Icon name="book" size={26} /></span>
          <h3 id="home-welcome-title">Your next story starts here</h3>
          <p>Start with a ready-made scenario, bring in a community card from Discover, or create a blank adventure and make it your own.</p>
          <div className="home-welcome-actions"><button className="btn" onClick={onBrowse}>Browse scenarios<Icon name="arrow" size={16} /></button>{onDiscover && <button className="btn" onClick={onDiscover}>Explore community stories</button>}</div>
        </section>}
        <aside className="home-start" aria-label="Start something new">
          <p className="home-start-title">Start something new</p>
          <button className="home-tile" onClick={onBrowse}><span className="home-tile-icon"><Icon name="layers" size={18} /></span><span><strong>Start from a scenario</strong><small>Ready-made beginnings and your saved scenarios</small></span></button>
          {onDiscover && <button className="home-tile" onClick={onDiscover}><span className="home-tile-icon"><Icon name="compass" size={18} /></span><span><strong>Explore community stories</strong><small>Preview cards from online libraries (opt-in)</small></span></button>}
          <FileButton label="Import a saved adventure" title="Import a .nexus.zip (or .json) exported from NEXUS Dungeon" accept=".zip,.json,application/zip,application/json" className="home-tile" icon={<span className="home-tile-icon"><Icon name="upload" size={18} /></span>} labelClassName="home-tile-label" onFile={importFile} />
        </aside>
      </div>}

      {adventures.length > 0 && <>
        <div className="home-toolbar">
          <label className="nx-search"><Icon name="search" size={17} /><input className="field" aria-label="Search adventures" placeholder="Search by title or description" value={query} onChange={(e) => setQuery(e.target.value)} />{query && <button type="button" className="search-clear" aria-label="Clear search" onClick={() => setQuery('')}><Icon name="close" size={15} /></button>}</label>
          <label className="home-sort"><span>Sort</span><select className="field" aria-label="Sort adventures" value={sort} onChange={(e) => setSort(e.target.value)}><option value="updated">Recently played</option><option value="created">Newest created</option><option value="title">Title A–Z</option></select></label>
        </div>
        <div className="home-filters" role="group" aria-label="Filter by experience">
          <button type="button" className="nx-chip" aria-pressed={experience === 'all'} onClick={() => setExperience('all')}>All <span>{adventures.length}</span></button>
          {EXPERIENCE_KEYS.filter((key) => counts[key]).map((key) => <button type="button" key={key} className="nx-chip home-chip" data-experience={key} aria-pressed={experience === key} onClick={() => setExperience(key)}><i />{EXPERIENCES[key].label} <span>{counts[key]}</span></button>)}
        </div>
        <div className="nx-section-label home-section-label"><h3>{filtered ? 'Search results' : 'All adventures'} <span className="library-count">{shown.length}</span></h3>{filtered && shown.length > 0 && <button className="btn-ghost btn-sm library-clear-filters" onClick={clearFilters}>Clear filters</button>}</div>
      </>}
      <div className="library-list home-grid">{shown.map((a) => {
        const exp = effectiveExperience(a)
        return <button className="library-entry home-card" key={a.id} aria-label={`Resume ${a.title}`} onClick={() => onOpen(a.id)} data-experience={exp}>
          <GeneratedCover title={a.title} experience={exp} className="home-card-cover" />
          <span className="library-entry-copy">
            <ExperienceBadge experience={exp} />
            <span className="library-entry-title">{a.title}</span>
            {a.description && <span className="library-entry-description">{a.description}</span>}
            <span className="library-entry-meta" title={fullDate(a.updated_at)}><Icon name="clock" size={13} />Updated {relativeTime(a.updated_at)}</span>
          </span>
          <span className="library-entry-action" aria-hidden="true"><span>Resume</span><Icon name="arrow" size={16} /></span>
        </button>
      })}</div>
      {adventures.length > 0 && shown.length === 0 && <div className="nx-empty home-empty"><Icon name="search" size={28} /><h3>No matching adventures</h3><p>Try another title or description, or show every experience.</p><button className="btn" onClick={clearFilters}>Clear filters</button></div>}
    </div>
  </div>
}
