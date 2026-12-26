// Isolated test entrypoint, not a Fast Refresh boundary or production component.
/* oxlint-disable react/only-export-components */
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { api, streamSSE } from '../src/api'
import MessageItem from '../src/components/MessageItem'
import MemoryTab from '../src/components/MemoryTab'
import useRemember, { rememberableObservation } from '../src/useRemember'
import '../src/index.css'
import '../src/phone-game.css'
import '../src/folio-surfaces.css'

const adventureId = new URLSearchParams(location.search).get('adventure')
const noop = () => undefined

function Reader() {
  const [story, setStory] = useState(null)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [version, setVersion] = useState(0)
  const [showMemory, setShowMemory] = useState(false)
  const [jumpedTo, setJumpedTo] = useState('')
  const [answer, setAnswer] = useState(null)
  const headId = story?.head_id ?? null
  const { rememberPassage, rememberObservation, pending } = useRemember({ adventureId, headId,
    onSaved: () => { setError(''); setNotice('Remembered on this branch.'); setVersion((v) => v + 1) },
    onError: (message) => { setNotice(''); setError(message) },
  })
  const latestRemember = useRef(rememberPassage)
  useLayoutEffect(() => { latestRemember.current = rememberPassage }, [rememberPassage])
  useEffect(() => { void api.story(adventureId).then(setStory) }, [])
  async function ask() {
    setAnswer(null)
    for await (const e of streamSSE(`/adventures/${adventureId}/ask`, { head_id: headId, question: 'How does the oak chest feel?' })) {
      if (e.type === 'done') setAnswer({ status: 'done', headId, saved: e.observation_saved, observation: e.observation, text: e.answer })
      if (e.type === 'error') setAnswer({ status: 'error', headId, text: e.message })
    }
  }
  const target = answer && rememberableObservation(answer, headId)
  return <main className="game-layout flex-col">
    <p id="off-passage">The brass bell hangs above the ferry.</p>
    <button type="button" onClick={() => setShowMemory((open) => !open)}>Memory</button>
    <button type="button" onClick={async () => { setStory(await api.story(adventureId)); setNotice(''); setVersion((v) => v + 1) }}>Reload branch</button>
    <button type="button" disabled={!headId} onClick={() => { void ask() }}>Ask fixture question</button>
    {answer && <article aria-label="Ask answer"><p>{answer.text}</p>
      {target && <button type="button" disabled={pending} onClick={() => { void rememberObservation(target) }}>Remember observation</button>}
    </article>}
    {story?.path.map((node) => <MessageItem key={node.id} node={node} disabled={false}
      isHead={node.id === story.head_id} images={[]} onEditStart={noop} onEdit={noop}
      onDelete={noop} onSelectSibling={noop} onCorrectCanon={noop} onIllustrate={noop} onOpenImage={noop}
      rememberDisabled={pending}
      onRememberPassage={(passage) => { void latestRemember.current(passage) }} />)}
    <p role="status">{notice}</p>
    {error && <p role="alert">{error}</p>}
    {jumpedTo && <p>Jumped to {jumpedTo}</p>}
    {showMemory && <MemoryTab adventureId={adventureId} version={version}
      remember={{ headId: story?.head_id ?? null, disabled: pending }}
      onJump={(passageId, onPath) => setJumpedTo(`${passageId} (${onPath ? 'this branch' : 'other branch'})`)} />}
  </main>
}

createRoot(document.getElementById('root')).render(<Reader />)
