import { useEffect, useState } from 'react'
import { type AidLink, api } from '../api'
import AidBrowse from './AidBrowse'
import AidWizard from './AidWizard'

const AID_URL = /^https:\/\/(play\.)?aidungeon\.(com|io)\/(scenario|adventure)\/([A-Za-z0-9_-]{3,40})(\/[^\s?#]*)?([?#].*)?$/

type Props = { companionEnabled: boolean; adultListings: boolean; onStarted: (adventureId: string) => void; onOpenScenarios: () => void }

/** AI Dungeon in Discover. Browsing and one-click import go through the browser companion
 *  (AidBrowse): the user's own AI Dungeon tab answers NEXUS, and NEXUS itself never contacts
 *  AI Dungeon. Below that: saved links and the file wizard for the user's own exports. */
export default function AidPanel({ companionEnabled, adultListings, onStarted, onOpenScenarios }: Props) {
  const [url, setUrl] = useState('')
  const [title, setTitle] = useState('')
  const [links, setLinks] = useState<AidLink[]>([])
  const [error, setError] = useState<string | null>(null)
  const [wizardFor, setWizardFor] = useState<string | null>(null)
  const valid = AID_URL.test(url.trim())

  useEffect(() => {
    let alive = true
    api
      .aidLinks()
      .then((r) => alive && setLinks(r.links))
      .catch(() => alive && setLinks([]))
    return () => {
      alive = false
    }
  }, [])

  async function saveLink() {
    setError(null)
    try {
      const l = await api.aidSaveLink(url.trim(), title.trim())
      setLinks((ls) => [l, ...ls.filter((x) => x.key !== l.key)])
      setUrl('')
      setTitle('')
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <div className="space-y-8" data-testid="discover-aidungeon">
      {companionEnabled ? <AidBrowse adultListings={adultListings} onStarted={onStarted} onOpenScenarios={onOpenScenarios} /> : (
        <div className="nx-alert" data-tone="info">
          <div className="nx-alert-body"><strong>Automatic browsing is paused</strong>Import your AI Dungeon exports below. No browser extension is required.</div>
        </div>
      )}
      <div className="max-w-3xl space-y-1 border-t border-gray-800 pt-6">
        <h3 className="text-sm font-semibold text-gray-200">Links & your own exports</h3>
        <p className="text-xs text-gray-500">
          Save links to{' '}
          <a className="text-purple-300 hover:underline" href="https://play.aidungeon.com/discover" target="_blank" rel="noopener noreferrer">
            AI Dungeon’s Discover ↗
          </a>{' '}
          and import files you exported with the <b>scenario wizard</b>. Saved links stay on this PC.
        </p>
      </div>

      <section className="max-w-3xl space-y-2">
        <h3 className="label">Open or save a scenario link</h3>
        <div className="flex flex-wrap gap-2">
          <input
            className="field flex-1 min-w-72"
            placeholder="https://play.aidungeon.com/scenario/…"
            aria-label="AI Dungeon link"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
          />
          <input className="field w-56" placeholder="Title (optional)" aria-label="Link title" value={title} onChange={(e) => setTitle(e.target.value)} />
        </div>
        <div className="flex flex-wrap gap-2">
          <a
            className={`btn ${valid ? '' : 'pointer-events-none opacity-40'}`}
            href={valid ? url.trim() : undefined}
            target="_blank"
            rel="noopener noreferrer"
            aria-disabled={!valid}
          >
            Open on AI Dungeon ↗
          </a>
          <button className="btn" disabled={!valid} onClick={saveLink}>
            ☆ Save link
          </button>
          <button className="btn-primary" disabled={!valid} onClick={() => setWizardFor(url.trim())}>
            Import its export…
          </button>
        </div>
        {url.trim() && !valid && <p className="text-xs text-amber-300">That doesn’t look like an AI Dungeon scenario or adventure link.</p>}
        {error && (
          <p className="text-xs text-red-400" role="alert">
            {error}
          </p>
        )}
      </section>

      <section className="max-w-3xl space-y-2">
        <h3 className="label">Saved links ({links.length})</h3>
        {links.length === 0 && <p className="text-xs text-gray-500">None yet.</p>}
        <ul className="space-y-1" data-testid="aid-links">
          {links.map((l) => (
            <li key={l.key} className="flex items-center gap-2 rounded border border-gray-800 px-3 py-2 text-sm">
              <span className="rounded bg-gray-800 px-1.5 text-[10px] uppercase text-gray-400">{l.kind}</span>
              <span className="flex-1 truncate">{l.title}</span>
              <a className="btn" href={l.url} target="_blank" rel="noopener noreferrer">
                Open ↗
              </a>
              <button className="btn" onClick={() => setWizardFor(l.url)}>
                Import its export…
              </button>
              <button
                className="btn text-red-300"
                aria-label={`Remove ${l.title}`}
                onClick={async () => {
                  await api.aidDeleteLink(l.key)
                  setLinks((ls) => ls.filter((x) => x.key !== l.key))
                }}
              >
                ✕
              </button>
            </li>
          ))}
        </ul>
      </section>

      <section className="max-w-3xl space-y-2 text-sm text-gray-300">
        <h3 className="label">How to bring a scenario over</h3>
        <ol className="list-decimal pl-5 space-y-1 text-xs text-gray-400">
          <li>
            <b className="text-gray-300">Your own scenarios:</b> in AI Dungeon’s scenario editor, export the Story Cards (Details → Export) and copy the prompt,
            plot essentials, author’s note and AI instructions into the wizard.
          </li>
          <li>
            <b className="text-gray-300">Your adventures:</b> use AI Dungeon’s <i>Download Adventure</i> (.zip) or your account data export, and add the file
            to the wizard — you can continue where you left off.
          </li>
          <li>
            <b className="text-gray-300">Other people’s scenarios:</b> only with the creator’s permission — e.g. a NEXUS scenario package (.zip with
            manifest.json) or files they published for use elsewhere. Their name, link and license are saved with the scenario.
          </li>
        </ol>
        <div className="flex gap-2">
          <button className="btn-primary" onClick={() => setWizardFor('')}>
            Open scenario wizard
          </button>
          <button className="btn" onClick={onOpenScenarios}>
            Your scenarios →
          </button>
        </div>
      </section>

      {wizardFor !== null && <AidWizard initialSourceUrl={wizardFor} onClose={() => setWizardFor(null)} onStarted={onStarted} />}
    </div>
  )
}
