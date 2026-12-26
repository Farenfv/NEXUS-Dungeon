// Dependency-free production UI server. Only this UI may be LAN-facing.
import http from 'node:http'
import { isIP } from 'node:net'
import { createReadStream } from 'node:fs'
import { realpath, stat } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const mime = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.png': 'image/png', '.ico': 'image/x-icon', '.json': 'application/json', '.woff2': 'font/woff2' }
const privateAddress = value => {
  const ip = value.toLowerCase().replace(/^::ffff:/, '')
  if (ip === '::1') return true
  if (isIP(ip) === 6) return /^(fc|fd|fe[89ab])/.test(ip)
  if (isIP(ip) !== 4) return false
  const [a, b] = ip.split('.').map(Number)
  return a === 127 || a === 10 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31) || (a === 169 && b === 254)
}
const safeHost = value => {
  try {
    const url = new URL('http://' + value)
    const host = url.hostname.replace(/^\[|\]$/g, '')
    return url.host === value.toLowerCase() && (host === 'localhost' || privateAddress(host))
  } catch { return false }
}
const reply = (res, code, body) => { res.writeHead(code, { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' }); res.end(body) }
const portNumber = value => {
  if (!/^\d+$/.test(String(value)) || Number(value) < 1 || Number(value) > 65535) throw new Error('Invalid port')
  return Number(value)
}
const inside = (root, file) => { const rel = path.relative(root, file); return rel !== '..' && !rel.startsWith(`..${path.sep}`) && !path.isAbsolute(rel) }
const cleanHeaders = headers => {
  const out = { ...headers }
  const names = String(headers.connection ?? '').toLowerCase().split(',').map(s => s.trim())
  for (const key of [...names, 'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'te', 'trailer', 'transfer-encoding', 'upgrade', 'forwarded', 'x-forwarded-host', 'x-forwarded-for', 'x-forwarded-proto']) delete out[key]
  return out
}

export async function createUiServer({ dist, apiPort = 8420 } = {}) {
  apiPort = portNumber(apiPort)
  const root = await realpath(dist ?? fileURLToPath(new URL('../dist', import.meta.url)))
  if (!(await stat(path.join(root, 'index.html'))).isFile()) throw new Error('Build frontend/dist first')
  const apiOrigin = `http://127.0.0.1:${apiPort}`
  return http.createServer(async (req, res) => {
    if (!privateAddress(req.socket.remoteAddress ?? '') || !safeHost(req.headers.host ?? '')) return reply(res, 421, 'Private LAN or loopback hosts only')
    if (req.headers.origin && req.headers.origin !== `http://${req.headers.host}`) return reply(res, 403, 'Cross-origin requests are not allowed')
    // Validate raw target BEFORE URL normalization, including NTFS streams.
    let pathname
    try {
      const raw = (req.url ?? '/').split('?')[0]
      if (!raw.startsWith('/') || raw.startsWith('//') || /%2f|%5c/i.test(raw)) throw new Error()
      pathname = decodeURIComponent(raw)
      if (/[\\:%\x00-\x1f\x7f]/.test(pathname) || pathname.split('/').some(s => s.startsWith('.') || /[. ]$/.test(s))) throw new Error()
    } catch { return reply(res, 400, 'Unsafe path') }
    if (pathname === '/api' || pathname.startsWith('/api/')) {
      const headers = cleanHeaders(req.headers)
      headers.host = `127.0.0.1:${apiPort}`
      const upstream = http.request({ hostname: '127.0.0.1', port: apiPort, path: req.url, method: req.method, headers }, incoming => {
        res.writeHead(incoming.statusCode, cleanHeaders(incoming.headers))
        res.flushHeaders()
        incoming.on('error', () => res.destroy())
        incoming.pipe(res)
      })
      upstream.setTimeout(120_000, () => upstream.destroy(new Error('Upstream idle timeout')))
      upstream.on('error', () => { if (res.headersSent) res.destroy(); else reply(res, 502, 'Loopback backend unavailable') })
      req.on('aborted', () => upstream.destroy())
      res.on('close', () => upstream.destroy())
      req.pipe(upstream)
      return
    }
    if (pathname === '/__nexus_ui_health') {
      res.writeHead(200, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' })
      res.end(JSON.stringify({ service: 'nexus-production-ui', pid: process.pid, dist: root, apiOrigin }))
      return
    }
    if (!['GET', 'HEAD'].includes(req.method)) return reply(res, 405, 'Method not allowed')
    try {
      let file = path.join(root, decodeURIComponent(pathname))
      try { if (!(await stat(file)).isFile()) file = path.join(root, 'index.html') } catch {
        if (path.extname(pathname)) return reply(res, 404, 'Not found')
        file = path.join(root, 'index.html')
      }
      file = await realpath(file)
      if (!inside(root, file)) return reply(res, 403, 'Outside UI root')
      const info = await stat(file)
      res.writeHead(200, { 'Content-Type': mime[path.extname(file)] ?? 'application/octet-stream', 'Content-Length': info.size, 'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff' })
      if (req.method === 'HEAD') res.end()
      else createReadStream(file).on('error', () => res.destroy()).pipe(res)
    } catch { reply(res, 400, 'Bad request') }
  })
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const server = await createUiServer({ apiPort: process.env.NEXUS_API_PORT ?? 8420 })
  const host = process.env.NEXUS_UI_HOST ?? '0.0.0.0'
  if (!['0.0.0.0', '127.0.0.1'].includes(host)) throw new Error('UI host must be 0.0.0.0 or 127.0.0.1')
  const port = portNumber(process.env.NEXUS_UI_PORT ?? 5173)
  server.on('error', error => { console.error(error.message); process.exitCode = 1 })
  server.listen(port, host, () => console.log(`NEXUS production UI on http://${host}:${port}`))
  // Launcher sends Ctrl+Break to its own process group; close cleanly.
  const shutdown = signal => {
    console.log(`NEXUS production UI stopping (${signal})`)
    server.close(() => process.exit(0))
    server.closeAllConnections?.()
    setTimeout(() => process.exit(0), 3000).unref()
  }
  for (const signal of ['SIGINT', 'SIGTERM', 'SIGBREAK']) process.on(signal, () => shutdown(signal))
}
