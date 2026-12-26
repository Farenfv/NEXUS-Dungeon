import { useId, useState, type ReactNode } from 'react'
import { imageUrl, type Story } from '../../api'
import { passageLabel } from './useBranchStatus'
import { initials, meterTone } from './xpText'

/** A persistent experience panel beside the story (desktop). Hidden by CSS in
 * the compact reader, where the experience dock offers the same workspaces. */
export function Rail({ side, label, eyebrow, title, actions, children, className = '' }: {
  side: 'left' | 'right'; label: string; eyebrow: string; title: ReactNode; actions?: ReactNode; children: ReactNode; className?: string
}) {
  return <aside className={`xp-rail xp-rail-${side} ${className}`} aria-label={label}>
    <div className="xp-rail-head">
      <div className="xp-rail-titles"><p className="xp-eyebrow">{eyebrow}</p><h2 className="xp-rail-title">{title}</h2></div>
      {actions && <div className="xp-rail-actions">{actions}</div>}
    </div>
    <div className="xp-rail-body">{children}</div>
  </aside>
}

/** Compact reader: the experience's workspaces as one row above the composer. */
export function Dock({ label, children }: { label: string; children: ReactNode }) {
  return <div className="xp-dock" aria-label={label}>{children}</div>
}

export function Section({ title, count, children, aside }: { title: string; count?: number; children: ReactNode; aside?: ReactNode }) {
  return <section className="xp-section">
    <div className="xp-section-head"><h3>{title}{count !== undefined && count > 0 && <span className="xp-count">{count}</span>}</h3>{aside}</div>
    {children}
  </section>
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="xp-empty">{children}</p>
}


export function Avatar({ name, portraitId, size = 'md', tone }: { name: string; portraitId?: string | null; size?: 'sm' | 'md' | 'lg' | 'xl'; tone?: string }) {
  return <span className={`xp-avatar is-${size}`} data-tone={tone} aria-hidden="true">
    <span className="xp-avatar-initials">{initials(name)}</span>
    {portraitId && <img src={imageUrl(portraitId)} alt="" loading="lazy" onError={(event) => { event.currentTarget.hidden = true }} />}
  </span>
}


/** A bar only for a value the saved story reported as current/max. */
export function Meter({ label, current, max }: { label: string; current: number; max: number }) {
  const ratio = max > 0 ? Math.min(1, Math.max(0, current / max)) : 0
  return <div className="xp-meter" data-tone={meterTone(label)}>
    <div className="xp-meter-row"><span className="xp-meter-label">{label}</span><span className="xp-meter-value">{current}<small> / {max}</small></span></div>
    <div className="xp-meter-track" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={max} aria-valuenow={current}><span style={{ inlineSize: `${ratio * 100}%` }} /></div>
  </div>
}

export function Tabs<T extends string>({ label, tabs, children }: { label: string; tabs: { id: T; label: string; count?: number }[]; children: (active: T) => ReactNode }) {
  const [active, setActive] = useState<T>(tabs[0].id)
  const base = useId()
  const current = tabs.some((tab) => tab.id === active) ? active : tabs[0].id
  return <div className="xp-tabs">
    <div className="xp-tablist" role="tablist" aria-label={label}>
      {tabs.map((tab, index) => <button key={tab.id} type="button" role="tab" id={`${base}-${tab.id}`} aria-selected={tab.id === current} aria-controls={`${base}-panel`}
        tabIndex={tab.id === current ? 0 : -1}
        onKeyDown={(event) => {
          const next = event.key === 'ArrowRight' ? (index + 1) % tabs.length : event.key === 'ArrowLeft' ? (index + tabs.length - 1) % tabs.length : -1
          if (next < 0) return
          event.preventDefault()
          setActive(tabs[next].id)
          event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[next]?.focus()
        }}
        onClick={() => setActive(tab.id)}>{tab.label}{tab.count ? <span className="xp-count">{tab.count}</span> : null}</button>)}
    </div>
    <div className="xp-tabpanel" role="tabpanel" id={`${base}-panel`} aria-labelledby={`${base}-${current}`}>{children(current)}</div>
  </div>
}

/** “As of Passage N”: where tracked values come from, as a jump link. */
export function SourceNote({ story, source, pending, error, loaded, onJump, retry, what = 'Tracked' }: {
  story: Story; source: string | null; pending?: boolean; error?: string; loaded: boolean; onJump: (id: string) => void; retry?: () => void; what?: string
}) {
  if (error) return <p className="xp-source is-error">Can’t read tracked state: {error} {retry && <button type="button" className="xp-link" onClick={retry}>Try again</button>}</p>
  if (!loaded) return <p className="xp-source">Reading saved state…</p>
  if (!source) return <p className="xp-source">{pending ? 'Tracking is still updating for this branch.' : 'Nothing tracked on this branch yet.'}</p>
  return <p className="xp-source">{what} as of <button type="button" className="xp-link" onClick={() => onJump(source)}>{passageLabel(story, source)}</button>{pending ? ' · updating' : ''}</p>
}
