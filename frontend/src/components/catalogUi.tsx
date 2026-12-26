import type { Experience } from '../api'
import { EXPERIENCES } from './adaptive/experiences'
import { coverHash, initials } from './catalogFormat'

/** Shared catalog presentation helpers. Everything here is derived from real
 *  saved data (titles, timestamps, identifiers); nothing invents metadata. */

/** A typographic cover generated from the title — used when no real art exists. */
export function GeneratedCover({ title, experience, className = '', compact = false, caption = false }: { title: string; experience?: Experience; className?: string; compact?: boolean; caption?: boolean }) {
  const h = coverHash(title)
  const hue = h % 360
  const angle = 110 + (h >> 9) % 70
  return <div className={`nx-gen-cover ${compact ? 'is-compact' : ''} ${className}`} aria-hidden="true" data-experience={experience}
    style={{ '--cover-hue': String(hue), '--cover-angle': `${angle}deg` } as React.CSSProperties}>
    <span className="nx-gen-cover-initials">{initials(title)}</span>
    {!compact && <span className="nx-gen-cover-rule" />}
    {caption && experience && <span className="nx-gen-cover-caption">{EXPERIENCES[experience].label}</span>}
  </div>
}

export function ExperienceBadge({ experience, className = '' }: { experience: Experience; className?: string }) {
  return <span className={`nx-exp-badge ${className}`} data-experience={experience}>{EXPERIENCES[experience].label}</span>
}

