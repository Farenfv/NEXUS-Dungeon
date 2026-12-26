import '../phone-browse.css'
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  type Adventure,
  type DiscoverItem,
  type DiscoverMeta,
  type DiscoverQuery,
  type DiscoverSort,
  type DiscoverTab,
  type PlayMode,
  api,
  aidThumbUrl,
} from '../api'
import { useSettings } from '../settingsStore'
import { providerName } from '../discoverNames'
import DiscoverPreview from './DiscoverPreview'
import { AidPreview } from './AidBrowse'
import AidPanel from './AidPanel'
import AidWizard from './AidWizard'
import FileButton from './FileButton'
import { GeneratedCover } from './catalogUi'

type Section = DiscoverTab | 'saved' | 'aidungeon' | 'files'
const AID_COMPANION_ENABLED = import.meta.env.DEV && import.meta.env.VITE_NEXUS_AID_COMPANION === '1'
type SavedList = 'favorites' | 'recent' | 'imported'

const TAB_LABEL: Record<Section, string> = {
  adventures: 'Adventures',
  scenarios: 'Scenarios',
  characters: 'Characters',
  worlds: 'Worlds',
  lorebooks: 'Lorebooks',
  saved: '♥ Saved',
  aidungeon: 'AI Dungeon',
  files: '⇪ From files',
}
const SORT_LABEL: Record<DiscoverSort, string> = { popular: 'Most popular', trending: 'Trending', newest: 'Newest', updated: 'Recently updated' }
const SAVED_LABEL: Record<SavedList, string> = { favorites: 'Favorites', recent: 'Recently viewed', imported: 'Imported' }

type Props = {
  adventures: Adventure[]
  onStarted: (adventureId: string) => void
  onOpenScenarios: () => void
}

export default function DiscoverPage({ adventures, onStarted, onOpenScenarios }: Props) {
  const [meta, setMeta] = useState<DiscoverMeta | null>(null)
  const [metaError, setMetaError] = useState<string | null>(null)
  const [section, setSection] = useState<Section>('adventures')
  const [savedList, setSavedList] = useState<SavedList>('favorites')
  const [provider, setProvider] = useState('all')
  const [sort, setSort] = useState<DiscoverSort>('popular')
  const [genre, setGenre] = useState('')
  const [text, setText] = useState('')
  const [q, setQ] = useState('')
  const [pendingAdult, setPendingAdult] = useState<boolean | null>(null)
  const [adultError, setAdultError] = useState<string | null>(null)
  const [items, setItems] = useState<DiscoverItem[]>([])
  const [page, setPage] = useState(1)
  const [hasMore, setHasMore] = useState(false)
  const [loading, setLoading] = useState(false)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [fatal, setFatal] = useState<string | null>(null)
  const [revealed, setRevealed] = useState<Set<string>>(new Set())
  const [preview, setPreview] = useState<DiscoverItem | null>(null)
  const [reloadTick, setReloadTick] = useState(0)
  const reqId = useRef(0)
  const sentinel = useRef<HTMLDivElement | null>(null)
  const saveSettings = useSettings((state) => state.save)
  // Settings saves publish the authoritative server response. Discover can
  // remain mounted under Settings, so its initial /meta snapshot goes stale.
  const savedMaxMb = useSettings((state) => state.settings?.discover_max_mb)
  const savedAdult = useSettings((state) => state.settings?.discover_adult_listings)
  const savedOnline = useSettings((state) => state.settings?.discover_online)
  // Hide immediately when switching off; wait for readback before showing anything on opt-in.
  const adult = pendingAdult !== false && (savedAdult ?? meta?.discover_adult_listings ?? false)

  const loadMeta = useCallback(() => {
    api
      .discoverMeta()
      .then((m) => {
        setMeta(m)
        setMetaError(null)
      })
      .catch((e) => setMetaError((e as Error).message))
  }, [])

  useEffect(() => {
    let alive = true
    api
      .discoverMeta()
      .then((m) => alive && setMeta(m))
      .catch((e) => alive && setMetaError((e as Error).message))
    return () => {
      alive = false
    }
  }, [])

  // Debounce typing; Enter searches immediately.
  useEffect(() => {
    const t = setTimeout(() => setQ(text.trim()), 450)
    return () => clearTimeout(t)
  }, [text])

  const browsing = section !== 'saved' && section !== 'files' && section !== 'aidungeon'
  const online = savedOnline ?? Boolean(meta?.online)

  const fetchPage = useCallback(
    async (n: number) => {
      if (!meta || (!online && section !== 'saved')) return
      const id = ++reqId.current
      setLoading(true)
      if (n === 1) setFatal(null)
      try {
        if (section === 'saved') {
          const r = await api.discoverSaved(savedList)
          if (id !== reqId.current) return
          setItems(r.items)
          setHasMore(false)
          setErrors({})
        } else if (section !== 'files' && section !== 'aidungeon') {
          const query: DiscoverQuery = { provider, tab: section, q, genre, sort, page: n, adult }
          const r = await api.discoverSearch(query)
          if (id !== reqId.current) return
          setItems((prev) => {
            if (n === 1) return r.items
            const seen = new Set(prev.map((i) => `${i.provider}:${i.key}`))
            return [...prev, ...r.items.filter((i) => !seen.has(`${i.provider}:${i.key}`))]
          })
          setHasMore(r.has_more)
          setErrors(r.errors)
        }
        setPage(n)
      } catch (e) {
        if (id === reqId.current) setFatal((e as Error).message)
      } finally {
        if (id === reqId.current) setLoading(false)
      }
    },
    [meta, online, section, savedList, provider, q, genre, sort, adult],
  )

  // New query → first page.
  useEffect(() => {
    if (!meta || (!online && section !== 'saved') || section === 'files' || section === 'aidungeon') return
    let cancelled = false
    queueMicrotask(() => {
      if (!cancelled) void fetchPage(1)
    })
    return () => {
      cancelled = true
    }
  }, [meta, online, section, fetchPage, reloadTick])

  // Infinite scroll: load the next page when the sentinel scrolls into view.
  useEffect(() => {
    const el = sentinel.current
    if (!el || !hasMore || loading) return
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) void fetchPage(page + 1)
    })
    io.observe(el)
    return () => io.disconnect()
  }, [hasMore, loading, page, fetchPage])

  async function goOnline() {
    await saveSettings({ discover_online: true })
  }

  async function changeAdult(enabled: boolean) {
    setPendingAdult(enabled)
    setAdultError(null)
    if (!enabled) {
      reqId.current++
      setLoading(false)
      setHasMore(false)
      setPreview((item) => item?.rating === 'nsfw' ? null : item)
    }
    try {
      await saveSettings({ discover_adult_listings: enabled })
      // Also refresh after opt-out: the first request may have started before the save.
      setReloadTick((t) => t + 1)
    } catch {
      setAdultError('Could not save your Discover preference. Try again.')
    } finally {
      setPendingAdult(null)
    }
  }

  async function toggleFavorite(item: DiscoverItem) {
    const fav = !item.favorite
    setItems((list) => list.map((i) => (i.provider === item.provider && i.key === item.key ? { ...i, favorite: fav } : i)))
    try {
      await api.discoverFavorite(item, fav)
      if (section === 'saved' && savedList === 'favorites' && !fav) setItems((l) => l.filter((i) => i.key !== item.key || i.provider !== item.provider))
    } catch {
      setItems((list) => list.map((i) => (i.provider === item.provider && i.key === item.key ? { ...i, favorite: !fav } : i)))
    }
  }

  function markImported(item: DiscoverItem, scenarioId: string | null) {
    setItems((list) => list.map((i) => (i.provider === item.provider && i.key === item.key ? { ...i, imported_scenario_id: scenarioId } : i)))
  }

  const blur = meta?.blur_adult_thumbs ?? false
  const visibleItems = items.filter((item) => (adult || item.rating !== 'nsfw') && (AID_COMPANION_ENABLED || item.provider !== 'aidungeon'))
  const providersForTab = meta?.providers.filter((p) => p.enabled && (!browsing || p.tabs.includes(section as DiscoverTab))) ?? []

  if (metaError) {
    return (
      <div className="nx-browse"><div className="nx-catalog"><div role="alert" className="nx-alert" data-tone="danger">
        <div className="nx-alert-body"><strong>Couldn't load Discover</strong>{metaError} Check that NEXUS is running on this PC.</div>
        <button className="btn btn-sm" onClick={loadMeta}>
          Retry
        </button>
      </div></div></div>
    )
  }
  if (!meta) return <div className="nx-browse" aria-busy="true"><div className="nx-catalog"><p className="nx-count" role="status">Loading Discover…</p><div className="nx-discover-grid">{Array.from({ length: 8 }).map((_, i) => <SkeletonCard key={i} />)}</div></div></div>

  return (
    <div className="nx-browse" data-testid="discover">
      <div className="nx-catalog">
        <header className="nx-catalog-heading catalog-heading-row">
          <div>
            <p className="nx-eyebrow">Beyond your bookshelf</p>
            <h2>Discover</h2>
            <p>
              Community adventures, characters and lorebooks — preview, then Import &amp; Play. Imports are saved locally and play offline.
            </p>
          </div>
          <span className="discover-status" title={online ? 'Online library browsing is on. Switch it off in Settings → Discover.' : 'Online library browsing is off.'}>
            <span className="nx-status-dot" data-state={online ? 'ok' : 'off'} />{online ? 'Online libraries on' : 'Offline — online libraries off'}
          </span>
        </header>

        <div role="tablist" aria-label="Discover sections" className="nx-tab-rail">
          {(['adventures', 'scenarios', 'characters', 'worlds', 'lorebooks', 'saved', 'aidungeon', 'files'] as Section[]).map((s) => (
            <button
              key={s}
              role="tab"
              aria-selected={section === s}
              tabIndex={section === s ? 0 : -1}
              onKeyDown={(event) => {
                if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
                event.preventDefault()
                const tabs = Array.from(event.currentTarget.parentElement!.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
                const index = tabs.indexOf(event.currentTarget)
                const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length
                tabs[next].focus()
                tabs[next].click()
                tabs[next].scrollIntoView({ block: 'nearest', inline: 'nearest' })
              }}
              className={s === 'saved' ? 'ml-auto' : undefined}
              onClick={() => {
                if (section === s) return
                reqId.current++
                setLoading(false)
                setSection(s)
                setItems([])
                setHasMore(false)
              }}
            >
              {TAB_LABEL[s]}
            </button>
          ))}
        </div>

        {section !== 'files' && (
          <div className="discover-toolbar">
            <label>
              <input type="checkbox" checked={pendingAdult ?? adult} disabled={pendingAdult !== null}
                onChange={(e) => void changeAdult(e.target.checked)} aria-describedby="discover-adult-help" />
              Include adult (18+) listings
            </label>
            <p id="discover-adult-help">Off by default. Only turn on if you’re 18 or older — it changes Discover listings and covers, not your stories.</p>
            {adultError && <p role="alert" className="text-red-300">{adultError}</p>}
          </div>
        )}

        {section === 'aidungeon' ? (
          <AidPanel companionEnabled={AID_COMPANION_ENABLED} adultListings={adult} onStarted={onStarted} onOpenScenarios={onOpenScenarios} />
        ) : section === 'files' ? (
          <FilesPanel onStarted={onStarted} onOpenScenarios={onOpenScenarios} />
        ) : !online && section !== 'saved' ? (
          <OfflinePanel meta={meta} onEnable={goOnline} />
        ) : (
          <>
            {browsing && (
              <div className="nx-discover-controls">
                <form
                  className="min-w-0"
                  role="search"
                  onSubmit={(e) => {
                    e.preventDefault()
                    setQ(text.trim())
                  }}
                >
                  <input
                    className="field"
                    type="search"
                    aria-label="Search community libraries"
                    placeholder={`Search ${TAB_LABEL[section].toLowerCase()}…`}
                    value={text}
                    onChange={(e) => setText(e.target.value)}
                  />
                </form>
                <select className="field w-44" aria-label="Provider" value={provider} onChange={(e) => setProvider(e.target.value)}>
                  <option value="all">All providers</option>
                  {meta.providers
                    .filter((p) => p.enabled)
                    .map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                </select>
                <select className="field w-44" aria-label="Sort" value={sort} onChange={(e) => setSort(e.target.value as DiscoverSort)}>
                  {meta.sorts.map((s) => (
                    <option key={s} value={s}>
                      {SORT_LABEL[s]}
                    </option>
                  ))}
                </select>
              </div>
            )}
            {browsing && (
              <div className="nx-chip-rail" aria-label="Genres">
                {[{ id: '', label: 'All genres' }, ...meta.genres].map((g) => (
                  <button
                    key={g.id || 'all'}
                    aria-pressed={genre === g.id}
                    onClick={() => setGenre(g.id)}
                  >
                    {g.label}
                  </button>
                ))}
              </div>
            )}
            {section === 'saved' && (
              <div className="nx-chip-rail">
                {(['favorites', 'recent', 'imported'] as SavedList[]).map((l) => (
                  <button
                    key={l}
                    aria-pressed={savedList === l}
                    onClick={() => setSavedList(l)}
                  >
                    {SAVED_LABEL[l]}
                  </button>
                ))}
                {savedList === 'recent' && items.length > 0 && (
                  <button
                    className="btn ml-auto"
                    onClick={async () => {
                      await api.discoverClearRecent()
                      setItems([])
                    }}
                  >
                    Clear history
                  </button>
                )}
              </div>
            )}

            {browsing && providersForTab.length === 0 && (
              <div className="nx-alert mb-3" data-tone="info"><div className="nx-alert-body">No enabled provider publishes {TAB_LABEL[section].toLowerCase()}. Turn providers on in Settings → Discover.</div></div>
            )}
            {Object.entries(errors).map(([pid, msg]) => (
              <div key={pid} role="alert" className="nx-alert mb-3" data-tone="warning">
                <div className="nx-alert-body"><strong>{providerName(pid)} didn’t respond</strong>{msg} Results from other providers are still shown.</div>
                <button className="btn btn-sm" onClick={() => setReloadTick((t) => t + 1)}>
                  Retry
                </button>
              </div>
            ))}
            {fatal && (
              <div role="alert" className="nx-alert mb-3" data-tone="danger">
                <div className="nx-alert-body"><strong>Discover couldn’t load results</strong>{fatal} Check your connection, then retry. Your library is unaffected.</div>
                <button className="btn btn-sm" onClick={() => setReloadTick((t) => t + 1)}>
                  Retry
                </button>
              </div>
            )}

            <p className="nx-count mb-3" data-testid="discover-count" aria-live="polite">{visibleItems.length} loaded{hasMore ? ' · more to explore' : ''}{loading ? ' · loading…' : ''}</p>
            <div
              className={`nx-discover-grid transition-opacity ${loading && page === 1 && items.length > 0 ? 'opacity-50' : ''}`}
              data-testid="discover-grid"
              aria-busy={loading}
            >
              {visibleItems.map((it) => (
                <ItemCard
                  key={`${it.provider}:${it.kind}:${it.key}`}
                  item={it}
                  cover={it.provider === 'aidungeon' ? (online ? aidThumbUrl(it.thumb) : '') : (it.thumb_url ?? '')}
                  blurred={blur && it.rating === 'nsfw' && !revealed.has(`${it.provider}:${it.key}`)}
                  onReveal={() => setRevealed((s) => new Set(s).add(`${it.provider}:${it.key}`))}
                  onOpen={() => setPreview(it)}
                  onFavorite={() => toggleFavorite(it)}
                />
              ))}
              {loading && visibleItems.length === 0 && Array.from({ length: 8 }).map((_, i) => <SkeletonCard key={i} />)}
            </div>
            {!loading && visibleItems.length === 0 && !fatal && (
              <div className="nx-empty discover-empty">
                {section === 'saved'
                  ? savedList === 'favorites'
                    ? 'No favorites yet — tap ♥ on anything you like.'
                    : savedList === 'recent'
                      ? 'Nothing viewed yet.'
                      : 'Nothing imported from Discover yet.'
                  : 'Nothing found. Try another search, genre or provider.'}
              </div>
            )}
            <div ref={sentinel} className="h-8" />
            {hasMore && (
              <div className="flex justify-center pb-6">
                <button className="btn" disabled={loading} onClick={() => fetchPage(page + 1)}>
                  {loading ? 'Loading…' : 'Load more'}
                </button>
              </div>
            )}
            {loading && items.length > 0 && <div className="text-center text-xs text-gray-500 pb-6">Loading…</div>}
          </>
        )}
      </div>

      {AID_COMPANION_ENABLED && preview && (adult || preview.rating !== 'nsfw') && preview.provider === 'aidungeon' && (
        <AidPreview
          shortId={preview.key}
          onClose={() => setPreview(null)}
          onStarted={onStarted}
          onOpenScenarios={onOpenScenarios}
          onChange={(change) => setItems((list) => list.map((i) => (i.provider === 'aidungeon' && i.key === preview.key ? { ...i, ...change } : i)))}
        />
      )}
      {preview && (adult || preview.rating !== 'nsfw') && preview.provider !== 'aidungeon' && (
        <DiscoverPreview
          item={preview}
          tab={browsing ? (section as DiscoverTab) : preview.kind === 'lorebook' ? 'lorebooks' : 'characters'}
          adventures={adventures}
          blurAdult={blur}
          maxMb={savedMaxMb ?? meta.max_mb}
          onClose={() => setPreview(null)}
          onFavorite={(fav) => {
            setItems((list) => list.map((i) => (i.provider === preview.provider && i.key === preview.key ? { ...i, favorite: fav } : i)))
            setPreview({ ...preview, favorite: fav })
          }}
          onImported={(scenarioId) => markImported(preview, scenarioId)}
          onStarted={onStarted}
          onOpenScenarios={onOpenScenarios}
        />
      )}
    </div>
  )
}

function fmt(n: number | string | undefined): string {
  if (n === undefined || n === null || n === '') return ''
  if (typeof n === 'string') return n
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`
  return String(n)
}

function ItemCard({
  item,
  cover,
  blurred,
  onReveal,
  onOpen,
  onFavorite,
}: {
  item: DiscoverItem
  cover: string
  blurred: boolean
  onReveal: () => void
  onOpen: () => void
  onFavorite: () => void
}) {
  const [broken, setBroken] = useState('')
  return (
    <article
      className="nx-discover-card group"
      data-testid="discover-card"
    >
      <div className="relative overflow-hidden">
        {cover && broken !== cover ? (
          <img
            src={cover}
            alt=""
            loading="lazy"
            onError={() => setBroken(cover)}
            className={`absolute inset-0 w-full h-full object-cover object-top transition ${blurred ? 'blur-xl scale-110' : ''}`}
          />
        ) : (
          <GeneratedCover title={item.title} className="absolute inset-0 w-full h-full" />
        )}
        {blurred && (
          <button
            className="absolute inset-0 flex flex-col items-center justify-center gap-1 bg-black/30 text-xs text-gray-200"
            onClick={onReveal}
            aria-label={`Reveal adult cover for ${item.title}`}
          >
            <span className="rounded bg-pink-900/80 px-2 py-0.5 font-semibold">18+</span>
            Click to reveal
          </button>
        )}
        <div className="discover-card-badges">
          <span>{providerName(item.provider)}</span>
          {item.rating === 'nsfw' && !blurred && <span className="is-adult">18+</span>}
          {item.imported_scenario_id && (
            <span className="is-imported" data-testid="imported-badge">
              ✓ Imported
            </span>
          )}
        </div>
        <button
          className="discover-fav"
          aria-label={item.favorite ? `Remove ${item.title} from favorites` : `Add ${item.title} to favorites`}
          aria-pressed={Boolean(item.favorite)}
          onClick={onFavorite}
        >
          {item.favorite ? '♥' : '♡'}
        </button>
      </div>
      <button className="discover-card-body" onClick={onOpen}>
        <h3 className="nx-card-title font-medium line-clamp-2">{item.title}</h3>
        {item.creator && <span className="discover-card-creator">by {item.creator}</span>}
        {item.tagline && <span className="discover-card-tagline">{item.tagline}</span>}
        {item.tags.length > 0 && <span className="discover-card-tags">
          {item.tags.slice(0, 3).map((t) => (
            <span key={t}>{t}</span>
          ))}
        </span>}
        <span className="discover-card-stats">
          {item.stats.downloads !== undefined && <span title="Downloads">⬇ {fmt(item.stats.downloads)}</span>}
          {item.stats.chats !== undefined && <span title="Chats">{fmt(item.stats.chats)} chats</span>}
          {item.stats.tokens !== undefined && <span title="Size in tokens">{fmt(item.stats.tokens)} tok</span>}
          {item.license && <span title="License">{item.license}</span>}
        </span>
        <span className="nx-card-link">Preview →</span>
      </button>
    </article>
  )
}

function SkeletonCard() {
  return (
    <div className="discover-skeleton" aria-hidden>
      <div className="nx-skeleton" />
      <div>
        <div className="nx-skeleton" style={{ height: 14, width: '75%' }} />
        <div className="nx-skeleton" style={{ height: 10, width: '45%' }} />
        <div className="nx-skeleton" style={{ height: 10, width: '90%' }} />
      </div>
    </div>
  )
}

function OfflinePanel({ meta, onEnable }: { meta: DiscoverMeta; onEnable: () => Promise<void> }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  return (
    <div className="discover-offline" data-testid="discover-offline">
      <h3>Browse online libraries?</h3>
      <p>
        Online library browsing is optional. When it's on, the sites below receive your <b>searches</b>, filters, and requests for covers and <b>items you open or import</b>.
        These requests do not include your saved story text. Imported content is saved locally and can be played with installed local models while offline.
      </p>
      <ul className="discover-providers">
        {meta.providers.map((p) => (
          <li key={p.id}>
            <strong>{p.name}</strong>
            <span className="discover-links">
              <a href={p.site} target="_blank" rel="noopener noreferrer">
                {p.site.replace('https://', '')} ↗
              </a>
              <a href={p.terms_url} target="_blank" rel="noopener noreferrer">
                terms ↗
              </a>
            </span>
            <p>{p.note}</p>
          </li>
        ))}
      </ul>
      <p className="nx-help">
        Not included: AI Dungeon (no public API; its terms forbid downloading), Pygmalion and Character Tavern (their terms / robots rules forbid
        automated access). Cards downloaded from those sites in a browser can be imported under “From files”, as can your own AI Dungeon exports.
      </p>
      <div className="about-actions">
        <button
          className="btn-primary"
          disabled={busy}
          onClick={async () => {
            setBusy(true)
            setError(null)
            try {
              await onEnable()
            } catch (e) {
              setError((e as Error).message)
            } finally {
              setBusy(false)
            }
          }}
        >
          Browse online libraries
        </button>
        <span className="nx-help">You can switch this off again in Settings → Discover.</span>
      </div>
      {error && <div role="alert" className="nx-alert" data-tone="danger"><div className="nx-alert-body"><strong>Couldn’t turn on online browsing</strong>{error}</div></div>}
    </div>
  )
}

function FilesPanel({ onStarted, onOpenScenarios }: { onStarted: (id: string) => void; onOpenScenarios: () => void }) {
  const [mode, setMode] = useState<PlayMode | ''>('')
  const [wizard, setWizard] = useState(false)
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null)
  const [result, setResult] = useState<{ scenarios: number; adventures: { id: string; title: string }[] } | null>(null)
  return (
    <div className="max-w-2xl space-y-4" data-testid="discover-files">
      <p className="text-sm text-gray-300">Import files you already have — nothing goes online:</p>
      <div className="rounded border border-purple-900 bg-purple-950/20 p-3 text-sm text-gray-300 flex flex-wrap items-center gap-3">
        <span className="flex-1 min-w-60">
          Building an <b>AI Dungeon scenario</b> from its parts (prompt, plot essentials, author’s note, instructions, story cards)? Use the
          wizard — it previews everything and asks for your character’s details.
        </span>
        <button className="btn-primary" onClick={() => setWizard(true)}>
          Open scenario wizard
        </button>
      </div>
      {wizard && <AidWizard onClose={() => setWizard(false)} onStarted={onStarted} />}
      <ul className="text-sm text-gray-400 list-disc pl-5 space-y-1">
        <li>
          <b className="text-gray-300">Character cards</b> — PNG, JSON (V1/V2/V3) or CHARX, from SillyTavern, Chub, RisuAI, Pygmalion, Character Tavern…
        </li>
        <li>
          <b className="text-gray-300">Lorebooks</b> — SillyTavern World Info JSON or card lorebooks → a world scenario.
        </li>
        <li>
          <b className="text-gray-300">Your AI Dungeon exports</b> — adventure or scenario JSON, story-card exports, or a .zip of an{' '}
          <a className="text-purple-300 hover:underline" href="https://github.com/andrew36999/AIDungeon_Exporter" target="_blank" rel="noopener noreferrer">
            AIDungeon_Exporter
          </a>{' '}
          folder. Adventures keep their full history, memory, author's note and story cards.
        </li>
      </ul>
      <div className="flex flex-wrap items-center gap-3">
        <label className="text-xs text-gray-400" htmlFor="file-mode">
          Cards play as
        </label>
        <select id="file-mode" className="field w-56" value={mode} onChange={(e) => setMode(e.target.value as PlayMode | '')}>
          <option value="">Roleplay with the character</option>
          <option value="adventure">Adventure (card is the narrator/setting)</option>
          <option value="world">World simulation</option>
        </select>
        <FileButton
          label="⇪ Choose file…"
          accept=".png,.json,.charx,.zip,image/png,application/json,application/zip"
          className="btn-primary"
          testId="discover-import-file"
          onFile={async (f) => {
            setMsg(null)
            setResult(null)
            try {
              const r = await api.discoverImportFile(f, mode || undefined)
              setResult({ scenarios: r.scenarios.length, adventures: r.adventures.map((a) => ({ id: a.id, title: a.title })) })
              const parts = []
              if (r.scenarios.length) parts.push(`${r.scenarios.length} scenario${r.scenarios.length > 1 ? 's' : ''} (${r.scenarios.map((s) => s.title).join(', ')})`)
              if (r.adventures.length) parts.push(`${r.adventures.length} adventure${r.adventures.length > 1 ? 's' : ''}`)
              setMsg({ ok: true, text: `Imported ${parts.join(' and ')}.` })
            } catch (e) {
              setMsg({ ok: false, text: (e as Error).message })
            }
          }}
        />
      </div>
      {msg && (
        <div role="status" className={`text-sm ${msg.ok ? 'text-emerald-300' : 'text-red-400'}`}>
          {msg.text}
        </div>
      )}
      {result && (
        <div className="flex flex-wrap gap-2">
          {result.scenarios > 0 && (
            <button className="btn" onClick={onOpenScenarios}>
              Open Scenarios →
            </button>
          )}
          {result.adventures.slice(0, 6).map((a) => (
            <button key={a.id} className="btn" onClick={() => onStarted(a.id)}>
              ▶ {a.title}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
