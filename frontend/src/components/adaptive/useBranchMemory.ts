import { useCallback } from 'react'
import { api, type Memory, type Story } from '../../api'
import { useSavedResource } from './useSavedResource'

const pending = (memory: Memory) => memory.pending

export function useBranchMemory(id: string, story: Story) {
  const load = useCallback((signal: AbortSignal) => api.memory(id, signal), [id])
  const resource = useSavedResource(load, pending)
  const source = resource.data?.state_message_id
  const state = source && story.path.some((node) => node.id === source) ? resource.data?.state ?? null : null
  return { ...resource, state, source: state ? source : null }
}
