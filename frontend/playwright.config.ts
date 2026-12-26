import { mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig, devices } from '@playwright/test'

// Browser tests run against an isolated copy of the app: a throwaway database
// in the temp folder, the deterministic fake model (no Ollama/GPU needed), and
// separate ports, so they never touch your real stories or a running instance.
const API_PORT = Number(process.env.NEXUS_E2E_API_PORT ?? 8431)
const UI_PORT = Number(process.env.NEXUS_E2E_UI_PORT ?? 5181)
if (![API_PORT, UI_PORT].every((port) => Number.isInteger(port) && port >= 1024 && port <= 65535) || API_PORT === UI_PORT || [API_PORT, UI_PORT].some((port) => port === 5173 || port === 8420)) {
  throw new Error('E2E ports must be distinct unprivileged test ports, not production 5173/8420.')
}
// The config is evaluated by the runner and by workers: create the temp dir once.
process.env.NEXUS_E2E_DIR ??= mkdtempSync(join(tmpdir(), 'nexus-e2e-'))
const dataDir = process.env.NEXUS_E2E_DIR
const here = fileURLToPath(new URL('.', import.meta.url))
const backend = resolve(here, '..', 'backend')
const python = resolve(backend, 'venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')

export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1, // one shared test database
  reporter: [['list']],
  outputDir: './e2e-results',
  use: {
    baseURL: `http://127.0.0.1:${UI_PORT}`,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    viewport: { width: 1400, height: 900 },
    acceptDownloads: true,
  },
  // Uses the installed Google Chrome (no browser download). Set PW_CHANNEL=chromium
  // to use Playwright's bundled Chromium instead (`npx playwright install chromium`).
  projects: [
    {
      name: 'chrome',
      use: {
        ...devices['Desktop Chrome'],
        viewport: { width: 1400, height: 900 },
        channel: process.env.PW_CHANNEL === 'chromium' ? undefined : (process.env.PW_CHANNEL ?? 'chrome'),
      },
    },
  ],
  webServer: [
    {
      command: `"${python}" -E -m uvicorn tests.e2e_server:app --host 127.0.0.1 --port ${API_PORT}`,
      cwd: backend,
      url: `http://127.0.0.1:${API_PORT}/api/health`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: {
        NEXUS_DB_PATH: join(dataDir, 'e2e.db'),
        NEXUS_E2E_DIR: dataDir,
        NEXUS_FAKE_MODEL: '1',
        NEXUS_FAKE_DELAY: '0.1',
        NEXUS_NO_AUTO_BACKUP: '1',
        NEXUS_FAKE_DISCOVER: '1',
      },
    },
    {
      command: `npx vite --port ${UI_PORT}`,
      url: `http://127.0.0.1:${UI_PORT}`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: { NEXUS_API_PORT: String(API_PORT), NEXUS_UI_PORT: String(UI_PORT), NEXUS_UI_HOST: '127.0.0.1' },
    },
  ],
})
