import { memo, useCallback, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { type ActionType, type StoryNode, type Adventure, type ExportFormat, type ImageJob, type ImageProfile, type ImageSize, type Story, type TurnMechanics, ApiError, api, exportUrl, isPending, streamSSE } from '../api'
import AdventurePanel, { type AdventureTab } from './AdventurePanel'
import { ManuscriptWorkspace } from './adaptive/ReadingWorkspaces'
import { RpgWorkspace } from './adaptive/RpgWorkspace'
import { RoleplayWorkspace, type Addressee } from './adaptive/RoleplayWorkspace'
import type { Speaker } from './adaptive/roleplayDialogue'
import { useCast } from './adaptive/useBranchState'
import { WorldWorkspace } from './adaptive/WorldWorkspace'
import { CorrectCanonSheet } from './CanonControls'
import { Lightbox } from './ImageView'
import MessageItem from './MessageItem'
import NarratorControls from './NarratorControls'
import PassageTypeface from './PassageTypeface'
import { EXPERIENCES, effectiveExperience } from './adaptive/experiences'
import Icon from './Icons'
import { clearPendingTurn, loadPendingTurn, newPendingTurn, type PendingTurn } from '../turnRecovery'
import useNarrator from '../useNarrator'
import usePassageTypeface from '../usePassageTypeface'
import useReaderFollow from '../useReaderFollow'
import useRemember, { rememberableObservation, type AskObservationMetadata } from '../useRemember'
import type { RememberPassage } from '../rememberApi'
import '../phone-game.css'
import './adaptive/adaptive.css'
import './adaptive/experience-stage.css'

type Props = {
  adventure: Adventure
  onChanged: (updated?: Adventure) => void
  onOpen: (id: string) => void
}

type TurnType = Exclude<ActionType, 'continue'> | 'ask'
type AskEntry = { id: number; question: string; answer: string; status: 'asking' | 'done' | 'error'; thinking: boolean; saved?: boolean; headId?: string; observation?: AskObservationMetadata }
const ACTIONS: { type: TurnType; label: string; hint: string; aria: string }[] = [
  { type: 'do', label: 'Do', hint: 'What do you do?', aria: 'Your action' },
  { type: 'say', label: 'Say', hint: 'What do you say? (e.g. I say laughingly, "hello")', aria: 'Your dialogue' },
  { type: 'story', label: 'Story', hint: 'Write what happens next…', aria: 'Your next passage' },
  { type: 'ask', label: 'Ask', hint: 'Ask the narrator about the story (does not take a turn)…', aria: 'Your question for the narrator' },
]
const SIZES = ['16', '18', '20', '22', '24']
const WIDE = '(min-width: 1024px)'
const TERMINAL_TURN_STATUSES = new Set(['completed', 'stopped', 'interrupted', 'error', 'superseded', 'deleted'])

/** Unsent text and its action mode, kept per adventure on this device. */
/** Answers are plain text in the panel: drop Markdown emphasis, keep list structure. */
function plainAnswer(text: string): string {
  return text
    .replace(/\*\*([^*\n]+)\*\*/g, '$1')
    .replace(/__([^_\n]+)__/g, '$1')
    .replace(/^\s{0,3}#{1,6}\s+/gm, '')
    .replace(/^\s{0,3}[*-]\s+/gm, '• ')
    .replace(/(^|\s)\*([^*\n]+)\*(?=\s|$|[.,;:!?])/g, '$1$2')
}

const NO_IMAGES: ImageJob[] = []

type LiveHandlers = {
  treeOp: (op: () => Promise<Story>) => unknown
  rememberPassage: (passage: RememberPassage) => unknown
  illustrate: (id: string) => unknown
  voice: { stop: () => void; replay: (id: string) => unknown }
  head?: StoryNode
}
type Correction = { headId: string; passageId: string; selected: string; excerpt: string }
type StoryListProps = {
  path: StoryNode[]
  disabled: boolean
  rememberDisabled: boolean
  headId?: string
  canReplay: boolean
  imagesByMessage: Map<string, ImageJob[]>
  turnMechanics: { messageId: string; result?: TurnMechanics; error?: string } | null
  live: { current: LiveHandlers }
  adventureId: string
  onCorrection: (c: Correction) => void
  busyRef: { current: boolean }
  onOpenImage: (job: ImageJob) => void
  speakers?: Speaker[]
}

/** The passage list renders only when the story, images or busy state change —
 * never while the player types or tokens stream (those live in GameView). */
const StoryList = memo(function StoryList({ path, disabled, rememberDisabled, headId, canReplay, imagesByMessage, turnMechanics, live, adventureId, onCorrection, busyRef, onOpenImage, speakers }: StoryListProps) {
  // Paint the current scene first. React can interrupt mounting older
  // Markdown passages for typing or a new turn. Keep stable passage keys
  // when prepending them so an edit or selection survives.
  const complete = useDeferredValue(path.length > 0, false)
  const rows = complete || path.length <= 200 ? path : path.slice(-60)
  return <>{rows.map((n) => <StoryRow key={n.id}
    n={n} disabled={disabled} rememberDisabled={rememberDisabled} headId={n.id === headId ? headId : undefined}
    canReplay={canReplay} images={imagesByMessage.get(n.id) ?? NO_IMAGES}
    turnMechanics={turnMechanics?.messageId === n.id ? turnMechanics : null}
    live={live} adventureId={adventureId} onCorrection={onCorrection} busyRef={busyRef}
    onOpenImage={onOpenImage} speakers={n.role === 'ai' ? speakers : undefined} />)}</>
})

type StoryRowProps = Omit<StoryListProps, 'path' | 'imagesByMessage'> & { n: StoryNode; images: ImageJob[] }
const StoryRow = memo(function StoryRow({ n, disabled, rememberDisabled, headId, canReplay, images, turnMechanics, live, adventureId, onCorrection, busyRef, onOpenImage, speakers }: StoryRowProps) {
  return <>
    <MessageItem
      key={n.id}
      node={n}
      disabled={disabled}
      isHead={n.id === headId}
      onEditStart={() => live.current.voice.stop()}
      onEdit={(content) => live.current.treeOp(() => api.editMessage(adventureId, n.id, content))}
      onDelete={() => {
        if (confirm('Erase this and everything after it on this branch?')) live.current.treeOp(() => api.deleteMessage(adventureId, n.id))
      }}
      onSelectSibling={(id) => live.current.treeOp(() => api.select(adventureId, id))}
      onReplay={n.role === 'ai' && canReplay ? () => { void live.current.voice.replay(n.id) } : undefined}
      rememberDisabled={rememberDisabled}
      onRememberPassage={(passage) => { void live.current.rememberPassage(passage) }}
      onCorrectCanon={(selected) => {
        const latest = live.current.head
        if (latest && !busyRef.current) onCorrection({ headId: latest.id, passageId: n.id, selected, excerpt: selected || n.content.slice(0, 480) })
      }}
      images={images}
      onIllustrate={() => live.current.illustrate(n.id)}
      onOpenImage={onOpenImage}
      speakers={n.role === 'ai' ? speakers : undefined}
    />
    {turnMechanics && <MechanicsNote {...turnMechanics} />}
  </>
})
const NATIVE_AUTOSIZE = typeof CSS !== 'undefined' && CSS.supports?.('field-sizing', 'content')

function readDraft(id: string): { text: string; mode: TurnType | null } {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(`nexus-draft:${id}`) ?? 'null')
    if (saved && typeof saved === 'object') {
      const { text, mode } = saved as { text?: unknown; mode?: unknown }
      return { text: typeof text === 'string' ? text : '', mode: ACTIONS.some((a) => a.type === mode) ? mode as TurnType : null }
    }
  } catch { /* storage unavailable or corrupt: start empty */ }
  return { text: '', mode: null }
}

function readRecovery(id: string): string {
  try { return localStorage.getItem(`nexus-recovery:${id}`) ?? '' } catch { return '' }
}

function composerRequestText(body: unknown) {
  // Anchored desk turns own a separate draft, even if their payload happens
  // to match text the player also has in the ordinary composer.
  if (body && typeof body === 'object' && !Object.hasOwn(body, 'expected_head') && 'content' in body && typeof body.content === 'string') return body.content
}

export default function GameView({ adventure, onChanged, onOpen }: Props) {
  const voice = useNarrator(adventure.id)
  const { typeface, changeTypeface } = usePassageTypeface()
  const [fontSize, setFontSize] = useState(() => { try { const saved = localStorage.getItem('nexus-story-size'); return saved && SIZES.includes(saved) ? saved : '20' } catch { return '20' } })
  const [draft] = useState(() => readDraft(adventure.id))
  const [story, setStory] = useState<Story | null>(null)
  const [streaming, setStreaming] = useState('')
  const [generating, setGenerating] = useState(false)
  const [changingTree, setChangingTree] = useState(false)
  const treeBusy = useRef(false)
  const [replacing, setReplacing] = useState<string | null>(null) // AI node hidden while retry streams
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [recovery, setRecovery] = useState(() => readRecovery(adventure.id))
  const [pendingTurn, setPendingTurn] = useState(() => loadPendingTurn(adventure.id))
  const pendingTurnRef = useRef(pendingTurn)
  useLayoutEffect(() => {
    pendingTurnRef.current = pendingTurn
    return () => { pendingTurnRef.current = null }
  }, [pendingTurn])
  const [checkingTurn, setCheckingTurn] = useState(false)
  const [actionType, setActionType] = useState<TurnType>(draft.mode ?? (adventure.mode === 'story' ? 'story' : 'do'))
  const [input, setInput] = useState(draft.text)
  const [wide, setWide] = useState(() => window.matchMedia(WIDE).matches)
  const [composerOpen, setComposerOpen] = useState(() => Boolean(draft.text))
  const [detailsTab, setDetailsTab] = useState<AdventureTab | null>(null)
  const panelOpen = detailsTab !== null
  const [workspaceOpen, setWorkspaceOpen] = useState(false)
  const [readerView, setReaderView] = useState<'story_cowriting' | 'world_simulation' | null>(null)
  // Character Roleplay: who a Say turn is addressed to (kept only for this reader session).
  const [addressed, setAddressed] = useState<{ adventureId: string; target: Addressee } | null>(null)
  const addressee = addressed?.adventureId === adventure.id ? addressed.target : null
  const setAddressee = (target: Addressee | null) => setAddressed(target && { adventureId: adventure.id, target })
  const [correction, setCorrection] = useState<{ headId: string; passageId: string; selected: string; excerpt: string } | null>(null)
  const [toolsOpen, setToolsOpen] = useState(false)
  const toolsRef = useRef<HTMLDivElement | null>(null)
  const toolsButtonRef = useRef<HTMLButtonElement | null>(null)
  const [version, setVersion] = useState(0) // bumps whenever the story changes (memory tab refetches)
  const [images, setImages] = useState<ImageJob[]>([])
  const [lightbox, setLightbox] = useState<ImageJob | null>(null)
  const [statusMsg, setStatusMsg] = useState<string | null>(null)
  // Latest turn's mechanics result (dice/stat notes), shown under its passage.
  const [turnMechanics, setTurnMechanics] = useState<{ messageId: string; result?: TurnMechanics; error?: string } | null>(null)
  const abortRef = useRef<AbortController | null>(null)
  const busyRef = useRef(false) // synchronous guard: a double tap must not send twice
  const { scrollerRef, pagesRef, away, pause, toLatest } = useReaderFollow()
  const inputRef = useRef<HTMLTextAreaElement | null>(null)
  const focusComposer = useRef(false)
  // Wide screens always show the composer; phones open it with "Take a turn".
  const composing = wide || composerOpen

  useEffect(() => {
    const query = window.matchMedia(WIDE)
    const update = () => setWide(query.matches)
    query.addEventListener('change', update)
    return () => query.removeEventListener('change', update)
  }, [])

  useEffect(() => {
    try { localStorage.setItem(`nexus-draft:${adventure.id}`, JSON.stringify({ text: input, mode: actionType })) } catch { /* storage unavailable */ }
  }, [adventure.id, input, actionType])

  // Leaving the reader mid-reply: ask the server to stop (it saves the partial
  // text), then retire the stream so nothing keeps generating unseen.
  useEffect(() => () => {
    const controller = abortRef.current
    if (!controller) return
    api.stop(adventure.id).catch(() => undefined).finally(() => controller.abort())
  }, [adventure.id])

  useEffect(() => {
    if (!toolsOpen) return
    const closeOutside = (e: PointerEvent) => {
      if (!toolsRef.current?.contains(e.target as Node)) setToolsOpen(false)
    }
    const closeOnEscape = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      setToolsOpen(false)
      toolsButtonRef.current?.focus()
      e.stopPropagation()
    }
    document.addEventListener('pointerdown', closeOutside)
    document.addEventListener('keydown', closeOnEscape)
    return () => {
      document.removeEventListener('pointerdown', closeOutside)
      document.removeEventListener('keydown', closeOnEscape)
    }
  }, [toolsOpen])

  const reloadSequence = useRef(0)
  const reload = useCallback(async () => {
    const seq = ++reloadSequence.current
    try {
      const next = await api.story(adventure.id)
      if (seq !== reloadSequence.current) return
      setStory(previous => {
        if (!previous) return next
        // Unchanged passages keep their memoized rendering across a turn.
        const path = next.path.map((node, i) => {
          const old = previous.path[i]
          return old && old.id === node.id && old.content === node.content &&
            old.parent_id === node.parent_id && old.action_type === node.action_type &&
            old.role === node.role && old.seq === node.seq && old.created_at === node.created_at &&
            old.sibling_index === node.sibling_index && old.sibling_ids.length === node.sibling_ids.length &&
            old.sibling_ids.every((id, index) => id === node.sibling_ids[index]) ? old : node
        })
        return { ...next, path }
      })
      setVersion((v) => v + 1)
    } catch (e) {
      if (seq === reloadSequence.current) setError((e as Error).message)
    }
  }, [adventure.id])

  useEffect(() => {
    // Initial load (setState happens in the promise callback, not synchronously in the effect).
    let alive = true
    api
      .story(adventure.id)
      .then((s) => {
        if (!alive) return
        setStory(s)
        setVersion((v) => v + 1)
      })
      .catch((e) => alive && setError((e as Error).message))
    return () => {
      alive = false
    }
  }, [adventure.id])

  // Images: load, and poll while any job is still in progress.
  const loadImages = useCallback(async () => {
    try {
      const list = await api.images(adventure.id)
      setImages(prev => {
        const old = new Map(prev.map(job => [job.id, job]))
        const next = list.map(job => {
          const prior = old.get(job.id)
          return prior && JSON.stringify(prior) === JSON.stringify(job) ? prior : job
        })
        return next.length === prev.length && next.every((job, i) => job === prev[i]) ? prev : next
      })
      return list
    } catch {
      return []
    }
  }, [adventure.id])
  const pendingImages = images.some(isPending)
  useEffect(() => {
    let alive = true
    api
      .images(adventure.id)
      .then((list) => alive && setImages(list))
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [adventure.id, version])
  useEffect(() => {
    if (!pendingImages) return
    const t = window.setInterval(loadImages, 2000)
    return () => window.clearInterval(t)
  }, [pendingImages, loadImages])

  async function requestImage(body: Parameters<typeof api.createImage>[1]) {
    try {
      const job = await api.createImage(adventure.id, body)
      setImages((prev) => [job, ...prev])
      return true
    } catch (e) {
      setError((e as Error).message)
      return false
    }
  }
  const illustrate = (messageId?: string) => requestImage({ kind: 'scene', message_id: messageId })
  const createCustom = async (prompt: string, size?: ImageSize, profile?: ImageProfile) => {
    if (!await requestImage({ kind: 'custom', prompt, size, profile })) throw new Error('Illustration service unavailable. Your prompt is preserved; check the error in the story and retry.')
  }
  const makePortrait = (characterId: string) => requestImage({ kind: 'portrait', character_id: characterId })


  // The entry grows with its text (up to the CSS max-height), then scrolls.
  useLayoutEffect(() => {
    // Native auto-height avoids a forced whole-page layout on every keystroke
    // (expensive with thousands of passages). JS sizing remains the fallback.
    if (NATIVE_AUTOSIZE) return
    const el = inputRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${el.scrollHeight + 2}px`
  }, [input, composing, actionType])

  useEffect(() => {
    if (composing && focusComposer.current) { focusComposer.current = false; inputRef.current?.focus() }
  }, [composing])

  async function run(path: string, body?: unknown, onAccepted?: () => void, replay?: PendingTurn) {
    if (busyRef.current || treeBusy.current) return
    const unresolved = pendingTurn ?? loadPendingTurn(adventure.id)
    if (unresolved && !replay) {
      setError('A previous turn is not yet confirmed. Check its saved status or retry that same turn below before sending a different one.')
      return
    }
    const request = replay ?? newPendingTurn(adventure.id, path, body)
    const voiceTicket = voice.turnTicket()
    setPendingTurn(request)
    busyRef.current = true
    setError(null)
    setNotice(null)
    setGenerating(true)
    setStreaming('')
    setTurnMechanics(null)
    const controller = new AbortController()
    abortRef.current = controller
    let acc = ''
    let frame = 0
    let confirmedSaved = false
    let accepted = false
    const accept = () => { if (!accepted) { accepted = true; onAccepted?.() } }
    try {
      for await (const evt of streamSSE(request.path, request.body, controller.signal, request.requestId)) {
        accept() // the server took the turn: only now is the unsent text retired
        if (evt.type === 'user_message') {
          // Keep draining the stream while the accepted action is fetched.
          void reload()
        } else if (evt.type === 'token') {
          acc += evt.text
          // At most one render per frame while tokens stream in.
          if (!frame) frame = requestAnimationFrame(() => { frame = 0; setStreaming(acc) })
        } else if (evt.type === 'error') {
          setError(evt.message)
        } else if (evt.type === 'status') {
          setStatusMsg(evt.message)
        } else if (evt.type === 'done') {
          // A replay's SSE stream can end while its durable turn is still
          // active, or after a failed terminal save. Keep the original ID.
          const terminal = evt.status === undefined || TERMINAL_TURN_STATUSES.has(evt.status)
          if (terminal) {
            clearPendingTurn(adventure.id, request.requestId)
            setPendingTurn((current) => current?.requestId === request.requestId ? null : current)
          } else {
            setNotice(`Recorded turn status: ${evt.status}. This request is not finalized; its recovery reference is retained. Check saved turn before submitting a different turn.`)
          }
          confirmedSaved = Boolean(evt.message_id) && evt.saved !== false
          if (evt.message_id && (evt.mechanics || evt.mechanics_error)) setTurnMechanics({ messageId: evt.message_id, result: evt.mechanics, error: evt.mechanics_error })
          else if (evt.mechanics_error) setNotice(`Mechanics did not run: ${evt.mechanics_error}`)
          const status = evt.quality?.status
          if (evt.message_id && evt.saved === true && evt.status === 'completed' && !evt.stopped && !evt.replayed && !evt.recovered && status === 'complete') {
            voice.playNew(evt.message_id, voiceTicket)
          }
          if (terminal && !evt.stopped && (status === 'truncated' || status === 'incomplete' || status === 'interrupted')) {
            setNotice(status === 'interrupted'
              ? `Partial response: the narrator was interrupted. ${evt.message_id ? 'The partial reply is saved. Press Continue to carry on from here.' : 'Check the recovery copy below before continuing.'}`
              : 'Partial response: the narrator reached the length limit mid-thought. Press Continue to carry on from here.')
          }
          await reload()
        }
      }
    } catch (e) {
      // A 422 response was rejected before a turn was accepted; keep the draft,
      // but do not make the owner reconcile a request that never began.
      if (!accepted && e instanceof ApiError && e.status === 422) {
        clearPendingTurn(adventure.id, request.requestId)
        setPendingTurn((current) => current?.requestId === request.requestId ? null : current)
      }
      if ((e as Error).name !== 'AbortError') setError((e as Error).message)
      await reload()
    } finally {
      if (acc && !confirmedSaved) {
        const previous = readRecovery(adventure.id)
        const recovered = previous && previous !== acc ? `${previous}\n\n---\n\n${acc}` : acc
        try { localStorage.setItem(`nexus-recovery:${adventure.id}`, recovered) } catch { /* Keep the visible copy even when device storage is full. */ }
        setRecovery(recovered)
      }
      busyRef.current = false
      if (frame) cancelAnimationFrame(frame)
      setStreaming('')
      setStatusMsg(null)
      setReplacing(null)
      setGenerating(false)
      abortRef.current = null
      onChanged()
      // Refocus only where it does not raise an on-screen keyboard.
      if (window.matchMedia('(pointer: fine)').matches) inputRef.current?.focus({ preventScroll: true })
    }
  }

  async function checkSavedTurn() {
    if (!pendingTurn || checkingTurn) return
    const request = pendingTurn
    setCheckingTurn(true)
    try {
      const response = await fetch(`/api/adventures/${adventure.id}/turns/by-request/${encodeURIComponent(request.requestId)}`)
      const data: unknown = await response.json()
      if (pendingTurnRef.current?.requestId !== request.requestId) return
      if (!response.ok) {
        const detail = data && typeof data === 'object' && 'detail' in data ? String(data.detail) : `Status lookup failed (${response.status})`
        throw new Error(detail)
      }
      if (!data || typeof data !== 'object' || !('status' in data) || typeof data.status !== 'string') throw new Error('The saved turn status could not be read.')
      setError(null)
      if (TERMINAL_TURN_STATUSES.has(data.status)) {
        clearPendingTurn(adventure.id, request.requestId)
        setPendingTurn((current) => current?.requestId === request.requestId ? null : current)
        const acceptedText = composerRequestText(request.body)
        if ('user_message_id' in data && data.user_message_id && acceptedText !== undefined) {
          setInput((current) => current.trim() === acceptedText.trim() ? '' : current)
        }
        if ('partial_text' in data && typeof data.partial_text === 'string' && data.partial_text && !('message_id' in data && data.message_id)) {
          // A superseded branch keeps its checkpoint in the ledger, not canon.
          // Preserve a visible recovery copy before retiring the local reference.
          const previous = readRecovery(adventure.id)
          const recovered = previous && previous !== data.partial_text ? `${previous}\n\n---\n\n${data.partial_text}` : data.partial_text
          try { localStorage.setItem(`nexus-recovery:${adventure.id}`, recovered) } catch { /* The visible copy remains available. */ }
          setRecovery(recovered)
        }
        setNotice(`Recorded turn status: ${data.status}. Its result was checked without generating another turn. Your selected story branch is unchanged.`)
      } else {
        setNotice(`Recorded turn status: ${data.status}. The request reference is retained; check again after the server finishes.`)
      }
      await reload()
    } catch (e) {
      if (pendingTurnRef.current?.requestId === request.requestId) setError((e as Error).message)
    } finally { setCheckingTurn(false) }
  }

  function retryPendingTurn() {
    if (!pendingTurn) return
    const text = composerRequestText(pendingTurn.body)
    void run(pendingTurn.path, pendingTurn.body, () => {
      if (text !== undefined) {
        setInput((current) => current.trim() === text.trim() ? '' : current)
      }
    }, pendingTurn)
  }

  const continueStory = () => run(`/adventures/${adventure.id}/actions`, { action_type: 'continue' })
  const [asks, setAsks] = useState<AskEntry[]>([])
  const askSeq = useRef(0)
  useEffect(() => { setAsks([]) }, [adventure.id])

  async function ask(question: string) {
    const id = ++askSeq.current
    const headId = story?.head_id ?? undefined
    const previous = headId ? [...asks].reverse().find((a) => a.headId === headId && a.status === 'done' && a.answer) : undefined
    const patch = (change: Partial<AskEntry>) => setAsks((all) => all.map((a) => a.id === id ? { ...a, ...change } : a))
    setAsks((all) => [...all.slice(-4), { id, question, answer: '', status: 'asking', thinking: false, headId }])
    setInput('')
    let answer = ''
    try {
      const follow_up = previous ? { head_id: headId, question: previous.question.slice(0, 1000), answer: previous.answer.slice(0, 600) } : undefined
      for await (const evt of streamSSE(`/adventures/${adventure.id}/ask`, { question, head_id: headId, follow_up })) {
        const e = evt as { type: string; text?: string; message?: string; thinking?: boolean; answer?: string; observation_saved?: boolean; observation?: AskObservationMetadata }
        if (e.type === 'status') patch({ thinking: Boolean(e.thinking) })
        else if (e.type === 'token' && e.text) { answer += e.text; patch({ answer }) }
        else if (e.type === 'done') patch({
          answer: (e.answer ?? answer).trim(), status: 'done', saved: e.observation_saved,
          observation: e.observation_saved === true ? e.observation : undefined,
        })
        else if (e.type === 'error') {
          patch({ answer: e.message ?? 'The narrator could not answer.', status: 'error' })
          return
        }
      }
    } catch (e) {
      patch({ answer: (e as Error).message, status: 'error' })
    }
  }

  function send() {
    const text = input.trim()
    if (actionType === 'ask') { if (text) void ask(text); return }
    if (busyRef.current) return
    if (!text) { continueStory(); return }
    if (talking && story) {
      // The targeted Say of the Encounter desk: same delivery cue and anchored, idempotent turn.
      run(`/adventures/${adventure.id}/actions`, { action_type: 'say', content: `${talking.cue} ${text}`, expected_head: story.head_id }, () => {
        setInput('')
        setComposerOpen(false)
      })
      return
    }
    run(`/adventures/${adventure.id}/actions`, { action_type: actionType, content: text }, () => {
      setInput('')
      setComposerOpen(false)
    })
  }

  function retry() {
    if (busyRef.current || treeBusy.current || !story) return
    voice.stop()
    const head = story.path[story.path.length - 1]
    if (head?.role === 'ai') setReplacing(head.id)
    run(`/adventures/${adventure.id}/retry`)
  }

  async function stop() {
    voice.stop()
    try {
      // Ask the server to stop: it saves the partial text and closes the stream.
      const r = await api.stop(adventure.id)
      if (!r.stopped) abortRef.current?.abort()
    } catch {
      abortRef.current?.abort()
    }
  }

  async function treeOp(op: () => Promise<Story>, errorSurface: 'reader' | 'caller' = 'reader') {
    if (busyRef.current || treeBusy.current) {
      if (errorSurface === 'caller') throw new Error('Wait for the current story operation to finish.')
      return
    }
    treeBusy.current = true
    setChangingTree(true)
    voice.stop()
    try {
      setNotice(null)
      setStory(await op())
      setVersion((v) => v + 1)
      onChanged()
    } catch (e) {
      if (errorSurface === 'caller') throw e
      setError((e as Error).message)
    } finally {
      treeBusy.current = false
      setChangingTree(false)
    }
  }

  function jump(messageId: string, onPath: boolean) {
    if (onPath) {
      const el = document.getElementById(`msg-${messageId}`)
      pause()
      el?.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'center' })
      el?.classList.add('passage-highlight')
      setTimeout(() => el?.classList.remove('passage-highlight'), 1800)
    } else if (confirm('That passage is on another branch. Switch to that branch?')) {
      treeOp(() => api.select(adventure.id, messageId))
    }
  }

  // Global shortcuts (ignored while typing in a field other than the main input)
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (!e.altKey || e.ctrlKey || e.metaKey || panelOpen || workspaceOpen || toolsOpen || lightbox || correction) return
      if (e.target instanceof HTMLElement && e.target.closest('input, textarea, select, [contenteditable="true"]') && e.target !== inputRef.current) return
      const k = e.key.toLowerCase()
      if (k === 'z') treeOp(() => api.undo(adventure.id))
      else if (k === 'y') treeOp(() => api.redo(adventure.id))
      else if (k === 'r') retry()
      else return
      e.preventDefault()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  const path = useMemo(() => (replacing ? story?.path.filter(n => n.id !== replacing) : story?.path) ?? [], [story, replacing])
  const head = story?.path[story.path.length - 1]
  const experience = effectiveExperience(adventure)
  const roleplay = experience === 'character_roleplay'
  const talking = roleplay && actionType === 'say' ? addressee : null
  const roleplayCast = useCast(adventure.id, version, roleplay)
  // Keyed by content so a refetch with the same cast does not re-render every passage.
  const speakerKey = useMemo(() => roleplay && roleplayCast.data?.length
    ? JSON.stringify(roleplayCast.data.filter((c) => c.name.trim()).map((c) => ({ name: c.name.trim(), portraitId: c.portrait_id })))
    : '', [roleplay, roleplayCast.data])
  const speakers = useMemo<Speaker[] | undefined>(() => speakerKey ? JSON.parse(speakerKey) as Speaker[] : undefined, [speakerKey])
  const canReplay = !generating && !changingTree
  const rememberHeadId = story?.head_id ?? null
  const { rememberPassage, rememberObservation, pending: remembering } = useRemember({
    adventureId: adventure.id,
    headId: rememberHeadId,
    onSaved: () => {
      setError(null)
      setNotice('Remembered on this branch.')
      setVersion((v) => v + 1)
    },
    onError: (message) => {
      setNotice(null)
      setError(message)
    },
  })
  const rememberDisabled = !rememberHeadId || !canReplay || remembering
  // Latest handlers/state for memoized passages (see MessageItem's comparator).
  const live = useRef({ treeOp, rememberPassage, illustrate, voice, head })
  live.current = { treeOp, rememberPassage, illustrate, voice, head }
  const imagesByMessage = useMemo(() => {
    const byId = new Map<string, ImageJob[]>()
    for (const job of images) {
      if (job.kind === 'portrait' || !job.message_id) continue
      const list = byId.get(job.message_id)
      if (list) list.push(job)
      else byId.set(job.message_id, [job])
    }
    return byId
  }, [images])
  const action = ACTIONS.find((a) => a.type === actionType)!
  const studio = experience === 'story_cowriting' && readerView !== experience
  const worldDesk = experience === 'world_simulation' && readerView !== experience
  const submitLabel = actionType === 'ask' ? 'Ask' : input.trim() ? 'Send' : 'Continue'
  const stopButton = <button className="btn composer-submit composer-stop" onClick={stop}>■ Stop</button>

  return (
    <div className={`game-layout flex-1 flex min-h-0 ${composing ? 'is-composing' : ''}`} data-experience={experience} data-passage-typeface={typeface} style={{ '--story-size': `${fontSize}px` } as React.CSSProperties}>
      <div className={`story-column flex-1 flex flex-col min-w-0 min-h-0 ${experience === 'rpg_adventure' || roleplay ? 'has-xp' : ''}`} data-main-workspace={studio ? 'studio' : worldDesk ? 'world' : 'reader'}>
        <header className="game-toolbar">
          <div className="story-heading min-w-0 mr-auto">
            <h1 className="truncate" title={adventure.title}>{adventure.title}</h1>
            <div className="story-subtitle">
              <span className="story-experience-badge">{EXPERIENCES[experience].label}</span>
              {adventure.model_name && <span className="story-model"> · {adventure.model_name}</span>}
            </div>
          </div>
          {(experience === 'world_simulation' || experience === 'story_cowriting') && <button className="reader-btn workspace-view-toggle" type="button" onClick={() => setReaderView(studio || worldDesk ? experience : null)}>{studio || worldDesk ? 'Read story' : experience === 'story_cowriting' ? 'Writing studio' : 'World dashboard'}</button>}
          <div className="toolbar-group toolbar-history" role="group" aria-label="Turn history">
            <button className="reader-btn" aria-label="Undo" title="Undo last turn (Alt+Z)" disabled={generating || !story?.head_id} onClick={() => treeOp(() => api.undo(adventure.id))}>
              <Icon name="undo" /><span>Undo</span>
            </button>
            <button className="reader-btn" aria-label="Redo" title="Redo (Alt+Y)" disabled={generating || !story?.can_redo} onClick={() => treeOp(() => api.redo(adventure.id))}>
              <Icon name="redo" /><span>Redo</span>
            </button>
            {wide && <button className="reader-btn" aria-label="Retry" title="Retry: a new version of the last reply, kept as a branch (Alt+R)" disabled={generating} onClick={retry}>
              <Icon name="retry" /><span>Retry</span>
            </button>}
          </div>
          <NarratorControls voice={voice} turnPending={generating} replayId={canReplay ? path.findLast((n) => n.role === 'ai')?.id : undefined} />
          <div ref={toolsRef} className={`story-tools ${toolsOpen ? 'is-open' : ''}`}>
            <button ref={toolsButtonRef} className="reader-btn story-tools-toggle" aria-label="Story tools" title="Reading and story tools" aria-expanded={toolsOpen} aria-controls="story-tools" onClick={() => setToolsOpen((v) => !v)}><Icon name="more" /><span className="story-tools-label" aria-hidden="true">Aa</span></button>
            <div id="story-tools" className="story-tools-body" role="group" aria-label="Story tools">
              <div className="tools-inline">
                <button
                  className="reader-btn"
                  title="Illustrate the current scene (unloads the story model while it renders)"
                  disabled={!story?.head_id}
                  onClick={() => illustrate()}
                >
                  <Icon name="image" /><span>Illustrate{pendingImages ? ` (${images.filter(isPending).length})` : ''}</span>
                </button>
                <button className="reader-btn" title="Portraits, scene illustrations and references" onClick={() => { setToolsOpen(false); setDetailsTab('gallery') }}><Icon name="grid" /><span>Gallery{images.length ? ` · ${images.length}` : ''}</span></button>
                <ExportMenu adventureId={adventure.id} />
              </div>
              <div className="tools-reading">
                <p className="tools-reading-title">Reading</p>
                <label className="reader-size">Text<select aria-label="Story text size" className="field" value={fontSize} onChange={(e) => { setFontSize(e.target.value); try { localStorage.setItem('nexus-story-size', e.target.value) } catch { /* storage unavailable */ } }}>{SIZES.map((s) => <option key={s} value={s}>{s}</option>)}</select></label>
                <PassageTypeface value={typeface} onChange={changeTypeface} />
                <button className="reader-btn" onClick={() => { setToolsOpen(false); setDetailsTab('settings') }}><Icon name="sliders" /><span>Change experience</span></button>
              </div>
            </div>
          </div>
          <button className={`reader-btn details-toggle ${panelOpen ? 'is-active' : ''}`} aria-label="Details" title="Adventure details: plot, memory, characters, world, settings" aria-expanded={panelOpen} aria-controls="adventure-details" onClick={() => { setToolsOpen(false); setDetailsTab((tab) => tab ? null : 'story') }}>
            <Icon name="sliders" /><span>Details</span>
          </button>
        </header>
        {story && experience === 'world_simulation' && <WorldWorkspace adventure={adventure} story={story} version={version} primary={worldDesk}
          onSimulationMutate={(operation) => treeOp(operation, 'caller')}
          progress={generating ? statusMsg ?? 'The world is changing…' : null} streamed={streaming}
          disabled={generating || changingTree || Boolean(pendingTurn)} open={workspaceOpen}
          onOpen={() => setWorkspaceOpen(true)} onClose={() => setWorkspaceOpen(false)}
          onJump={(id) => { setWorkspaceOpen(false); setReaderView('world_simulation'); requestAnimationFrame(() => jump(id, true)) }}
          onWorld={() => { setWorkspaceOpen(false); setDetailsTab('world') }}
          onOrder={(content) => {
            if (busyRef.current || treeBusy.current || pendingTurn || loadPendingTurn(adventure.id)) return
            setWorkspaceOpen(false)
            void run(`/adventures/${adventure.id}/actions`, { action_type: 'do', content, expected_head: story.head_id })
          }} />}
        {story && experience === 'character_roleplay' && <RoleplayWorkspace key={adventure.id} adventureId={adventure.id} story={story} version={version}
          voices={voice.speakers} onVoice={voice.assignSpeaker}
          disabled={generating || changingTree || Boolean(pendingTurn)} error={error} open={workspaceOpen}
          onOpen={() => setWorkspaceOpen(true)} onClose={() => setWorkspaceOpen(false)}
          onJump={(id) => jump(id, true)} onCharacters={() => setDetailsTab('characters')}
          talkTo={addressee} onPortrait={(id) => { void makePortrait(id) }}
          onTalkTo={(target) => {
            setAddressee(target)
            if (!target) return
            setActionType('say')
            setComposerOpen(true)
            requestAnimationFrame(() => inputRef.current?.focus({ preventScroll: true }))
          }}
          onListen={canReplay ? (id) => { jump(id, true); void voice.replay(id) } : undefined}
          onSay={(expectedHead, content, onAccepted) => {
            if (busyRef.current || treeBusy.current || pendingTurn || loadPendingTurn(adventure.id) || expectedHead !== story.head_id) return false
            void run(`/adventures/${adventure.id}/actions`, { action_type: 'say', content, expected_head: expectedHead }, onAccepted)
            return true
          }} />}
        {story && experience === 'rpg_adventure' && <RpgWorkspace key={adventure.id} adventureId={adventure.id} story={story} version={version}
          adventure={adventure}
          onResourceChange={(change) => treeOp(async () => (await api.changeRpg(adventure.id, change)).story, 'caller')}
          onRefresh={() => treeOp(() => api.story(adventure.id), 'caller')}
          disabled={generating || changingTree || Boolean(pendingTurn)} error={error} open={workspaceOpen}
          onOpen={() => setWorkspaceOpen(true)} onClose={() => setWorkspaceOpen(false)}
          onJump={(id) => jump(id, true)} onScripts={() => setDetailsTab('mechanics')} onCharacters={() => setDetailsTab('characters')}
          onAttempt={(expectedHead, content, onAccepted) => {
            if (busyRef.current || treeBusy.current || pendingTurn || loadPendingTurn(adventure.id) || expectedHead !== story.head_id) return false
            void run(`/adventures/${adventure.id}/actions`, { action_type: 'do', content, expected_head: expectedHead }, onAccepted)
            return true
          }} />}
        {story && experience === 'story_cowriting' && <ManuscriptWorkspace key={adventure.id}
          adventure={adventure} story={story} version={version} disabled={generating || changingTree} visible={studio}
          onJump={(id) => { setReaderView('story_cowriting'); requestAnimationFrame(() => jump(id, true)) }}
          onNotesSaved={onChanged} onCharacters={() => setDetailsTab('characters')}
          onSave={async (id, text) => {
            if (busyRef.current || treeBusy.current) throw new Error('Wait for the current story operation to finish, then try again.')
            if (!story.path.some((node) => node.id === id)) throw new Error('This passage is not on the selected branch.')
            await treeOp(() => api.editMessage(adventure.id, id, text), 'caller')
          }}
          onWrite={() => {
            if (busyRef.current || treeBusy.current) return
            if (input.trim() && actionType !== 'story' && !confirm('Use your current draft with this action type? Your text will be kept.')) return
            setReaderView('story_cowriting')
            setActionType('story')
            setComposerOpen(true)
            requestAnimationFrame(() => requestAnimationFrame(() => inputRef.current?.focus()))
          }} />}

        <div ref={scrollerRef} hidden={studio || worldDesk} className="story-scroller flex-1 min-h-0 overflow-y-auto" role="region" aria-label="Story passages" tabIndex={0}>
          <div ref={pagesRef} className="story-pages mx-auto">
            {story && path.length === 0 && !generating && (
              <div className="story-blank">
                <p>The page is blank.</p>
                <p>Take a turn to write the opening, or press Continue and the narrator will begin.</p>
              </div>
            )}
            <StoryList path={path} disabled={generating || changingTree} rememberDisabled={rememberDisabled} headId={head?.id} canReplay={canReplay}
              imagesByMessage={imagesByMessage} turnMechanics={turnMechanics} live={live} adventureId={adventure.id}
              onCorrection={setCorrection} busyRef={busyRef} onOpenImage={setLightbox} speakers={speakers} />
            {recovery && <section className="recovery-copy" role="region" aria-label="Recovered response">
              <h2>Recovered response</h2>
              <p>This text was not confirmed saved to the story. A recovery copy is kept on this device when storage is available. It may already appear in the story if the save succeeded after the connection was lost.</p>
              <pre>{recovery}</pre>
              <div className="flex flex-wrap gap-2">
                <a className="btn" href={`data:text/plain;charset=utf-8,${encodeURIComponent(recovery)}`} download={`nexus-recovered-${adventure.id}.txt`}>Download recovered text</a>
                <button className="btn" onClick={() => {
                  if (!confirm('Remove this device’s recovery copy? Download or copy it first if you need it. Your saved story is not changed.')) return
                  try { localStorage.removeItem(`nexus-recovery:${adventure.id}`) } catch { /* storage unavailable */ }
                  setRecovery('')
                }}>Remove recovery copy</button>
              </div>
            </section>}
            {streaming && (
              <div className="prose-story streaming-passage whitespace-pre-wrap" data-testid="streaming" aria-live="polite">
                {streaming}
              </div>
            )}
            {generating && composing && !streaming && (
              <div className="narrator-status" role="status">{statusMsg ?? 'Retrieving memories and preparing the story…'}</div>
            )}
          </div>
        </div>

        <div className="game-composer" hidden={studio && !generating && !pendingTurn && !error && !asks.length}>
          {away && <button className="jump-latest" aria-label="Jump to latest passage" title="Jump to latest passage" onClick={toLatest}><Icon name="down" /></button>}
          <div className="composer-inner">
            {error && (
              <div role="alert" className="story-error">
                <span>{error}</span>
                <button onClick={() => setError(null)} aria-label="Dismiss error"><Icon name="close" size={16} /></button>
              </div>
            )}
            {pendingTurn && !generating && <section className="pending-turn-recovery" role="region" aria-label="Pending turn recovery">
              <p>A previous turn has not been confirmed on this device. Check its saved status or retry the exact same request before sending a different turn.</p>
              <div className="flex flex-wrap gap-2">
                <button className="btn" disabled={checkingTurn} onClick={checkSavedTurn}>{checkingTurn ? 'Checking…' : 'Check saved turn'}</button>
                <button className="btn" onClick={retryPendingTurn}>Retry same turn</button>
                <button className="btn" onClick={() => {
                  if (!confirm('Forget this request reference? This does not cancel or delete the server turn. Sending a new turn before checking the old result could duplicate your action.')) return
                  clearPendingTurn(adventure.id, pendingTurn.requestId)
                  setPendingTurn(null)
                }}>Forget request reference</button>
              </div>
            </section>}
            {notice && !generating && (
              <div role="status" className="story-notice">
                <span>{notice}</span>
                <button onClick={() => setNotice(null)} aria-label="Dismiss note"><Icon name="close" size={16} /></button>
              </div>
            )}
            {!composing && (generating ? (
              <div className="turn-actions is-busy">
                <span className="turn-busy" role="status">{streaming ? 'The narrator is writing…' : statusMsg ?? 'Retrieving memories and preparing the story…'}</span>
                {stopButton}
              </div>
            ) : (
              <div className="turn-actions" role="group" aria-label="Turn actions">
                <button className="turn-btn is-primary" onClick={() => { focusComposer.current = true; setComposerOpen(true) }}><Icon name="pen" size={18} />Take a turn</button>
                <button className="turn-btn" onClick={continueStory}><Icon name="sparkle" size={18} />Continue</button>
                <button className="turn-btn" disabled={!story?.head_id} onClick={retry}><Icon name="retry" size={18} />Retry</button>
              </div>
            ))}
            {asks.length > 0 && (
              <section className="ask-panel" aria-label="Answers from the narrator" aria-live="polite">
                <div className="ask-panel-head">
                  <span>Ask the narrator · no story turn</span>
                  <button type="button" onClick={() => setAsks([])} aria-label="Close answers"><Icon name="close" size={16} /></button>
                </div>
                {asks.map((a) => {
                  const bookmark = rememberableObservation(a, rememberHeadId)
                  return <article key={a.id} className={`ask-entry is-${a.status}`}>
                    <p className="ask-question">{a.question}</p>
                    <p className="ask-answer">{a.answer ? plainAnswer(a.answer) : (a.thinking ? 'Thinking it over…' : 'Checking the story…')}</p>
                    {a.status === 'done' && a.answer && <button type="button" className="reader-btn" onClick={() => void voice.speakText(a.answer)}>Listen</button>}
                    {a.saved !== undefined && <small>{a.saved ? 'Observation saved on this branch.' : 'Observation not saved.'}</small>}
                    {bookmark && <button type="button" className="reader-btn" disabled={rememberDisabled}
                      onClick={() => { void rememberObservation(bookmark) }}>Remember observation</button>}
                    {a.saved && a.headId && a.headId === story?.head_id && <button type="button" className="reader-btn" onClick={() => {
                      if (a.headId) setCorrection({ headId: a.headId, passageId: a.headId, selected: '', excerpt: a.answer.slice(0, 480) })
                    }}>Correct observation</button>}
                  </article>
                })}
              </section>
            )}
            {composing && (
              <>
                <div className="composer-modes">
                  {!wide && <button className="composer-close" aria-label="Close composer" title="Close (your text is kept)" onClick={() => setComposerOpen(false)}><Icon name="close" size={18} /></button>}
                  <div className="action-segments" role="radiogroup" aria-label="Action type">
                    {ACTIONS.map((a) => (
                      <button
                        key={a.type}
                        role="radio"
                        aria-checked={actionType === a.type}
                        tabIndex={actionType === a.type ? 0 : -1}
                        className={actionType === a.type ? 'is-active' : ''}
                        onKeyDown={(e) => {
                          const index = ACTIONS.findIndex((x) => x.type === actionType)
                          const next = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? (index + 1) % ACTIONS.length : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? (index + ACTIONS.length - 1) % ACTIONS.length : e.key === 'Home' ? 0 : e.key === 'End' ? ACTIONS.length - 1 : -1
                          if (next < 0) return
                          e.preventDefault()
                          setActionType(ACTIONS[next].type)
                          e.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="radio"]')[next]?.focus()
                        }}
                        onClick={() => {
                          setActionType(a.type)
                          inputRef.current?.focus()
                        }}
                      >
                        {a.label}
                      </button>
                    ))}
                  </div>
                </div>
                {roleplay && addressee && <div className="composer-target">
                  {actionType === 'say'
                    ? <span className="composer-target-chip">Talking to <strong>{addressee.name}</strong></span>
                    : <button type="button" className="composer-target-chip is-idle" onClick={() => setActionType('say')}>Say to <strong>{addressee.name}</strong></button>}
                  <button type="button" className="composer-target-clear" aria-label={`Stop addressing ${addressee.name}`} onClick={() => setAddressee(null)}><Icon name="close" size={14} /></button>
                </div>}
                <div className="composer-entry">
                  {worldDesk && <span className="sr-only" id="world-composer-hint">World action or instruction</span>}
                  <textarea
                    ref={inputRef}
                    rows={1}
                    aria-label={action.aria}
                    className="field flex-1 resize-none"
                    placeholder={talking ? `What do you say to ${talking.name}?` : worldDesk && actionType === 'do' ? 'What should happen in the world?' : action.hint}
                    aria-describedby={worldDesk ? 'world-composer-hint' : undefined}
                    title="Leave empty and send to let the narrator continue"
                    value={input}
                    onChange={(e) => setInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && !window.matchMedia('(pointer: coarse)').matches) {
                        e.preventDefault()
                        send()
                      }
                    }}
                  />
                  {generating && actionType !== 'ask' ? stopButton : <button className="composer-submit composer-send" aria-label={submitLabel} title={submitLabel === 'Send' ? 'Send your turn' : submitLabel === 'Ask' ? 'Ask without taking a turn' : 'Continue the story'} onClick={send}>
                    <Icon name={submitLabel === 'Continue' ? 'sparkle' : 'send'} />
                  </button>}
                </div>
              </>
            )}
          </div>
        </div>
      </div>

      {panelOpen && (
        <AdventurePanel
          adventure={adventure}
          initialTab={detailsTab ?? 'story'}
          onClose={() => setDetailsTab(null)}
          onSaved={onChanged}
          onForked={onOpen}
          version={version}
          remember={{ headId: rememberHeadId, disabled: rememberDisabled }}
          onJump={(id, onPath) => {
            if (onPath) setDetailsTab(null)
            jump(id, onPath)
          }}
          images={images}
          onOpenImage={setLightbox}
          onCreateImage={createCustom}
          onPortrait={makePortrait}
          onImagesChanged={loadImages}
          onStoryChanged={reload}
        />
      )}

      {correction && <CorrectCanonSheet adventureId={adventure.id} target={correction}
        onClose={() => setCorrection(null)} onSaved={() => {
          setCorrection(null)
          setNotice('Canon correction saved on this branch.')
          setVersion((v) => v + 1)
        }} />}
      {lightbox && (
        <Lightbox
          job={lightbox}
          onClose={() => setLightbox(null)}
          onRetry={async (newPrompt) => {
            const j = await api.retryImage(lightbox.id, newPrompt)
            setImages((prev) => [j, ...prev])
            setLightbox(null)
          }}
          onDelete={async () => {
            if (!confirm('Delete this image?')) return
            await api.deleteImage(lightbox.id)
            setLightbox(null)
            loadImages()
          }}
        />
      )}
    </div>
  )
}




/** Small, non-prose note: what the adventure's scripts did on this turn. */
function MechanicsNote({ result, error }: { result?: TurnMechanics; error?: string }) {
  if (error) return <p className="mechanics-note is-error" data-testid="mechanics-note">Mechanics not applied: {error}</p>
  const notes = result?.notifications.map((n) => n.text) ?? []
  const rolls = notes.length ? [] : result?.rolls.map((r) => `${r.expression} → ${r.total}`) ?? []
  if (!notes.length && !rolls.length) return null
  return <p className="mechanics-note" data-testid="mechanics-note" aria-label="Mechanics this turn">{[...notes, ...rolls].map((text, i) => <span key={i}>{text}</span>)}</p>
}

const EXPORTS: { format: ExportFormat; label: string; hint: string }[] = [
  { format: 'archive', label: 'Full archive (.nexus.zip)', hint: 'Everything: all branches, memory, characters, images. Re-importable.' },
  { format: 'html', label: 'Readable page (.html)', hint: 'The current branch as a styled page, with scene images.' },
  { format: 'markdown', label: 'Plain text (.md)', hint: 'The current branch as Markdown.' },
  { format: 'json', label: 'Data only (.json)', hint: 'Like the archive, without image files.' },
]

function ExportMenu({ adventureId }: { adventureId: string }) {
  const ref = useRef<HTMLDetailsElement | null>(null)
  useEffect(() => {
    const close = (e: MouseEvent) => {
      if (ref.current?.open && !ref.current.contains(e.target as Node)) ref.current.open = false
    }
    window.addEventListener('mousedown', close)
    return () => window.removeEventListener('mousedown', close)
  }, [])
  return (
    <details ref={ref} className="export-menu relative" onKeyDown={(e) => {
      if (e.key === 'Escape' && ref.current?.open) {
        e.stopPropagation()
        ref.current.open = false
        ref.current.querySelector('summary')?.focus()
      }
    }}>
      <summary className="reader-btn list-none cursor-pointer select-none" title="Download this adventure">
        <Icon name="download" /><span className="export-text"><span className="export-glyph">⇩</span> Export</span>
      </summary>
      <div className="export-list" role="menu">
        {EXPORTS.map((x) => (
          <a
            key={x.format}
            role="menuitem"
            href={exportUrl(adventureId, x.format)}
            download
            onClick={() => {
              if (ref.current) ref.current.open = false
            }}
          >
            <div className="export-label">{x.label}</div>
            <div className="export-hint">{x.hint}</div>
          </a>
        ))}
      </div>
    </details>
  )
}
