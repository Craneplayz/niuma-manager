import assert from 'node:assert/strict'
import { once } from 'node:events'
import { createServer } from 'node:http'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer as createViteServer } from 'vite'

async function listen(server, t) {
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  t.after(() => new Promise(resolve => server.close(resolve)))
  return 'http://127.0.0.1:' + server.address().port
}

test('Vite forwards CalDAV capability queries and handles browser preflights', async t => {
  const upstream = []
  const api = await listen(createServer((req, res) => {
    upstream.push([req.method, req.url])
    res.writeHead(200, { DAV: '1, calendar-access, sync-collection' }).end()
  }), t)
  const vite = await createViteServer({
    root: fileURLToPath(new URL('../', import.meta.url)),
    configLoader: 'runner',
    cacheDir: '.vite/phone-calendar-proxy',
    logLevel: 'silent',
    server: { middlewareMode: true, hmr: false, proxy: { '/api': { target: api }, '/.well-known/caldav': { target: api } } },
    optimizeDeps: { noDiscovery: true, include: [] },
  })
  t.after(() => vite.close())
  const web = await listen(createServer(vite.middlewares), t)
  const path = '/api/caldav/principal/'
  const options = (url, headers) => fetch(web + url, { method: 'OPTIONS', headers })

  for (const headers of [{}, { Origin: web }]) {
    const reply = await options(path, headers)
    assert.equal(reply.status, 200)
    assert.match(reply.headers.get('DAV'), /calendar-access/)
  }
  for (const origin of [web, 'https://example.test']) {
    const preflight = await options(path, { Origin: origin, 'Access-Control-Request-Method': 'PROPFIND' })
    assert.equal(preflight.status, 204)
    assert.equal(preflight.headers.get('Access-Control-Allow-Origin'), origin === web ? web : null)
  }
  assert.equal((await options('/api/health')).status, 204)
  const discovery = '/.well-known/caldav'
  assert.match((await options(discovery)).headers.get('DAV'), /calendar-access/)
  assert.equal((await options(discovery, { Origin: web, 'Access-Control-Request-Method': 'PROPFIND' })).status, 204)
  assert.deepEqual(upstream, [['OPTIONS', path], ['OPTIONS', path], ['OPTIONS', discovery]])
})
