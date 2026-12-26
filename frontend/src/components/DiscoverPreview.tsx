import { useEffect, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { type Adventure, type DiscoverDetail, type DiscoverItem, type DiscoverTab, type PlayMode, api } from '../api'
import { providerName } from '../discoverNames'
import { fillMacros } from '../macros'
import AidDiagnostics from './AidDiagnostics'
import { Modal } from './ScenarioBrowser'

type ImportIssues = Parameters<typeof AidDiagnostics>[0]['issues']


const MODE_HELP: Record<PlayMode, string> = {
  roleplay: 'Talk with the character; its greeting opens the story.',
  adventure: 'The card is the narrator / setting (typical for RPG and scenario cards). You act, the AI narrates.',
  world: 'A persistent world simulation built from the card and its lore.',
}

function defaultMode(tab: DiscoverTab): PlayMode {
  if (tab === 'adventures' || tab === 'scenarios') return 'adventure'
  if (tab === 'worlds' || tab === 'lorebooks') return 'world'
  return 'roleplay'
}

/** Creator-written markdown: no images (they'd load from anywhere), links open outside, raw HTML is not rendered. */
export function SafeMarkdown({ children }: { children: string }) {
  return (
    <ReactMarkdown
      components={{
        img: () => null,
        a: ({ href, children: c }) => (
          <a href={href} target="_blank" rel="noopener noreferrer nofollow" className="text-purple-300 hover:underline">
            {c}
          </a>
        ),
      }}
    >
      {children}
    </ReactMarkdown>
  )
}

type Props = {
  item: DiscoverItem
  tab: DiscoverTab
  adventures: Adventure[]
  blurAdult: boolean
  maxMb: number
  onClose: () => void
  onFavorite: (favorite: boolean) => void
  onImported: (scenarioId: string | null) => void
  onStarted: (adventureId: string) => void
  onOpenScenarios: () => void
}

export default function DiscoverPreview({
  item,
  tab,
  adventures,
  blurAdult,
  maxMb,
  onClose,
  onFavorite,
  onImported,
  onStarted,
  onOpenScenarios,
}: Props) {
  const [detail, setDetail] = useState<DiscoverDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [mode, setMode] = useState<PlayMode>(defaultMode(tab))
  const [greeting, setGreeting] = useState(0)
  const [busy, setBusy] = useState<string | null>(null)
  const [done, setDone] = useState<string | null>(null)
  const [issues, setIssues] = useState<ImportIssues>([])
  const [importedAdventure, setImportedAdventure] = useState<string | null>(null)
  const [revealed, setRevealed] = useState(false)
  const [target, setTarget] = useState('')
  const lore = item.kind === 'lorebook'

  useEffect(() => {
    let alive = true
    api
      .discoverItem(item.provider, item.kind, item.key)
      .then((d) => alive && setDetail(d))
      .catch((e) => alive && setError((e as Error).message))
    return () => {
      alive = false
    }
  }, [item.provider, item.kind, item.key])

  const d = detail ?? null
  const view: DiscoverItem = d ?? item
  const cover = d?.image_full_url || view.thumb_url
  const fav = Boolean(item.favorite)
  const blurred = blurAdult && view.rating === 'nsfw' && !revealed
  const tooBig = Boolean(d?.size_bytes && d.size_bytes > maxMb * 1024 * 1024)
  const name = d?.character?.name || item.title
  const greetingText = d?.greetings[greeting] ? fillMacros(d.greetings[greeting], name, 'you') : ''

  async function run(label: string, body: { play?: boolean; adventure_id?: string }) {
    setBusy(label)
    setError(null)
    setDone(null)
    setIssues([])
    try {
      const r: Awaited<ReturnType<typeof api.discoverImport>> & { diagnostics?: ImportIssues } = await api.discoverImport({
        provider: item.provider,
        kind: item.kind,
        key: item.key,
        item: d ?? item,
        as_mode: lore ? undefined : mode,
        greeting,
        ...body,
      })
      const diagnostics = r.diagnostics ?? []
      setIssues(diagnostics)
      if (r.adventure) {
        onImported(r.scenario?.id ?? null)
        if (diagnostics.some((entry) => entry.status === 'unsupported' || entry.status === 'partial')) {
          setImportedAdventure(r.adventure.id)
          setDone(`Imported “${r.adventure.title}”. Review the compatibility notes before opening it.`)
        } else {
          onStarted(r.adventure.id)
        }
        return
      }
      if (r.scenario) {
        onImported(r.scenario.id)
        setDone(`Imported “${r.scenario.title}” to your Scenarios.`)
      } else if (r.adventure_id) {
        const adv = adventures.find((a) => a.id === r.adventure_id)
        setDone(`Added ${r.added_entries} new world entr${r.added_entries === 1 ? 'y' : 'ies'} to “${adv?.title ?? 'the adventure'}”.`)
      }
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  async function toggleFav() {
    try {
      await api.discoverFavorite(d ?? item, !fav)
      onFavorite(!fav)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <Modal title={view.title} onClose={onClose} wide footer={
          <div className="nx-sheet-actions">
            {importedAdventure ? (
              <button className="btn-primary" onClick={() => onStarted(importedAdventure)}>
                Open imported adventure
              </button>
            ) : !lore ? (
              <>
                <button className="btn-primary" disabled={!d || Boolean(busy) || tooBig} onClick={() => run('play', { play: true })}>
                  {busy === 'play' ? 'Importing…' : '▶ Import & Play'}
                </button>
                <button className="btn" disabled={!d || Boolean(busy) || tooBig} onClick={() => run('import', {})}>
                  {busy === 'import' ? 'Importing…' : 'Import to Scenarios'}
                </button>
              </>
            ) : (
              <>
                <button className="btn-primary" disabled={!d || Boolean(busy)} onClick={() => run('play', { play: true })}>
                  {busy === 'play' ? 'Importing…' : '▶ Play as world'}
                </button>
                <button className="btn" disabled={!d || Boolean(busy)} onClick={() => run('import', {})}>
                  Import to Scenarios
                </button>
                {adventures.length > 0 && (
                  <span className="flex items-center gap-1">
                    <select className="field w-48 py-1 text-xs" aria-label="Adventure to add the lorebook to" value={target} onChange={(e) => setTarget(e.target.value)}>
                      <option value="">Add to adventure…</option>
                      {adventures.map((a) => (
                        <option key={a.id} value={a.id}>
                          {a.title}
                        </option>
                      ))}
                    </select>
                    <button className="btn" disabled={!target || !d || Boolean(busy)} onClick={() => run('add', { adventure_id: target })}>
                      Add
                    </button>
                  </span>
                )}
              </>
            )}
          </div>
    }>
      <div className="nx-preview-grid" data-testid="discover-preview">
        <div className="space-y-2">
          <div className="nx-preview-cover relative rounded-lg overflow-hidden border border-gray-800 bg-gray-950 aspect-[3/4]">
            {cover ? (
              <img
                src={cover}
                alt={`Cover art for ${view.title}`}
                className={`absolute inset-0 w-full h-full object-cover object-top ${blurred ? 'blur-xl scale-110' : ''}`}
              />
            ) : (
              <div className="w-full h-full flex items-center justify-center text-5xl text-gray-700"><span className="nx-no-cover">No cover art</span></div>
            )}
            {blurred && (
              <button className="absolute inset-0 flex flex-col items-center justify-center gap-1 text-xs text-gray-200" onClick={() => setRevealed(true)}>
                <span className="rounded bg-pink-900/80 px-2 py-0.5 font-semibold">18+</span>
                Click to reveal
              </button>
            )}
          </div>
          <div className="text-xs text-gray-400 space-y-0.5">
            <div>
              {providerName(view.provider)}
              {view.creator && <> · by {view.creator}</>}
            </div>
            {view.license && <div>License: {view.license}</div>}
            {view.stats.downloads !== undefined && <div>⬇ {String(view.stats.downloads)} downloads</div>}
            {view.stats.tokens !== undefined && <div>{view.stats.tokens} tokens</div>}
            {d?.size_bytes ? <div>Download: {(d.size_bytes / 1048576).toFixed(1)} MB</div> : null}
            {view.source_url && (
              <a className="text-purple-300 hover:underline" href={view.source_url} target="_blank" rel="noopener noreferrer">
                Open on {providerName(view.provider)} ↗
              </a>
            )}
          </div>
          <button className="btn w-full justify-center" aria-pressed={fav} onClick={toggleFav}>
            {fav ? '♥ Favorited' : '♡ Add to favorites'}
          </button>
        </div>

        <div className="min-w-0 space-y-4">
          {view.tagline && <p className="text-sm text-gray-300">{view.tagline}</p>}
          {view.tags.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {view.tags.map((t) => (
                <span key={t} className="rounded bg-gray-800 px-1.5 py-0.5 text-[11px] text-gray-400">
                  {t}
                </span>
              ))}
            </div>
          )}
          {item.imported_scenario_id && <div className="text-xs text-emerald-300">✓ Already imported — importing again makes another copy.</div>}
          {!d && !error && <div className="text-sm text-gray-500">Loading details…</div>}

          {d && !lore && (
            <fieldset className="space-y-1">
              <legend className="label">Play as</legend>
              <div className="flex flex-wrap gap-2">
                {(['roleplay', 'adventure', 'world'] as PlayMode[]).map((m) => (
                  <label
                    key={m}
                    className={`cursor-pointer rounded border px-2.5 py-1 text-xs ${mode === m ? 'border-purple-500 bg-purple-900/30 text-purple-100' : 'border-gray-700 text-gray-400'}`}
                  >
                    <input type="radio" name="play-mode" className="sr-only" checked={mode === m} onChange={() => setMode(m)} />
                    {m === 'roleplay' ? `Roleplay with ${name}` : m === 'adventure' ? 'Adventure' : 'World simulation'}
                  </label>
                ))}
              </div>
              <p className="text-xs text-gray-500">{MODE_HELP[mode]}</p>
            </fieldset>
          )}

          {d && d.greetings.length > 0 && (
            <section>
              <div className="flex items-center gap-2 mb-1">
                <h4 className="label mb-0">Opening</h4>
                {d.greetings.length > 1 && (
                  <select
                    className="field w-auto py-0.5 text-xs"
                    aria-label="Choose the opening"
                    value={greeting}
                    onChange={(e) => setGreeting(Number(e.target.value))}
                  >
                    {d.greetings.map((_, i) => (
                      <option key={i} value={i}>
                        {i === 0 ? 'Main greeting' : `Alternate ${i}`}
                      </option>
                    ))}
                  </select>
                )}
              </div>
              <div className="prose-story text-sm text-gray-300 border-l-2 border-purple-800 pl-3 max-h-56 overflow-y-auto [&_p]:mb-2">
                <SafeMarkdown>{greetingText}</SafeMarkdown>
              </div>
            </section>
          )}

          {d?.description && (
            <details className="group" open={!d.greetings.length}>
              <summary className="label cursor-pointer select-none">Creator's description</summary>
              <div className="text-sm text-gray-400 max-h-64 overflow-y-auto break-words [&_p]:mb-2 [&_h1]:font-semibold [&_h2]:font-semibold [&_ul]:list-disc [&_ul]:pl-5">
                <SafeMarkdown>{d.description}</SafeMarkdown>
              </div>
            </details>
          )}

          {d && (d.lore_count ?? 0) > 0 && (
            <details>
              <summary className="label cursor-pointer select-none">
                {lore ? 'Entries' : 'Lorebook'} ({d.lore_count})
              </summary>
              <ul className="text-xs text-gray-400 space-y-1 max-h-48 overflow-y-auto">
                {d.lore.map((e, i) => (
                  <li key={i}>
                    <span className="text-gray-200">{e.name}</span>
                    {e.keywords && <span className="text-gray-500"> · {e.keywords}</span>}
                  </li>
                ))}
                {(d.lore_count ?? 0) > d.lore.length && <li className="text-gray-600">…and {(d.lore_count ?? 0) - d.lore.length} more</li>}
              </ul>
            </details>
          )}

          {tooBig && (
            <div className="text-xs text-amber-300" role="alert">
              This download is {(d!.size_bytes! / 1048576).toFixed(0)} MB (mostly bundled expression art) — over your {maxMb} MB limit. Raise it in ⚙
              Settings → Discover, or open it on the site.
            </div>
          )}
          {error && (
            <div className="text-sm text-red-400" role="alert">
              {error}
            </div>
          )}
          <AidDiagnostics issues={issues} testId="discover-import-compatibility" />
          {done && (
            <div className="text-sm text-emerald-300 flex items-center gap-3" role="status">
              {done}
              {!importedAdventure && <button className="btn" onClick={onOpenScenarios}>
                Open Scenarios →
              </button>}
            </div>
          )}


        </div>
      </div>
    </Modal>
  )
}
