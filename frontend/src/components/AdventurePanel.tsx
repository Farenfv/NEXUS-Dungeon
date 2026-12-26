import { useEffect, useRef, useState } from 'react'
import {
  type Adventure,
  type Character,
  type CharacterIn,
  type ImageJob,
  type ImageProfile,
  type ImageSize,
  type Experience,
  type WorldEntry,
  type WorldEntryIn,
  type WorldKind,
  api,
  cardUrl,
} from '../api'
import FileButton from './FileButton'
import Icon from './Icons'
import GalleryTab from './GalleryTab'
import { ImageThumb } from './ImageView'
import MechanicsPanel from './MechanicsPanel'
import MemoryTab, { type RememberReviewScope } from './MemoryTab'
import ExperienceSelect from './adaptive/ExperienceSelect'
import { EXPERIENCES, effectiveExperience } from './adaptive/experiences'

type Props = {
  adventure: Adventure
  onClose: () => void
  onSaved: (updated?: Adventure) => void
  onForked: (id: string) => void
  version: number
  remember?: RememberReviewScope
  onJump: (messageId: string, onPath: boolean) => void
  images: ImageJob[]
  onOpenImage: (job: ImageJob) => void
  onCreateImage: (prompt: string, size?: ImageSize, profile?: ImageProfile) => Promise<void>
  onPortrait: (characterId: string) => void
  onImagesChanged: () => void
  onStoryChanged?: () => void
  initialTab?: AdventureTab
}

export type AdventureTab = 'story' | 'memory' | 'characters' | 'world' | 'gallery' | 'mechanics' | 'settings'
const TABS: AdventureTab[] = ['story', 'memory', 'characters', 'world', 'gallery', 'mechanics', 'settings']

const LENGTH_PRESETS = [{ label: 'Brief', tokens: 90 }, { label: 'Standard', tokens: 160 }, { label: 'Long', tokens: 250 }, { label: 'Extended', tokens: 400 }, { label: 'Detailed', tokens: 700 }, { label: 'Chapter', tokens: 1200 }]

export default function AdventurePanel(props: Props) {
  const { adventure, onClose, onSaved, onForked, version, onJump, images, onOpenImage, onCreateImage, onPortrait, onImagesChanged } = props
  const [worldVersion, setWorldVersion] = useState(0)
  const [tab, setTab] = useState<AdventureTab>(props.initialTab ?? 'story')
  const panelRef = useRef<HTMLElement | null>(null)
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    panelRef.current?.querySelector<HTMLButtonElement>('[aria-label="Close panel"]')?.focus()
    return () => { if (previous?.isConnected) previous.focus() }
  }, [])
  return (
    <>
    <button className="details-backdrop" aria-label="Close adventure details" onClick={onClose} />
    <aside ref={panelRef} id="adventure-details" className="adventure-panel w-[26rem] shrink-0 border-l border-gray-800 flex flex-col min-h-0" aria-label="Adventure details" onKeyDown={(e) => {
      if (e.key === 'Escape') { e.stopPropagation(); onClose(); return }
      if (e.key !== 'Tab' || !window.matchMedia('(max-width: 1023px)').matches) return
      const fields = [...(panelRef.current?.querySelectorAll<HTMLElement>('button:not(:disabled), a[href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), summary, [tabindex="0"]') ?? [])].filter((el) => el.getClientRects().length)
      const first = fields[0], last = fields[fields.length - 1]
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus() }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus() }
    }}>
      <header className="details-header">
        <div className="min-w-0"><h2 className="nx-eyebrow">Adventure details</h2><p className="details-story-title truncate" title={adventure.title}>{adventure.title}</p></div>
        <button className="btn" onClick={onClose} aria-label="Close panel"><Icon name="close" size={18} /></button>
      </header>
      <div className="details-tabs flex items-center border-b border-gray-800" aria-label="Detail sections">
        {TABS.map((t) => (
          <button
            key={t}

            aria-pressed={tab === t}
            aria-controls="details-content"
            className="details-tab"
            onClick={() => setTab(t)}
          >
            {t}
          </button>
        ))}
      </div>
      <div id="details-content" className="details-content flex-1 min-h-0 overflow-y-auto p-4" role="region" aria-label={`${tab} details`}>
        {tab === 'story' && <StoryTab adventure={adventure} onSaved={onSaved} />}
        {tab === 'memory' && <MemoryTab adventureId={adventure.id} version={version} onJump={onJump} remember={props.remember} />}
        {tab === 'characters' && (
          <CharactersTab
            adventureId={adventure.id}
            version={version}
            images={images}
            onPortrait={onPortrait}
            onOpenImage={onOpenImage}
            onImported={() => {
              onImagesChanged()
              setWorldVersion((v) => v + 1)
            }}
          />
        )}
        {tab === 'gallery' && <GalleryTab images={images} onCreate={onCreateImage} onOpen={onOpenImage} onChanged={onImagesChanged} adventureId={adventure.id} onJump={(id) => onJump(id, true)} />}
        {tab === 'world' && <WorldTab key={worldVersion} adventureId={adventure.id} />}
        {tab === 'mechanics' && <><p className="adaptive-note mb-3">Advanced · Configure deterministic scripts. This is separate from the narrator’s recorded status.</p><MechanicsPanel adventureId={adventure.id} version={version} /></>}
        {tab === 'settings' && <SettingsTab adventure={adventure} onSaved={onSaved} onForked={onForked} />}
      </div>
    </aside>
    </>
  )
}

function useSaver(adventure: Adventure, onSaved: (updated?: Adventure) => void) {
  const [status, setStatus] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const inFlight = useRef(false)
  const resetTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => { if (resetTimer.current) clearTimeout(resetTimer.current) }, [])
  async function save(patch: Partial<Adventure>) {
    if (inFlight.current) return
    inFlight.current = true
    setSaving(true)
    setStatus('Saving…')
    if (resetTimer.current) clearTimeout(resetTimer.current)
    try {
      const updated = await api.updateAdventure(adventure.id, patch)
      setStatus('Saved ✓')
      onSaved(updated)
      resetTimer.current = setTimeout(() => setStatus(null), 2500)
    } catch (e) {
      setStatus((e as Error).message)
    } finally {
      inFlight.current = false
      setSaving(false)
    }
  }
  return { status, saving, save }
}

function StoryTab({ adventure, onSaved }: { adventure: Adventure; onSaved: () => void }) {
  const [description, setDescription] = useState(adventure.description)
  const [plot, setPlot] = useState(adventure.plot_essentials)
  const [note, setNote] = useState(adventure.authors_note)
  const [style, setStyle] = useState(adventure.image_style)
  const [autoEvery, setAutoEvery] = useState(adventure.auto_illustrate_every)
  const { status, saving, save } = useSaver(adventure, onSaved)
  const dirty =
    description !== adventure.description ||
    plot !== adventure.plot_essentials ||
    note !== adventure.authors_note ||
    style !== adventure.image_style ||
    autoEvery !== adventure.auto_illustrate_every
  return (
    <div className="space-y-4">
      <div>
        <label className="label" htmlFor="detail-plot">Plot essentials</label>
        <p className="text-xs text-gray-500 mb-1">Facts the AI must always remember. Always in context.</p>
        <textarea id="detail-plot" className="field h-32" value={plot} onChange={(e) => setPlot(e.target.value)} />
      </div>
      <div>
        <label className="label" htmlFor="detail-note">Author's note</label>
        <p className="text-xs text-gray-500 mb-1">Short style/tone guidance, placed right before the AI writes. e.g. “Tense, short sentences.”</p>
        <textarea id="detail-note" className="field h-20" value={note} onChange={(e) => setNote(e.target.value)} />
      </div>
      <div>
        <label className="label" htmlFor="detail-style">Art style for images</label>
        <input
          id="detail-style"
          className="field"
          placeholder="Empty = app default (⚙ Settings). e.g. “grim oil painting, muted colours”"
          value={style}
          onChange={(e) => setStyle(e.target.value)}
        />
      </div>
      <div>
        <label className="label" htmlFor="detail-auto-image">Auto-illustrate</label>
        <select id="detail-auto-image" className="field" value={autoEvery} onChange={(e) => setAutoEvery(Number(e.target.value))}>
          <option value={0}>Off — only when I click 🖼 Illustrate</option>
          {[3, 5, 10].map((n) => (
            <option key={n} value={n}>
              Every {n} AI replies
            </option>
          ))}
        </select>
        <p className="text-xs text-gray-500 mt-1">Each image unloads the story model; the next reply takes ~20 s longer.</p>
      </div>
      <div>
        <label className="label" htmlFor="detail-description">Description</label>
        <textarea id="detail-description" className="field h-20" value={description} onChange={(e) => setDescription(e.target.value)} />
      </div>
      <RepairImport adventure={adventure} onRepaired={onSaved} />
      <SaveRow
        dirty={dirty}
        status={status}
        saving={saving}
        onSave={() =>
          save({
            description,
            plot_essentials: plot,
            authors_note: note,
            image_style: style,
            auto_illustrate_every: autoEvery,
          })
        }
      />
    </div>
  )
}

/** v1.1.2: clean up an adventure imported from AI Dungeon by an older version, in place. */
function RepairImport({ adventure, onRepaired }: { adventure: Adventure; onRepaired: () => void }) {
  const [state, setState] = useState<string | null>(null)
  async function run() {
    if (!confirm('Repair this AI Dungeon import?\n\nFixes “You say”/“You do” labels and leftover export headings in place, and moves character story cards from World to Characters. Your later turns, edits, memories, characters and images are kept. Nothing is deleted from the story.')) return
    setState('Repairing…')
    try {
      const r = await fetch(`/api/adventures/${encodeURIComponent(adventure.id)}/aidungeon-repair`, { method: 'POST' })
      const body = await r.json()
      if (!r.ok) throw new Error(body?.detail ?? `${r.status}`)
      setState(body.messages_fixed || body.cards_moved
        ? `Repaired ${body.messages_fixed} passage(s) and moved ${body.cards_moved} character card(s).`
        : 'Nothing needed repairing.')
      onRepaired()
    } catch (e) {
      setState(`Repair failed: ${(e as Error).message}`)
    }
  }
  return (
    <div>
      <span className="label">Imported from AI Dungeon?</span>
      <p className="text-xs text-gray-500 mb-1">Fix imports made with NEXUS 1.1.1 or older without starting over. AI Dungeon’s Markdown export does not include Plot Essentials, Author’s Note or AI Instructions — paste them here and in Settings.</p>
      <button type="button" className="btn" onClick={() => void run()}>Repair AI Dungeon import</button>
      {state && <p className="text-xs text-gray-400 mt-1" role="status">{state}</p>}
    </div>
  )
}

function SettingsTab({ adventure, onSaved, onForked }: { adventure: Adventure; onSaved: () => void; onForked: (id: string) => void }) {
  const [title, setTitle] = useState(adventure.title)
  const [experience, setExperience] = useState<Experience | null>(adventure.experience ?? null)
  const [model, setModel] = useState(adventure.model_name)
  const [temperature, setTemperature] = useState(adventure.temperature)
  const [lengthInput, setLengthInput] = useState(String(adventure.max_tokens))
  const maxTokens = lengthInput.trim() === '' ? 160 : Number(lengthInput)
  const lengthValid = Number.isInteger(maxTokens) && maxTokens >= 16 && maxTokens <= 4096
  const [systemPrompt, setSystemPrompt] = useState(adventure.system_prompt)
  const [contextTokens, setContextTokens] = useState(adventure.context_tokens)
  const [trackState, setTrackState] = useState(adventure.track_state)
  const [autoSummarize, setAutoSummarize] = useState(adventure.auto_summarize)
  const [models, setModels] = useState<string[]>([])
  const [msg, setMsg] = useState<string | null>(null)
  const { status, saving, save } = useSaver(adventure, onSaved)

  useEffect(() => {
    api.models().then((m) => setModels(m.models)).catch(() => setModels([]))
  }, [])

  const dirty =
    title !== adventure.title ||
    experience !== (adventure.experience ?? null) ||
    model !== adventure.model_name ||
    temperature !== adventure.temperature ||
    maxTokens !== adventure.max_tokens ||
    systemPrompt !== adventure.system_prompt ||
    contextTokens !== adventure.context_tokens ||
    trackState !== adventure.track_state ||
    autoSummarize !== adventure.auto_summarize

  return (
    <div className="space-y-4">
      <div>
        <label className="label" htmlFor="detail-title">Title</label>
        <input id="detail-title" className="field" value={title} onChange={(e) => setTitle(e.target.value)} />
      </div>
      <div>
        <p className="experience-choice-help">Currently using <strong>{EXPERIENCES[effectiveExperience(adventure)].label}</strong>. Changing the experience keeps your passages, branches, and custom prompt.</p>
        <ExperienceSelect value={experience ?? 'auto'} recommendation={adventure.recommended_experience} onChange={(choice) => setExperience(choice === 'auto' || choice === 'inherit' ? null : choice)} />
      </div>
      <div>
        <label className="label" htmlFor="detail-model">Model</label>
        <select id="detail-model" className="field" value={model} onChange={(e) => setModel(e.target.value)}>
          <option value="">Default (app setting)</option>
          {models.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
          {model && !models.includes(model) && <option value={model}>{model} (not found)</option>}
        </select>
      </div>
      <div>
        <label className="label" htmlFor="detail-temperature">Creativity (temperature): {temperature.toFixed(2)}</label>
        <input
          id="detail-temperature"
          type="range"
          min={0}
          max={1.5}
          step={0.05}
          value={temperature}
          onChange={(e) => setTemperature(Number(e.target.value))}
          className="w-full accent-purple-500"
        />
      </div>
      <div className="response-length-control">
        <label className="label" htmlFor="detail-length">Response length (tokens)</label>
        <div className="flex items-center gap-2">
          <input
            id="detail-length"
            type="number"
            inputMode="numeric"
            min={16}
            max={4096}
            step={1}
            placeholder="160"
            value={lengthInput}
            onChange={(e) => setLengthInput(e.target.value)}
            onBlur={() => { if (!lengthInput.trim()) setLengthInput('160') }}
            aria-describedby="detail-length-help"
            aria-invalid={!lengthValid}
            className="field"
          />
        </div>
        <div className="length-presets" role="group" aria-label="Response length presets">
          {LENGTH_PRESETS.map((p) => (
            <button key={p.tokens} type="button" aria-pressed={lengthValid && maxTokens === p.tokens} onClick={() => setLengthInput(String(p.tokens))}>{p.label} · {p.tokens}</button>
          ))}
        </div>
        <p id="detail-length-help" className="text-xs text-gray-500 mt-1">{lengthValid ? `About ${Math.max(5, Math.floor(maxTokens * 55 / 100 / 5) * 5)} words per reply. ` : ''}The narrator is told to finish its thought inside this length. If a reply still reaches the limit mid-sentence, it gets a few extra tokens to end that sentence instead of being cut off. Any whole number from 16 to 4096 works; leave blank for 160.</p>
        {!lengthValid && <p role="alert" className="text-xs text-red-300 mt-1">Enter a whole number from 16 to 4096, or leave blank for 160.</p>}
      </div>
      <div>
        {adventure.context_managed ? <p className="text-xs text-gray-400">
          Memory window · {adventure.context_tokens.toLocaleString()} tokens. Change in Launcher → Models.
        </p> : <>
        <label className="label" htmlFor="detail-context">Context size (memory window)</label>
        <select id="detail-context" className="field" value={contextTokens} onChange={(e) => setContextTokens(Number(e.target.value))}>
          {[8192, 16384, 32768, 65536, 122880, 131072, 163840, 196608, 262144]
            .concat([4096, 2048].filter((n) => n === contextTokens))
            .map((n) => (
              <option key={n} value={n}>
                {Math.round(n / 1024)}K tokens{n === 122880 ? ' (default)' : n === 262144 ? ' (model maximum)' : ''}
              </option>
            ))}
        </select>
        <p className="text-xs text-gray-500 mt-1">
          Larger windows use more memory and take longer to process.
        </p></>}
      </div>
      <label className="flex items-center gap-2 text-xs text-gray-300">
        <input type="checkbox" className="accent-purple-500" checked={trackState} onChange={(e) => setTrackState(e.target.checked)} />
        Track story state (location, inventory, quests) after each reply
      </label>
      <label className="flex items-center gap-2 text-xs text-gray-300">
        <input type="checkbox" className="accent-purple-500" checked={autoSummarize} onChange={(e) => setAutoSummarize(e.target.checked)} />
        Auto-summarise older story as it scrolls out of context
      </label>
      <div>
        <label className="label" htmlFor="detail-system">System prompt override</label>
        <p className="text-xs text-gray-500 mb-1">Leave empty to use the built-in instructions for this mode.</p>
        <textarea id="detail-system" className="field h-28" value={systemPrompt} onChange={(e) => setSystemPrompt(e.target.value)} />
      </div>
      <SaveRow
        dirty={dirty && lengthValid}
        status={status}
        saving={saving}
        onSave={() =>
          save({
            title: title.trim() || adventure.title,
            ...(experience !== (adventure.experience ?? null) ? { experience } : {}),
            model_name: model,
            temperature,
            max_tokens: maxTokens,
            system_prompt: systemPrompt,
            ...(!adventure.context_managed ? { context_tokens: contextTokens } : {}),
            track_state: trackState,
            auto_summarize: autoSummarize,
          })
        }
      />

      <div className="border-t border-gray-800 pt-4 space-y-2">
        <button
          className="btn w-full justify-center"
          onClick={async () => {
            const f = await api.forkAdventure(adventure.id)
            onForked(f.id)
          }}
        >
          ⑂ Fork into a new adventure
        </button>
        <button
          className="btn w-full justify-center"
          onClick={async () => {
            try {
              const s = await api.saveAsScenario(adventure.id)
              setMsg(`Saved as scenario “${s.title}”.`)
            } catch (e) {
              setMsg((e as Error).message)
            }
          }}
        >
          📜 Save setup as scenario
        </button>
        {msg && <p className="text-xs text-gray-400">{msg}</p>}
      </div>
    </div>
  )
}

function SaveRow({ dirty, status, saving = false, onSave }: { dirty: boolean; status: string | null; saving?: boolean; onSave: () => void }) {
  return (
    <div className="flex items-center gap-3">
      <button className="btn-primary" disabled={!dirty || saving} onClick={onSave}>
        {saving ? 'Saving…' : 'Save'}
      </button>
      {status && <span role="status" className="text-xs text-gray-400">{status}</span>}
      {dirty && !status && <span className="text-xs text-amber-400">Unsaved changes</span>}
    </div>
  )
}

// ------------------------------------------------------------- characters

const NEW_CHAR: CharacterIn = {
  name: '',
  description: '',
  personality: '',
  speech_style: '',
  is_player: false,
  scenario: '',
  first_message: '',
  example_dialogue: '',
  creator_notes: '',
  tags: '',
  card_extra: null,
  appearance: '',
  story_role: '',
  relationships: '',
  memories: '',
  auto_created: false,
}

function CharactersTab({
  adventureId,
  version,
  images,
  onPortrait,
  onOpenImage,
  onImported,
}: {
  adventureId: string
  version: number
  images: ImageJob[]
  onPortrait: (characterId: string) => void
  onOpenImage: (job: ImageJob) => void
  onImported: () => void
}) {
  const [items, setItems] = useState<Character[]>([])
  const [msg, setMsg] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [loaded, setLoaded] = useState(false)
  const matches = (c: Character) => matchesIndex(query, c.name, c.story_role, c.description)
  // Keep unchanged rows identical so an open, unsaved card is not reset when
  // newly tracked characters arrive after a turn.
  const load = () => api.characters(adventureId).then((next) => setItems((prev) => next.map((c) => {
    const old = prev.find((p) => p.id === c.id)
    return old && JSON.stringify(old) === JSON.stringify(c) ? old : c
  })))
  useEffect(() => {
    void load().then(() => setLoaded(true)).catch((e: Error) => setMsg(e.message))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [adventureId, version])
  return (
    <div className="details-index">
      <IndexHeading title="Cast" description="Keep character cards, portraits, and pinned memories together. Branch-specific relationships and memories live in Memory." />
      <IndexSearch label="Search characters" value={query} onChange={setQuery} />
      <div className="index-actions">
        <button className="btn-primary" onClick={async () => {
          try { await api.createCharacter(adventureId, { ...NEW_CHAR, name: 'New character' }); setQuery(''); setMsg(null); await load(); setLoaded(true) }
          catch (e) { setMsg((e as Error).message) }
        }}><Icon name="plus" size={16} />Add character</button>
        <FileButton
          label="Import character card"
          accept=".png,.json,image/png,application/json"
          title="SillyTavern / Character Card V2 or V3 — PNG or JSON"
          testId="import-card"
          onFile={async (f) => {
            setMsg(null)
            try {
              const r = await api.importCharacterCard(adventureId, f)
              await load()
              setQuery('')
              setLoaded(true)
              onImported()
              const lore = r.world_entries.length
              setMsg(`Imported ${r.character.name}${lore ? ` and ${lore} lore entr${lore === 1 ? 'y' : 'ies'} (World tab)` : ''}.`)
            } catch (e) {
              setMsg((e as Error).message)
            }
          }}
        />

      </div>
      {msg && (
        <p className="text-xs text-gray-400" role="status">
          {msg}
        </p>
      )}
      {loaded && !items.some(matches) && <p className="index-empty" role="status">{items.length ? 'No characters match this search.' : 'No characters yet. Add a card or import one from a PNG or JSON file.'}</p>}
      {items.map((c) => {
        const portrait = images.find((j) => j.kind === 'portrait' && j.character_id === c.id)
        return (
        <article key={c.id} className="cast-entry" hidden={!matches(c)}>
          <div className="cast-portrait">
            {portrait ? (
              <ImageThumb job={portrait} onOpen={onOpenImage} className="w-full" />
            ) : (
              <div className="cast-initial" aria-hidden="true">{[...(c.name.trim() || '?')][0].toLocaleUpperCase()}</div>
            )}
          </div>
          <EntityCard
          title={c.name || 'Unnamed character'}
          badge={c.is_player ? 'player' : c.auto_created ? 'tracked' : undefined}
          excerpt={c.story_role || c.description}
          actions={<>
            <button className="btn" title="Generate a portrait from the card and the story" onClick={() => onPortrait(c.id)}><Icon name="image" size={15} />Portrait</button>
            <a href={cardUrl(adventureId, c.id, 'png')} download className="btn" title="Download as a character card PNG (V2 + V3)">⇩ PNG</a>
            <a href={cardUrl(adventureId, c.id, 'json')} download className="btn" title="Download as Character Card V2 JSON">⇩ JSON</a>
          </>}
          initial={c as CharacterIn}
          render={(v, set) => <CharacterFields v={v} set={set} />}
          onSave={async (v) => {
            await api.updateCharacter(adventureId, c.id, v)
            await load()
          }}
          onDelete={async () => {
            await api.deleteCharacter(adventureId, c.id)
            await load()
          }}
          />
        </article>
        )
      })}

    </div>
  )
}

const CHAR_MACRO_HINT = "{{char}} and {{user}} are replaced with this character's and the player's names."
const EXAMPLE_PLACEHOLDER = '<START>\n{{user}}: Hello?\n{{char}}: Go away.'

function metadataObject(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

function CharacterFields({ v, set }: { v: CharacterIn; set: (v: CharacterIn) => void }) {
  const extra = metadataObject(v.card_extra)
  const extensions = metadataObject(extra.extensions)
  const nexus = metadataObject(extensions.nexus)
  const [aliases, setAliases] = useState(() => Array.isArray(nexus.aliases) ? nexus.aliases.filter((a): a is string => typeof a === 'string').join(', ') : '')
  return (
    <div className="space-y-2">
      <label className="block"><span className="label">Name</span><input className="field" placeholder="Name" value={v.name} onChange={(e) => set({ ...v, name: e.target.value })} /></label>
      <label className="block"><span className="label">Aliases (comma-separated)</span><input className="field" placeholder="e.g. The Keeper, Lantern Warden" value={aliases} onChange={(e) => {
        const text = e.target.value
        setAliases(text)
        set({ ...v, card_extra: { ...extra, extensions: { ...extensions, nexus: { ...nexus, aliases: [...new Set(text.split(',').map((a) => a.trim()).filter(Boolean))] } } } })
      }} /></label>
      <p className="text-xs text-gray-500">Names you supply help recall earlier passages about this character. Imported card metadata is preserved.</p>
      <label className="block"><span className="label">Description</span><textarea className="field h-16" placeholder="Description / background" value={v.description} onChange={(e) => set({ ...v, description: e.target.value })} /></label>
      <label className="block"><span className="label">Appearance (used for illustrations)</span><textarea className="field h-16" placeholder="Face, hair, build, usual clothing" value={v.appearance ?? ''} onChange={(e) => set({ ...v, appearance: e.target.value })} /></label>
      <label className="block"><span className="label">Role in the story</span><input className="field" placeholder="e.g. rival smuggler, the player's mentor" value={v.story_role ?? ''} onChange={(e) => set({ ...v, story_role: e.target.value })} /></label>
      <label className="block"><span className="label">Personality</span><textarea className="field h-16" placeholder="Personality" value={v.personality} onChange={(e) => set({ ...v, personality: e.target.value })} /></label>
      <label className="block"><span className="label">Speech style</span><input className="field" placeholder="Speech style" value={v.speech_style} onChange={(e) => set({ ...v, speech_style: e.target.value })} /></label>
      <label className="block"><span className="label">Relationships (pinned; per-branch changes are in Story state)</span><textarea className="field h-16" placeholder="How they feel about the player and others right now" value={v.relationships ?? ''} onChange={(e) => set({ ...v, relationships: e.target.value })} /></label>
      <label className="block"><span className="label">Pinned memories (every branch; one per line)</span><textarea className="field h-24" placeholder="Things this character always remembers. Story memories are tracked per branch in Memory → Story state" value={v.memories ?? ''} onChange={(e) => set({ ...v, memories: e.target.value })} /></label>
      <label className="flex items-center gap-2 text-xs text-gray-400">
        <input type="checkbox" checked={v.is_player} onChange={(e) => set({ ...v, is_player: e.target.checked })} className="accent-purple-500" />
        This is the player's character
      </label>
      <details className="rounded border border-gray-800 px-2 py-1" open={Boolean(v.scenario || v.example_dialogue || v.first_message)}>
        <summary className="text-xs text-gray-400 cursor-pointer">Card fields (situation, example dialogue…)</summary>
        <div className="space-y-2 pt-2">
          <p className="text-[10px] text-gray-500">{CHAR_MACRO_HINT}</p>
          <label className="block">
            <span className="label">Situation</span>
            <textarea className="field h-16" placeholder="Where things stand when the story starts" value={v.scenario} onChange={(e) => set({ ...v, scenario: e.target.value })} />
          </label>
          <label className="block">
            <span className="label">Example dialogue (style reference)</span>
            <textarea
              className="field h-24 font-mono text-xs"
              placeholder={EXAMPLE_PLACEHOLDER}
              value={v.example_dialogue}
              onChange={(e) => set({ ...v, example_dialogue: e.target.value })}
            />
          </label>
          <label className="block">
            <span className="label">First message</span>
            <textarea
              className="field h-16"
              placeholder="The greeting — used as the opening when this card becomes a scenario"
              value={v.first_message}
              onChange={(e) => set({ ...v, first_message: e.target.value })}
            />
          </label>
          <label className="block">
            <span className="label">Tags</span>
            <input className="field" placeholder="comma-separated" value={v.tags} onChange={(e) => set({ ...v, tags: e.target.value })} />
          </label>
          <label className="block">
            <span className="label">Creator notes (not sent to the AI)</span>
            <textarea className="field h-12" value={v.creator_notes} onChange={(e) => set({ ...v, creator_notes: e.target.value })} />
          </label>
          <p className="text-xs text-gray-500">Card instructions are sent to the narrator as notes for portraying this character. Imported cards keep the author's text; edit or clear it here.</p>
          <label className="block">
            <span className="label">Card system instructions</span>
            <textarea className="field h-16" value={cardText(v, 'system_prompt')}
              onChange={(e) => set({ ...v, card_extra: withCardText(v, 'system_prompt', e.target.value) })} />
          </label>
          <label className="block">
            <span className="label">Post-history instructions</span>
            <textarea className="field h-16" value={cardText(v, 'post_history_instructions')}
              onChange={(e) => set({ ...v, card_extra: withCardText(v, 'post_history_instructions', e.target.value) })} />
          </label>
          <label className="block">
            <span className="label">Character note (depth prompt)</span>
            <textarea className="field h-12" value={depthText(v)}
              onChange={(e) => set({ ...v, card_extra: withDepthText(v, e.target.value) })} />
          </label>
        </div>
      </details>
    </div>
  )
}

type CardFields = { card_extra?: Record<string, unknown> | null }
function cardText(v: CardFields, key: 'system_prompt' | 'post_history_instructions'): string {
  const value = v.card_extra?.[key]
  return typeof value === 'string' ? value : ''
}
function withCardText(v: CardFields, key: 'system_prompt' | 'post_history_instructions', text: string) {
  return { ...(v.card_extra ?? {}), [key]: text }
}
function depthText(v: CardFields): string {
  const ext = v.card_extra?.extensions as Record<string, unknown> | undefined
  const depth = ext?.depth_prompt as Record<string, unknown> | undefined
  return typeof depth?.prompt === 'string' ? depth.prompt : ''
}
function withDepthText(v: CardFields, text: string) {
  const extra = { ...(v.card_extra ?? {}) }
  const ext = { ...((extra.extensions as Record<string, unknown> | undefined) ?? {}) }
  ext.depth_prompt = { ...((ext.depth_prompt as Record<string, unknown> | undefined) ?? {}), prompt: text }
  extra.extensions = ext
  return extra
}

// ------------------------------------------------------------- world

const KINDS: WorldKind[] = ['location', 'faction', 'item', 'lore', 'other']
const NEW_WORLD: WorldEntryIn = { name: '', kind: 'lore', content: '', keywords: '', always_on: false }

function WorldTab({ adventureId }: { adventureId: string }) {
  const [items, setItems] = useState<WorldEntry[]>([])
  const [query, setQuery] = useState('')
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState('')
  const matches = (w: WorldEntry) => matchesIndex(query, w.name, w.kind, w.content, w.keywords)
  const load = () => api.world(adventureId).then(setItems)
  useEffect(() => {
    void load().then(() => setLoaded(true)).catch((e: Error) => setError(e.message))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [adventureId])
  return (
    <div className="details-index">
      <IndexHeading title="World index" description="Record places, factions, items, and lore. Entries surface when their name or a keyword appears; pinned entries are always in context." />
      <IndexSearch label="Search world entries" value={query} onChange={setQuery} />
      <div className="index-actions"><button className="btn-primary" onClick={async () => {
        try { await api.createWorld(adventureId, { ...NEW_WORLD, name: 'New entry' }); setQuery(''); setError(''); await load(); setLoaded(true) }
        catch (e) { setError((e as Error).message) }
      }}><Icon name="plus" size={16} />Add world entry</button></div>
      {error && <p role="alert">{error}</p>}
      {loaded && !items.some(matches) && <p className="index-empty" role="status">{items.length ? 'No world entries match this search.' : 'No world entries yet. Start with a place, faction, or piece of lore.'}</p>}
      {items.map((w) => (
        <article key={w.id} className="world-entry" hidden={!matches(w)}>
        <EntityCard
          title={w.name || 'Unnamed entry'}
          badge={w.always_on ? `${w.kind} · pinned` : w.kind}
          excerpt={w.content}
          initial={w as WorldEntryIn}
          render={(v, set) => <WorldFields v={v} set={set} />}
          onSave={async (v) => {
            await api.updateWorld(adventureId, w.id, v)
            await load()
          }}
          onDelete={async () => {
            await api.deleteWorld(adventureId, w.id)
            await load()
          }}
        />
        </article>
      ))}
    </div>
  )
}

function WorldFields({ v, set }: { v: WorldEntryIn; set: (v: WorldEntryIn) => void }) {
  return (
    <div className="space-y-2">
      <div className="flex gap-2">
        <label className="block min-w-0 flex-1"><span className="label">Name</span><input className="field" placeholder="Name" value={v.name} onChange={(e) => set({ ...v, name: e.target.value })} /></label>
        <label className="block"><span className="label">Kind</span><select className="field w-32" value={v.kind} onChange={(e) => set({ ...v, kind: e.target.value as WorldKind })}>
          {KINDS.map((k) => (
            <option key={k}>{k}</option>
          ))}
        </select></label>
      </div>
      <label className="block"><span className="label">What the AI should know</span><textarea className="field h-20" placeholder="What the AI should know" value={v.content} onChange={(e) => set({ ...v, content: e.target.value })} /></label>
      <label className="block"><span className="label">Trigger keywords, comma-separated</span><input className="field" placeholder="Trigger keywords, comma-separated" value={v.keywords} onChange={(e) => set({ ...v, keywords: e.target.value })} /></label>
      <label className="flex items-center gap-2 text-xs text-gray-400">
        <input type="checkbox" checked={v.always_on} onChange={(e) => set({ ...v, always_on: e.target.checked })} className="accent-purple-500" />
        Pinned — always in context
      </label>
    </div>
  )
}

// ------------------------------------------------------------- shared card

function matchesIndex(query: string, ...fields: (string | undefined)[]) {
  return fields.join(' ').toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())
}

function IndexHeading({ title, description }: { title: string; description: string }) {
  return <header className="details-section-intro"><h3>{title}</h3><p>{description}</p></header>
}

function IndexSearch({ label, value, onChange }: { label: string; value: string; onChange: (value: string) => void }) {
  return <label className="index-search"><Icon name="search" size={17} /><input type="search" className="field" aria-label={label} placeholder={label} value={value} onChange={(e) => onChange(e.target.value)} /></label>
}

function EntityCard<T>({
  title,
  badge,
  excerpt,
  actions,
  initial,
  render,
  onSave,
  onDelete,
}: {
  title: string
  badge?: string
  excerpt?: string
  actions?: React.ReactNode
  initial: T
  render: (v: T, set: (v: T) => void) => React.ReactNode
  onSave: (v: T) => Promise<void>
  onDelete: () => Promise<void>
}) {
  const [open, setOpen] = useState(false)
  const [v, setV] = useState<T>(initial)
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('')
  // Reset the draft when the saved value changes — adjusting state during
  // render (React's recommended pattern) rather than setState in an effect.
  const [seen, setSeen] = useState<T>(initial)
  if (seen !== initial) {
    setSeen(initial)
    setV(initial)
  }
  return (
    <div className="entity-card">
      <button className="entity-toggle" onClick={() => { setOpen((o) => !o); setStatus('') }} aria-expanded={open}>
        <span className="entity-name">{title}</span>
        {badge && <span className="entity-badge">{badge}</span>}
        <Icon name="chevron" size={16} />
      </button>
      {!open && excerpt && <p className="entity-excerpt">{excerpt}</p>}
      {actions && <div className="entity-actions">{actions}</div>}
      {open && (
        <div className="entity-form space-y-3">
          {render(v, setV)}
          <div className="flex gap-2 pt-1">
            <button
              className="btn-primary text-xs"
              disabled={busy}
              onClick={async () => {
                setBusy(true)
                setStatus('')
                try {
                  await onSave(v)
                  setStatus('Saved')
                } catch (e) {
                  setStatus((e as Error).message)
                } finally {
                  setBusy(false)
                }
              }}
            >
              Save
            </button>
            <button
              className="btn text-red-300 ml-auto"
              disabled={busy}
              onClick={async () => {
                if (!confirm(`Delete “${title}”?`)) return
                setBusy(true)
                try { await onDelete() }
                catch (e) { setStatus((e as Error).message); setBusy(false) }
              }}
            >
              Delete
            </button>
          </div>
          {status && <p className="text-sm" role="status">{status}</p>}
        </div>
      )}
    </div>
  )
}
