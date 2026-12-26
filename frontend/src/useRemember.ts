import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { rememberApi, type RememberItem, type RememberPassage } from './rememberApi'

type AskRememberEntry = {
  status: 'asking' | 'done' | 'error'
  saved?: boolean
  headId?: string | null
  observation?: unknown
}
export type AskObservationMetadata = { passage_id: string; text: string }
type RememberObservation = { headId: string; passageId: string; text: string }

/** A saved observation is distinct from the display answer or a canon correction. */
export function rememberableObservation(entry: AskRememberEntry, activeHeadId: string | null): RememberObservation | null {
  if (!activeHeadId || entry.headId !== activeHeadId || entry.status !== 'done' || entry.saved !== true) return null
  const meta = entry.observation
  if (!meta || typeof meta !== 'object' || !('passage_id' in meta) || !('text' in meta)
    || typeof meta.passage_id !== 'string' || !meta.passage_id || typeof meta.text !== 'string' || !meta.text.trim()) return null
  return { headId: activeHeadId, passageId: meta.passage_id, text: meta.text }
}

type Options = {
  adventureId: string
  headId: string | null
  onSaved: (item: RememberItem) => void
  onError: (message: string) => void
}

/** Mutations belong to the branch visible when clicked. Retire late UI effects
 * on a branch/adventure change, even if the user subsequently returns to it. */
export default function useRemember({ adventureId, headId, onSaved, onError }: Options) {
  const scope = useMemo(() => ({ adventureId, headId }), [adventureId, headId])
  const active = useRef<typeof scope | null>(null)
  const inFlight = useRef<typeof scope | null>(null)
  const [pendingScope, setPendingScope] = useState<typeof scope | null>(null)
  useLayoutEffect(() => {
    active.current = scope
    return () => { active.current = null }
  }, [scope])

  const save = useCallback(async (body: Parameters<typeof rememberApi.add>[1]) => {
    if (active.current !== scope || inFlight.current === scope || body.head_id !== scope.headId) return
    inFlight.current = scope
    setPendingScope(scope)
    try {
      const item = await rememberApi.add(scope.adventureId, body)
      if (active.current === scope) onSaved(item)
    } catch (error) {
      if (active.current === scope) onError((error as Error).message)
    } finally {
      if (inFlight.current === scope) inFlight.current = null
      setPendingScope((current) => current === scope ? null : current)
    }
  }, [scope, onSaved, onError])

  const rememberPassage = useCallback(({ passageId, selectedText }: RememberPassage) => {
    if (!headId) return
    return save({ head_id: headId, passage_id: passageId, selected_text: selectedText })
  }, [headId, save])

  const rememberObservation = useCallback(({ headId, passageId, text }: RememberObservation) => (
    save({ head_id: headId, passage_id: passageId, observation_detail: text })
  ), [save])

  return { pending: pendingScope === scope, rememberPassage, rememberObservation }
}
