import { useCallback, useMemo } from 'react'
import { api, type BranchStatus, type Story } from '../../api'
import { useSavedResource } from './useSavedResource'

export function passageLabel(story: Story, id: string) {
  const index = story.path.findIndex((passage) => passage.id === id)
  return index < 0 ? 'Saved passage' : index === 0 ? 'Opening passage' : `Passage ${index + 1}`
}

export function useBranchStatus(id: string, head: string | null, anchor = head, revision = 0) {
  // Invalidate even a same-head edit before the next fetch, without remounting the dialog or its trigger.
  const request = useMemo(() => ({ id, head, anchor, revision }), [id, head, anchor, revision])
  const load = useCallback(async (signal: AbortSignal): Promise<{ request: typeof request; status?: BranchStatus; error?: string }> => {
    try {
      const status = await api.branchStatus(request.id, request.anchor, signal)
      if (status.head_id !== request.head || status.as_of_id !== request.anchor) throw new Error('The saved branch changed. Reopen this story if the status does not refresh.')
      return { request, status }
    } catch (error) {
      return { request, error: (error as Error).message }
    }
  }, [request])
  const { data, retry } = useSavedResource(load)
  return data?.request === request ? { data: data.status, error: data.error, retry } : { retry }
}
