import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

globalThis.window = new EventTarget();
const { browserSupport, createPushPanel } = await import('../src/system-push.js');
const { session } = await import('../src/team-store.js');
const settings = JSON.parse(readFileSync(new URL('../../contracts/examples/system-push.json', import.meta.url)));

test('permissions and platform prerequisites are independent', () => {
  const env = {
    isSecureContext: true, Notification: { permission: 'default' }, PushManager: {},
    navigator: { serviceWorker: {}, userAgent: 'Mozilla Android Chrome/1' }, matchMedia: () => ({ matches: false }),
  };
  assert.equal(browserSupport(env).label, 'Chrome · Android');
  assert.equal(browserSupport(env).help, '');
  assert.match(browserSupport({ ...env, isSecureContext: false }).help, /HTTPS/);
  assert.match(browserSupport({ ...env, Notification: { permission: 'denied' } }).help, /权限/);
  env.navigator.userAgent = 'iPhone Safari/1';
  assert.match(browserSupport(env).help, /16.4.*主屏幕/);
  env.navigator.standalone = true;
  assert.equal(browserSupport(env).help, '');
  assert.match(browserSupport({ ...env, PushManager: null }).help, /升级/);
});

test('a real initial focus outside the panel renders shared settings; pre-consent avoids the native push daemon', async t => {
  session.user = { id: settings.owner };
  const panel = { isConnected: true, closest: () => ({open: true}), contains: () => false, innerHTML: '' };
  let subscriptionReads = 0;
  const registration = { pushManager: { getSubscription() { subscriptionReads++; } } };
  let path;
  t.mock.method(globalThis, 'fetch', async value => {
    path = value;
    return { ok: true, json: async () => ({...settings, devices: [], test: null}) };
  });
  const globals = {
    document: { activeElement: {dataset:{}}, querySelector: () => panel },
    navigator: { userAgent: 'Chrome/1', serviceWorker: { register: async () => registration, ready: Promise.resolve(registration) } },
    isSecureContext: true, PushManager: {}, Notification: {permission:'default'},
  };
  for (const [key, value] of Object.entries(globals)) {
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { value, configurable:true });
    t.after(() => descriptor ? Object.defineProperty(globalThis,key,descriptor) : delete globalThis[key]);
  }
  const ui = createPushPanel({escapeHtml: String, openDialog() {}, icon: () => ''});
  t.after(() => { ui.close(); session.user = null; });
  ui.open();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(path, '/api/push/settings?owner=' + settings.owner);
  assert.match(panel.innerHTML, /开启本机提醒/);
  assert.match(panel.innerHTML, /此账号尚未连接设备/);
  assert.match(panel.innerHTML, /尚未决定/);
  assert.equal(subscriptionReads, 0);
});

test('a long reminder window preserves a dismissed receipt after an offline worker restart', async () => {
  const script = readFileSync(new URL('../public/push-worker.js', import.meta.url), 'utf8');
  const buckets = new Map(), stages = [], notifications = [];
  let visible = [], loseAck = true, day = 21000;
  const worker = () => {
    const listeners = {};
    const self = { location: new URL('https://example.test/'), addEventListener(name, func) { listeners[name] = func; },
      registration: { getNotifications: async () => visible, showNotification: async (title, content) => {
        notifications.push({title,content}); visible = [{ tag: content.tag }];
      } } };
    const caches = { keys: async () => [...buckets.keys()], match: async key => [...buckets.values()].some(bucket => bucket.has(key)), open: async name => {
      if (!buckets.has(name)) buckets.set(name,new Map());
      const bucket = buckets.get(name);
      return { match: async key => bucket.get(key), put: async (key,v) => bucket.set(key,v) };
    }, delete: async name => buckets.delete(name) };
    vm.runInNewContext(script,{ self, caches, URL, Response, Date: { now: () => day * 86400000 }, fetch: async (_, options) => {
      const {stage} = JSON.parse(options.body);
      stages.push(stage);
      if (stage === 'show') return Response.json({title:'作业提醒',body:'今天截止'});
      if (loseAck) throw new TypeError('offline');
      return new Response(null,{status:204});
    } });
    return () => {
      let done;
      listeners.push({data:{json:() => ({id:'a'.repeat(24)})}, waitUntil: value => { done = value; }});
      return done;
    };
  };
  await assert.rejects(worker()(), /offline/);
  loseAck = false;
  visible = [];
  day += 30;
  buckets.set('niuma-push-shown-' + (day - 32), new Map());
  await worker()();
  assert.deepEqual(stages,['show','displayed','displayed']);
  assert.equal(notifications.length,1);
  assert.equal(buckets.has('niuma-push-shown-' + (day - 32)), false);
});
