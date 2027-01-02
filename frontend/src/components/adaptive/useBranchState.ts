import { useCallback, useMemo } from 'react'
import { api, type Character, type Story, type StoryState, type WorldEntry } from '../../api'
import { useSavedResource } from './useSavedResource'

/** Optional world maps arrive from newer servers; older ones omit them. */
export type TrackedState = StoryState & Partial<Record<'factions' | 'places' | 'schedules', Record<string, string>>>
export type BranchState = { head_id: string | null; state: TrackedState | null; state_message_id: string | null; state_source: string | null; pending: boolean; history_progress?: [number, number] }

export async function readBranchState(id: string, signal: AbortSignal): Promise<BranchState> {
  const response = await fetch(`/api/adventures/${encodeURIComponent(id)}/state`, { signal })
  if (!response.ok) {
    let detail = `Tracked state could not be read (${response.status}).`
    try { const body: unknown = await response.json(); if (body && typeof body === 'object' && 'detail' in body) detail = String(body.detail) } catch { /* keep the status text */ }
    throw new Error(detail)
  }
  return response.json()
}

const stillPending = (value: BranchState) => value.pending

/** The tracked snapshot on the selected branch (cheap GET /state, no prompt build).
 * A snapshot is shown only while its source passage is on the selected path. */
export function useBranchState(id: string, story: Story, revision: number) {
  const request = useMemo(() => ({ id, revision, head: story.head_id }), [id, revision, story.head_id])
  const load = useCallback((signal: AbortSignal) => readBranchState(request.id, signal), [request])
  const resource = useSavedResource(load, stillPending)
  const source = resource.data?.state_message_id
  const onPath = Boolean(source && resource.data?.head_id === story.head_id && story.path.some((node) => node.id === source))
  return {
    error: resource.error, retry: resource.retry, pending: Boolean(resource.data?.pending),
    loaded: Boolean(resource.data),
    catchingUp: Boolean(resource.data?.history_progress),
    state: onPath ? resource.data?.state ?? null : null,
    source: onPath ? source ?? null : null,
  }
}
export type BranchStateResource = ReturnType<typeof useBranchState>

/** Story-wide saved character profiles (refetched whenever the story changes). */
export function useCast(id: string, revision: number, enabled = true) {
  const request = useMemo(() => ({ id, revision, enabled }), [id, revision, enabled])
  const load = useCallback((signal: AbortSignal) => request.enabled ? api.characters(request.id, signal) : Promise.resolve([]), [request])
  const resource = useSavedResource<Character[]>(load)
  return { data: resource.data, error: resource.error, retry: resource.retry }
}

export function useWorldEntries(id: string, revision: number) {
  const request = useMemo(() => ({ id, revision }), [id, revision])
  const load = useCallback((signal: AbortSignal) => api.world(request.id, signal), [request])
  const resource = useSavedResource<WorldEntry[]>(load)
  return { data: resource.data, error: resource.error, retry: resource.retry }
}

export const nameKey = (name: string) => name.trim().replace(/\s+/g, ' ').toLowerCase()
