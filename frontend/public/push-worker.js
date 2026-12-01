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

self.addEventListener('push', event => {
  let id;
  try { id = event.data?.json()?.id; } catch { return; }
  if (!receipt(id)) return;
  event.waitUntil(inOrder(async () => {
    const response = await post('receive', { id, stage: 'show' });
    if (response.status !== 200) return;
    const content = await response.json();
    await self.registration.showNotification(content.title, {
      body: content.body, tag: tagPrefix + id, data: { id }, icon: '/push-icon-192.png',
    });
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
    for (const item of await self.registration.getNotifications()) {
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
