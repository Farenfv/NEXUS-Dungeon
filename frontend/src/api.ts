export type Mode = 'adventure' | 'story' | 'roleplay' | 'world'
export type Experience = 'rpg_adventure' | 'standard_adventure' | 'character_roleplay' | 'story_cowriting' | 'world_simulation'
export type ExperienceFields = {
  experience: Experience | null
  effective_experience: Experience
  recommended_experience: Experience | null
}
export type ContentRating = 'standard' | 'mature' | 'explicit'
export type ActionType = 'do' | 'say' | 'story' | 'continue'

export type Adventure = ExperienceFields & {
  id: string
  title: string
  mode: Mode
  model_name: string
  system_prompt: string
  description: string
  plot_essentials: string
  authors_note: string
  temperature: number
  max_tokens: number
  context_tokens: number
  context_managed?: boolean
  track_state: boolean
  auto_summarize: boolean
  content_rating: ContentRating
  image_style: string
  auto_illustrate_every: number
  head_id: string | null
  created_at: string
  updated_at: string
}

export type StoryNode = {
  id: string
  adventure_id: string
  parent_id: string | null
  role: 'user' | 'ai'
  action_type: ActionType | 'opening'
  content: string
  seq: number
  created_at: string
  sibling_ids: string[]
  sibling_index: number
}

export type Story = { head_id: string | null; path: StoryNode[]; can_redo: boolean }

export type RpgSetupField = 'description' | 'plot_essentials' | 'system_prompt' | 'authors_note'
export type RpgSource = { kind: 'passage'; message_id: string; quote: string } | { kind: 'setup'; field: RpgSetupField; quote: string }
export type RpgView = {
  head_id: string | null; revision: string; availability: 'available' | 'initialized' | 'authored' | 'not_rpg'
  resource: { name: string; quantity: number; initial_quantity: number; source: RpgSource; initialized_message_id: string; updated_message_id: string } | null
}
export type RpgChange = ({ operation: 'initialize'; name: string; quantity: number; source: RpgSource } | { operation: 'spend'; amount: number }) & {
  expected_head: string | null; expected_revision: string
}

export type StatusValue = null | boolean | number | string | StatusValue[] | { [key: string]: StatusValue }
export type StatusField = {
  key: string; section: string; path: string[]; value: StatusValue
  visibility: 'known' | 'unknown' | 'hidden'; progress: { current: number; max: number } | null; message_id: string
}
export type BranchStatus = {
  head_id: string | null; as_of_id: string | null; approach: 'none' | 'narrative' | 'scripted' | 'hybrid'
  narrative: {
    fields: StatusField[]
    history: { message_id: string; blocks: { section: string; start: number; end: number; raw: string; parsed: boolean }[]; changes: { key: string; before: StatusValue; after: StatusValue }[] }[]
    history_truncated: boolean; fields_truncated: boolean
  }
  scripted: TurnMechanics & { snapshot_message_id: string | null; enabled: boolean }
}

export type Character = {
  id: string
  adventure_id: string
  name: string
  description: string
  personality: string
  speech_style: string
  is_player: boolean
  portrait_id: string | null
  scenario: string
  first_message: string
  example_dialogue: string
  creator_notes: string
  tags: string
  card_extra: Record<string, unknown> | null
  appearance?: string
  story_role?: string
  relationships?: string
  memories?: string
  auto_created?: boolean
}
export type CharacterIn = Omit<Character, 'id' | 'adventure_id' | 'portrait_id'>

export type WorldKind = 'location' | 'faction' | 'item' | 'lore' | 'other'
export type WorldEntry = {
  id: string
  adventure_id: string
  name: string
  kind: WorldKind
  content: string
  keywords: string
  always_on: boolean
}
export type WorldEntryIn = Omit<WorldEntry, 'id' | 'adventure_id'>

export type Scenario = ExperienceFields & {
  id: string
  title: string
  description: string
  mode: Mode
  tags: string
  opening: string
  system_prompt: string
  plot_essentials: string
  authors_note: string
  characters: CharacterIn[]
  world_entries: WorldEntryIn[]
  builtin: boolean
  source?: {
    provider: string
    key?: string
    url?: string
    creator?: string
    license?: string
    file?: string
    authorization?: string
    scripts_ignored?: { name: string; size: number; features: string[] }[]
  } | null
  created_at: string
  has_cover: boolean
}
export type ScenarioIn = Omit<Scenario, 'id' | 'builtin' | 'created_at' | 'has_cover' | 'mode' | keyof ExperienceFields> & { mode?: Mode; experience?: Experience | null }

export type StoryState = {
  location: string
  time: string
  scene: string
  present: string[]
  positions: Record<string, string>
  whereabouts?: Record<string, string>
  mood: string
  pacing: string
  inventory: string[]
  party: string[]
  quests: string[]
  threads: string[]
  promises: string[]
  relationships: Record<string, string>
  npcs: Record<string, string>
  events: string[]
  facts: string[]
  character_memories: Record<string, string[]>
  backfilled?: boolean
}

export type SummaryInfo = {
  id: string
  start_id: string
  end_id: string
  level: number
  content: string
  edited: boolean
  covered_count: number
  in_context: boolean
}

export type ContextSection = { name: string; tokens: number; content: string; detail: string; original_tokens?: number | null; source_ids?: string[]; status?: string }

export type Memory = {
  report: {
    budget: number
    context_tokens: number
    reserve: number
    used: number
    sections: ContextSection[]
    recent_messages: number
    total_messages: number
    dropped_messages: number
    count_method?: string
    warnings?: string[]
    adjustments?: Record<string, unknown>[]
    output_reserve?: number
    finish_reserve?: number
    framing_reserve?: number
    fits?: boolean
    recall_evidence?: Record<string, unknown>[]
    recall_mode?: string
  }
  state: StoryState | null
  state_message_id: string | null
  state_source: string | null
  summaries: SummaryInfo[]
  prompt: { role: string; content: string }[]
  pending: boolean
}

export type SearchHit = { message_id: string; role: string; snippet: string; on_path: boolean }

export type ImageStatus = 'queued' | 'prompting' | 'waiting_gpu' | 'rendering' | 'done' | 'error'
export type ImageJob = {
  id: string
  adventure_id: string
  kind: 'scene' | 'portrait' | 'custom'
  message_id: string | null
  character_id: string | null
  user_prompt: string
  prompt: string
  width: number
  height: number
  steps?: number
  seed: number
  status: ImageStatus
  error: string
  nsfw: boolean
  seconds: number
  created_at: string
}
export type ImageSize = 'landscape' | 'portrait' | 'square'
export type ImageProfile = 'auto' | 'fast_preview' | 'standard' | 'character_portrait' | 'story_scene' | 'high_quality'
export type ImageProfileOption = { id: Exclude<ImageProfile, 'auto'>; label: string; description: string }
export type ImageProfileCatalog = {
  profiles: ImageProfileOption[]
  recommended: Record<ImageJob['kind'], Exclude<ImageProfile, 'auto'>>
}

export type AppSettings = {
  default_model: string
  comfy_url: string
  comfy_dir: string
  image_steps: number
  image_style: string
  adult_mode: boolean
  adult_confirmed_at: string | null
  blur_explicit: boolean
  backups_enabled: boolean
  backup_interval_hours: number
  backup_keep: number
  discover_online: boolean
  discover_adult_listings: boolean
  discover_providers: string[]
  discover_max_mb: number
  blur_adult_thumbs: boolean
  thinking_mode: 'auto' | 'on' | 'off'
  voice_preset: string
}

export type VoicePreset = { key: string; name: string; description: string; selected: boolean }

// ---------------------------------------------------------------- Discover

export type DiscoverTab = 'adventures' | 'scenarios' | 'characters' | 'worlds' | 'lorebooks'
export type DiscoverSort = 'popular' | 'trending' | 'newest' | 'updated'
export type DiscoverKind = 'character' | 'lorebook' | 'scenario'
export type DiscoverItem = {
  provider: string
  key: string
  kind: DiscoverKind
  title: string
  tagline: string
  creator: string
  tags: string[]
  thumb: string
  thumb_url?: string
  rating: 'sfw' | 'nsfw' | 'unknown'
  stats: { downloads?: number | string; chats?: number; favorites?: number; tokens?: number; votes?: number; plays?: number; saves?: number; aid_rating?: string }
  created_at: string | null
  updated_at: string | null
  source_url: string
  license: string
  has_lore: boolean | null
  format: string
  favorite?: boolean
  viewed?: boolean
  imported_scenario_id?: string | null
}
export type DiscoverDetail = DiscoverItem & {
  description: string
  greetings: string[]
  character: { name: string; description: string; personality: string; scenario: string } | null
  lore: { name: string; keywords: string; content: string }[]
  lore_count: number | null
  size_bytes: number | null
  image_full: string
  image_full_url?: string
}
export type DiscoverProvider = { id: string; name: string; site: string; terms_url: string; note: string; tabs: DiscoverTab[]; enabled: boolean }
export type DiscoverMeta = {
  online: boolean
  adult_mode: boolean
  discover_adult_listings: boolean
  blur_adult_thumbs: boolean
  max_mb: number
  providers: DiscoverProvider[]
  tabs: DiscoverTab[]
  sorts: DiscoverSort[]
  genres: { id: string; label: string }[]
}
export type DiscoverPage = {
  items: DiscoverItem[]
  has_more: boolean
  errors: Record<string, string>
  adult: boolean
  totals: Record<string, number | null>
  page: number
}
export type DiscoverQuery = { provider: string; tab: DiscoverTab; q: string; genre: string; sort: DiscoverSort; page: number; adult: boolean }
export type PlayMode = 'roleplay' | 'adventure' | 'world'
export type DiscoverImport = {
  provider: string
  kind: DiscoverKind
  key: string
  item?: DiscoverItem
  as_mode?: PlayMode
  greeting?: number
  play?: boolean
  adventure_id?: string
}
export type DiscoverImportResult = {
  scenario: Scenario | null; adventure: Adventure | null; added_entries: number; adventure_id: string | null
  diagnostics?: (AidIssue & { status?: 'supported' | 'translated' | 'partial' | 'unsupported' | null })[]
}
export type FileImportResult = { detected: string; scenarios: Scenario[]; adventures: Adventure[]; message: string }

/** AI Dungeon covers load from its CDN only when the online surface permits it. */
export const aidThumbUrl = (u: string) =>
  u.startsWith('https://images.aidungeon.com/') ? `${u.split('?')[0]}?class=thumb` : ''

export type BackupKind = 'auto' | 'manual' | 'pre-migration' | 'pre-restore'
export type BackupInfo = {
  name: string
  kind: BackupKind
  created_at: string
  size_bytes: number
  schema_version: number | null
  adventures: number | null
  messages: number | null
  ok: boolean | null
  error: string
}
export type RestoreResult = {
  restored: string
  safety_backup: string
  migrated: { from: number; to: number; backup: string | null }
  adventures: number
  messages: number
}
export type ExportFormat = 'archive' | 'json' | 'markdown' | 'html'

export const exportUrl = (adventureId: string, format: ExportFormat) => `/api/adventures/${adventureId}/export?format=${format}`
export const cardUrl = (adventureId: string, characterId: string, format: 'png' | 'json') =>
  `/api/adventures/${adventureId}/characters/${characterId}/card?format=${format}`
export const coverUrl = (scenarioId: string) => `/api/scenarios/${scenarioId}/cover`

export type ImageBackendStatus = {
  comfy_up: boolean
  comfy_folder_found: boolean
  missing: string[]
  queue: number
  current: string | null
}

export const imageUrl = (id: string) => `/api/images/${id}/file`
export const isPending = (j: ImageJob) => j.status !== 'done' && j.status !== 'error'

const BASE = '/api'

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function req<T>(path: string, init?: RequestInit & { json?: unknown }): Promise<T> {
  const { json, ...rest } = init ?? {}
  const r = await fetch(`${BASE}${path}`, {
    ...rest,
    headers: json !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: json !== undefined ? JSON.stringify(json) : rest.body,
  })
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`
    try {
      const body = await r.json()
      if (body?.detail) msg = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
    } catch {
      /* not JSON */
    }
    throw new ApiError(r.status, msg)
  }
  return r.json() as Promise<T>
}

/** Upload one file as multipart form data (field name "file"). */
function upload<T>(path: string, file: File): Promise<T> {
  const form = new FormData()
  form.append('file', file)
  return req<T>(path, { method: 'POST', body: form })
}

export type CanonCorrection = { id: string; anchor_id: string; text: string; excerpt: string }
export type BranchCanon = { head_id: string | null; corrections: CanonCorrection[] }

export const api = {
  importAdventure: (file: File) => upload<Adventure>('/adventures/import', file),
  importCharacterCard: (adventureId: string, file: File) =>
    upload<{ character: Character; world_entries: WorldEntry[]; spec: string }>(`/adventures/${adventureId}/characters/import`, file),
  importCardScenario: (file: File) => upload<Scenario>('/scenarios/import-card', file),

  backups: (check = false) => req<{ backups: BackupInfo[]; folder: string; schema_version: number }>(`/backups?check=${check}`),
  backupNow: () => req<BackupInfo>('/backups', { method: 'POST' }),
  verifyBackup: (name: string) => req<BackupInfo>(`/backups/${encodeURIComponent(name)}/verify`, { method: 'POST' }),
  restoreBackup: (name: string) => req<RestoreResult>(`/backups/${encodeURIComponent(name)}/restore`, { method: 'POST' }),
  deleteBackup: (name: string) => req<{ ok: boolean }>(`/backups/${encodeURIComponent(name)}`, { method: 'DELETE' }),

  models: () => req<{ adapter: string; available: boolean; models: string[] }>('/models'),

  discoverMeta: () => req<DiscoverMeta>('/discover/meta'),
  discoverSearch: (q: DiscoverQuery) => {
    const p = new URLSearchParams({ ...q, page: String(q.page), adult: String(q.adult) })
    return req<DiscoverPage>(`/discover/search?${p}`)
  },
  discoverItem: (provider: string, kind: DiscoverKind, key: string) =>
    req<DiscoverDetail>(`/discover/item?${new URLSearchParams({ provider, kind, key })}`),
  discoverFavorite: (item: DiscoverItem, favorite: boolean) =>
    req<{ ok: boolean; favorite: boolean }>('/discover/favorite', { method: 'POST', json: { item, favorite } }),
  discoverSaved: (list: 'favorites' | 'recent' | 'imported') => req<{ items: DiscoverItem[] }>(`/discover/saved?list=${list}`),
  discoverClearRecent: () => req<{ ok: boolean }>('/discover/recent', { method: 'DELETE' }),
  discoverImport: (body: DiscoverImport) => req<DiscoverImportResult>('/discover/import', { method: 'POST', json: body }),
  discoverImportFile: (file: File, asMode?: PlayMode) => {
    const form = new FormData()
    form.append('file', file)
    if (asMode) form.append('as_mode', asMode)
    return req<FileImportResult>('/discover/import-file', { method: 'POST', body: form })
  },
  settings: () => req<AppSettings>('/settings'),
  putSettings: (s: Partial<AppSettings> & { confirm_adult?: boolean }) => req<AppSettings>('/settings', { method: 'PUT', json: s }),

  images: (id: string) => req<ImageJob[]>(`/adventures/${id}/images`),
  imageProfiles: (signal?: AbortSignal) => req<ImageProfileCatalog>('/images/profiles', { signal }),
  createImage: (
    id: string,
    body: { kind: ImageJob['kind']; message_id?: string; character_id?: string; prompt?: string; size?: ImageSize; profile?: ImageProfile },
  ) => req<ImageJob>(`/adventures/${id}/images`, { method: 'POST', json: body }),
  retryImage: (imageId: string, newPrompt = false) =>
    req<ImageJob>(`/images/${imageId}/retry?new_prompt=${newPrompt}`, { method: 'POST' }),
  deleteImage: (imageId: string) => req<{ ok: boolean }>(`/images/${imageId}`, { method: 'DELETE' }),
  imageStatus: () => req<ImageBackendStatus>('/images/status'),
  startComfy: () => req<{ comfy_up: boolean; missing: string[] }>('/images/start-comfy', { method: 'POST' }),

  listAdventures: () => req<Adventure[]>('/adventures'),
  createAdventure: (body: Partial<Adventure> & { opening?: string }) =>
    req<Adventure>('/adventures', { method: 'POST', json: body }),
  updateAdventure: (id: string, body: Partial<Adventure>) =>
    req<Adventure>(`/adventures/${id}`, { method: 'PATCH', json: body }),
  deleteAdventure: (id: string) => req<{ ok: boolean }>(`/adventures/${id}`, { method: 'DELETE' }),
  forkAdventure: (id: string) => req<Adventure>(`/adventures/${id}/fork`, { method: 'POST' }),
  saveAsScenario: (id: string) => req<Scenario>(`/adventures/${id}/save-as-scenario`, { method: 'POST' }),

  story: (id: string) => req<Story>(`/adventures/${id}/story`),
  rpg: (id: string, signal?: AbortSignal) => req<RpgView>(`/adventures/${id}/mechanics/rpg`, { signal }),
  changeRpg: (id: string, change: RpgChange) => req<{ story: Story; rpg: RpgView }>(`/adventures/${id}/mechanics/rpg`, { method: 'POST', json: change }),
  branchStatus: (id: string, messageId: string | null, signal?: AbortSignal) =>
    req<BranchStatus>(`/adventures/${id}/status${messageId ? `?message_id=${encodeURIComponent(messageId)}` : ''}`, { signal }),
  undo: (id: string) => req<Story>(`/adventures/${id}/undo`, { method: 'POST' }),
  redo: (id: string) => req<Story>(`/adventures/${id}/redo`, { method: 'POST' }),
  select: (id: string, messageId: string) =>
    req<Story>(`/adventures/${id}/select`, { method: 'POST', json: { message_id: messageId } }),
  editMessage: (id: string, messageId: string, content: string) =>
    req<Story>(`/adventures/${id}/messages/${messageId}`, { method: 'PATCH', json: { content } }),
  deleteMessage: (id: string, messageId: string) =>
    req<Story>(`/adventures/${id}/messages/${messageId}`, { method: 'DELETE' }),
  stop: (id: string) => req<{ stopped: boolean }>(`/adventures/${id}/stop`, { method: 'POST' }),

  characters: (id: string, signal?: AbortSignal) => req<Character[]>(`/adventures/${id}/characters`, { signal }),
  createCharacter: (id: string, c: CharacterIn) =>
    req<Character>(`/adventures/${id}/characters`, { method: 'POST', json: c }),
  updateCharacter: (id: string, cid: string, c: CharacterIn) =>
    req<Character>(`/adventures/${id}/characters/${cid}`, { method: 'PUT', json: c }),
  deleteCharacter: (id: string, cid: string) =>
    req<{ ok: boolean }>(`/adventures/${id}/characters/${cid}`, { method: 'DELETE' }),

  world: (id: string, signal?: AbortSignal) => req<WorldEntry[]>(`/adventures/${id}/world`, { signal }),
  createWorld: (id: string, w: WorldEntryIn) => req<WorldEntry>(`/adventures/${id}/world`, { method: 'POST', json: w }),
  updateWorld: (id: string, wid: string, w: WorldEntryIn) =>
    req<WorldEntry>(`/adventures/${id}/world/${wid}`, { method: 'PUT', json: w }),
  deleteWorld: (id: string, wid: string) => req<{ ok: boolean }>(`/adventures/${id}/world/${wid}`, { method: 'DELETE' }),

  memory: (id: string, signal?: AbortSignal) => req<Memory>(`/adventures/${id}/memory`, { signal }),
  voicePresets: () => req<VoicePreset[]>('/voice/presets'),
  canon: (id: string) => req<BranchCanon>(`/adventures/${id}/canon`),
  addCanon: (id: string, body: { head_id: string; passage_id: string; selected_text: string; text: string }) =>
    req<CanonCorrection>(`/adventures/${id}/canon`, { method: 'POST', json: body }),
  removeCanon: (id: string, correctionId: string, headId: string) =>
    req<{ ok: boolean }>(`/adventures/${id}/canon/${encodeURIComponent(correctionId)}?head_id=${encodeURIComponent(headId)}`, { method: 'DELETE' }),
  putState: (id: string, state: StoryState) => req<StoryState>(`/adventures/${id}/state`, { method: 'PUT', json: state }),
  editSummary: (id: string, sid: string, content: string) =>
    req<SummaryInfo>(`/adventures/${id}/summaries/${sid}`, { method: 'PATCH', json: { content } }),
  deleteSummary: (id: string, sid: string) => req<{ ok: boolean }>(`/adventures/${id}/summaries/${sid}`, { method: 'DELETE' }),
  refreshMemory: (id: string) =>
    req<{ pending: boolean }>(`/adventures/${id}/memory/refresh?background=true`, { method: 'POST' }),
  search: (id: string, q: string) => req<SearchHit[]>(`/adventures/${id}/search?q=${encodeURIComponent(q)}`),

  scenarios: () => req<Scenario[]>('/scenarios'),
  createScenario: (s: ScenarioIn) => req<Scenario>('/scenarios', { method: 'POST', json: s }),
  updateScenario: (sid: string, s: ScenarioIn) => req<Scenario>(`/scenarios/${sid}`, { method: 'PUT', json: s }),
  deleteScenario: (sid: string) => req<{ ok: boolean }>(`/scenarios/${sid}`, { method: 'DELETE' }),
  startScenario: (sid: string, title?: string, values?: Record<string, string>, experience?: Experience | null) =>
    req<Adventure>(`/scenarios/${sid}/start`, { method: 'POST', json: { title: title || null, values: values ?? {}, experience } }),

  aidParse: (file: File, base: AidDraft | null) => {
    const form = new FormData()
    form.append('file', file)
    if (base) form.append('draft_file', new Blob([JSON.stringify(base)], { type: 'application/json' }), 'draft.json')
    return req<AidDraft>('/aidungeon/parse', { method: 'POST', body: form })
  },
  aidReview: (draft: AidDraft) => req<AidDraft>('/aidungeon/review', { method: 'POST', json: draft }),
  aidSave: (body: AidSave) => req<{ scenario: Scenario; adventure: Adventure | null }>('/aidungeon/save', { method: 'POST', json: body }),
  aidBridgeStatus: () => req<AidBridgeStatus>('/aidungeon/bridge/status'),
  aidBridgeSearch: (q: { q?: string; sort?: string; rating?: string; tag?: string; scripts?: boolean; offset?: number }) => {
    const p = new URLSearchParams()
    for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== '' && v !== false) p.set(k, String(v))
    return req<{ items: DiscoverItem[]; has_more: boolean; next_offset: number }>(`/aidungeon/bridge/search?${p}`)
  },
  aidBridgeScenario: (shortId: string, option = '') =>
    req<AidPreviewData>(`/aidungeon/bridge/scenario/${encodeURIComponent(shortId)}${option ? `?option=${encodeURIComponent(option)}` : ''}`),
  aidBridgeImport: (body: AidBridgeImport) =>
    req<{ scenario: Scenario; adventure: Adventure | null }>('/aidungeon/bridge/import', { method: 'POST', json: body }),
  aidBridgeDropInbox: (shortId: string) => req<{ ok: boolean }>(`/aidungeon/bridge/inbox/${encodeURIComponent(shortId)}`, { method: 'DELETE' }),
  aidLinks: () => req<{ links: AidLink[] }>('/aidungeon/links'),
  aidSaveLink: (url: string, title = '', note = '') => req<AidLink>('/aidungeon/links', { method: 'POST', json: { url, title, note } }),
  aidDeleteLink: (key: string) => req<{ ok: boolean }>(`/aidungeon/links/${encodeURIComponent(key)}`, { method: 'DELETE' }),
}

// ---------------------------------------------------------------- AI Dungeon wizard

export type AidStoryCard = {
  title: string
  type: string
  keys: string
  value: string
  description: string
  use_for_character_creation: boolean
  include: boolean
}
export type AidIssue = { code: string; severity: 'info' | 'warning' | 'blocked'; message: string }
export type AidDraft = {
  title: string
  description: string
  opening: string
  plot_essentials: string
  authors_note: string
  instructions: string
  tags: string
  content_rating: string
  third_person: boolean
  story_cards: AidStoryCard[]
  options: { title: string; prompt: string }[]
  scripts: { name: string; size: number; features: string[] }[]
  issues: AidIssue[]
  history: { role: 'user' | 'ai'; action_type: string; content: string }[]
  creator: string
  source_url: string
  license: string
  permission_note: string
  external_use: boolean | null
  cover_b64: string | null
  files: string[]
  ignored_fields: string[]
  placeholders?: string[]
}
export type AidAuthorization = 'own' | 'creator' | 'permission'
export type AidSave = {
  draft: AidDraft
  authorization: AidAuthorization
  option_index?: number | null
  play?: boolean
  values?: Record<string, string>
  keep_history?: boolean
  instructions_mode?: 'add' | 'replace'
  model?: string
}
export type AidBridgeStatus = {
  connected: boolean
  companion_version: number
  wanted_version: number
  page: string
  adult: boolean
  sorts: string[]
  ratings: string[]
  inbox: DiscoverItem[]
}
export type AidOption = { short_id: string; title: string; parent: string | null; prompt: string }
export type AidPreviewData = {
  item: DiscoverItem
  type: string
  options: AidOption[]
  needs_option: boolean
  about: string
  story_card_count: number
  draft: AidDraft
}
export type AidBridgeImport = {
  short_id: string
  option?: string
  draft?: AidDraft
  play?: boolean
  values?: Record<string, string>
  model?: string
  instructions_mode?: 'add' | 'replace'
}
export type AidLink = { key: string; kind: 'scenario' | 'adventure'; title: string; note: string; url: string }

export const EMPTY_AID_DRAFT: AidDraft = {
  title: '',
  description: '',
  opening: '',
  plot_essentials: '',
  authors_note: '',
  instructions: '',
  tags: '',
  content_rating: '',
  third_person: false,
  story_cards: [],
  options: [],
  scripts: [],
  issues: [],
  history: [],
  creator: '',
  source_url: '',
  license: '',
  permission_note: '',
  external_use: null,
  cover_b64: null,
  files: [],
  ignored_fields: [],
}

/** `${...}` placeholders in a scenario's text (AI Dungeon style), in order of first appearance. */
export function findPlaceholders(...texts: string[]): string[] {
  const out: string[] = []
  for (const t of texts)
    for (const m of (t || '').matchAll(/\$\{([^{}]{1,120})\}/g)) {
      const k = m[1].trim()
      if (k && !out.includes(k)) out.push(k)
    }
  return out
}

export type StreamEvent =
  | { type: 'user_message'; message_id: string }
  | { type: 'token'; text: string }
  | {
      type: 'done'; message_id: string | null; stopped?: boolean
      turn_id?: string; request_id?: string | null; user_message_id?: string | null
      status?: string; saved?: boolean; replayed?: boolean; recovered?: boolean; proposal?: string
      finish_reason?: string | null; output_tokens?: number | null; max_tokens?: number
      length_policy?: { target_tokens: number; finish_allowance_tokens: number; hard_limit_tokens: number }
      sentence_finish?: { attempted: boolean; status: 'not_needed' | 'interrupted' | 'finished' | 'unfinished' | 'discarded_count_conflict' }
      generation_attempts?: { phase: string; max_tokens: number; finish_reason: string | null; output_tokens: number | null }[]
      quality?: { status: 'complete' | 'incomplete' | 'interrupted' | 'truncated' | 'unknown'; tail_issue: string | null }
      mechanics?: TurnMechanics; mechanics_error?: string
    }
  | { type: 'error'; message: string }
  | { type: 'status'; message: string }

/** POST to a streaming endpoint and yield its SSE events. */
export async function* streamSSE(path: string, body?: unknown, signal?: AbortSignal, requestId?: string,
  incompleteMessage = 'The connection ended before the response was confirmed saved. Reopen the story before retrying.',
): AsyncGenerator<StreamEvent> {
  const headers: Record<string, string> = {}
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (requestId) headers['Idempotency-Key'] = requestId
  const send = () => fetch(`${BASE}${path}`, {
    method: 'POST',
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
    signal,
  })
  let r = await send()
  // 503 + Retry-After = transient database contention. With an idempotency key
  // the server replays an accepted turn instead of creating a second one, so
  // resending automatically is safe and the player never has to click again.
  for (let attempt = 0; requestId && r.status === 503 && r.headers.get('Retry-After') && attempt < 4; attempt++) {
    const wait = Math.min(10, Number(r.headers.get('Retry-After')) || 3) * 1000
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(resolve, wait)
      signal?.addEventListener('abort', () => { clearTimeout(timer); reject(new DOMException('Aborted', 'AbortError')) }, { once: true })
    })
    r = await send()
  }
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`
    try {
      const j = await r.json()
      if (j?.detail) msg = String(j.detail)
    } catch {
      /* ignore */
    }
    throw new ApiError(r.status, msg)
  }
  if (!r.body) throw new Error('No response body')
  const reader = r.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let terminalReceived = false
  const parseFrame = (frame: string): StreamEvent | null => {
    const data = frame.split(/\r?\n/).filter((line) => line.startsWith('data:')).map((line) => line.slice(5).replace(/^ /, '')).join('\n')
    if (!data.trim()) return null // SSE comments/heartbeat, not response text.
    return JSON.parse(data) as StreamEvent
  }
  try {
    while (true) {
      const { done, value } = await reader.read()
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true })
      const parts = buffer.split(/\r?\n\r?\n/)
      buffer = parts.pop() ?? ''
      if (done && buffer.trim()) { parts.push(buffer); buffer = '' }
      for (const part of parts) {
        const event = parseFrame(part)
        if (!event) continue
        if (event.type === 'done') terminalReceived = true
        yield event
        if (terminalReceived) return
      }
      if (done) break
    }
    if (!terminalReceived) throw new Error(incompleteMessage)
  } finally {
    try { await reader.cancel() } catch { /* The request may already be aborted. */ }
    reader.releaseLock()
  }
}

export type ManuscriptProposalInput = {
  head_id: string; scene_id: string; saved_text: string; source: string; direction: string; mode: 'revise' | 'expand'
}

export async function requestManuscriptProposal(id: string, body: ManuscriptProposalInput, signal: AbortSignal): Promise<string> {
  const incomplete = 'The connection ended before a proposal arrived. Your draft was kept.'
  for await (const event of streamSSE(`/adventures/${encodeURIComponent(id)}/manuscript/proposal`, body, signal, undefined, incomplete)) {
    if (event.type === 'error') throw new Error(event.message)
    if (event.type === 'done' && event.proposal?.trim()) return event.proposal
  }
  throw new Error(incomplete)
}

// ---------------------------------------------------------------- mechanics
export type MechanicsPhase = 'input' | 'context' | 'output'
export type MechanicsScript = { id: string; key: string; name: string; phase: MechanicsPhase; source: string; enabled: boolean }
export type MechanicsRoll = { expression: string; values: number[]; modifier: number; total: number; script_key?: string; phase?: string }
export type MechanicsNote = { text: string; script_key?: string; phase?: string }
export type TurnMechanics = { state: Record<string, unknown>; rolls: MechanicsRoll[]; notifications: MechanicsNote[] }
export type MechanicsView = {
  scripts: MechanicsScript[]; state: Record<string, unknown>; rolls: MechanicsRoll[]; notifications: MechanicsNote[]
  snapshot_message_id: string | null; runtime: string
  limits: { cpu_ms: number; process_seconds: number; guest_heap_mib: number; source_bytes: number; state_bytes: number }
}
export type MechanicsTestResult = { text: string; state: Record<string, unknown>; rolls: MechanicsRoll[]; notifications: string[]; committed: false }

const mech = (id: string) => `/adventures/${encodeURIComponent(id)}/mechanics`
export const mechanicsApi = {
  list: (id: string) => req<MechanicsView>(mech(id)),
  create: (id: string, body: { name: string; phase: MechanicsPhase; source: string }) => req<MechanicsScript>(mech(id), { method: 'POST', json: body }),
  update: (id: string, scriptId: string, body: Partial<Pick<MechanicsScript, 'name' | 'phase' | 'source' | 'enabled'>> & { consent?: boolean }) =>
    req<MechanicsScript>(`${mech(id)}/${encodeURIComponent(scriptId)}`, { method: 'PATCH', json: body }),
  remove: (id: string, scriptId: string) => req<{ ok: boolean }>(`${mech(id)}/${encodeURIComponent(scriptId)}`, { method: 'DELETE' }),
  test: (id: string, scriptId: string, text: string) => req<MechanicsTestResult>(`${mech(id)}/${encodeURIComponent(scriptId)}/test`, { method: 'POST', json: { text } }),
}
