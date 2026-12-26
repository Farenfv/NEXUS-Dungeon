import { memo, useEffect, useMemo, useRef, useState } from 'react'
import type { ImageJob, StoryNode } from '../api'
import type { RememberPassage } from '../rememberApi'
import { ImageThumb } from './ImageView'
import NarrativePassage from './NarrativePassage'
import { commandView } from './adaptive/commands'
import { readAddressedSay, type Speaker } from './adaptive/roleplayDialogue'
import '../remember.css'

type Props = {
  node: StoryNode
  disabled: boolean
  isHead: boolean
  onEditStart: () => void
  onEdit: (content: string) => void
  onReplay?: () => void
  onDelete: () => void
  onSelectSibling: (id: string) => void

  onRememberPassage?: (passage: RememberPassage) => void
  rememberDisabled?: boolean
  onCorrectCanon: (selected: string) => void
  images: ImageJob[]
  onIllustrate: () => void
  onOpenImage: (job: ImageJob) => void
  /** Character Roleplay: cast names that may be attributed as speakers. */
  speakers?: Speaker[]
}

function MessageItem({ node, disabled, isHead, onEditStart, onEdit, onReplay, onDelete, onSelectSibling, onRememberPassage, rememberDisabled, onCorrectCanon, images, onIllustrate, onOpenImage, speakers }: Props) {
  const [editing, setEditing] = useState(false)
  const [actionsOpen, setActionsOpen] = useState(false)
  const [draft, setDraft] = useState(node.content)
  const [rememberError, setRememberError] = useState('')
  const ref = useRef<HTMLTextAreaElement | null>(null)
  const passage = useRef<HTMLDivElement | null>(null)
  const menuSelection = useRef<Range | null>(null)
  const buttonSelection = useRef<Range | null>(null)

  useEffect(() => {
    if (editing && ref.current) {
      ref.current.focus({ preventScroll: true })
      ref.current.style.height = `${ref.current.scrollHeight}px`
    }
  }, [editing])

  const isUser = node.role === 'user'
  const playerLabel = node.action_type === 'say' ? 'Dialogue' : node.action_type === 'story' ? 'Your prose' : 'Your action'
  const nSib = node.sibling_ids.length
  const idx = node.sibling_index

  function save() {
    const v = draft.trim()
    if (v && v !== node.content) onEdit(v)
    setEditing(false)
  }

  function rememberSelection() {
    if (!onRememberPassage || disabled || rememberDisabled) return
    const range = currentRange() ?? buttonSelection.current ?? menuSelection.current
    buttonSelection.current = null
    const prose = passage.current?.querySelector('.prose-story')
    const selectedText = range?.toString().trim()
    if (range && (!prose?.contains(range.commonAncestorContainer) || !selectedText || !node.content.includes(selectedText))) {
      setRememberError('Select exact text from this passage, or clear the selection and reopen Passage actions to remember it whole.')
      return
    }
    if (selectedText && [...selectedText].length > 500) {
      setRememberError('Select 500 characters or fewer, or clear the selection and reopen Passage actions to remember it whole.')
      return
    }
    setRememberError('')
    onRememberPassage({ passageId: node.id, ...(selectedText ? { selectedText } : {}) })
  }

  // Markdown parsing is the expensive part of a passage; only redo it when the text changes.
  const body = useMemo<React.ReactNode>(() => {
    if (isUser && node.action_type === 'do') {
      const command = commandView(node.content)
      if (command) return <div className="player-action prose-story command-card" data-narrative="action">
        <span className="command-kind">{command.kind}</span>
        <span className="command-title">{command.title}</span>
        {command.detail && <span className="command-detail">{command.detail}</span>}
      </div>
      const c = node.content
      const text = /^(you|i)\b/i.test(c) ? c : `You ${c.charAt(0).toLowerCase()}${c.slice(1)}`
      return <p className="player-action prose-story" data-narrative="action">{text}</p>
    }
    if (isUser && node.action_type === 'say') {
      const addressed = readAddressedSay(node.content)
      if (addressed) return <p className="player-action prose-story whitespace-pre-wrap" data-narrative="dialogue" data-addressee={addressed.target}>To {addressed.target}: {addressed.words}</p>
      return <p className="player-action prose-story" data-narrative="dialogue">You say, “{node.content.replace(/^["“]|["”]$/g, '')}”</p>
    }
    return <NarrativePassage source={node.content} player={isUser} speakers={speakers} />
  }, [isUser, node.action_type, node.content, speakers])

  return (
    <div ref={passage} id={`msg-${node.id}`} className={`message-item group relative ${isUser ? 'is-player' : 'is-narrator'} ${isHead && !isUser ? 'is-latest' : ''}`}>
      {isUser && !editing && <p className="passage-byline">{playerLabel}</p>}
      {editing ? (
        <div className="space-y-2">
          <textarea
            ref={ref}
            aria-label="Edit passage"
            className="field prose-story min-h-24"
            value={draft}
            onChange={(e) => {
              setDraft(e.target.value)
              e.target.style.height = 'auto'
              e.target.style.height = `${e.target.scrollHeight}px`
            }}
            onKeyDown={(e) => {
              if (e.key === 'Escape') {
                setDraft(node.content)
                setEditing(false)
              } else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                save()
              }
            }}
          />
          <div className="flex gap-2 text-xs">
            <button className="btn-primary text-xs" onClick={save}>
              Save (Ctrl+Enter)
            </button>
            <button
              className="btn"
              onClick={() => {
                setDraft(node.content)
                setEditing(false)
              }}
            >
              Cancel (Esc)
            </button>
          </div>
        </div>
      ) : (
        body
      )}

      {images.length > 0 && (
        <div className={`passage-figures mt-3 grid gap-2 grid-cols-1 ${images.length > 1 ? 'sm:grid-cols-2' : ''}`}>
          {images.map((j) => (
            <ImageThumb key={j.id} job={j} onOpen={onOpenImage} className="w-full" />
          ))}
        </div>
      )}

      {!editing && (
        <div className={`passage-toolbar text-xs ${actionsOpen ? 'is-open' : ''}`}>
          {isHead && !isUser && <span className="latest-passage-mark">Latest passage</span>}
          {nSib > 1 && (
            <div className="flex items-center gap-1 mr-2" aria-label="Branches">
              <button
                className="px-1 hover:text-gray-200 disabled:opacity-30"
                disabled={disabled || idx === 0}
                onClick={() => onSelectSibling(node.sibling_ids[idx - 1])}
                aria-label="Previous version"
              >
                ‹
              </button>
              <span title="Alternate versions of this passage (branches)">
                {idx + 1}/{nSib}
              </span>
              <button
                className="px-1 hover:text-gray-200 disabled:opacity-30"
                disabled={disabled || idx === nSib - 1}
                onClick={() => onSelectSibling(node.sibling_ids[idx + 1])}
                aria-label="Next version"
              >
                ›
              </button>
            </div>
          )}
          <button className="passage-actions-toggle" aria-label="Passage actions" aria-expanded={actionsOpen} aria-controls={`actions-${node.id}`}
            onPointerDown={() => { menuSelection.current = currentRange() }}
            onClick={(e) => {
              // Moving focus to the menu may collapse the native selection.
              menuSelection.current = actionsOpen ? null : currentRange() ?? (e.detail ? menuSelection.current : null)
              setRememberError('')
              setActionsOpen((v) => !v)
            }}>···</button>
          <div id={`actions-${node.id}`} className="passage-actions" onKeyDown={(e) => { if (e.key === 'Escape') { setActionsOpen(false); e.currentTarget.parentElement?.querySelector<HTMLButtonElement>('.passage-actions-toggle')?.focus() } }}>
            <button
              className="px-1.5 py-0.5 rounded hover:bg-gray-800 hover:text-gray-200"
              disabled={disabled}
              onClick={() => {
                onEditStart()
                setDraft(node.content)
                setActionsOpen(false)
                setEditing(true)
              }}
            >
              Edit
            </button>
            {onReplay && (
              <button className="px-1.5 py-0.5 rounded hover:bg-gray-800 hover:text-gray-200" onClick={onReplay}>
                Replay passage
              </button>
            )}
            {onRememberPassage && <button
              type="button"
              className="px-1.5 py-0.5 rounded hover:bg-gray-800 hover:text-amber-200"
              title="Save a reference for recall on this branch"
              disabled={disabled || rememberDisabled}
              onPointerDown={() => { buttonSelection.current = currentRange() }}
              onPointerCancel={() => { buttonSelection.current = null }}
              onMouseDown={(e) => { if (currentRange()) e.preventDefault() }}
              onClick={rememberSelection}
            >
              Remember
            </button>}
            <button className="px-1.5 py-0.5 rounded hover:bg-gray-800" disabled={disabled}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => {
                const selected = window.getSelection()?.toString().trim().slice(0, 480) ?? ''
                onCorrectCanon(selected && node.content.includes(selected) ? selected : '')
              }}>
              Correct canon
            </button>
            {node.role === 'ai' && (
              <button className="px-1.5 py-0.5 rounded hover:bg-gray-800 hover:text-sky-200" title="Illustrate this passage" onClick={onIllustrate}>
                Illustrate
              </button>
            )}
            <button className="px-1.5 py-0.5 rounded hover:bg-gray-800 hover:text-red-300" disabled={disabled} onClick={onDelete}>
              Erase from here
            </button>
          </div>
          {rememberError && <p className="remember-selection-error" role="alert">{rememberError}</p>}
        </div>
      )}
    </div>
  )
}

function currentRange(): Range | null {
  const selection = window.getSelection()
  return selection?.rangeCount === 1 && !selection.isCollapsed ? selection.getRangeAt(0).cloneRange() : null
}

function sameImages(a: ImageJob[], b: ImageJob[]) {
  return a.length === b.length && a.every((job, i) => job === b[i] || JSON.stringify(job) === JSON.stringify(b[i]))
}

/** Passages re-render only when their own data changes, not on every keystroke
 * or streamed token. Callbacks are ignored here: GameView passes handlers
 * that read its latest state through a ref, so they are never stale. */
export default memo(MessageItem, (a, b) => a.node === b.node && a.disabled === b.disabled && a.isHead === b.isHead
  && Boolean(a.onRememberPassage) === Boolean(b.onRememberPassage) && a.rememberDisabled === b.rememberDisabled
  && Boolean(a.onReplay) === Boolean(b.onReplay) && sameImages(a.images, b.images) && a.speakers === b.speakers)
