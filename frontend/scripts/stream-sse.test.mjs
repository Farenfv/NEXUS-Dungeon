import assert from 'node:assert/strict'
import test from 'node:test'
import { streamSSE } from '../src/api.ts'

async function collectWith(body, action) {
  const original = globalThis.fetch
  let cancelled = false
  globalThis.fetch = async () => new Response(new ReadableStream({
    start(controller) {
      for (const chunk of body) controller.enqueue(typeof chunk === 'string' ? new TextEncoder().encode(chunk) : chunk)
      controller.close()
    },
    cancel() { cancelled = true },
  }), { headers: { 'Content-Type': 'text/event-stream' } })
  try { return await action(() => cancelled) }
  finally { globalThis.fetch = original }
}

test('an interrupted SSE stream cannot be mistaken for a saved complete response', async () => {
  await collectWith(['data: {"type":"token","text":"The door opens"}\n\n'], async () => {
    await assert.rejects(async () => {
      for await (const event of streamSSE('/synthetic')) void event
    }, /interrupted|ended before|connection/i)
  })
})

test('SSE accepts CRLF frames and a final event without an extra blank line', async () => {
  await collectWith([': heartbeat\r\n\r\ndata: {"type":"token","text":"A quiet café."}\r', '\n\r\ndata: {"type":"done","message_id":"synthetic","stopped":false}\r\n'], async () => {
    const events = []
    for await (const event of streamSSE('/synthetic')) events.push(event)
    assert.deepEqual(events, [
      { type: 'token', text: 'A quiet café.' },
      { type: 'done', message_id: 'synthetic', stopped: false },
    ])
  })
})
