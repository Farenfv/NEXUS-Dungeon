import { useCallback, useRef, useState } from 'react'
import { ApiError, api, type Story } from '../../api'
import { useSavedResource } from './useSavedResource'

export type SimulationMutation = (operation: () => Promise<Story>) => Promise<void>
export type SimulationResource = { name: string; quantity: number; per_hour: number }
type History = { message_id: string; hours: number; elapsed_hours: number; changes: { name: string; before: number; after: number }[] }
export type Economy = {
  head_id: string | null; revision: string; availability: 'available' | 'configured' | 'authored' | 'not_world'
  resources: SimulationResource[]; elapsed_hours: number; history: History[]
}
type Operation = { operation: 'configure'; confirm_rules: true; resources: SimulationResource[] } | { operation: 'advance'; hours: number }

async function request<T>(id: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api/adventures/${encodeURIComponent(id)}/world/simulation`, init)
  if (response.ok) return response.json() as Promise<T>
  const data = await response.json().catch(() => null)
  const detail = data?.detail
  throw new ApiError(response.status, typeof detail === 'string' ? detail : 'Could not save or read the world simulation.')
}

export function useWorldEconomy(id: string, head: string | null, version: number, write?: SimulationMutation) {
  const scope = JSON.stringify([id, head, version])
  const load = useCallback(async (signal: AbortSignal) => ({ scope, economy: await request<Economy>(id, { signal }) }), [id, scope])
  const resource = useSavedResource(load)
  const current = resource.data?.scope === scope ? resource.data.economy : undefined
  const economy = current?.head_id === head ? current : undefined
  const [problem, setProblem] = useState<{ id: string; message: string; refresh: boolean }>()
  const [busy, setBusy] = useState(false)
  const locked = useRef(false)

  async function run(operation: () => Promise<Story>) {
    if (!write || locked.current) return false
    locked.current = true
    setBusy(true)
    setProblem(undefined)
    let accepted = false
    try {
      await write(async () => {
        const story = await operation()
        accepted = true
        return story
      })
      if (!accepted) setProblem({ id, message: 'Finish the current story operation and try again.', refresh: false })
      return accepted
    } catch (error) {
      setProblem({ id, message: (error as Error).message, refresh: !(error instanceof ApiError) || error.status === 409 })
      return false
    } finally {
      locked.current = false
      setBusy(false)
    }
  }

  async function save(operation: Operation) {
    if (!economy || (problem?.id === id && problem.refresh)) return false
    return run(async () => (await request<{ story: Story }>(id, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...operation, expected_head: economy.head_id, expected_revision: economy.revision }),
    })).story)
  }

  return {
    economy, busy, problem: problem?.id === id ? problem : undefined,
    writable: Boolean(write), mismatch: current !== undefined && economy === undefined,
    loadError: resource.error, retry: resource.retry, save,
    refresh: () => run(() => api.story(id)),
  }
}

export type WorldEconomyModel = ReturnType<typeof useWorldEconomy>
