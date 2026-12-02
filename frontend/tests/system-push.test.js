import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

globalThis.window = new EventTarget();
const { browserSupport } = await import('../src/system-push.js');
const { exampleSchedule } = await import('../src/push-schedule.js');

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

test('the reminder preview uses Beijing dates across years and separate date-only times', () => {
  const now = Date.parse('2026-12-31T16:01:00Z'); // Friday morning in Beijing
  assert.deepEqual(exampleSchedule('timed', [4320, 300], '09:00', now), {
    deadline: '1 月 1 日 18:00', reminders: ['12 月 29 日 18:00', '1 月 1 日 13:00'],
  });
  assert.deepEqual(exampleSchedule('date', [3, 0], '07:45', now), {
    deadline: '1 月 1 日', reminders: ['12 月 29 日 07:45', '1 月 1 日 07:45'],
  });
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
