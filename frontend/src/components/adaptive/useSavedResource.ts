import { useEffect, useState } from 'react'

export type Resource<T> = { data?: T; error?: string }

/** Discard retired responses even if abort reaches the server after it replied. */
export function useSavedResource<T>(load: (signal: AbortSignal) => Promise<T>, poll?: (value: T) => boolean) {
  const [resource, setResource] = useState<Resource<T>>({})
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const abort = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const expires = Date.now() + 30_000
    async function request() {
      try {
        const data = await load(abort.signal)
        if (abort.signal.aborted) return
        setResource({ data })
        if (poll?.(data) && Date.now() < expires) timer = setTimeout(request, 1500)
      } catch (e) {
        if (!abort.signal.aborted) setResource({ error: (e as Error).message })
      }
    }
    void request()
    return () => { abort.abort(); clearTimeout(timer) }
  }, [load, poll, attempt])
  return { ...resource, retry: () => { setResource({}); setAttempt((a) => a + 1) } }
}
