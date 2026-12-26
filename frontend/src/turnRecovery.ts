export type PendingTurn = {
  requestId: string
  path: string
  body?: unknown
  createdAt: string
}

const key = (adventureId: string) => `nexus-pending-turn:${adventureId}`

export function loadPendingTurn(adventureId: string): PendingTurn | null {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(key(adventureId)) ?? 'null')
    if (!value || typeof value !== 'object') return null
    const item = value as Partial<PendingTurn>
    if (typeof item.requestId !== 'string' || !/^[a-zA-Z0-9-]{16,128}$/.test(item.requestId)) return null
    if (item.path !== `/adventures/${adventureId}/actions` && item.path !== `/adventures/${adventureId}/retry`) return null
    if (typeof item.createdAt !== 'string') return null
    return item as PendingTurn
  } catch { return null }
}

export function newPendingTurn(adventureId: string, path: string, body?: unknown): PendingTurn {
  if (path !== `/adventures/${adventureId}/actions` && path !== `/adventures/${adventureId}/retry`) throw new Error('Unexpected turn endpoint')
  // randomUUID needs HTTPS on some phones; getRandomValues also works on the LAN page.
  const bytes = new Uint8Array(16)
  crypto.getRandomValues(bytes)
  const requestId = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
  const item = { requestId, path, body, createdAt: new Date().toISOString() }
  try { localStorage.setItem(key(adventureId), JSON.stringify(item)) } catch { /* Current-page retry still retains the ID in React state. */ }
  return item
}

export function clearPendingTurn(adventureId: string, requestId: string) {
  try {
    if (loadPendingTurn(adventureId)?.requestId === requestId) localStorage.removeItem(key(adventureId))
  } catch { /* Device storage may be unavailable. */ }
}
