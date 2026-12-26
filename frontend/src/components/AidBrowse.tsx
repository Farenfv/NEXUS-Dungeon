import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { type AidBridgeStatus, type AidDraft, type AidOption, type AidPreviewData, type DiscoverItem, api, aidThumbUrl } from '../api'
import { fillPlaceholders, placeholderLabel } from '../placeholders'
import { SafeMarkdown } from './DiscoverPreview'
import { Modal } from './ScenarioBrowser'
import AidDiagnostics from './AidDiagnostics'

const SORT_LABEL: Record<string, string> = {
  trending: 'Trending',
  popular: 'Most popular',
  newest: 'Newest',
  random: 'Surprise me',
}
const GENRES = ['fantasy', 'sci-fi', 'horror', 'mystery', 'romance', 'adventure', 'rpg', 'sandbox', 'comedy', 'isekai', 'modern', 'historical']
const generalRating = (rating: string) => rating === 'Everyone' || rating === 'Teen'

function fmtCount(n: number | undefined): string {
  if (!n) return '0'
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`
  return String(n)
}

type Props = {
  adultListings: boolean
  onStarted: (adventureId: string) => void
  onOpenScenarios: () => void
}

/** Discover → AI Dungeon: browse published scenarios through the browser companion. */
export default function AidBrowse({ adultListings, onStarted, onOpenScenarios }: Props) {
  const [status, setStatus] = useState<AidBridgeStatus | null>(null)
  const [q, setQ] = useState('')
  const [term, setTerm] = useState('')
  const [sort, setSort] = useState('trending')
  const [tag, setTag] = useState('')
  const [ratings, setRatings] = useState<string[]>(['Everyone', 'Teen'])
  const [scripts, setScripts] = useState(false)
  const [items, setItems] = useState<DiscoverItem[]>([])
  const [next, setNext] = useState<number | null>(0)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [preview, setPreview] = useState<DiscoverItem | null>(null)
  const [tick, setTick] = useState(0)
  const run = useRef(0)
  const connected = Boolean(status?.connected)
  const visible = (item: DiscoverItem) => adultListings || item.rating !== 'nsfw'
  const inbox = status?.inbox.filter(visible) ?? []
  const cards = items.filter(visible)

  useEffect(() => {
    let alive = true
    const load = () =>
      api
        .aidBridgeStatus()
        .then((s) => alive && setStatus(s))
        .catch(() => alive && setStatus(null))
    load()
    const t = setInterval(load, 4000)
    return () => {
      alive = false
      clearInterval(t)
    }
  }, [adultListings])

  const fetchPage = useCallback(
    async (offset: number) => {
      const id = ++run.current
      setLoading(true)
      setError(null)
      try {
        const r = await api.aidBridgeSearch({
          q: term,
          sort,
          tag,
          rating: ratings.filter((r) => adultListings || generalRating(r)).join(','),
          scripts,
          offset,
        })
        if (id !== run.current) return
        setItems((old) => {
          const have = new Set(offset ? old.map((i) => i.key) : [])
          return [...(offset ? old : []), ...r.items.filter((i) => !have.has(i.key))]
        })
        setNext(r.has_more ? r.next_offset : null)
      } catch (e) {
        if (id === run.current) setError((e as Error).message)
      } finally {
        if (id === run.current) setLoading(false)
      }
    },
    [term, sort, tag, ratings, scripts, adultListings],
  )

  useEffect(() => {
    if (!connected) return
    // eslint-disable-next-line react-hooks/set-state-in-effect -- reload when the filters change or the companion connects
    void fetchPage(0)
  }, [connected, fetchPage, tick])

  // infinite scroll
  const sentinel = useRef<HTMLDivElement | null>(null)
  useEffect(() => {
    const el = sentinel.current
    if (!el || next === null || loading || error || !items.length) return
    const io = new IntersectionObserver((es) => es[0].isIntersecting && void fetchPage(next), { rootMargin: '600px' })
    io.observe(el)
    return () => io.disconnect()
  }, [next, loading, error, items.length, fetchPage])

  function patch(key: string, change: Partial<DiscoverItem>) {
    setItems((list) => list.map((i) => (i.key === key ? { ...i, ...change } : i)))
  }

  async function favorite(item: DiscoverItem) {
    const fav = !item.favorite
    patch(item.key, { favorite: fav })
    try {
      await api.discoverFavorite(item, fav)
    } catch {
      patch(item.key, { favorite: !fav })
    }
  }

  return (
    <div className="space-y-4" data-testid="aid-browse">
      <CompanionBanner status={status} />

      {inbox.length > 0 && (
        <section className="rounded-lg border border-purple-900/60 bg-purple-950/20 p-3" data-testid="aid-inbox">
          <h3 className="label">Sent from your browser</h3>
          <div className="flex flex-wrap gap-2">
            {inbox.map((i) => (
              <button key={i.key} className="btn" onClick={() => setPreview(i)}>
                ⇪ {i.title}
              </button>
            ))}
          </div>
        </section>
      )}

      {connected && (
        <>
          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault()
              setTerm(q.trim())
            }}
          >
            <input
              className="field flex-1 min-w-56"
              type="search"
              placeholder="Search AI Dungeon scenarios…"
              aria-label="Search AI Dungeon"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
            <button className="btn-primary" type="submit">
              Search
            </button>
            <select className="field w-40" aria-label="Sort AI Dungeon results" value={sort} onChange={(e) => setSort(e.target.value)}>
              {(status?.sorts ?? []).map((s) => (
                <option key={s} value={s}>
                  {SORT_LABEL[s] ?? s}
                </option>
              ))}
            </select>
            {sort === 'random' && (
              <button className="btn" type="button" onClick={() => setTick((t) => t + 1)}>
                ↻ Shuffle
              </button>
            )}
          </form>
          <div className="nx-chip-rail text-xs">
            {GENRES.map((g) => (
              <button
                key={g}
                className={`rounded-full px-2.5 py-1 border ${tag === g ? 'border-purple-500 bg-purple-900/50 text-purple-100' : 'border-gray-800 text-gray-400 hover:border-gray-600'}`}
                aria-pressed={tag === g}
                onClick={() => setTag(tag === g ? '' : g)}
              >
                {g}
              </button>
            ))}
            <span className="mx-1 h-4 w-px bg-gray-800" />
            {(status?.ratings ?? []).filter((r) => adultListings || generalRating(r)).map((r) => (
              <label key={r} className="inline-flex items-center gap-1 text-gray-400">
                <input
                  type="checkbox"
                  checked={ratings.includes(r)}
                  onChange={(e) => setRatings((old) => (e.target.checked ? [...old, r] : old.filter((x) => x !== r)))}
                />
                {r}
              </label>
            ))}
            <label className="inline-flex items-center gap-1 text-gray-400 ml-2" title="Scenarios that use AI Dungeon scripting">
              <input type="checkbox" checked={scripts} onChange={(e) => setScripts(e.target.checked)} />
              Scripted
            </label>
          </div>

          {error && (
            <div className="rounded border border-amber-800 bg-amber-950/40 px-3 py-2 text-sm text-amber-200 flex items-center gap-3" role="alert">
              <span className="flex-1">{error}</span>
              <button className="btn" onClick={() => void fetchPage(items.length && next !== null ? next : 0)}>
                Retry
              </button>
            </div>
          )}

          <div className="nx-discover-grid" data-testid="aid-grid">
            {cards.map((i) => (
              <AidCard key={i.key} item={i} onOpen={() => setPreview(i)} onFavorite={() => void favorite(i)} />
            ))}
            {loading && Array.from({ length: items.length ? 4 : 8 }, (_, n) => <Skeleton key={n} />)}
          </div>
          {!loading && !error && cards.length === 0 && <p className="text-sm text-gray-500 py-8 text-center">No scenarios match.</p>}
          {next !== null && !loading && items.length > 0 && (
            <div className="text-center">
              <button className="btn" onClick={() => void fetchPage(next)}>
                Load more
              </button>
            </div>
          )}
          <div ref={sentinel} />
        </>
      )}

      {preview && visible(preview) && (
        <AidPreview
          shortId={preview.key}
          onClose={() => setPreview(null)}
          onStarted={onStarted}
          onOpenScenarios={onOpenScenarios}
          onChange={(change) => patch(preview.key, change)}
        />
      )}
    </div>
  )
}

function CompanionBanner({ status }: { status: AidBridgeStatus | null }) {
  if (status?.connected) {
    return (
      <div
        className="flex flex-wrap items-center gap-2 rounded-lg border border-emerald-900/70 bg-emerald-950/20 px-3 py-2 text-sm text-emerald-200"
        data-testid="aid-companion"
      >
        <span className="h-2 w-2 rounded-full bg-emerald-400" />
        Companion connected
        <span className="text-xs text-gray-500">
          Results come from your own AI Dungeon tab. For private play on this PC; the creator and link are saved with every import.
        </span>
      </div>
    )
  }
  return (
    <div className="rounded-lg border border-gray-800 bg-gray-900/50 p-4 text-sm text-gray-300 space-y-2" data-testid="aid-companion">
      <div className="flex items-center gap-2 font-medium">
        <span className="h-2 w-2 rounded-full bg-gray-600" />
        Browser companion not connected
      </div>
      <p className="text-xs text-gray-400">
        NEXUS doesn’t contact AI Dungeon itself. A small browser extension lets your own AI Dungeon tab answer NEXUS’s searches, so you can browse and import
        published scenarios here.
      </p>
      <ol className="list-decimal pl-5 text-xs text-gray-400 space-y-0.5">
        <li>
          Open <code className="text-gray-300">brave://extensions</code> (or <code className="text-gray-300">chrome://extensions</code>) and turn on{' '}
          <b className="text-gray-300">Developer mode</b>.
        </li>
        <li>
          Click <b className="text-gray-300">Load unpacked</b> and choose the <code className="text-gray-300">companion</code> folder inside your NEXUS Dungeon
          folder.
        </li>
        <li>
          Open{' '}
          <a className="text-purple-300 hover:underline" href="https://play.aidungeon.com/" target="_blank" rel="noopener noreferrer">
            play.aidungeon.com ↗
          </a>{' '}
          and leave the tab open. This panel connects by itself.
        </li>
      </ol>
    </div>
  )
}

function AidCard({ item, onOpen, onFavorite }: { item: DiscoverItem; onOpen: () => void; onFavorite: () => void }) {
  const [broken, setBroken] = useState(false)
  return (
    <article
      className="nx-discover-card group"
      data-testid="aid-card"
    >
      <div className="relative aspect-video overflow-hidden bg-gray-950">
        {item.thumb && !broken ? (
          <img
            src={aidThumbUrl(item.thumb)}
            alt=""
            loading="lazy"
            referrerPolicy="no-referrer"
            onError={() => setBroken(true)}
            className="absolute inset-0 w-full h-full object-cover transition duration-300 group-hover:scale-105"
          />
        ) : (
          <div className="w-full h-full flex items-center justify-center text-4xl text-gray-700">✦</div>
        )}
        <div className="absolute top-2 left-2 flex flex-wrap gap-1 pointer-events-none">
          <span className="rounded bg-black/70 px-1.5 py-0.5 text-[10px] text-gray-300">{item.stats.aid_rating || 'AI Dungeon'}</span>
          {item.imported_scenario_id && (
            <span className="rounded bg-emerald-900/90 px-1.5 py-0.5 text-[10px] text-emerald-100" data-testid="imported-badge">
              ✓ Imported
            </span>
          )}
        </div>
        <button
          className={`absolute top-1.5 right-1.5 rounded-full w-8 h-8 flex items-center justify-center bg-black/60 text-base ${
            item.favorite ? 'text-pink-400' : 'text-gray-300 opacity-70 group-hover:opacity-100'
          }`}
          aria-label={item.favorite ? `Remove ${item.title} from favorites` : `Add ${item.title} to favorites`}
          aria-pressed={Boolean(item.favorite)}
          onClick={onFavorite}
        >
          {item.favorite ? '♥' : '♡'}
        </button>
      </div>
      <button className="text-left p-3 flex flex-col gap-1 flex-1" onClick={onOpen}>
        <div className="nx-card-title font-medium line-clamp-2">{item.title}</div>
        {item.creator && <div className="text-[11px] text-gray-500 truncate">by {item.creator}</div>}
        {item.tagline && <div className="text-xs text-gray-400 line-clamp-3">{item.tagline}</div>}
        <div className="mt-auto pt-1 flex flex-wrap gap-1">
          {item.tags.slice(0, 3).map((t) => (
            <span key={t} className="rounded bg-gray-800 px-1.5 py-0.5 text-[10px] text-gray-400">
              {t}
            </span>
          ))}
        </div>
        <div className="flex gap-3 text-[10px] text-gray-500">
          <span title="Adventures played">▶ {fmtCount(item.stats.plays)}</span>
          <span title="Votes">▲ {fmtCount(item.stats.votes)}</span>
          <span title="Saves">★ {fmtCount(item.stats.saves)}</span>
        </div>
      </button>
    </article>
  )
}

function Skeleton() {
  return (
    <div className="rounded-lg border border-gray-800 bg-gray-900/40 overflow-hidden animate-pulse" aria-hidden>
      <div className="aspect-video bg-gray-800/50" />
      <div className="p-3 space-y-2">
        <div className="h-3 bg-gray-800 rounded w-3/4" />
        <div className="h-2 bg-gray-800 rounded w-1/2" />
        <div className="h-2 bg-gray-800 rounded w-full" />
      </div>
    </div>
  )
}

// ---------------------------------------------------------------- preview

type PreviewProps = {
  shortId: string
  onClose: () => void
  onStarted: (adventureId: string) => void
  onOpenScenarios: () => void
  onChange?: (change: Partial<DiscoverItem>) => void
}

/** Scenario preview: details, option picker, player questions, Import & Play / Save, optional editing. */
export function AidPreview({ shortId, onClose, onStarted, onOpenScenarios, onChange }: PreviewProps) {
  const [data, setData] = useState<AidPreviewData | null>(null)
  const [draft, setDraft] = useState<AidDraft | null>(null)
  const [edited, setEdited] = useState(false)
  const [customize, setCustomize] = useState(false)
  const [picks, setPicks] = useState<string[]>([]) // chosen option at each level
  const [values, setValues] = useState<Record<string, string>>({})
  const [models, setModels] = useState<string[]>([])
  const [model, setModel] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<'load' | 'play' | 'save' | null>('load')
  const [saved, setSaved] = useState(false)
  const [favorite, setFavorite] = useState(false)

  const children = useCallback((parent: string | null, opts: AidOption[]) => opts.filter((o) => o.parent === parent), [])
  const leaf = useMemo(() => {
    if (!data?.needs_option) return ''
    const last = picks[picks.length - 1]
    return last && !children(last, data.options).length ? last : ''
  }, [data, picks, children])

  useEffect(() => {
    let alive = true
    api
      .models()
      .then((m) => alive && setModels(m.models))
      .catch(() => undefined)
    return () => {
      alive = false
    }
  }, [])

  useEffect(() => {
    let alive = true
    // eslint-disable-next-line react-hooks/set-state-in-effect -- loading state for the fetch below
    setBusy('load')
    api
      .aidBridgeScenario(shortId, leaf)
      .then((d) => {
        if (!alive) return
        setData(d)
        setDraft(d.draft)
        setEdited(false)
        setFavorite(Boolean(d.item.favorite))
        setError(null)
      })
      .catch((e) => alive && setError((e as Error).message))
      .finally(() => alive && setBusy(null))
    return () => {
      alive = false
    }
  }, [shortId, leaf])

  function edit(change: Partial<AidDraft>) {
    setDraft((d) => (d ? { ...d, ...change } : d))
    setEdited(true)
  }

  async function run(play: boolean) {
    if (!data || !draft) return
    setBusy(play ? 'play' : 'save')
    setError(null)
    try {
      const r = await api.aidBridgeImport({
        short_id: shortId,
        option: leaf,
        draft: edited ? draft : undefined,
        play,
        values,
        model,
      })
      onChange?.({ imported_scenario_id: r.scenario.id })
      if (r.adventure) onStarted(r.adventure.id)
      else setSaved(true)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  async function toggleFavorite() {
    if (!data) return
    const fav = !favorite
    setFavorite(fav)
    onChange?.({ favorite: fav })
    await api.discoverFavorite(data.item, fav).catch(() => setFavorite(!fav))
  }

  const item = data?.item
  const blocked = draft?.issues.some((i) => i.severity === 'blocked') ?? false
  const ready = Boolean(data && draft && !blocked && (!data.needs_option || leaf) && busy === null)
  const placeholders = draft?.placeholders ?? []
  const cards = draft?.story_cards.filter((c) => c.include) ?? []
  const levels: { parent: string | null; options: AidOption[] }[] = []
  if (data?.needs_option) {
    let parent: string | null = null
    for (let i = 0; ; i++) {
      const opts = children(parent, data.options)
      if (!opts.length) break
      levels.push({ parent, options: opts })
      if (!picks[i]) break
      parent = picks[i]
    }
  }

  return (
    <Modal testId="aid-preview" title={item?.title ?? 'AI Dungeon scenario'} onClose={onClose} wide footer={data && draft ? (
            <div className="nx-sheet-actions">
              <button className="btn-primary" disabled={!ready} onClick={() => void run(true)}>
                {busy === 'play' ? 'Importing…' : '▶ Import & Play'}
              </button>
              <button className="btn" disabled={!ready} onClick={() => void run(false)}>
                {busy === 'save' ? 'Saving…' : 'Save scenario'}
              </button>
              <button className="btn" aria-pressed={customize} disabled={!ready} onClick={() => setCustomize(!customize)}>
                ✎ {customize ? 'Done customizing' : 'Customize'}
              </button>
              <button className="btn" aria-pressed={favorite} onClick={() => void toggleFavorite()}>
                {favorite ? '♥ Favorited' : '♡ Favorite'}
              </button>
              <a className="btn" href={item?.source_url} target="_blank" rel="noopener noreferrer">
                Open on AI Dungeon ↗
              </a>
            </div>
    ) : undefined}>
      <div className="space-y-4">
        {error && (
          <p className="rounded border border-red-900 bg-red-950/40 px-3 py-2 text-sm text-red-300" role="alert">
            {error}
          </p>
        )}
        {!data && busy === 'load' && <p className="text-sm text-gray-500">Asking your AI Dungeon tab…</p>}
        {data && item && draft && (
          <>
            <div className="flex flex-col sm:flex-row gap-4">
              {item.thumb && (
                <img
                  src={item.thumb}
                  alt=""
                  referrerPolicy="no-referrer"
                  className="sm:w-72 w-full self-start aspect-video object-cover rounded-lg border border-gray-800"
                />
              )}
              <div className="flex-1 min-w-0 space-y-2">
                <div className="text-xs text-gray-500">
                  by <span className="text-gray-300">{item.creator || 'unknown'}</span> · {item.stats.aid_rating || 'Unrated'} · ▶ {fmtCount(item.stats.plays)}{' '}
                  · ▲ {fmtCount(item.stats.votes)}
                  {data.story_card_count > 0 && ` · ${data.story_card_count} story card${data.story_card_count === 1 ? '' : 's'}`}
                </div>
                <p className="text-sm text-gray-300 whitespace-pre-wrap max-h-44 overflow-y-auto pr-1">{draft.description || item.tagline}</p>
                <div className="flex flex-wrap gap-1">
                  {item.tags.map((t) => (
                    <span key={t} className="rounded bg-gray-800 px-1.5 py-0.5 text-[10px] text-gray-400">
                      {t}
                    </span>
                  ))}
                </div>
              </div>
            </div>

            {data.about && (
              <details className="rounded border border-gray-800 px-3 py-2 text-sm">
                <summary className="cursor-pointer text-gray-400">About this scenario</summary>
                <div className="prose prose-invert prose-sm max-w-none mt-2 text-gray-300">
                  <SafeMarkdown>{data.about}</SafeMarkdown>
                </div>
              </details>
            )}

            {levels.length > 0 && (
              <section className="space-y-2" data-testid="aid-options">
                <h4 className="label">Choose your start</h4>
                {levels.map((lv, i) => (
                  <div key={lv.parent ?? 'root'} className="flex flex-wrap gap-1.5">
                    {lv.options.map((o) => (
                      <button
                        key={o.short_id}
                        className={`rounded-full px-3 py-1 text-xs border ${picks[i] === o.short_id ? 'border-purple-500 bg-purple-900/50 text-purple-100' : 'border-gray-700 text-gray-300 hover:border-gray-500'}`}
                        aria-pressed={picks[i] === o.short_id}
                        onClick={() => setPicks([...picks.slice(0, i), o.short_id])}
                      >
                        {o.title || 'Option'}
                      </button>
                    ))}
                  </div>
                ))}
              </section>
            )}

            <AidDiagnostics issues={draft.issues} testId="aid-notes" />

            {(!data.needs_option || leaf) && (
              <>
                {placeholders.length > 0 && (
                  <section className="space-y-2" data-testid="aid-questions">
                    <h4 className="label">Your character & choices</h4>
                    <div className="grid sm:grid-cols-2 gap-2">
                      {placeholders.map((k) => (
                        <label key={k} className="text-xs text-gray-400">
                          {placeholderLabel(k)}
                          <input className="field mt-0.5" value={values[k] ?? ''} onChange={(e) => setValues({ ...values, [k]: e.target.value })} />
                        </label>
                      ))}
                    </div>
                  </section>
                )}

                <section>
                  <h4 className="label">Opening</h4>
                  {customize ? (
                    <textarea className="field h-40" aria-label="Opening" value={draft.opening} onChange={(e) => edit({ opening: e.target.value })} />
                  ) : (
                    <div className="rounded border border-gray-800 bg-gray-950/50 px-4 py-3 text-[15px] leading-relaxed text-gray-200 whitespace-pre-wrap max-h-64 overflow-y-auto font-serif">
                      {fillPlaceholders(draft.opening, values) || <span className="text-gray-600">No opening text.</span>}
                    </div>
                  )}
                </section>

                {customize ? (
                  <section className="grid gap-2">
                    <label className="text-xs text-gray-400">
                      Title
                      <input className="field mt-0.5" value={draft.title} onChange={(e) => edit({ title: e.target.value })} />
                    </label>
                    <label className="text-xs text-gray-400">
                      Plot essentials
                      <textarea className="field h-28 mt-0.5" value={draft.plot_essentials} onChange={(e) => edit({ plot_essentials: e.target.value })} />
                    </label>
                    <label className="text-xs text-gray-400">
                      Author’s note
                      <textarea className="field h-16 mt-0.5" value={draft.authors_note} onChange={(e) => edit({ authors_note: e.target.value })} />
                    </label>
                    <label className="text-xs text-gray-400">
                      AI instructions
                      <textarea className="field h-28 mt-0.5" value={draft.instructions} onChange={(e) => edit({ instructions: e.target.value })} />
                    </label>
                  </section>
                ) : (
                  <div className="grid gap-1.5 text-sm">
                    {(
                      [
                        ['Plot essentials', draft.plot_essentials],
                        ['Author’s note', draft.authors_note],
                        ['AI instructions', draft.instructions],
                      ] as const
                    )
                      .filter(([, v]) => v.trim())
                      .map(([label, v]) => (
                        <details key={label} className="rounded border border-gray-800 px-3 py-2">
                          <summary className="cursor-pointer text-gray-400">{label}</summary>
                          <p className="mt-2 whitespace-pre-wrap text-gray-300 text-xs max-h-60 overflow-y-auto">{v}</p>
                        </details>
                      ))}
                    {cards.length > 0 && (
                      <details className="rounded border border-gray-800 px-3 py-2" data-testid="aid-cards">
                        <summary className="cursor-pointer text-gray-400">World & characters ({cards.length} story card{cards.length === 1 ? '' : 's'})</summary>
                        <ul className="mt-2 space-y-1.5 max-h-72 overflow-y-auto">
                          {cards.slice(0, 80).map((c, n) => (
                            <li key={n} className="text-xs">
                              <span className="rounded bg-gray-800 px-1.5 py-0.5 text-[10px] uppercase text-gray-400 mr-1.5">{c.type || 'lore'}</span>
                              <b className="text-gray-200">{c.title || c.keys.split(',')[0]}</b>
                              <span className="text-gray-500"> — {c.value.slice(0, 160)}</span>
                            </li>
                          ))}
                          {cards.length > 80 && <li className="text-xs text-gray-600">…and {cards.length - 80} more</li>}
                        </ul>
                      </details>
                    )}
                  </div>
                )}

                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <label className="text-xs text-gray-400 inline-flex items-center gap-1.5">
                    Story model
                    <select className="field w-56" value={model} onChange={(e) => setModel(e.target.value)}>
                      <option value="">Default</option>
                      {models.map((m) => (
                        <option key={m} value={m}>
                          {m}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
              </>
            )}

            {saved && (
              <p className="rounded border border-emerald-900 bg-emerald-950/30 px-3 py-2 text-sm text-emerald-200">
                Saved to your scenarios.{' '}
                <button className="underline" onClick={onOpenScenarios}>
                  Open Scenarios →
                </button>
              </p>
            )}


          </>
        )}
      </div>
    </Modal>
  )
}
