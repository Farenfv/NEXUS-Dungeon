import { useLayoutEffect, useRef, useState } from 'react'

const PREF_KEY = 'nexus-narrator'
const CAST_KEY = 'nexus-narrator-cast:'
export const MAX_SPEAKER_NAME = 60
const MAX_SPEAKERS = 16
const NAME = /^[\p{L}\p{N}]+(?:[ ’'-][\p{L}\p{N}]+)*$/u
type Speakers = Record<string, string>
const DEFAULTS = { enabled: false, volume: 1, speed: 1 }
export const NARRATOR_SPEEDS = [0.75, 1, 1.25, 1.5, 2]
type Preferences = typeof DEFAULTS
type Phase = 'idle' | 'loading' | 'playing' | 'paused' | 'blocked' | 'finished' | 'error'
type Chunk = { blob: Blob } | { error: unknown }
type Source = { plan: string; chunk: (index: number, version: string) => string; body?: unknown }
type Playback = {
  controller: AbortController
  url?: string
  paused: boolean
  attempt: number
}

function readPreferences(): Preferences {
  try {
    const saved: Partial<Preferences> | null = JSON.parse(localStorage.getItem(PREF_KEY) ?? 'null')
    return {
      enabled: saved?.enabled === true,
      volume: typeof saved?.volume === 'number' && saved.volume >= 0 && saved.volume <= 1 ? saved.volume : DEFAULTS.volume,
      speed: typeof saved?.speed === 'number' && NARRATOR_SPEEDS.includes(saved.speed) ? saved.speed : DEFAULTS.speed,
    }
  } catch { return DEFAULTS }
}

function readSpeakers(adventureId: string): Speakers {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(CAST_KEY + adventureId) ?? 'null')
    if (typeof saved === 'object' && saved !== null && !Array.isArray(saved)) {
      return Object.fromEntries(Object.entries(saved).filter(([name, key]) => (
        name.length <= MAX_SPEAKER_NAME && NAME.test(name) && (key === 'elder' || key === 'velvet')
      )).slice(0, MAX_SPEAKERS))
    }
  } catch { /* device storage unavailable */ }
  return {}
}

async function voiceGet(path: string, signal: AbortSignal, body?: unknown): Promise<Response> {
  const response = await fetch(path, body === undefined
    ? { signal, mode: 'same-origin', redirect: 'error', cache: 'no-store' }
    : { signal, mode: 'same-origin', redirect: 'error', cache: 'no-store', method: 'POST',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  if (!response.ok) throw new Error(response.status === 404 || response.status === 409
    ? 'Voice is unavailable for this passage or the passage has changed.'
    : `Voice request failed (${response.status}).`)
  return response
}

export default function useNarrator(adventureId: string) {
  const [preferences, setPreferences] = useState(readPreferences)
  const [cast, setCast] = useState(() => ({ adventureId, speakers: readSpeakers(adventureId) }))
  const castRef = useRef(cast)
  const settings = useRef(preferences)
  const [state, setState] = useState<{ phase: Phase; detail?: string }>({ phase: 'idle' })
  const audioRef = useRef<HTMLAudioElement>(null)
  const active = useRef<Playback | null>(null)
  // Turns capture this ticket when dispatched. A late done must never restart
  // audio after Stop/Off or supersede an explicit replay.
  const ticket = useRef({ version: 0 })
  const lifetime = useRef<string | null>(null)

  useLayoutEffect(() => {
    lifetime.current = adventureId
    if (castRef.current.adventureId !== adventureId) {
      castRef.current = { adventureId, speakers: readSpeakers(adventureId) }
      setCast(castRef.current)
      setState({ phase: 'idle' })
    }
    const audio = audioRef.current
    const clock = ticket.current
    return () => {
      lifetime.current = null
      clock.version++
      const previous = active.current
      active.current = null
      if (previous && audio) release(previous, audio)
    }
  }, [adventureId])

  function retire(phase: Phase = 'idle', detail?: string) {
    const previous = active.current
    active.current = null
    if (previous && audioRef.current) release(previous, audioRef.current)
    setState({ phase, detail })
  }

  function stop() {
    ticket.current.version++
    retire()
  }

  function update(change: Partial<Preferences>) {
    const next = { ...settings.current, ...change }
    settings.current = next
    setPreferences(next)
    try { localStorage.setItem(PREF_KEY, JSON.stringify(next)) } catch { /* device storage unavailable */ }
    const audio = audioRef.current
    if (audio) {
      audio.volume = next.volume
      audio.playbackRate = next.speed
    }
    if (change.enabled === false) stop()
  }

  function assignSpeaker(value: string, key?: string): string | undefined {
    const name = value.trim()
    const speakers = castRef.current.speakers
    if (lifetime.current !== adventureId) return 'Reopen the voice controls for this story.'
    if (!name || name.length > MAX_SPEAKER_NAME || !NAME.test(name)) return 'Enter an exact name using letters, numbers, spaces, apostrophes or hyphens.'
    if (key !== undefined && key !== 'elder' && key !== 'velvet') return 'Choose an available voice preset.'
    if (key !== undefined && !Object.hasOwn(speakers, name) && Object.keys(speakers).length >= MAX_SPEAKERS) return `Assign up to ${MAX_SPEAKERS} speakers per story.`
    const next = key === undefined ? { ...speakers } : { ...speakers, [name]: key }
    if (key === undefined) delete next[name]
    stop()
    castRef.current = { adventureId, speakers: next }
    setCast(castRef.current)
    try { localStorage.setItem(CAST_KEY + adventureId, JSON.stringify(next)) } catch { /* works for this session */ }
  }

  function playChunk(session: Playback, audio: HTMLAudioElement) {
    const attempt = ++session.attempt
    void audio.play().then(() => {
      if (active.current === session && session.attempt === attempt) setState({ phase: 'playing' })
    }).catch((error: unknown) => {
      if (active.current !== session || session.attempt !== attempt) return
      if (error instanceof DOMException && error.name === 'NotAllowedError') {
        session.paused = true
        setState({ phase: 'blocked' })
      } else retire('error', 'Could not play this WAV. Replay the passage to try again.')
    })
  }

  function start(passageId: string) {
    const path = `/api/adventures/${encodeURIComponent(adventureId)}/voice/${encodeURIComponent(passageId)}`
    const speakers = castRef.current.speakers
    const body = Object.keys(speakers).length ? { speakers } : undefined
    const plan = body ? `${path}/cast` : path
    return play({ plan, body, chunk: (index, version) => `${plan}/${index}?version=${encodeURIComponent(version)}` })
  }

  /** Read text that is not a saved passage (an Ask answer). Nothing is stored. */
  function speakText(text: string) {
    return play({ plan: '/api/voice/text', body: { text },
      chunk: (index, version) => `/api/voice/text/${index}?version=${encodeURIComponent(version)}` })
  }

  function preview(key: string) {
    const path = `/api/voice/preview/${encodeURIComponent(key)}`
    return play({ plan: path, chunk: (index) => `${path}/${index}` })
  }

  async function play(source: Source) {
    const element = audioRef.current
    if (!element || lifetime.current !== adventureId) return
    const audio = element
    ticket.current.version++
    retire('loading')
    const session: Playback = { controller: new AbortController(), paused: false, attempt: 0 }
    active.current = session
    const { signal } = session.controller
    const current = () => active.current === session
    const fail = (error: unknown) => {
      if (current()) retire('error', error instanceof Error ? error.message : 'Voice playback failed.')
    }

    try {
      const status = await (await voiceGet('/api/voice/status', signal)).json()
      if (!current()) return
      if (status?.ready !== true) throw new Error(typeof status?.detail === 'string' && status.detail || 'Elder Storyteller is not ready.')
      const manifest = await (await voiceGet(source.plan, signal, source.body)).json()
      if (!current()) return
      const { chunks, version } = manifest ?? {}
      if (!Number.isSafeInteger(chunks) || chunks < 0 || typeof version !== 'string' || !version) throw new Error('Invalid voice passage response.')
      if (chunks === 0) {
        retire('finished', 'This passage has no complete sentences to play.')
        return
      }

      async function fetchChunk(index: number): Promise<Chunk> {
        try {
          const response = await voiceGet(source.chunk(index, version), signal, source.body)
          const blob = await response.blob()
          if (blob.type.split(';')[0] !== 'audio/wav' || !blob.size) throw new Error('The narrator did not return a WAV chunk.')
          return { blob }
        } catch (error) { return { error } } // A prefetch can fail before its predecessor finishes.
      }

      async function advance(index: number, buffer: Promise<Chunk>) {
        if (!current()) return
        clearChunk(session, audio)
        if (!session.paused) setState({ phase: 'loading' })
        const chunk = await buffer
        if (!current()) return
        if ('error' in chunk) { fail(chunk.error); return }
        session.url = URL.createObjectURL(chunk.blob)
        audio.src = session.url
        audio.volume = settings.current.volume
        audio.playbackRate = settings.current.speed
        audio.onerror = () => {
          if (current() && audio.error) retire('error', 'Could not play this WAV. Replay the passage to try again.')
        }
        if (!session.paused) playChunk(session, audio)
        // Hold at most one upcoming WAV; start it only when the current chunk is installed.
        const next = index + 1 < chunks ? fetchChunk(index + 1) : null
        audio.onended = () => {
          if (!current() || !audio.ended) return
          if (next) void advance(index + 1, next).catch(fail)
          else retire('finished')
        }
      }

      await advance(0, fetchChunk(0))
    } catch (error) { fail(error) }
  }

  function togglePlayback() {
    const session = active.current
    const audio = audioRef.current
    if (!session || !audio) return
    if (session.paused) {
      session.paused = false
      // Call play directly from the click when a browser rejected autoplay.
      if (session.url) playChunk(session, audio)
      else setState({ phase: 'loading' })
    } else {
      session.paused = true
      session.attempt++
      audio.pause()
      setState({ phase: 'paused' })
    }
  }

  return {
    preferences, update, state, audioRef, togglePlayback, replay: start, stop, speakText, preview,
    speakers: cast.adventureId === adventureId ? cast.speakers : {}, assignSpeaker,
    turnTicket: () => ticket.current.version,
    playNew: (passageId: string, captured: number) => {
      if (captured === ticket.current.version && settings.current.enabled) void start(passageId)
    },
  }
}

function clearChunk(session: Playback, audio: HTMLAudioElement) {
  if (!session.url) return
  session.attempt++
  audio.onended = null
  audio.onerror = null
  audio.pause()
  audio.removeAttribute('src')
  audio.load()
  URL.revokeObjectURL(session.url)
  session.url = undefined
}

function release(session: Playback, audio: HTMLAudioElement) {
  session.controller.abort()
  clearChunk(session, audio)
}
