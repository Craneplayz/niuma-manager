import type { IncomingMessage } from 'node:http'
import cors from 'cors'
import { defaultAllowedOrigins, defineConfig, type PreviewServer, type ViteDevServer } from 'vite'

const apiTarget = 'http://127.0.0.1:' + (process.env.NIUMA_PORT || 1332)

function calendarCors(server: ViteDevServer | PreviewServer) {
  const dev = 'watcher' in server
  const handleCors = cors<IncomingMessage>((req, done) => {
    const preflight = req.headers.origin && req.headers['access-control-request-method']
    const davOptions = req.method === 'OPTIONS' && !preflight
      && /^\/(?:api\/caldav(?:[/?]|$)|\.well-known\/caldav(?:[?]|$))/.test(req.url || '')
    // Native clients read the API's DAV header before offering an account.
    done(null, { origin: defaultAllowedOrigins, preflightContinue: davOptions })
  })
  server.middlewares.use((req, res, next) => {
    // Leave invalid development request targets to Vite's own validator.
    if (dev && req.url?.includes('#')) return next()
    handleCors(req, res, next)
  })
}

export default defineConfig({
  plugins: [{ name: 'caldav-options', configureServer: calendarCors, configurePreviewServer: calendarCors }],
  build: { rollupOptions: { input: { app: 'index.html', admin: 'admin.html', calendarSubscribe: 'calendar-subscribe.html' } } },
  server: {
    cors: false,
    port: Number(process.env.NIUMA_WEB_PORT || 1331),
    strictPort: true,
    proxy: {
      '/.well-known/caldav': apiTarget,
      '/api': {
        target: apiTarget,
        configure(proxy) {
          // Vite includes req.url in upstream connection errors.
          proxy.on('error', (_error, req) => {
            if (/^\/api\/(?:caldav|phone-calendar)(?:[/?]|$)/.test(req.url || '')) req.url = '/api/calendar/redacted'
          })
        },
      },
    },
  },
})
