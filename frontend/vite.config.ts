import { defineConfig } from 'vite'

const apiTarget = 'http://127.0.0.1:' + (process.env.NIUMA_PORT || 1332)

export default defineConfig({
  build: { rollupOptions: { input: { app: 'index.html', admin: 'admin.html' } } },
  server: {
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
