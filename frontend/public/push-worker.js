// No fetch handler or app-shell cache. Only user-authorized notifications use this worker.
const receipt = value => typeof value === 'string' && /^[A-Za-z0-9_-]{24}$/.test(value);
const tagPrefix = 'niuma-push-';
let pending = Promise.resolve();

function inOrder(work) {
  pending = pending.catch(() => {}).then(work);
  return pending;
}

async function post(path, body) {
  return fetch('/api/push/' + path, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
}

// Persist only opaque IDs, across worker restarts, so a lost acknowledgement can
// be repeated even if the user has already dismissed the system notification.
async function shownReceipts(id) {
  const prefix = 'niuma-push-shown-';
  const day = Math.floor(Date.now() / 86400000);
  const key = new URL('/.push-receipts/' + id, self.location.origin).href;
  // A 30-day date-only reminder can stay valid until the end of its due day.
  const expired = (await caches.keys()).filter(name => name.startsWith(prefix) && Number(name.slice(prefix.length)) < day - 31);
  await Promise.all(expired.map(name => caches.delete(name)));
  const seen = Boolean(await caches.match(key));
  return { seen, save: async () => (await caches.open(prefix + day)).put(key, new Response('1')) };
}

self.addEventListener('push', event => {
  let id;
  try { id = event.data?.json()?.id; } catch { return; }
  if (!receipt(id)) return;
  event.waitUntil(inOrder(async () => {
    const history = await shownReceipts(id).catch(() => null);
    const visible = await self.registration.getNotifications?.({ tag: tagPrefix + id }).catch(() => []);
    if (history?.seen || visible?.length) {
      await post('receive', { id, stage: 'displayed' });
      return;
    }
    const response = await post('receive', { id, stage: 'show' });
    if (response.status !== 200) return;
    const content = await response.json();
    await self.registration.showNotification(content.title, {
      body: content.body, tag: tagPrefix + id, data: { id }, icon: '/push-icon-192.png',
    });
    await history?.save().catch(() => {});
    await post('receive', { id, stage: 'displayed' });
  }));
});

self.addEventListener('notificationclick', event => {
  const id = event.notification.data?.id;
  event.notification.close();
  if (receipt(id)) event.waitUntil(self.clients.openWindow('/?reminder=' + id));
});

self.addEventListener('message', event => {
  if (event.data !== 'clear-system-notifications') return;
  event.waitUntil(inOrder(async () => {
    for (const item of (await self.registration.getNotifications?.()) || []) {
      if (item.tag.startsWith(tagPrefix)) item.close();
    }
  }));
});

self.addEventListener('pushsubscriptionchange', event => {
  const old = event.oldSubscription;
  if (!old?.options.applicationServerKey) return;
  event.waitUntil((async () => {
    const next = event.newSubscription || await self.registration.pushManager.subscribe(old.options);
    const key = btoa(String.fromCharCode(...new Uint8Array(old.options.applicationServerKey)))
      .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    await post('renew', { oldEndpoint: old.endpoint, publicKey: key, subscription: next.toJSON() });
  })());
});
