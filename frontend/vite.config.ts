import { defaultAllowedOrigins, defineConfig, type ProxyOptions } from 'vite'

const apiTarget = 'http://127.0.0.1:' + (process.env.NIUMA_PORT || 1332)
const apiProxy: ProxyOptions = {
  target: apiTarget,
  bypass(req, res) {
    if (req.method !== 'OPTIONS' || !res) return
    // Vite has already applied its CORS headers and host validation. Only
    // native DAV discovery needs the API's full OPTIONS response.
    const preflight = req.headers.origin && req.headers['access-control-request-method']
    if (!preflight && /^\/(?:api\/caldav(?:[/?]|$)|\.well-known\/caldav(?:[?]|$))/.test(req.url || '')) return
    res.writeHead(204, { 'Content-Length': '0' }).end()
    return req.url
  },
  configure(proxy) {
    // Vite logs the upstream request URL on proxy errors.
    proxy.on('error', (_error, req) => {
      if (/^\/api\/(?:caldav|phone-calendar)(?:[/?]|$)/.test(req.url || '')) req.url = '/api/calendar/redacted'
    })
  },
}

export default defineConfig({
  build: { rollupOptions: { input: { app: 'index.html', admin: 'admin.html', calendarSubscribe: 'calendar-subscribe.html' } } },
  server: {
    port: Number(process.env.NIUMA_WEB_PORT || 1331),
    strictPort: true,
    cors: { origin: defaultAllowedOrigins, preflightContinue: true },
    proxy: { '/.well-known/caldav': apiProxy, '/api': apiProxy },
  },
})
