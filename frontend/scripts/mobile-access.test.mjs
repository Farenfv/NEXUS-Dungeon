import assert from 'node:assert/strict'
import test from 'node:test'
import { loadConfigFromFile } from 'vite'

// Exercise the real Vite configuration, not a source-text match.
test('phone access defaults to LAN binding; test runs can stay on loopback', async () => {
  const previous = process.env.NEXUS_UI_HOST
  try {
    delete process.env.NEXUS_UI_HOST
    const normal = await loadConfigFromFile({ command: 'serve', mode: 'development' })
    assert.equal(normal.config.server.host, '0.0.0.0', 'a phone cannot reach a loopback-only UI')
    assert.equal(normal.config.server.strictPort, true)
    assert.equal(normal.config.server.proxy['/api'], 'http://127.0.0.1:8420', 'the backend stays private behind the UI proxy')

    process.env.NEXUS_UI_HOST = '127.0.0.1'
    const isolated = await loadConfigFromFile({ command: 'serve', mode: 'development' })
    assert.equal(isolated.config.server.host, '127.0.0.1')
  } finally {
    if (previous === undefined) delete process.env.NEXUS_UI_HOST
    else process.env.NEXUS_UI_HOST = previous
  }
})
