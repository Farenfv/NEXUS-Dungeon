import { useMemo } from 'react'
import ReactMarkdown, { type Components } from 'react-markdown'
import type { Element, ElementContent } from 'hast'
import { Avatar } from './adaptive/Rail'
import { speakerOf, type Speaker } from './adaptive/roleplayDialogue'
import { remarkNarrativeStructure } from './narrativeStructure'
import './narrative-passage.css'

const NARRATIVE_PLUGINS = [remarkNarrativeStructure]
const NO_SPEAKERS: Speaker[] = []

function plain(node: Element | ElementContent): string {
  if (node.type === 'text') return node.value
  return 'children' in node ? node.children.map(plain).join('') : ''
}

/** Conversation view: a paragraph that names exactly one cast speaker becomes a
 * speech bubble. The paragraph's own rendered children are kept verbatim. */
function speakerComponents(speakers: Speaker[]): Components {
  return {
    p({ node, children, ...rest }) {
      const speaker = node ? speakerOf(plain(node), speakers) : null
      if (!speaker) return <p {...rest}>{children}</p>
      return <div className="rp-say" data-speaker={speaker.name}>
        <span className="rp-say-who"><Avatar name={speaker.name} portraitId={speaker.portraitId} size="sm" /><span>{speaker.name}</span></span>
        <p {...rest} className={`rp-say-text ${rest.className ?? ''}`}>{children}</p>
      </div>
    },
  }
}

/** Only the view is enriched. The story node remains the source for editing,
 * persistence, export, voice, and any future experience-specific UI. */
export default function NarrativePassage({ source, player = false, speakers = NO_SPEAKERS }: { source: string; player?: boolean; speakers?: Speaker[] }) {
  const components = useMemo(() => speakers.length && !player ? speakerComponents(speakers) : undefined, [speakers, player])
  return (
    <div className={`prose-story narrative-passage ${player ? 'is-player-text' : ''}`}>
      <ReactMarkdown remarkPlugins={player ? undefined : NARRATIVE_PLUGINS} components={components}>{source}</ReactMarkdown>
    </div>
  )
}
