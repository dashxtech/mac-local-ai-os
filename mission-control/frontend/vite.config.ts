import { createLogger, defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// The live telemetry socket drops whenever the page reloads or the backend
// restarts; the browser reconnects by itself, so those proxy errors are noise.
const logger = createLogger()
const quiet = /ws proxy (socket )?error[\s\S]*(ECONNRESET|EPIPE|ECONNREFUSED|ECONNABORTED)/
for (const level of ['error', 'warn'] as const) {
  const log = logger[level]
  logger[level] = (msg, options) => { if (!quiet.test(msg)) log(msg, options) }
}

export default defineConfig({
  customLogger: logger,
  plugins: [react(), tailwindcss()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8090',
        changeOrigin: true,
      },
      '/ws': {
        target: 'ws://127.0.0.1:8090',
        ws: true,
      },
    },
  },
})
