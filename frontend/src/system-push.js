import { api, session } from './team-store.js';
import { createScheduleEditor } from './push-schedule.js';

export function browserSupport(env = globalThis) {
  const ua = env.navigator?.userAgent || '';
  const ios = /iPad|iPhone|iPod/.test(ua) || /Macintosh/.test(ua) && env.navigator?.maxTouchPoints > 1;
  const platform = ios ? 'iOS' : /Android/.test(ua) ? 'Android' : /Macintosh|Mac OS X/.test(ua) ? 'macOS' : /Windows/.test(ua) ? 'Windows' : '桌面';
  const browser = /Edg\//.test(ua) ? 'Edge' : /Firefox|FxiOS/.test(ua) ? 'Firefox' : /Chrome|CriOS/.test(ua) ? 'Chrome' : /Safari/.test(ua) ? 'Safari' : '浏览器';
  const permission = env.Notification?.permission || 'unavailable';
  let help = '';
  if (!env.isSecureContext) help = '请通过本站的 HTTPS 地址打开；本机开发可使用 localhost。';
  else if (ios && !(env.navigator.standalone || env.matchMedia?.('(display-mode: standalone)').matches))
    help = '请在 iOS 或 iPadOS 16.4 及以上版本中，通过分享菜单添加到主屏幕，再从主屏幕图标打开。';
  else if (!env.navigator?.serviceWorker || !env.PushManager || !env.Notification)
    help = ios ? '请升级至 iOS 或 iPadOS 16.4 及以上版本，再从主屏幕打开。' : platform === 'Android' ? '请在支持推送的 Android 浏览器中打开，例如 Chrome 或 Firefox。' : '请使用支持 Web Push 的浏览器，例如新版 Chrome、Edge、Firefox 或 Safari。';
  else if (permission === 'denied')
    help = ios ? '请在系统「设置 → 通知」中允许牛马管理器发送通知，再返回检查。' : '请在浏览器的本站权限中将「通知」改为允许，再返回检查。';
  return { label: browser + ' · ' + platform, platform, permission, help };
}

const stages = {
  queued: '已排队，正在等待发送。', sending: '正在发送至推送服务。', accepted: '推送服务已接收，正在等待本机回执。',
  displayed: '本机系统已接受提醒。若未看到横幅，请检查系统通知和专注模式。', failed: '发送失败，请检查网络和本机连接后重试。',
  unconfirmed: '推送服务已接收，未收到本机回执。请检查系统通知和勿扰设置，再发送测试。',
};
const permissions = { granted: '已允许', denied: '已拒绝', default: '尚未授权', unavailable: '当前不可用' };

async function readSettings(owner) {
  const result = await api('/api/push/settings?owner=' + encodeURIComponent(owner));
  if (result.owner !== owner) throw Object.assign(new Error('账号已切换，请刷新页面。'), { status: 409 });
  return result;
}

async function hashEndpoint(subscription) {
  if (!subscription) return null;
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(subscription.endpoint));
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
}

function deviceConnected(data, subscription, endpointHash) {
  if (!subscription || !endpointHash || globalThis.Notification?.permission !== 'granted' || data?.service !== 'ready') return false;
  const key = applicationKey(subscription);
  return (!key || key === data.publicKey) && data.devices.some(device => device.current && device.endpointHash === endpointHash);
}

export async function readDeviceReminder(owner) {
  try {
    if (globalThis.Notification?.permission !== 'granted') return false;
    const registration = await globalThis.navigator?.serviceWorker?.getRegistration('/');
    const subscription = await registration?.pushManager?.getSubscription();
    if (!subscription || session.user?.id !== owner) return false;
    const [data, hash] = await Promise.all([readSettings(owner), hashEndpoint(subscription)]);
    return deviceConnected(data, subscription, hash);
  } catch { return false; }
}

export function createPushPanel(host) {
  const esc = host.escapeHtml;
  let panel, owner, data, registration, subscription, endpointHash, busy, message, failure, revision = 0, timer, actionFocus, editor;
  let localMarkup, listMarkup, needsReload;
  const current = () => Boolean(panel?.isConnected && panel.closest('dialog')?.open && session.user?.id === owner);
  const button = (action, label, primary = false, device = '', accessible = '') =>
    `<button type="button" class="btn ${primary ? 'primary' : 'quiet'}" data-account-action="push-${action}" ${accessible ? `aria-label="${esc(accessible)}"` : ''} ${device ? `data-device="${esc(device)}"` : ''} ${busy ? 'disabled' : ''}>${label}</button>`;
  function paint() {
    if (!current()) return;
    const support = browserSupport();
    const here = data?.devices.find(item => item.current);
    const connected = deviceConnected(data, subscription, endpointHash);
    const available = data?.service === 'ready' && !support.help && registration;
    const guidance = [support.help, data?.service === 'unconfigured' ? '本站尚未配置推送服务，请联系管理员启用。' :
      data?.service === 'test_account_required' ? '此测试环境只对指定账号发送提醒，请联系测试负责人开通。' : ''].filter(Boolean);
    if (data?.expired) guidance.push('本机订阅已失效，请重新开启本机提醒。');
    else if (here && !connected && available) guidance.push('本机的浏览器订阅已变化，请重新连接。');
    const controls = connected ? button('test', busy === 'test' ? '正在请求…' : '发送测试提醒') :
      available ? button('enable', busy === 'enable' ? '正在连接…' : here ? '重新连接本机' : '开启本机提醒', true) : '';
    const devices = data?.devices || [];
    const state = connected ? '已开启' : !data && !failure ? '检查中' : here && !available && !failure && !guidance.length ? '检查中' : '未开启';
    const local = `<div class="push-local-top"><div><h3>本机通知 <span class="push-connection" data-connected="${Boolean(connected)}">${state}</span></h3>
      <p class="push-permission">${esc(support.label)} · 浏览器权限${permissions[support.permission]}</p></div>${controls}</div>
      ${guidance.length ? `<p class="push-guidance">${esc(guidance.join(' '))}</p>` : ''}
      ${needsReload ? button('reload', '刷新页面') : guidance.length || failure || data && !available && !connected && !busy ? button('refresh', '重新检查') : ''}
      <p class="${failure ? 'error' : 'status-note'} push-feedback" role="status">${esc(message || (data?.test ? stages[data.test.state] : ''))}</p>`;
    const list = devices.length ? `<ul>${devices.map(device => `<li><div><strong>${esc(device.label)}</strong><small>${device.current ? '本机 · ' : ''}${esc(new Date(device.boundAt * 1000).toLocaleDateString('zh-CN'))} 连接 · ${esc(device.id.slice(-5))}</small></div>
      ${button('remove', device.current ? '关闭本机提醒' : '解绑', false, device.id, device.current ? '' : '解绑 ' + device.label + ' ' + device.id.slice(-5))}</li>`).join('')}</ul>` :
      `<p class="status-note">${data ? '此账号尚未连接设备。' : failure ? '设备列表暂不可用。' : '正在读取设备列表…'}</p>`;
    const focused = panel.contains(document.activeElement) ? document.activeElement : null;
    if (local !== localMarkup) {
      panel.querySelector('[data-push-local]').innerHTML = local;
      localMarkup = local;
    }
    if (list !== listMarkup) {
      panel.querySelector('[data-device-list]').innerHTML = list;
      listMarkup = list;
    }
    panel.querySelector('[data-device-count]').textContent = data ? String(devices.length) : '…';
    const form = panel.querySelector('[data-push-schedule]');
    const footer = panel.querySelector('[data-push-footer]');
    if (data?.reminderSchedule) {
      if (!editor) {
        editor = createScheduleEditor(form, footer, { icon: host.icon, owner, current: () => form.isConnected && current(),
          readLatest: () => readSettings(owner), accountChanged });
      }
      editor.accept(data.reminderSchedule);
    } else {
      form.hidden = footer.hidden = true;
      if (editor) form.replaceWith(form.cloneNode(false));
      editor = null;
    }
    if (focused?.isConnected && !focused.disabled) {
      actionFocus = null;
    } else if (actionFocus || focused?.dataset.accountAction) {
      const restore = actionFocus || focused.dataset;
      const buttons = [...panel.querySelectorAll('button[data-account-action]:not(:disabled)')];
      const replacement = buttons.find(el => el.dataset.accountAction === restore.accountAction && el.dataset.device === restore.device);
      if (replacement || !busy) {
        (replacement || panel.querySelector('[data-push-local] button:not(:disabled)') || panel.querySelector('summary'))?.focus({ preventScroll: true });
        actionFocus = null;
      }
    }
  }
  function accountChanged() {
    revision++;
    clearTimeout(timer);
    busy = '';
    data = registration = subscription = endpointHash = null;
    failure = needsReload = true;
    message = '账号或设备状态已变化，请刷新页面后重新打开作业提醒。';
    paint();
  }
  async function browserStep(operation) {
    let timeout;
    try {
      return await Promise.race([operation, new Promise((_, reject) => {
        timeout = setTimeout(() => reject(new Error('浏览器连接推送服务超时，请检查网络后重新检查。')), 12000);
      })]);
    } finally { clearTimeout(timeout); }
  }
  async function refresh(token, checkBrowser = true) {
    clearTimeout(timer);
    const result = await readSettings(owner);
    if (token !== revision || !current()) return;
    const previousDevice = data?.devices.find(item => item.current);
    data = result;
    needsReload = false;
    const here = data.devices.find(item => item.current);
    if (previousDevice && !here && !data.expired && !message) message = '本机已解绑。';
    if (checkBrowser && here && browserSupport().permission === 'denied') {
      await api('/api/push/unbind', { owner, deviceId: here.id });
      if (token !== revision || !current()) return;
      const updated = await readSettings(owner);
      if (token !== revision || !current()) return;
      data = updated;
      message = '通知权限已撤销，本机已解绑。';
    }
    paint();
    if (checkBrowser && data.service === 'ready' && !browserSupport().help) {
      await browserStep(navigator.serviceWorker.register('/push-worker.js', { scope: '/' }));
      const ready = await browserStep(navigator.serviceWorker.ready);
      if (token !== revision || !current()) return;
      registration = ready;
      // WebKit may wait indefinitely for its push daemon before first consent.
      const sub = Notification.permission === 'granted' ? await browserStep(ready.pushManager.getSubscription()) : null;
      const hash = await hashEndpoint(sub);
      if (token !== revision || !current()) return;
      subscription = sub;
      endpointHash = hash;
    }
    if (token !== revision || !current()) return;
    host.onDeviceReminderChange?.(deviceConnected(data, subscription, endpointHash));
    paint();
    if (['queued','sending','accepted'].includes(data.test?.state)) {
      timer = setTimeout(() => run('poll'), data.test.state === 'accepted' ? 4000 : 1500);
    }
  }
  async function run(action, deviceId) {
    if (!current() || busy) return;
    const token = ++revision, same = () => token === revision && current();
    const here = data?.devices.find(item => item.current);
    if (action !== 'poll') {
      const focused = document.activeElement;
      actionFocus = panel.contains(focused) && focused.dataset.accountAction ? { ...focused.dataset } : null;
      busy = action;
      message = '';
      failure = false;
      paint();
    }
    try {
      if (action === 'enable') {
        const permission = Notification.permission === 'granted' ? 'granted' : await Notification.requestPermission();
        if (!same()) return;
        if (permission !== 'granted') {
          message = permission === 'denied' ? '浏览器已拒绝本次请求。' : '尚未授权，可再次开启。';
        } else {
          let sub = await browserStep(registration.pushManager.getSubscription());
          if (!same()) return;
          if (sub && (!here || applicationKey(sub) !== data.publicKey)) {
            await browserStep(sub.unsubscribe());
            sub = null;
          }
          if (!same()) return;
          sub ||= await browserStep(registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes(data.publicKey) }));
          if (!same()) return;
          await api('/api/push/bind', { owner, label: browserSupport().label, publicKey: data.publicKey, subscription: sub.toJSON() });
          if (!same()) return;
          message = '本机已连接，可以发送测试提醒。';
        }
      } else if (action === 'remove') {
        await api('/api/push/unbind', { owner, deviceId });
        if (!same()) return;
        if (deviceId === here?.id) {
          const existing = await navigator.serviceWorker?.getRegistration('/');
          if (!same()) return;
          const sub = await existing?.pushManager?.getSubscription();
          if (!same()) return;
          if (sub && sub.endpoint === subscription?.endpoint) await sub.unsubscribe().catch(() => {});
          if (same()) existing?.active?.postMessage('clear-system-notifications');
        }
        if (!same()) return;
        message = '设备已解绑。';
      } else if (action === 'test' && here) {
        await api('/api/push/test', { owner, deviceId: here.id });
      }
      if (same()) await refresh(token, action !== 'poll');
    } catch (error) {
      if (same()) {
        failure = true;
        if (error.status === 409 && action === 'enable') {
          // A bind conflict can come from the subscription or a changed account.
          try {
            const latest = await readSettings(owner);
            if (!same()) return;
            data = latest;
          } catch {
            if (same()) accountChanged();
            return;
          }
        } else if (error.status === 401 || error.status === 409) {
          accountChanged();
          return;
        }
        message = error.name === 'NotAllowedError' ? '浏览器未允许通知，请检查站点和系统权限。' :
          ['AbortError','InvalidStateError','NotSupportedError','NetworkError'].includes(error.name) ?
            '浏览器未能连接推送服务，请检查网络、浏览器设置后重新检查。' : error.message || '无法读取提醒设置，请重新检查。';
      }
    } finally {
      if (same()) { busy = ''; paint(); }
    }
  }
  function close() {
    revision++;
    clearTimeout(timer);
    globalThis.window?.removeEventListener?.('focus', onFocus);
    panel = editor = actionFocus = null;
  }
  const onFocus = () => { if (!busy && current()) void run('refresh'); };
  function open() {
    close();
    owner = session.user?.id;
    if (!owner) return;
    data = registration = subscription = endpointHash = null;
    busy = message = localMarkup = listMarkup = '';
    failure = needsReload = false;
    host.openDialog(`<div class="push-modal" data-push-panel>
      <header class="dialog-header"><div><h2>作业提醒</h2><p>作业截止前，即使关闭网页也能收到系统通知。</p></div>
      <button type="button" class="icon-button" data-account-action="close" aria-label="关闭作业提醒">${host.icon('close')}</button></header>
      <div class="push-content"><section class="push-local" data-push-local></section>
      <form id="push-rules" data-push-schedule novalidate hidden></form>
      <details class="push-devices"><summary>已连接设备 <span data-device-count>…</span>${host.icon('chevron')}</summary><div data-device-list></div></details></div>
      <footer class="push-footer" data-push-footer hidden>
      <span data-save-note role="status" tabindex="-1"></span><button type="submit" class="btn primary" form="push-rules" disabled>保存提醒时间</button></footer></div>`);
    panel = document.querySelector('[data-push-panel]');
    window.addEventListener('focus', onFocus);
    void run('refresh');
  }
  function click(button) {
    if (button.dataset.accountAction === 'push-reload') {
      if (needsReload && current()) window.location.reload();
      return;
    }
    return run(button.dataset.accountAction.slice(5), button.dataset.device);
  }
  return { open, close, click };
}

function bytes(key) {
  return Uint8Array.from(atob(key.replace(/-/g, '+').replace(/_/g, '/')), letter => letter.charCodeAt(0));
}

function applicationKey(subscription) {
  const value = subscription?.options?.applicationServerKey;
  if (!value) return null;
  return btoa(String.fromCharCode(...new Uint8Array(value))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
