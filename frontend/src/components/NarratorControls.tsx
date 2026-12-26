import { useEffect, useRef, useState } from 'react'
import { MAX_SPEAKER_NAME, NARRATOR_SPEEDS, type default as useNarrator } from '../useNarrator'
import { api, type VoicePreset } from '../api'
import './narrator.css'

type Voice = ReturnType<typeof useNarrator>
const LABELS = {
  idle: '', loading: 'Loading voice…', playing: 'Playing passage…', paused: 'Playback paused.',
  blocked: 'Autoplay was blocked. Press Play to listen.', finished: 'Passage finished.', error: 'Voice playback failed.',
}

export default function NarratorControls({ voice, replayId, turnPending }: { voice: Voice; replayId?: string; turnPending: boolean }) {
  const [open, setOpen] = useState(false)
  const [presets, setPresets] = useState<VoicePreset[]>([])
  const [speakerName, setSpeakerName] = useState('')
  const [speakerPreset, setSpeakerPreset] = useState('velvet')
  const [castError, setCastError] = useState('')
  const selected = presets.find((p) => p.selected)
  const shell = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const { phase, detail } = voice.state
  const { enabled, volume, speed } = voice.preferences
  const { audioRef, togglePlayback, stop } = voice
  const active = phase === 'playing' || phase === 'loading' || phase === 'paused' || phase === 'blocked'
  const pause = phase === 'playing' || phase === 'loading'

  useEffect(() => {
    if (!open || presets.length) return
    api.voicePresets().then(setPresets).catch(() => { /* voice not installed: controls still work */ })
  }, [open, presets.length])

  async function choose(key: string) {
    voice.stop()
    setPresets((all) => all.map((p) => ({ ...p, selected: p.key === key })))
    try { await api.putSettings({ voice_preset: key }) } catch { setPresets([]) }
  }

  useEffect(() => {
    if (!open) return
    function outside(e: PointerEvent) {
      if (!shell.current?.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [open])

  return <div className="narrator-controls" ref={shell} onKeyDown={(e) => {
    if (e.key !== 'Escape' || !open) return
    e.stopPropagation()
    setOpen(false)
    trigger.current?.focus()
  }}>
    <button type="button" className="reader-btn narrator-trigger" ref={trigger} aria-label="Narrator voice" aria-expanded={open}
      aria-controls="narrator-playback" onClick={() => setOpen(!open)}>
      <span>Voice</span><span>{phase === 'blocked' ? 'Play' : enabled ? 'On' : 'Off'}</span>
    </button>
    <audio ref={audioRef} preload="none" />
    <div className="narrator-playback" id="narrator-playback" role="group" aria-label="Narrator playback" hidden={!open}>
      <div className="narrator-heading">{selected?.name ?? 'Elder Storyteller'}</div>
      {presets.length > 1 && <div className="narrator-voice-pick">
        <label className="narrator-setting">Voice <select className="field" value={selected?.key ?? 'elder'} onChange={(e) => void choose(e.target.value)}>
          {presets.map((p) => <option key={p.key} value={p.key} title={p.description}>{p.name}</option>)}
        </select></label>
        <button type="button" className="reader-btn" onClick={() => void voice.preview(selected?.key ?? 'elder')}>Preview voice</button>
      </div>}
      <div className="narrator-buttons">
        <button type="button" className="reader-btn" aria-pressed={enabled} onClick={() => voice.update({ enabled: !enabled })}>Voice {enabled ? 'On' : 'Off'}</button>
        <button type="button" className="reader-btn" disabled={!active} onClick={togglePlayback}>{pause ? 'Pause' : 'Play'}</button>
        <button type="button" className="reader-btn" disabled={!active && !(turnPending && enabled)} onClick={stop}>Stop</button>
        <button type="button" className="reader-btn" disabled={!replayId} onClick={() => { if (replayId) void voice.replay(replayId) }}>Replay passage</button>
      </div>
      <label className="narrator-setting">Volume <input type="range" min="0" max="100" value={Math.round(volume * 100)}
        aria-valuetext={`${Math.round(volume * 100)}%`} onChange={(e) => voice.update({ volume: Number(e.target.value) / 100 })} /></label>
      <label className="narrator-setting">Playback speed <select className="field" value={speed} onChange={(e) => voice.update({ speed: Number(e.target.value) })}>
        {NARRATOR_SPEEDS.map((rate) => <option key={rate} value={rate}>{rate}×</option>)}
      </select></label>
      <p role="status">{detail ?? LABELS[phase]}</p>
      {presets.length > 1 && <details>
        <summary>Speaker assignments</summary>
        <p>On this device, for this story. Use the exact name in a dialogue tag or label (e.g. Mara said, “Wait.” or Mara: “Wait.”). Use Player or System only as a dialogue label. If unclear, the narrator reads it.</p>
        <label className="narrator-setting">Exact speaker name <input className="field" value={speakerName}
          maxLength={MAX_SPEAKER_NAME} onChange={(e) => setSpeakerName(e.target.value)} /></label>
        <label className="narrator-setting">Speaker preset <select className="field" value={speakerPreset} onChange={(e) => setSpeakerPreset(e.target.value)}>
          {presets.map((p) => <option key={p.key} value={p.key}>{p.name}</option>)}
        </select></label>
        <div className="narrator-buttons">
          <button type="button" className="reader-btn" onClick={() => {
            const error = voice.assignSpeaker(speakerName, speakerPreset)
            setCastError(error ?? '')
            if (!error) setSpeakerName('')
          }}>Assign voice</button>
          <button type="button" className="reader-btn" onClick={() => void voice.preview(speakerPreset)}>Preview speaker</button>
        </div>
        {castError && <p role="alert">{castError}</p>}
        {Object.entries(voice.speakers).map(([name, key]) => <div className="narrator-setting" key={name}>
          <span>{name}: {presets.find((p) => p.key === key)?.name ?? key}</span>
          <button type="button" className="reader-btn" aria-label={`Remove voice for ${name}`}
            onClick={() => setCastError(voice.assignSpeaker(name) ?? '')}>Remove</button>
        </div>)}
      </details>}
    </div>
  </div>
}
