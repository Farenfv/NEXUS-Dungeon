import { useMemo, useRef, useState } from 'react'
import { api, type Adventure, type Story, type StoryNode } from '../../api'

import { Dock, Empty, Rail, Section, SourceNote } from './Rail'
import { useBranchMemory } from './useBranchMemory'
import { useBranchState } from './useBranchState'
import { passageLabel } from './useBranchStatus'
import { SceneProposal } from './SceneProposal'
import { clip, wordCount } from './xpText'

type Jump = (messageId: string) => void
type Props = { adventure: Adventure; story: Story; onJump: Jump }
const isProse = (node: StoryNode) => node.role === 'ai' || node.action_type === 'story'
const excerpt = (text: string) => text.trim().replace(/\s+/g, ' ').slice(0, 140)

export function MemorySource({ memory, story, onJump }: { memory: ReturnType<typeof useBranchMemory>; story: Story; onJump: Jump }) {
  return <div className="adaptive-source-line">
    {memory.error ? <p role="alert">Can’t read branch memory: {memory.error} <button className="adaptive-source" onClick={memory.retry}>Try again</button></p> :
      !memory.data ? <p role="status">Reading branch memory…</p> : memory.source ? <p>Tracked as of <button className="adaptive-source" onClick={() => onJump(memory.source!)}>{passageLabel(story, memory.source)}</button>{memory.data.pending ? ' · update pending' : ''}</p> :
      <p>{memory.data.pending ? 'Branch tracking is still pending.' : 'No tracked state is saved on this branch.'}</p>}
  </div>
}

export function TextList({ title, items }: { title: string; items?: string[] }) {
  if (!items?.length) return null
  return <section className="adaptive-section"><h4>{title}</h4><ul className="adaptive-values">{items.map((item, i) => <li key={i}>{item}</li>)}</ul></section>
}

function heading(text: string) {
  let fence = ''
  for (const line of text.split('\n')) {
    const marker = /^ {0,3}(`{3,}|~{3,})/.exec(line)?.[1]
    if (marker && !fence) { fence = marker; continue }
    if (marker && marker[0] === fence[0] && marker.length >= fence.length) { fence = ''; continue }
    if (!fence) {
      const label = /^ {0,3}#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*\r?$/.exec(line)?.[1]
      if (label) return label
    }
  }
  return ''
}

function downloadManuscript(adventure: Adventure, passages: StoryNode[]) {
  const title = adventure.title.trim().replace(/[\r\n]+/g, ' ')
  const markdown = `# ${title}\n\n${passages.map((node) => node.content).join('\n\n')}\n`
  const url = URL.createObjectURL(new Blob([markdown], { type: 'text/markdown;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  // Windows filename rules reserve control characters as well as these delimiters.
  // oxlint-disable-next-line eslint/no-control-regex
  link.download = `${title.replace(/[<>:"/\\|?*\u0000-\u001f]+/gu, '-').slice(0, 120) || 'Manuscript'}.md`
  document.body.append(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function ManuscriptThreads({ adventure, story, onJump }: Props) {
  const memory = useBranchMemory(adventure.id, story)
  return <>
    <h4>Story threads</h4>
    <MemorySource memory={memory} story={story} onJump={onJump} />
    {memory.state?.threads.length ? <ul className="adaptive-values">{memory.state.threads.map((thread, i) => <li key={i}>{thread}</li>)}</ul> : memory.source && !memory.data?.pending && <p className="adaptive-note">No threads are recorded yet.</p>}
    {memory.state && memory.state.promises.length > 0 && <details className="adaptive-disclosure"><summary>Promises in the draft</summary><ul className="adaptive-values">{memory.state.promises.map((promise, i) => <li key={i}>{promise}</li>)}</ul></details>}
  </>
}

type Scene = { node: StoryNode; number: number; label: string }
type Chapter = { title: string; start: StoryNode; scenes: Scene[] }

function chaptersOf(passages: StoryNode[]) {
  const grouped: Chapter[] = []
  for (const [i, node] of passages.entries()) {
    const title = heading(node.content)
    if (title || !grouped.length) grouped.push({ title: title || 'Opening', start: node, scenes: [] })
    grouped[grouped.length - 1].scenes.push({ node, number: i + 1, label: title || excerpt(node.content) })
  }
  return grouped
}

/** Co-writing's persistent outline (left) and notes desk (right). The manuscript
 * page itself is the reader; edits and AI proposals stay in the writing desk. */
export function ManuscriptRails({ adventure, story, version, disabled, onJump, onDesk, onWrite, onPlot, onCharacters }: {
  adventure: Adventure; story: Story; version: number; disabled: boolean; onJump: Jump
  onDesk: () => void; onWrite: () => void; onPlot: () => void; onCharacters: () => void
}) {
  const passages = useMemo(() => story.path.filter((node) => isProse(node) && node.content.trim()), [story])
  const chapters = useMemo(() => chaptersOf(passages), [passages])
  const words = useMemo(() => passages.reduce((sum, node) => sum + wordCount(node.content), 0), [passages])
  const directions = story.path.length - passages.length
  const tracked = useBranchState(adventure.id, story, version)
  const threads = tracked.state?.threads ?? []
  const promises = tracked.state?.promises ?? []
  const latest = passages.at(-1)?.id
  const plot = (adventure.plot_essentials ?? '').trim()
  const note = (adventure.authors_note ?? '').trim()
  const tools = <>
    <button className="xp-tool" type="button" onClick={onDesk}>Manuscript</button>
    <button className="xp-tool" type="button" disabled={!passages.length} onClick={() => downloadManuscript(adventure, passages)}>Export manuscript</button>
  </>
  return <>
    <div className="xp-rails">
    <Rail side="left" label="Outline" eyebrow="Story Co-writing" title="Outline" className="ms-rail">
      <p className="ms-stats"><span>{chapters.length} {chapters.length === 1 ? 'chapter' : 'chapters'}</span><span>{passages.length} {passages.length === 1 ? 'scene' : 'scenes'}</span><span>{words.toLocaleString()} words</span></p>
      {chapters.length ? <ol className="ms-outline">{chapters.map((chapter, c) => <li key={chapter.start.id} className="ms-chapter">
        <button type="button" className="ms-chapter-title" onClick={() => onJump(chapter.start.id)}><span className="ms-chapter-number">{c + 1}</span>{chapter.title}</button>
        <ol className="ms-scenes">{chapter.scenes.slice(-14).map((scene) => <li key={scene.node.id}>
          {/* The label is drawn from an attribute so the outline never duplicates the passage text itself on the page. */}
          <button type="button" className="ms-scene" aria-label={`Scene ${scene.number}: ${clip(scene.label, 70)}`} aria-current={scene.node.id === latest ? 'true' : undefined} onClick={() => onJump(scene.node.id)}>
            <span className="ms-scene-number" aria-hidden="true">{scene.number}</span><span className="ms-scene-label" aria-hidden="true" data-label={clip(scene.label, 70)} />
          </button>
        </li>)}</ol>
        {chapter.scenes.length > 14 && <p className="xp-footnote">{chapter.scenes.length - 14} earlier scenes in this chapter.</p>}
      </li>)}</ol> : <Empty>No prose saved on this branch yet.</Empty>}
      <p className="xp-footnote">A Markdown heading in a passage starts a new chapter.{directions > 0 ? ` ${directions} Do/Say directions are kept out of the manuscript count.` : ''}</p>
    </Rail>
    <Rail side="right" label="Notes and proposals" eyebrow="Writing desk" title="Notes" actions={tools} className="ms-rail">
      <div className="ms-actions">
        <button type="button" className="xp-chip-btn is-primary" disabled={disabled} onClick={onWrite}>Write the next passage</button>
        <button type="button" className="xp-chip-btn" disabled={!passages.length} onClick={onDesk}>Revise a scene with AI</button>
      </div>
      <p className="xp-footnote">AI proposals open in the writing desk and stay separate until you adopt them into a draft and save the scene.</p>
      <SourceNote story={story} source={tracked.source} pending={tracked.pending} error={tracked.error} loaded={tracked.loaded} onJump={onJump} retry={tracked.retry} what="Threads tracked" />
      <Section title="Plot threads" count={threads.length}>{threads.length ? <ul className="xp-list">{threads.map((t, i) => <li key={i} className="xp-item ms-thread">{t}</li>)}</ul> : <Empty>No open threads recorded yet.</Empty>}</Section>
      {promises.length > 0 && <Section title="Promises to keep" count={promises.length}><ul className="xp-list">{promises.map((t, i) => <li key={i} className="xp-item">{t}</li>)}</ul></Section>}
      <Section title="Plot essentials" aside={<button type="button" className="xp-link" onClick={onPlot}>Edit</button>}>
        {plot ? <p className="xp-prose ms-note">{clip(plot, 600)}</p> : <Empty>No plot essentials saved.</Empty>}
      </Section>
      <Section title="Author’s note" aside={<button type="button" className="xp-link" onClick={onPlot}>Edit</button>}>
        {note ? <p className="xp-prose ms-note">{clip(note, 400)}</p> : <Empty>No style note saved.</Empty>}
      </Section>
      <button type="button" className="xp-link" onClick={onCharacters}>Manage characters</button>
    </Rail>
    </div>
    <Dock label="Story Co-writing tools">{tools}</Dock>
  </>
}

function WritingNotes({ adventure, disabled, onSaved }: { adventure: Adventure; disabled: boolean; onSaved: () => void }) {
  const [draft, setDraft] = useState<Partial<Pick<Adventure, 'plot_essentials' | 'authors_note'>>>({})
  const [saving, setSaving] = useState(false)
  const busy = useRef(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const plot = draft.plot_essentials ?? adventure.plot_essentials
  const note = draft.authors_note ?? adventure.authors_note
  const changed = plot !== adventure.plot_essentials || note !== adventure.authors_note

  async function save() {
    if (!changed || disabled || busy.current) return
    busy.current = true
    setSaving(true)
    setMessage('')
    setError('')
    try {
      await api.updateAdventure(adventure.id, {
        ...(plot !== adventure.plot_essentials ? { plot_essentials: plot } : {}),
        ...(note !== adventure.authors_note ? { authors_note: note } : {}),
      })
      setDraft({})
      setMessage('Writing notes saved.')
      onSaved()
    } catch (err) { setError((err as Error).message) }
    finally { busy.current = false; setSaving(false) }
  }

  return <details className="adaptive-disclosure manuscript-plot">
    <summary>Plot &amp; style notes</summary>
    <p className="adaptive-note">Shared across this story’s branches.</p>
    <form className="manuscript-notes-form" onSubmit={(event) => { event.preventDefault(); void save() }}>
      <label className="manuscript-field">Plot essentials<textarea className="field" value={plot} rows={3} disabled={saving} onChange={(event) => { setMessage(''); setDraft({ ...draft, plot_essentials: event.target.value }) }} /></label>
      <label className="manuscript-field">Author’s note<textarea className="field" value={note} rows={3} disabled={saving} onChange={(event) => { setMessage(''); setDraft({ ...draft, authors_note: event.target.value }) }} /></label>
      <button className="btn" type="submit" disabled={disabled || saving || !changed}>Save writing notes</button>
      {message && <p role="status">{message}</p>}
      {error && <p role="alert">{error}</p>}
    </form>
  </details>
}

export function ManuscriptWorkspace({ adventure, story, version, disabled, visible, onJump, onWrite, onSave, onNotesSaved, onCharacters }: Props & {
  version: number
  disabled: boolean
  visible: boolean
  onWrite: () => void
  onSave: (id: string, text: string) => Promise<void>
  onNotesSaved: () => void
  onCharacters: () => void
}) {
  const passages = useMemo(() => story.path.filter((node) => isProse(node) && node.content.trim()), [story])
  const chapters = useMemo(() => chaptersOf(passages), [passages])
  const [selectedId, select] = useState(() => passages.at(-1)?.id)
  const [draft, setDraft] = useState<{ id: string; base: string; text: string } | null>(null)
  const editor = useRef<HTMLTextAreaElement>(null)
  const [saving, setSaving] = useState(false)
  const savingRef = useRef(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState('')
  const chapter = chapters.find((group) => group.scenes.some(({ node }) => node.id === selectedId)) ?? chapters.at(-1)
  const scene = chapter?.scenes.find(({ node }) => node.id === selectedId) ?? chapter?.scenes.at(-1)
  const activeDraft = draft && draft.id === scene?.node.id ? draft : null
  const text = activeDraft?.text ?? scene?.node.content ?? ''
  const dirty = Boolean(draft && draft.text !== draft.base)
  const conflict = dirty && (!activeDraft || activeDraft.base !== scene?.node.content)

  function editDraft(value: string) {
    if (!scene || savingRef.current || conflict) return
    setDraft({ id: scene.node.id, base: activeDraft?.base ?? scene.node.content, text: value })
    setSaved(false)
    setError('')
  }

  function leave(action: () => void) {
    if (savingRef.current || (dirty && !window.confirm('Discard your unsaved scene changes?'))) return
    action()
  }

  function choose(id: string) {
    if (id === scene?.node.id && !conflict) return
    leave(() => { select(id); setDraft(null); setSaved(false); setError('') })
  }

  function discard() {
    leave(() => { setDraft(null); setError('') })
  }

  async function save() {
    if (!scene || savingRef.current || disabled || conflict || !dirty || !text.trim()) return
    savingRef.current = true
    setSaving(true)
    setSaved(false)
    setError('')
    try {
      await onSave(scene.node.id, text)
      setDraft(null)
      setSaved(true)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      savingRef.current = false
      setSaving(false)
    }
  }

  return <section className="manuscript-desk primary-writing" aria-label="Writing studio" hidden={!visible}>
      <div className="manuscript-toolbar">
        <div><p className="nx-eyebrow">Manuscript</p><p className="adaptive-note">{passages.length} {passages.length === 1 ? 'scene' : 'scenes'}</p></div>
        <div className="manuscript-actions">
          <button className="btn" disabled={!passages.length || saving} onClick={() => downloadManuscript(adventure, passages)}>Download manuscript (.md)</button>
          <button className="btn" disabled={disabled || saving} onClick={onWrite}>New scene</button>
        </div>
      </div>
      <div className="manuscript-grid">
        <nav className="adaptive-section manuscript-outline" aria-label="Chapter outline">
          <h4>Chapters</h4>
          {chapters.length ? <ol className="adaptive-records manuscript-chapters">{chapters.map((group) => <li key={group.start.id}>
            <button className="adaptive-passage-link" aria-current={chapter === group ? 'true' : undefined} disabled={saving} onClick={() => choose(group.start.id)}>{group.title}</button>
            {chapter === group && <ol className="studio-scene-list">{group.scenes.map(({ node, label, number }) => <li key={node.id}><button type="button" aria-current={scene?.node.id === node.id ? 'true' : undefined} disabled={saving} onClick={() => choose(node.id)}>Scene {number} · {label}</button></li>)}</ol>}
          </li>)}</ol> : <p className="adaptive-note">No prose has been saved on this branch yet.</p>}
        </nav>
        <section className="adaptive-section manuscript-editor" aria-label="Scene editor">
          <h4>Scene editor</h4>
          {scene && chapter ? <form onSubmit={(event) => { event.preventDefault(); void save() }}>
            <label className="manuscript-field">Scene in chapter
              <select className="field" value={scene.node.id} disabled={saving} onChange={(event) => choose(event.target.value)}>
                {chapter.scenes.map(({ node, number, label }) => <option value={node.id} key={node.id}>Scene {number} · {label}</option>)}
              </select>
            </label>
            <label className="manuscript-field">Scene text
              <textarea className="field" ref={editor} value={text} readOnly={saving || conflict} onChange={(event) => editDraft(event.target.value)} />
            </label>
            <p className="adaptive-note">A saved edit also changes this passage on any branch that shares it.</p>
            <div className="manuscript-actions">
              <button className="btn-primary" type="submit" disabled={disabled || saving || conflict || !dirty || !text.trim()}>Save scene</button>
              {dirty && <button className="btn" type="button" disabled={saving} onClick={discard}>Discard changes</button>}
              <button className="btn" type="button" disabled={saving} onClick={() => leave(() => onJump(scene.node.id))}>Read in story</button>
            </div>
            <p className="adaptive-note" role="status" aria-label="Scene save status">{saving ? 'Saving scene…' : saved ? 'Scene saved.' : dirty ? 'Unsaved changes.' : ''}</p>
          </form> : <p className="adaptive-note">Write a passage in the Story composer to start the manuscript.</p>}

          {conflict && <p role="alert">The saved passage or branch changed. Copy your changes before discarding them to load the saved scene.</p>}
          {conflict && !activeDraft && <label className="manuscript-field">Unsaved scene copy<textarea className="field" value={draft?.text ?? ''} readOnly /></label>}
          {!scene && dirty && <button className="btn" disabled={saving} onClick={discard}>Discard changes</button>}
          {error && <p role="alert">Scene could not be saved: {error}</p>}
        </section>
        <aside className="adaptive-section manuscript-context" aria-label="Writing context">
          <h4>Writing assistant</h4>
          {scene && story.head_id && <SceneProposal key={`${version}:${story.head_id}:${scene.node.id}`}
            adventureId={adventure.id} headId={story.head_id} sceneId={scene.node.id} savedText={scene.node.content}
            source={text} dirty={dirty} disabled={disabled || saving || conflict} onUse={(value) => {
              editDraft(value)
              editor.current?.focus()
            }} />}
          <ManuscriptThreads key={`${version}:${story.head_id ?? ''}`} adventure={adventure} story={story} onJump={(id) => leave(() => onJump(id))} />
          <WritingNotes key={adventure.id} adventure={adventure} disabled={disabled || saving} onSaved={onNotesSaved} />
          <div className="manuscript-context-links"><button className="adaptive-source" onClick={() => leave(onCharacters)}>Manage characters</button></div>
        </aside>
      </div>
  </section>
}
