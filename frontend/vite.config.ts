import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { defineConfig } from 'vite'

// NEXUS_API_PORT / NEXUS_UI_PORT let the browser tests run an isolated copy
// of the app (test database, fake model) next to the real one.
const apiPort = process.env.NEXUS_API_PORT ?? '8420'
const uiPort = Number(process.env.NEXUS_UI_PORT ?? 5173)

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    // Only the UI is LAN-facing. /api stays same-origin and is proxied to
    // the loopback-only backend; never expose Ollama or ComfyUI to the LAN.
    host: process.env.NEXUS_UI_HOST ?? '0.0.0.0',
    port: uiPort,
    strictPort: true,
    proxy: {
      '/api': `http://127.0.0.1:${apiPort}`,
    },
  },
})
