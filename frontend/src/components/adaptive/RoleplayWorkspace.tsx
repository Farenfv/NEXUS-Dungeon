import { useCallback, useMemo, useState } from 'react'
import { api, imageUrl, type Character, type Story, type StoryNode } from '../../api'
import { Modal } from '../ScenarioBrowser'
import { addressCue, readAddressedSay } from './roleplayDialogue'
import { MemorySource } from './ReadingWorkspaces'
import { Avatar, Dock, Empty, Rail, Section, SourceNote } from './Rail'
import { useBranchMemory } from './useBranchMemory'
import { nameKey, useBranchState, useCast } from './useBranchState'
import { passageLabel } from './useBranchStatus'
import { useSavedResource } from './useSavedResource'
import { clip } from './xpText'
import './roleplay-workspace.css'

const LIMIT = 20
const excerpt = (text: string) => {
  const line = text.trim().replace(/\s+/g, ' ')
  return line.length > 240 ? `${line.slice(0, 240)}…` : line
}

/** List only explicit quotation starts and saved Say actions, with no guessed speakers. */
function dialogueLine(node: StoryNode) {
  if (node.role === 'user' && node.action_type === 'say') return excerpt(node.content)
  if (node.role !== 'ai' && node.action_type !== 'story') return ''
  let fence = ''
  for (const raw of node.content.split('\n')) {
    const line = raw.trim()
    const marker = /^(`{3,}|~{3,})/.exec(line)?.[1]
    if (marker && !fence) { fence = marker; continue }
    if (marker && marker[0] === fence[0] && marker.length >= fence.length) { fence = ''; continue }
    if (!fence && /^[“"]\S/.test(line)) return excerpt(line)
    if (!fence && /^<dialogue>/i.test(line)) {
      return excerpt(raw.trimStart().slice('<dialogue>'.length).trim().replace(/<\/dialogue>$/i, ''))
        || excerpt(node.content.split(/<dialogue>\s*/i, 2)[1]?.split(/\s*<\/dialogue>/i, 1)[0] ?? '')
    }
  }
  return ''
}

function Portrait({ character }: { character: Character }) {
  const initials = character.name.trim().split(/\s+/).slice(0, 2).map((word) => [...word][0] ?? '').join('')
  return <span className="roleplay-portrait" aria-hidden="true">
    {initials}
    {character.portrait_id && <img src={imageUrl(character.portrait_id)} alt="" loading="lazy" onError={(event) => { event.currentTarget.hidden = true }} />}
  </span>
}

function ExchangeHistory({ story, onJump, onListen }: { story: Story; onJump: (id: string) => void; onListen?: (id: string) => void }) {
  const [filter, setFilter] = useState('')
  const { exchanges, dialogue } = useMemo(() => {
    const replies = new Set<string>()
    const exchanges = story.path.flatMap((node, i) => {
      const said = node.role === 'user' && node.action_type === 'say' ? readAddressedSay(node.content) : null
      if (!said) return []
      const next = story.path[i + 1]
      const reply = next?.role === 'ai' && next.parent_id === node.id ? next : null
      if (reply) replies.add(reply.id)
      return [{ ...said, id: node.id, reply }]
    }).reverse()
    const targeted = new Set(exchanges.map(({ id }) => id))
    const dialogue = story.path.flatMap((node) => {
      if (targeted.has(node.id) || replies.has(node.id)) return []
      const line = dialogueLine(node)
      return line ? [{ node, line }] : []
    }).slice(-LIMIT).reverse()
    return { exchanges, dialogue }
  }, [story])
  const targets = [...new Set(exchanges.map(({ target }) => target))]
  const visible = filter ? exchanges.filter(({ target }) => target === filter) : exchanges
  return <section className="adaptive-section roleplay-history" aria-label="Saved exchanges">
    <div className="adaptive-row"><h4>Saved exchanges</h4>{targets.length > 1 && <label>Addressed to <select className="field" value={filter} onChange={(event) => setFilter(event.target.value)}>
      <option value="">Everyone</option>{targets.map((target) => <option key={target}>{target}</option>)}
    </select></label>}</div>
    <p className="adaptive-note">Selected branch only. The next saved narrator passage is linked without guessing who spoke.</p>
    {visible.length > LIMIT && <p className="adaptive-note">Showing the {LIMIT} newest exchanges.</p>}
    {visible.length ? <ol className="adaptive-records roleplay-exchanges">{visible.slice(0, LIMIT).map(({ id, target, words, reply }) => <li key={id}>
      <h5>To {target}</h5>
      <p className="roleplay-words">{words}</p>
      {reply ? <div className="roleplay-reply"><small>Narrator response</small><p>{excerpt(reply.content)}</p></div> : <p className="adaptive-note">No narrator response is saved after this dialogue.</p>}
      <div className="roleplay-links">
        <button className="adaptive-source" type="button" onClick={() => onJump(id)}>Read dialogue · {passageLabel(story, id)}</button>
        {reply && <button className="adaptive-source" type="button" onClick={() => onJump(reply.id)}>Read narrator response · {passageLabel(story, reply.id)}</button>}
        {reply && onListen && <button className="adaptive-source" type="button" onClick={() => onListen(reply.id)}>Listen to response</button>}
      </div>
    </li>)}</ol> : <p className="adaptive-note roleplay-empty">No targeted dialogue is saved on this branch yet.</p>}
    {dialogue.length > 0 && <section className="roleplay-legacy" aria-label="Other conversation passages">
      <h5>Other conversation passages</h5>
      <ol className="adaptive-records">{dialogue.map(({ node, line }) => <li key={node.id}>
        <button className="adaptive-passage-link" type="button" onClick={() => onJump(node.id)}><small>{node.role === 'user' && node.action_type === 'say' ? 'Your dialogue' : passageLabel(story, node.id)}</small><span>{line}</span></button>
      </li>)}</ol>
    </section>}
  </section>
}

type Selection = { characterId: string; head: string | null }
export type Addressee = { id: string; name: string; cue: string }
type Props = {
  adventureId: string; story: Story; version: number; open: boolean; disabled: boolean; error: string | null
  onOpen: () => void; onClose: () => void; onCharacters: () => void; onJump: (id: string) => void; onListen?: (id: string) => void
  onSay: (head: string | null, content: string, onAccepted: () => void) => boolean
  talkTo: Addressee | null; onTalkTo: (target: Addressee | null) => void; onPortrait?: (characterId: string) => void
  voices: Record<string, string>; onVoice: (name: string, preset?: string) => string | undefined
}

/** Characters the cast rail can offer on this branch, and their addressing cues. */
function useScene(adventureId: string, story: Story, version: number) {
  const cast = useCast(adventureId, version)
  const tracked = useBranchState(adventureId, story, version)
  return useMemo(() => {
    const state = tracked.state
    const present = new Set((state?.present ?? []).map(nameKey))
    const away = new Set(Object.keys(state?.whereabouts ?? {}).map(nameKey))
    const known = new Set([...(state?.present ?? []), ...away, ...(state?.party ?? []), ...Object.keys(state?.npcs ?? {}), ...Object.keys(state?.relationships ?? {}), ...Object.keys(state?.character_memories ?? {})].map(nameKey))
    const characters = (cast.data ?? []).filter((c) => c.name.trim() && (!c.auto_created || known.has(nameKey(c.name))))
    const counts = new Map<string, number>()
    for (const c of characters) counts.set(nameKey(c.name), (counts.get(nameKey(c.name)) ?? 0) + 1)
    const cueFor = (c: Character) => !c.is_player && counts.get(nameKey(c.name)) === 1 ? addressCue(c.name) : null
    // Present characters first, then the rest in saved order; the player last.
    const order = (c: Character) => c.is_player ? 2 : present.has(nameKey(c.name)) ? 0 : 1
    const sorted = [...characters].sort((a, b) => order(a) - order(b))
    return { cast, tracked, characters: sorted, present, away, cueFor }
  }, [cast, tracked])
}

function presence(c: Character, scene: ReturnType<typeof useScene>) {
  if (c.is_player) return 'You'
  if (scene.present.has(nameKey(c.name))) return 'In the scene'
  if (scene.away.has(nameKey(c.name))) return 'Away from the scene'
  return scene.tracked.pending && !scene.tracked.state ? 'Checking scene…' : 'Presence unknown'
}

export function RoleplayWorkspace({ adventureId, story, version, open, disabled, error, onOpen, onClose, onCharacters, onJump, onListen, onSay, talkTo, onTalkTo, onPortrait, voices, onVoice }: Props) {
  const [voiceError, setVoiceError] = useState('')
  const [selection, select] = useState<Selection | null>(null)
  const [draft, setDraft] = useState('')
  const [submitted, setSubmitted] = useState(false)
  const [focusId, setFocusId] = useState<string | null>(null)
  const scene = useScene(adventureId, story, version)
  const exchanges = useMemo(() => story.path.flatMap((node, i) => {
    const said = node.role === 'user' && node.action_type === 'say' ? readAddressedSay(node.content) : null
    if (!said) return []
    const next = story.path[i + 1]
    return [{ ...said, id: node.id, reply: next?.role === 'ai' && next.parent_id === node.id ? next : null }]
  }), [story])
  function finish() {
    select(null)
    setDraft('')
    setSubmitted(false)
    onClose()
  }
  function leave(action?: () => void) {
    if (draft.trim() && !window.confirm('Discard your unsent encounter dialogue?')) return
    finish()
    action?.()
  }
  const npcs = scene.characters.filter((c) => !c.is_player)
  const focused = scene.characters.find((c) => c.id === (focusId ?? talkTo?.id)) ?? npcs.find((c) => scene.present.has(nameKey(c.name))) ?? npcs[0]
  const state = scene.tracked.state
  const tools = <>
    <button className="xp-tool" type="button" onClick={onOpen}>Cast &amp; conversation</button>
  </>
  const choose = (c: Character) => {
    setFocusId(c.id)
    setVoiceError('')
    const cue = scene.cueFor(c)
    if (cue) onTalkTo({ id: c.id, name: c.name, cue })
  }
  const lines = focused ? exchanges.filter(({ target }) => nameKey(target) === nameKey(focused.name)).slice(-4).reverse() : []
  const relationship = focused && Object.entries(state?.relationships ?? {}).find(([name]) => nameKey(name) === nameKey(focused.name))?.[1]
  const memories = focused ? Object.entries(state?.character_memories ?? {}).find(([name]) => nameKey(name) === nameKey(focused.name))?.[1] ?? [] : []
  const tracking = focused && Object.entries(state?.npcs ?? {}).find(([name]) => nameKey(name) === nameKey(focused.name))?.[1]
  return <>
    <div className="xp-rails">
    <Rail side="left" label="Cast" eyebrow="Character Roleplay" title="Cast" className="rp-rail">
      <SourceNote story={story} source={scene.tracked.source} pending={scene.tracked.pending && !scene.tracked.catchingUp} error={scene.tracked.error} loaded={scene.tracked.loaded} onJump={onJump} retry={scene.tracked.retry} what="Presence tracked" />
      {scene.cast.error ? <p className="xp-source is-error">Can’t read the cast: {scene.cast.error} <button type="button" className="xp-link" onClick={scene.cast.retry}>Try again</button></p>
        : !scene.cast.data ? <p className="xp-source">Reading cast…</p>
          : !scene.characters.length ? <Empty>No character profiles yet. <button type="button" className="xp-link" onClick={onCharacters}>Add a character</button></Empty>
            : <ul className="rp-cast">{scene.characters.map((c) => {
              const addressable = Boolean(scene.cueFor(c))
              return <li key={c.id}>
                <button type="button" className="rp-cast-row" aria-pressed={focused?.id === c.id} data-talking={talkTo?.id === c.id || undefined} onClick={() => choose(c)}>
                  <Avatar name={c.name} portraitId={c.portrait_id} size="md" tone={scene.present.has(nameKey(c.name)) ? 'present' : c.is_player ? 'player' : undefined} />
                  <span className="rp-cast-text"><span className="rp-cast-name">{c.name}</span>
                    <span className="rp-cast-presence">{presence(c, scene)}{talkTo?.id === c.id ? ' · talking' : !addressable && !c.is_player ? ' · can’t be addressed by name' : ''}</span></span>
                </button>
              </li>
            })}</ul>}
      {talkTo && <button type="button" className="xp-chip-btn rp-clear" onClick={() => onTalkTo(null)}>Speak to the whole scene</button>}
      {(state?.location || state?.scene || state?.mood) && <Section title="The scene">
        <dl className="xp-stat-grid">{([['Where', state?.location], ['Scene', state?.scene], ['Mood', state?.mood]] as [string, string | undefined][]).filter(([, v]) => v).map(([label, value]) => <div key={label} className="xp-stat"><dt>{label}</dt><dd className="rp-scene-value">{value}</dd></div>)}</dl>
      </Section>}
      <p className="xp-footnote">Choose who to address when you use Say. The narrator decides who hears and answers.</p>
    </Rail>
    <Rail side="right" label="Character card" eyebrow="Character card" title={focused ? focused.name : 'No one selected'} actions={tools} className="rp-rail">
      {!focused ? <Empty>Choose someone from the cast to see their card.</Empty> : <>
        <div className="rp-card-hero">
          <Avatar name={focused.name} portraitId={focused.portrait_id} size="xl" tone={scene.present.has(nameKey(focused.name)) ? 'present' : undefined} />
          <div>
            <p className="rp-card-role">{focused.story_role || (focused.is_player ? 'Player character' : 'Character')}</p>
            <p className="rp-card-presence">{presence(focused, scene)}</p>
            {!focused.portrait_id && onPortrait && <button type="button" className="xp-link" onClick={() => onPortrait(focused.id)}>Create portrait</button>}
          </div>
        </div>
        {!focused.is_player && (scene.cueFor(focused)
          ? <button type="button" className="xp-chip-btn is-primary" aria-pressed={talkTo?.id === focused.id} onClick={() => choose(focused)}>{talkTo?.id === focused.id ? `Talking to ${focused.name}` : `Talk to ${focused.name}`}</button>
          : <p className="xp-footnote">Give this profile a unique, plain name to address it directly.</p>)}
        {focused.description && <Section title="About"><p className="xp-prose">{clip(focused.description, 420)}</p></Section>}
        {(focused.personality || focused.speech_style) && <Section title="Personality">
          {focused.personality && <p className="xp-prose">{clip(focused.personality, 320)}</p>}
          {focused.speech_style && <p className="xp-footnote">Speech: {clip(focused.speech_style, 160)}</p>}
        </Section>}
        <Section title="Relationship">{relationship ? <p className="xp-prose">{relationship}</p> : tracking ? <p className="xp-prose">{tracking}</p> : <Empty>No relationship established yet.</Empty>}</Section>
        {!focused.is_player && <label className="rp-voice-field">Voice for {focused.name}
          <select className="field" value={voices[focused.name] ?? ''} disabled={disabled} onChange={(event) => setVoiceError(onVoice(focused.name, event.target.value || undefined) ?? '')}>
            <option value="">Use narrator voice</option><option value="elder">Elder</option><option value="velvet">Velvet</option>
          </select>
          {voiceError && <span role="alert">{voiceError}</span>}
        </label>}
        <Section title="Memories" count={memories.length}>{memories.length ? <ul className="xp-list">{memories.map((m, i) => <li key={i} className="xp-item">{m}</li>)}</ul> : <Empty>No memories recorded for {focused.name} on this branch.</Empty>}</Section>
        {lines.length > 0 && <Section title="Your recent words">
          <ul className="rp-lines">{lines.map(({ id, words, reply }) => <li key={id}>
            <button type="button" className="rp-line-link" onClick={() => onJump(id)}>“{clip(words, 120)}”</button>
            {reply && onListen && <button type="button" className="xp-link" onClick={() => onListen(reply.id)}>Hear reply</button>}
          </li>)}</ul>
        </Section>}
      </>}
    </Rail>
    </div>
    <Dock label="Character Roleplay tools">{tools}{talkTo && <span className="xp-dock-stat">Talking to {talkTo.name}</span>}</Dock>
    {open && <Modal title="Cast & conversation" onClose={() => leave()} wide>
      <EncounterDesk key={`${version}:${story.head_id ?? ''}`} adventureId={adventureId} story={story} disabled={disabled} error={error} selection={selection} draft={draft}
        onSelect={(characterId) => select({ characterId, head: story.head_id })} onDraft={setDraft}
        onSubmit={(head, content) => { if (onSay(head, content, finish)) setSubmitted(true) }} submitted={submitted}
        onCharacters={() => leave(onCharacters)} onJump={(id) => leave(() => onJump(id))}
        onListen={onListen && ((id) => leave(() => onListen(id)))} />
    </Modal>}
  </>
}

type DeskProps = Pick<Props, 'adventureId' | 'story' | 'disabled' | 'error' | 'onCharacters' | 'onJump' | 'onListen'> & {
  selection: Selection | null; draft: string; submitted: boolean
  onSelect: (characterId: string) => void; onDraft: (text: string) => void
  onSubmit: (head: string | null, content: string) => void
}

function EncounterDesk({ adventureId, story, disabled, error, onCharacters, onJump, onListen, selection, draft, submitted, onSelect, onDraft, onSubmit }: DeskProps) {
  const load = useCallback((signal: AbortSignal) => api.characters(adventureId, signal), [adventureId])
  const cast = useSavedResource(load)
  const memory = useBranchMemory(adventureId, story)
  const state = memory.state
  const present = new Set((state?.present ?? []).map(nameKey))
  const tracked = new Set([...(state?.present ?? []), ...(state?.party ?? []), ...Object.keys(state?.npcs ?? {}), ...Object.keys(state?.relationships ?? {}), ...Object.keys(state?.character_memories ?? {})].map(nameKey))
  // The cast catalogue is story-wide; don't offer automatically tracked NPCs
  // unless an on-branch snapshot corroborates them. Profiles aren't proof of presence.
  const characters = (cast.data ?? []).filter((c) => !c.auto_created || tracked.has(nameKey(c.name)))
  const counts = new Map<string, number>()
  for (const c of characters) { const key = nameKey(c.name); counts.set(key, (counts.get(key) ?? 0) + 1) }
  const cueFor = (c: Character) => !c.is_player && counts.get(nameKey(c.name)) === 1 ? addressCue(c.name) : null
  const target = selection?.head === story.head_id ? characters.find((c) => c.id === selection.characterId) : undefined
  const cue = target ? cueFor(target) : null
  const hasDraft = Boolean(draft.trim())
  const canSend = Boolean(cue && hasDraft && !disabled)
  return <div className="roleplay-desk">
    <header className="roleplay-intro">
      <p className="nx-eyebrow">Encounter desk</p>
      <p className="roleplay-lede">Choose who to talk to.</p>
      <p className="adaptive-note">Nothing happens until you send. Sending takes one Say turn on this branch; the narrator resolves who can hear and respond.</p>
    </header>
    <div className="roleplay-grid">
      <section className="adaptive-section roleplay-cast" aria-label="Encounter cast">
        <div className="adaptive-row"><h4>Cast</h4><button className="adaptive-source" type="button" onClick={onCharacters}>Manage characters</button></div>
        <MemorySource memory={memory} story={story} onJump={onJump} />
        {cast.error ? <p role="alert">{cast.error} <button className="adaptive-source" type="button" onClick={cast.retry}>Try again</button></p> :
          !cast.data ? <p role="status">Reading cast…</p> : !characters.length ? <p className="adaptive-note">No character profiles are available on this branch.</p> :
            <ul className="roleplay-roster">{characters.map((c) => <li key={c.id}>
              <div className="roleplay-profile">
                <Portrait key={c.portrait_id ?? ''} character={c} />
                <div><h5>{c.name || 'Unnamed character'}</h5><p className="adaptive-note">{c.is_player ? 'Player character' : present.has(nameKey(c.name)) ? 'In the tracked scene' : state?.whereabouts?.[c.name] ? 'Away from the scene' : 'Presence not established here'}</p></div>
              </div>
              {c.description && <p className="roleplay-description">{c.description}</p>}
              {!c.is_player && cueFor(c) && <button className="btn" type="button" disabled={disabled} aria-pressed={target?.id === c.id} onClick={() => onSelect(c.id)}>Address {c.name}</button>}
              {!c.is_player && !cueFor(c) && <p className="adaptive-note">Use a unique, plain character name to address this profile.</p>}
            </li>)}</ul>}
      </section>
      <section className="adaptive-section roleplay-turn" aria-label="Targeted dialogue">
        <h4>Dialogue</h4>
        {target ? <div className="roleplay-context">
          <h5>To {target.name}</h5>
          {target.personality && <p><strong>Personality:</strong> <span>{target.personality}</span></p>}
          {target.speech_style && <p><strong>Speech style:</strong> <span>{target.speech_style}</span></p>}
          {!target.auto_created && (target.relationships || target.memories) && <details className="adaptive-disclosure"><summary>Character setup</summary>
            {target.relationships && <p>{target.relationships}</p>}{target.memories && <p>{target.memories}</p>}
          </details>}
        </div> : <p className="adaptive-note">Choose a character from the cast before sending.</p>}
        {selection && selection.head !== story.head_id && <p role="status">The selected branch changed. Your words are kept; choose who to address again.</p>}
        <form onSubmit={(event) => { event.preventDefault(); if (cue && canSend) onSubmit(story.head_id, `${cue} ${draft.trim()}`) }}>
          <label>Your words<textarea className="field" rows={4} maxLength={4000} readOnly={disabled} value={draft} onChange={(event) => onDraft(event.target.value)} /></label>
          <div className="roleplay-links"><button className="btn-primary" type="submit" disabled={!canSend}>Send dialogue</button>
            {hasDraft && <button className="adaptive-source" type="button" onClick={() => onDraft('')}>Clear dialogue draft</button>}</div>
        </form>
        {disabled && <p className="adaptive-note">Finish or check the current turn in the reader before sending.</p>}
        {submitted && error && <p role="alert">{error}</p>}
      </section>
      <ExchangeHistory story={story} onJump={onJump} onListen={onListen} />
    </div>
    {state && (Object.keys(state.relationships ?? {}).length > 0 || Object.keys(state.character_memories ?? {}).length > 0) && <section className="adaptive-section" aria-label="Character records">
      <h4>Character records</h4>
      <p className="adaptive-note">Tracked notes on this branch, not proof of what someone knows now.</p>
      <dl className="adaptive-cards">{[...new Set([...Object.keys(state.relationships ?? {}), ...Object.keys(state.character_memories ?? {})])].map((name) => <div className="adaptive-card" key={name}>
        <dt>{name}</dt>
        {state.relationships?.[name] && <dd><small>Recorded relationship</small><p>{state.relationships[name]}</p></dd>}
        {Boolean(state.character_memories?.[name]?.length) && <dd><small>Recorded memories</small><ul className="adaptive-values">{state.character_memories[name].map((item, i) => <li key={i}>{item}</li>)}</ul></dd>}
      </div>)}</dl>
    </section>}
  </div>
}
