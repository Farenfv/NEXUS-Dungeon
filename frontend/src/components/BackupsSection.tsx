import { useCallback, useEffect, useState } from 'react'
import { type AppSettings, type BackupInfo, api } from '../api'

const KIND_LABEL: Record<BackupInfo['kind'], string> = {
  auto: 'automatic',
  manual: 'manual',
  'pre-migration': 'before upgrade',
  'pre-restore': 'before restore',
}

function fmtSize(n: number) {
  if (n < 1024 * 1024) return `${Math.max(1, Math.round(n / 1024))} KB`
  return `${(n / (1024 * 1024)).toFixed(1)} MB`
}

function fmtDate(iso: string) {
  return new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

type Props = {
  draft: AppSettings
  set: <K extends keyof AppSettings>(k: K, v: AppSettings[K]) => void
}

/** Backup settings, the backup list, and backup/restore actions. */
export default function BackupsSection({ draft, set }: Props) {
  const [items, setItems] = useState<BackupInfo[] | null>(null)
  const [folder, setFolder] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)

  const load = useCallback(async () => {
    const r = await api.backups()
    setItems(r.backups)
    setFolder(r.folder)
  }, [])

  useEffect(() => {
    let alive = true
    api
      .backups()
      .then((r) => {
        if (!alive) return
        setItems(r.backups)
        setFolder(r.folder)
      })
      .catch((e) => alive && setMsg((e as Error).message))
    return () => {
      alive = false
    }
  }, [])

  async function act(key: string, fn: () => Promise<void>) {
    setBusy(key)
    setMsg(null)
    try {
      await fn()
    } catch (e) {
      setMsg((e as Error).message)
    } finally {
      setBusy(null)
    }
  }

  const backupNow = () =>
    act('new', async () => {
      const b = await api.backupNow()
      await load()
      setMsg(`Backed up ${b.adventures ?? 0} adventures (${fmtSize(b.size_bytes)}) ✓`)
    })

  const verify = (b: BackupInfo) =>
    act(b.name, async () => {
      const v = await api.verifyBackup(b.name)
      setItems((prev) => prev?.map((x) => (x.name === v.name ? v : x)) ?? null)
      setMsg(v.ok ? `${fmtDate(v.created_at)}: intact — ${v.adventures} adventures, ${v.messages} passages ✓` : `Problem: ${v.error}`)
    })

  const restore = (b: BackupInfo) => {
    const when = fmtDate(b.created_at)
    if (
      !confirm(
        `Restore the backup from ${when}?\n\nThis replaces ALL current adventures, scenarios and settings with that copy. ` +
          'Your current data is saved as a "before restore" backup first, so you can undo this.',
      )
    )
      return
    return act(b.name, async () => {
      const r = await api.restoreBackup(b.name)
      setMsg(`Restored ${r.adventures} adventures. Reloading…`)
      setTimeout(() => window.location.reload(), 900)
    })
  }

  const remove = (b: BackupInfo) => {
    if (!confirm(`Delete the backup from ${fmtDate(b.created_at)}? This can't be undone.`)) return
    return act(b.name, async () => {
      await api.deleteBackup(b.name)
      await load()
    })
  }

  return (
    <section className="space-y-2" aria-label="Backups">
      <h4 className="label">Backups</h4>
      <label className="flex items-center gap-2 text-xs text-gray-300">
        <input
          type="checkbox"
          className="accent-purple-500"
          checked={draft.backups_enabled}
          onChange={(e) => set('backups_enabled', e.target.checked)}
        />
        Back up automatically
      </label>
      <div className="grid grid-cols-2 gap-2">
        <div>
          <label className="label" htmlFor="backup-interval">
            How often
          </label>
          <select
            id="backup-interval"
            className="field"
            value={draft.backup_interval_hours}
            disabled={!draft.backups_enabled}
            onChange={(e) => set('backup_interval_hours', Number(e.target.value))}
          >
            {[1, 3, 6, 12, 24].map((h) => (
              <option key={h} value={h}>
                Every {h === 1 ? 'hour' : `${h} hours`} (if changed)
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="backup-keep">
            Automatic backups to keep
          </label>
          <input
            id="backup-keep"
            type="number"
            min={1}
            max={100}
            className="field"
            value={draft.backup_keep}
            onChange={(e) => set('backup_keep', Math.max(1, Math.min(100, Number(e.target.value) || 1)))}
          />
        </div>
      </div>
      <p className="text-xs text-gray-500">
        Manual backups are never deleted automatically. A backup is also taken before every database upgrade and every restore.
        Images aren't inside backups — use ⇩ Export on an adventure for a copy with its pictures.
      </p>

      <div className="flex items-center gap-2">
        <button className="btn" disabled={busy !== null} onClick={backupNow}>
          {busy === 'new' ? 'Backing up…' : '⛁ Back up now'}
        </button>
        {msg && (
          <span className="text-xs text-gray-400" role="status">
            {msg}
          </span>
        )}
      </div>

      <div className="rounded border border-gray-800 divide-y divide-gray-800 max-h-56 overflow-y-auto" data-testid="backup-list">
        {items === null && <div className="p-2 text-xs text-gray-500">Loading…</div>}
        {items?.length === 0 && <div className="p-2 text-xs text-gray-500">No backups yet.</div>}
        {items?.map((b) => (
          <div key={b.name} className="flex items-center gap-2 px-2 py-1.5 text-xs">
            <div className="min-w-0 mr-auto">
              <div className="text-gray-200">
                {fmtDate(b.created_at)}{' '}
                <span className="text-[10px] uppercase tracking-wide text-purple-300 ml-1">{KIND_LABEL[b.kind]}</span>
                {b.ok === true && <span className="text-emerald-400 ml-1" title="Verified intact">✓</span>}
                {b.ok === false && (
                  <span className="text-red-400 ml-1" title={b.error}>
                    ⚠ damaged
                  </span>
                )}
              </div>
              <div className="text-gray-500">
                {fmtSize(b.size_bytes)}
                {b.adventures !== null && ` · ${b.adventures} adventures · ${b.messages} passages`}
              </div>
            </div>
            <button className="px-1.5 py-0.5 rounded hover:bg-gray-800" disabled={busy !== null} onClick={() => verify(b)}>
              Verify
            </button>
            <button
              className="px-1.5 py-0.5 rounded hover:bg-gray-800 text-amber-300"
              disabled={busy !== null || b.ok === false}
              onClick={() => restore(b)}
            >
              Restore
            </button>
            <button
              className="px-1.5 py-0.5 rounded hover:bg-gray-800 text-red-300"
              disabled={busy !== null}
              aria-label={`Delete backup from ${fmtDate(b.created_at)}`}
              onClick={() => remove(b)}
            >
              ✕
            </button>
          </div>
        ))}
      </div>
      {folder && <p className="text-[10px] text-gray-600 break-all">Folder: {folder}</p>}
    </section>
  )
}
