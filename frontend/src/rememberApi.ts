import { ApiError } from './api'

export type RememberPassage = { passageId: string; selectedText?: string }

export type RememberItem = {
  id: string
  anchor_id: string
  passage_id: string
  kind: 'passage' | 'observation'
  text: string
  selected: boolean
}

export type RememberList = { head_id: string | null; items: RememberItem[] }
type RememberBody = { head_id: string; passage_id: string } & (
  | { selected_text?: string; observation_detail?: never }
  | { observation_detail: string; selected_text?: never }
)

async function rememberRequest<T>(path: string, { json, ...init }: RequestInit & { json?: RememberBody } = {}): Promise<T> {
  const response = await fetch(`/api${path}`, {
    ...init,
    ...(json && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(json) }),
  })
  if (!response.ok) {
    const body = await response.json().catch(() => null) as { detail?: unknown } | null
    const detail = body?.detail
    throw new ApiError(response.status, typeof detail === 'string' ? detail :
      detail ? JSON.stringify(detail) : `${response.status} ${response.statusText}`)
  }
  return response.json() as Promise<T>
}

const rememberedPath = (id: string) => `/adventures/${encodeURIComponent(id)}/remember`

export const rememberApi = {
  list: (id: string, signal?: AbortSignal) => rememberRequest<RememberList>(rememberedPath(id), { signal }),
  add: (id: string, json: RememberBody) => rememberRequest<RememberItem>(rememberedPath(id), { method: 'POST', json }),
  remove: (id: string, itemId: string, headId: string) => rememberRequest<{ ok: true }>(
    `${rememberedPath(id)}/${encodeURIComponent(itemId)}?${new URLSearchParams({ head_id: headId })}`, { method: 'DELETE' }),
}
