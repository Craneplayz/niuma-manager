import { api, session } from './team-store.js';

const units = [[1440, '天'], [60, '小时'], [1, '分钟']];
const dayLabel = days => days === 0 ? '当天' : `提前 ${days} 天`;

function splitMinutes(minutes) {
  const [factor, unit] = units.find(([size]) => minutes % size === 0);
  return { amount: minutes / factor, factor, unit };
}

export function scheduleSummary(rules, esc) {
  const timed = rules.timedMinutes.map(value => {
    const { amount, unit } = splitMinutes(value);
    return `提前 ${amount} ${unit}`;
  });
  const dates = rules.dateDays.map(dayLabel);
  const clock = `<span class="push-schedule-clock">${esc(rules.dateTime)}（北京时间）</span>`;
  return `<dl class="push-schedule-summary"><dt>有截止时刻</dt><dd>${esc(timed.join('、') || '已关闭')}</dd>
    <dt>仅有截止日期</dt><dd>${dates.length ? esc(dates.join('、')) + ' ' + clock : '已关闭'}</dd></dl>`;
}

export function editSchedule(host, owner, initial, done) {
  const { icon, escapeHtml: esc } = host;
  const group = (name, title, help) => `<fieldset class="push-rule-group" data-group="${name}"><legend>${title}</legend>
    <p class="status-note">${help}</p>
    <div data-rows></div><p class="status-note" data-empty hidden>未设置提醒。</p>
    <button type="button" class="btn quiet push-rule-add" data-add>${icon('plus')}添加提醒</button>
    ${name === 'date' ? `<label class="push-rule-clock">提醒时刻（北京时间）<input type="time" name="dateTime" required value="${esc(initial.dateTime)}"></label>` : ''}
    </fieldset>`;
  host.openDialog(`<header class="dialog-header"><h2 tabindex="-1" data-editor-title>默认提醒时间</h2><button type="button" class="icon-button" data-account-action="close" aria-label="关闭">${icon('close')}</button></header>
    <form data-push-schedule><p class="status-note push-rule-intro">对本账号所有已连接设备生效。每类最多 5 次，最早可提前 30 天。</p>
    ${group('timed', '有截止时刻的作业', '按截止时刻倒推，每个时间各提醒一次。')}
    ${group('date', '仅有截止日期的作业', '按日历日期提醒，填 0 表示截止当天。')}
    <p class="error" role="alert" data-schedule-error></p>
    <div class="dialog-actions"><button type="button" class="btn quiet" data-back>取消</button>
    <button type="submit" class="btn primary">保存提醒时间</button></div></form>`);
  const form = document.querySelector('[data-push-schedule]');
  const current = () => form.isConnected && form.closest('dialog')?.open && session.user?.id === owner;
  const groups = [...form.querySelectorAll('[data-group]')];
  const clock = form.elements.dateTime;
  const errorBox = form.querySelector('[role=alert]');
  const back = form.querySelector('[data-back]');
  const save = form.querySelector('[type=submit]');

  function syncGroup(section) {
    const timed = section.dataset.group === 'timed';
    const rows = section.querySelectorAll('[data-row]');
    section.querySelector('[data-empty]').hidden = Boolean(rows.length);
    section.querySelector('[data-add]').disabled = rows.length >= 5;
    if (!timed) {
      clock.disabled = !rows.length;
      clock.closest('label').hidden = clock.disabled;
    }
    rows.forEach((row, i) => {
      const label = (timed ? '有时刻' : '仅日期') + `提醒 ${i+1}`;
      const factor = Number(row.querySelector('select')?.value || 1440);
      const input = row.querySelector('input');
      input.max = String(30 * 1440 / factor);
      input.setAttribute('aria-label', label + '的提前量');
      row.querySelector('select')?.setAttribute('aria-label', label + '的单位');
      row.querySelector('button').setAttribute('aria-label', '移除' + label);
    });
  }

  function addRow(section, value) {
    const timed = section.dataset.group === 'timed';
    const { factor, amount } = timed ? splitMinutes(value ?? 1440) : { amount: value };
    const options = units.map(([size, unit]) => `<option value="${size}" ${size === factor ? 'selected' : ''}>${unit}</option>`).join('');
    section.querySelector('[data-rows]').insertAdjacentHTML('beforeend', `<div class="push-rule-row" data-row>
      <span>提前</span><input type="number" inputmode="numeric" required step="1" min="${timed ? 1 : 0}" value="${value == null ? '' : Number(amount)}">
      ${timed ? `<select>${options}</select>` : '<span>天</span>'}
      <button type="button" class="icon-button" data-remove>${icon('trash')}</button></div>`);
  }
  for (const section of groups) {
    const values = section.dataset.group === 'timed' ? initial.timedMinutes : initial.dateDays;
    values.forEach(value => addRow(section, value));
    syncGroup(section);
    section.addEventListener('change', () => syncGroup(section));
    section.addEventListener('click', event => {
      const button = event.target.closest('button');
      if (!button || section.disabled) return;
      if (button.hasAttribute('data-add')) {
        addRow(section);
        syncGroup(section);
        section.querySelector('[data-row]:last-child input').focus();
      } else if (button.hasAttribute('data-remove')) {
        const row = button.closest('[data-row]');
        const next = row.nextElementSibling || row.previousElementSibling;
        row.remove();
        syncGroup(section);
        (next?.querySelector('input') || section.querySelector('[data-add]')).focus();
      }
    });
  }
  form.closest('dialog').querySelector('[data-editor-title]').focus({ preventScroll: true });
  back.addEventListener('click', () => { if (current()) done(false); });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    event.stopPropagation();
    if (!current() || save.disabled) return;
    errorBox.textContent = '';
    const changes = { owner, version: initial.version, dateTime: clock.value || initial.dateTime };
    for (const section of groups) {
      const timed = section.dataset.group === 'timed';
      const values = [...section.querySelectorAll('[data-row]')].map(row =>
        row.querySelector('input').valueAsNumber * Number(row.querySelector('select')?.value || 1));
      if (new Set(values).size !== values.length) {
        errorBox.textContent = (timed ? '有截止时刻' : '仅有截止日期') + '的作业有重复的提醒时间，请修改或移除。';
        return;
      }
      changes[timed ? 'timedMinutes' : 'dateDays'] = values;
    }
    groups.forEach(section => { section.disabled = true; });
    save.disabled = back.disabled = true;
    save.textContent = '正在保存…';
    try {
      await api('/api/push/schedule', changes);
      if (current()) done(true);
    } catch (error) {
      if (!current()) return;
      const stale = [401, 409, 412].includes(error.status);
      errorBox.textContent = error.message || '保存失败，请重试。';
      groups.forEach(section => { section.disabled = stale; });
      save.disabled = stale;
      back.disabled = false;
      if (stale) back.textContent = '返回查看最新设置';
      save.textContent = '保存提醒时间';
      (stale ? back : save).focus();
    }
  });
}
