import assert from 'node:assert/strict'
import { existsSync } from 'node:fs'
import { mkdtemp, writeFile, mkdir, rm, symlink } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import http from 'node:http'
import { once } from 'node:events'
import test from 'node:test'

const entry = new URL('./serve-ui.mjs', import.meta.url)
const get = (port, url, method = 'GET', body = '', headers = {}) => new Promise((resolve, reject) => {
  const req = http.request({ hostname: '127.0.0.1', port, path: url, method, headers }, res => {
    const chunks = []
    res.on('data', c => chunks.push(c))
    res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks).toString() }))
  })
  req.on('error', reject)
  req.end(body)
})

test('production UI serves compiled files and SPA routes without dev dependencies', async () => {
  assert.ok(existsSync(entry), 'production server implementation is missing')
  const { createUiServer } = await import(entry)
  const root = await mkdtemp(path.join(tmpdir(), 'nexus-ui-'))
  let server
  try {
    await mkdir(path.join(root, 'assets'))
    await writeFile(path.join(root, 'index.html'), '<html>compiled UI</html>')
    await writeFile(path.join(root, 'assets', 'app.js'), 'console.log("compiled")')
    server = await createUiServer({ dist: root, apiPort: 8443 })
    server.listen(0, '127.0.0.1')
    await once(server, 'listening')
    const port = server.address().port
    assert.equal((await get(port, '/')).body, '<html>compiled UI</html>')
    assert.equal((await get(port, '/adventure/example')).status, 200)
    assert.match((await get(port, '/assets/app.js')).headers['content-type'], /javascript/)
    assert.equal((await get(port, '/assets/missing.js')).status, 404)
    assert.equal((await get(port, '/', 'HEAD')).body, '')
    assert.equal((await get(port, '/', 'GET', '', { Host: 'attacker.example' })).status, 421)
    assert.equal((await get(port, '/api/write', 'POST', '', { Origin: 'https://attacker.example' })).status, 403)
    const health = JSON.parse((await get(port, '/__nexus_ui_health')).body)
    assert.equal(health.service, 'nexus-production-ui')
    assert.equal(health.pid, process.pid)
    assert.equal(health.apiOrigin, 'http://127.0.0.1:8443')
  } finally {
    if (server) await new Promise(resolve => server.close(resolve))
    await rm(root, { recursive: true, force: true })
  }
})

test('raw traversal, hidden paths, Windows paths and malformed encodings are denied', async () => {
  const { createUiServer } = await import(entry)
  const root = await mkdtemp(path.join(tmpdir(), 'nexus-ui-safe-'))
  let server
  try {
    await writeFile(path.join(root, 'index.html'), 'safe')
    await writeFile(path.join(root, '.env'), 'never publish')
    const outside = await mkdtemp(path.join(tmpdir(), 'nexus-private-'))
    try {
      await writeFile(path.join(outside, 'private.txt'), 'secret fixture')
      await symlink(outside, path.join(root, 'linked'), process.platform === 'win32' ? 'junction' : 'dir')
      server = await createUiServer({ dist: root })
      server.listen(0, '127.0.0.1'); await once(server, 'listening')
      assert.equal((await get(server.address().port, '/linked/private.txt')).status, 403)
      await new Promise(resolve => server.close(resolve))
    } finally { await rm(outside, { recursive: true, force: true }) }
    server = await createUiServer({ dist: root })
    server.listen(0, '127.0.0.1'); await once(server, 'listening')
    for (const url of ['/../secret', '/%2e%2e/secret', '/%252e%252e/secret', '/.env', '/assets/../index.html', '/x%2fy', '/x%5cy', '/C:/Windows/file', '//elsewhere/a', '/bad%ZZ', '/a%00b', '/a\\b']) {
      assert.equal((await get(server.address().port, url)).status, 400, url)
    }
  } finally {
    if (server) await new Promise(resolve => server.close(resolve))
    await rm(root, { recursive: true, force: true })
  }
})

test('loopback API proxy preserves method, query, body, status and streamed bytes', async () => {
  const { createUiServer } = await import(entry)
  const root = await mkdtemp(path.join(tmpdir(), 'nexus-ui-proxy-'))
  const backend = http.createServer((req, res) => {
    let body = ''
    req.on('data', c => { body += c })
    req.on('end', () => {
      res.writeHead(201, { 'Content-Type': 'text/event-stream', 'X-Upstream': 'yes' })
      res.write(`data: ${JSON.stringify({ method: req.method, url: req.url, body, host: req.headers.host })}\n\n`)
      setTimeout(() => res.end('data: done\n\n'), 5)
    })
  })
  let server
  try {
    await writeFile(path.join(root, 'index.html'), 'safe')
    backend.listen(8443, '127.0.0.1'); await once(backend, 'listening')
    server = await createUiServer({ dist: root, apiPort: 8443 })
    server.listen(5193, '127.0.0.1'); await once(server, 'listening')
    const result = await get(5193, '/api/echo?q=hello%20world', 'POST', 'payload')
    assert.equal(result.status, 201)
    assert.equal(result.headers['x-upstream'], 'yes')
    assert.match(result.body, /"method":"POST"/)
    assert.match(result.body, /"url":"\/api\/echo\?q=hello%20world"/)
    assert.match(result.body, /"body":"payload"/)
    assert.match(result.body, /"host":"127.0.0.1:8443"/)
    assert.ok(result.body.endsWith('data: done\n\n'))
    assert.equal((await get(5193, '/apian')).body, 'safe')
    await new Promise(resolve => backend.close(resolve))
    assert.equal((await get(5193, '/api/health')).status, 502)
    await assert.rejects(createUiServer({ dist: root, apiPort: '80/evil' }), /port/i)
  } finally {
    if (server) await new Promise(resolve => server.close(resolve))
    if (backend.listening) await new Promise(resolve => backend.close(resolve))
    await rm(root, { recursive: true, force: true })
  }
})
