import { api } from './team-store.js';

const units = [[1440, '天'], [60, '小时'], [1, '分钟']];
const kinds = ['timed', 'date'];
const keys = { timed: 'timedMinutes', date: 'dateDays' };
const presets = { timed: [4320, 1440, 300, 60, 15], date: [7, 3, 1, 0] };
const maxRules = 5;
const maxDays = 30;
const descending = (a, b) => b - a;

function offsetLabel(kind, value) {
  if (kind === 'date') return value === 0 ? '截止当天' : `提前 ${value} 天`;
  const [factor, unit] = units.find(([size]) => value % size === 0);
  return `提前 ${value / factor} ${unit}`;
}

// Work in Beijing wall-clock components, independently of the browser's time zone.
export function exampleSchedule(kind, values, clock, now = Date.now()) {
  const dayMs = 86400000;
  const local = new Date(now + 8 * 3600000);
  const friday = (5 - local.getUTCDay() + 7) % 7 || (local.getUTCHours() >= 18 ? 7 : 0);
  const day = Date.UTC(local.getUTCFullYear(), local.getUTCMonth(), local.getUTCDate() + friday);
  const dateLabel = time => {
    const d = new Date(time);
    return `${d.getUTCMonth()+1} 月 ${d.getUTCDate()} 日`;
  };
  const timeLabel = time => new Date(time).toISOString().slice(11, 16);
  const timed = kind === 'timed';
  const due = day + 18 * 3600000;
  const reminders = values.map(value => {
    const at = timed ? due - value * 60000 : day - value * dayMs;
    return `${dateLabel(at)} ${timed ? timeLabel(at) : clock}`;
  });
  return { deadline: dateLabel(day) + (timed ? ' 18:00' : ''), reminders };
}

export function createScheduleEditor(form, footer, { icon, owner, current, readLatest, accountChanged }) {
  const group = kind => {
    const timed = kind === 'timed';
    return `<section id="push-${kind}-panel" role="tabpanel" aria-labelledby="push-${kind}-tab" data-kind="${kind}" ${timed ? '' : 'hidden'}>
      <fieldset class="push-options"><legend>${timed ? '截止前多久提醒？' : '哪几天提醒？'} <span>最多选 5 个</span></legend>
        <div class="push-choice-grid"><div data-choices></div>
        <button type="button" class="push-custom-toggle" data-toggle aria-expanded="false" aria-controls="push-${kind}-custom">${icon('plus')}<span>自定义时间</span></button></div>
        <div class="push-custom" id="push-${kind}-custom" data-custom hidden>
          <label>提前 <input type="number" inputmode="numeric" min="${timed ? 1 : 0}" step="1" aria-label="自定义提前量"></label>
          ${timed ? `<select aria-label="提前量单位">${units.map(([v, text]) => `<option value="${v}" ${v === 60 ? 'selected' : ''}>${text}</option>`).join('')}</select>` : '<span>天</span>'}
          <button class="btn" type="button" data-add>添加</button></div>
      </fieldset>
      ${timed ? '' : '<label class="push-time">提醒时刻（北京时间）<input type="time" name="dateTime"></label>'}
      <div class="push-example"><span class="push-example-icon">${icon('clock')}</span><div><p data-example-title></p><ul data-example-times aria-label="示例提醒时刻（北京时间）"></ul><p data-example-empty></p></div></div>
    </section>`;
  };
  form.innerHTML = `<div class="push-section-title"><h3>提醒时间</h3><span>适用于本账号所有设备</span></div>
    <div class="push-tabs" role="tablist" aria-label="作业截止类型">${kinds.map((kind, i) =>
      `<button type="button" role="tab" id="push-${kind}-tab" aria-controls="push-${kind}-panel" aria-selected="${!i}" tabindex="${i ? -1 : 0}" data-tab="${kind}">${i ? '只有截止日期' : '有截止时刻'}</button>`).join('')}</div>
    ${kinds.map(group).join('')}<div class="push-rule-error"><p class="error" role="alert"></p>
    <button type="button" class="btn quiet" data-reload hidden>载入最新设置</button></div>`;
  const panels = Object.fromEntries(kinds.map(k => [k, form.querySelector(`[data-kind="${k}"]`)]));
  const tabs = [...form.querySelectorAll('[role=tab]')];
  const clock = form.elements.dateTime;
  const save = footer.querySelector('[type=submit]');
  const note = footer.querySelector('[data-save-note]');
  const alert = form.querySelector('[role=alert]');
  const reload = form.querySelector('[data-reload]');
  let latestVersion = -1;
  let saved = null, saving = false, conflict = false, active = 'timed';
  const checked = kind => [...panels[kind].querySelectorAll('input[type=checkbox]:checked')].map(el => Number(el.value)).sort(descending);
  const pending = kind => {
    const custom = panels[kind].querySelector('[data-custom]');
    return !custom.hidden && (custom.querySelector('input').value !== '' || custom.querySelector('input').validity.badInput);
  };
  const focusLost = () => {
    const element = document.activeElement;
    return !element || element === document.body || element.matches(':disabled') || Boolean(element.closest('[hidden]'));
  };
  const conflictMessage = '另一台设备已修改提醒时间。载入最新设置会替换这里的修改。';
  const dirty = () => saved && (clock.value !== saved.dateTime || kinds.some(k =>
    pending(k) || checked(k).join() !== saved[keys[k]].join()));

  function customChoice(kind, values) {
    const custom = panels[kind].querySelector('[data-custom]');
    const input = custom.querySelector('input');
    const factor = Number(custom.querySelector('select')?.value || 1);
    const value = input.valueAsNumber * factor;
    const timed = kind === 'timed';
    let error = '';
    if (!Number.isInteger(input.valueAsNumber) || value < (timed ? 1 : 0) || value > maxDays * (timed ? 1440 : 1)) {
      error = '请输入有效的整数，最多可提前 30 天。';
    } else if (values.includes(value)) error = '这个时间已经选中。';
    else if (values.length >= maxRules) error = '每类最多选 5 个时间，请先取消一个。';
    return { input, value, error };
  }

  function sync() {
    if (!saved) return;
    for (const kind of kinds) {
      const panel = panels[kind], values = checked(kind), full = values.length >= maxRules;
      panel.querySelectorAll('input[type=checkbox]').forEach(el => { el.disabled = saving || conflict || (!el.checked && full); });
      panel.querySelector('[data-toggle]').disabled = saving || conflict || (full && panel.querySelector('[data-custom]').hidden);
      panel.querySelector('fieldset').disabled = saving || conflict;
      const toPreview = [...values];
      if (pending(kind)) {
        const choice = customChoice(kind, values);
        if (!choice.error) toPreview.push(choice.value);
      }
      toPreview.sort(descending);
      if (kind === 'date') {
        if (!toPreview.length && !clock.value) clock.value = saved.dateTime;
        clock.disabled = saving || conflict || !toPreview.length;
        clock.closest('label').hidden = !toPreview.length;
      }
      const example = exampleSchedule(kind, toPreview, clock.value);
      panel.querySelector('[data-example-title]').textContent = `例如，${example.deadline} 截止（北京时间）`;
      const times = panel.querySelector('[data-example-times]');
      const missing = !toPreview.length ? '这类作业将不发送提醒。' : kind === 'date' && !clock.value ? '选择时刻后可预览提醒。' : '';
      panel.querySelector('[data-example-empty]').textContent = missing;
      times.replaceChildren(...(missing ? [] : example.reminders.map((when, index) => {
        const row = document.createElement('li');
        const label = document.createElement('span');
        label.textContent = offsetLabel(kind, toPreview[index]);
        row.append(label, when);
        return row;
      })));
    }
    save.disabled = saving || conflict || !dirty();
    save.textContent = saving ? '正在保存…' : '保存提醒时间';
    note.textContent = conflict ? '设置已在别处更新' : saving ? '正在保存' : kinds.some(pending) ? '自定义时间待保存' : dirty() ? '有未保存的修改' : '已保存';
    reload.hidden = !conflict;
  }

  function drawChoices(kind, values, extra = []) {
    const all = [...new Set([...presets[kind], ...extra, ...values])].sort(descending);
    panels[kind].querySelector('[data-choices]').innerHTML = all.map(value =>
      `<label class="push-choice"><input type="checkbox" value="${value}" ${values.includes(value) ? 'checked' : ''}>
        <span><i aria-hidden="true">${icon('check')}</i>${offsetLabel(kind, value)}</span></label>`).join('');
  }

  function toggleCustom(kind, open) {
    const panel = panels[kind], custom = panel.querySelector('[data-custom]');
    custom.hidden = !open;
    const toggle = panel.querySelector('[data-toggle]');
    toggle.setAttribute('aria-expanded', String(open));
    toggle.querySelector('span').textContent = open ? '取消自定义' : '自定义时间';
    if (open) custom.querySelector('input').focus();
    else custom.querySelector('input').value = '';
  }

  function accept(rules, force = false) {
    if (!rules || !current() || rules.version < latestVersion) return;
    latestVersion = rules.version;
    if (!force && saved && rules.version === saved.version) return;
    const focused = document.activeElement;
    const wasInRules = form.contains(focused) || focused === save;
    if (!force && dirty()) {
      conflict = true;
      alert.textContent = conflictMessage;
    } else {
      saved = rules;
      conflict = false;
      alert.textContent = '';
      clock.value = rules.dateTime;
      for (const k of kinds) {
        drawChoices(k, rules[keys[k]]);
        toggleCustom(k, false);
      }
      form.hidden = footer.hidden = false;
    }
    sync();
    if (wasInRules && focusLost()) {
      const equivalent = focused.type === 'checkbox'
        ? panels[active].querySelector(`input[type="checkbox"][value="${Number(focused.value)}"]:not(:disabled)`) : null;
      (conflict ? reload : equivalent || form.querySelector('[aria-selected="true"]')).focus({ preventScroll: true });
    }
  }

  function selectTab(kind, focus = false) {
    active = kind;
    tabs.forEach(tab => {
      const selected = tab.dataset.tab === kind;
      tab.setAttribute('aria-selected', String(selected));
      tab.tabIndex = selected ? 0 : -1;
      panels[tab.dataset.tab].hidden = !selected;
      if (selected && focus) tab.focus();
    });
  }

  function addCustom(kind) {
    const panel = panels[kind], values = checked(kind);
    const { input, value, error } = customChoice(kind, values);
    if (error) {
      selectTab(kind);
      alert.textContent = error;
      input.focus();
      return false;
    }
    const existing = [...panel.querySelectorAll('input[type=checkbox]')].map(el => Number(el.value));
    drawChoices(kind, [...values, value], existing);
    toggleCustom(kind, false);
    sync();
    panel.querySelector(`input[value="${value}"]`).focus();
    return true;
  }

  form.addEventListener('input', () => {
    if (!current() || conflict || saving) return;
    alert.textContent = '';
    sync();
  });
  form.addEventListener('click', async event => {
    const button = event.target.closest('button');
    if (!button || !current()) return;
    if (button.dataset.tab) { selectTab(button.dataset.tab); return; }
    if (button === reload) {
      reload.disabled = true;
      try {
        const result = await readLatest();
        if (current()) {
          accept(result.reminderSchedule, true);
          if (focusLost()) selectTab(active, true);
        }
      }
      catch (error) { if (current()) { if ([401,409].includes(error.status)) accountChanged(); else alert.textContent = error.message; } }
      finally {
        reload.disabled = false;
        if (current() && conflict && focusLost()) reload.focus();
      }
      return;
    }
    if (saving || conflict) return;
    alert.textContent = '';
    if (button.hasAttribute('data-toggle')) { toggleCustom(active, panels[active].querySelector('[data-custom]').hidden); sync(); }
    else if (button.hasAttribute('data-add')) addCustom(active);
  });
  form.addEventListener('keydown', event => {
    if (event.target.matches('[data-custom] input') && event.key === 'Enter') {
      event.preventDefault();
      if (!saving && !conflict && current()) addCustom(active);
    }
    if (current() && event.target.dataset.tab && ['ArrowRight','ArrowLeft','Home','End'].includes(event.key)) {
      event.preventDefault();
      selectTab(event.key === 'Home' ? 'timed' : event.key === 'End' ? 'date' : kinds.find(k => k !== active), true);
    }
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    event.stopPropagation();
    if (!current() || !saved || saving || conflict || !dirty()) return;
    alert.textContent = '';
    for (const k of kinds) if (pending(k) && !addCustom(k)) return;
    if (checked('date').length && !clock.value) {
      selectTab('date'); alert.textContent = '请选择提醒时刻。'; clock.focus(); return;
    }
    const body = { owner, version: saved.version, dateTime: clock.value || saved.dateTime, timedMinutes: checked('timed'), dateDays: checked('date') };
    saving = true; sync();
    try {
      const rules = await api('/api/push/schedule', body);
      if (current()) accept(rules, true);
    } catch (error) {
      if (!current()) return;
      if ([401,409].includes(error.status)) { accountChanged(); return; }
      conflict ||= error.status === 412;
      alert.textContent = conflict ? conflictMessage : error.message || '保存失败，请重试。';
    } finally {
      saving = false;
      if (current()) {
        sync();
        if (focusLost()) (conflict ? reload : alert.textContent ? save : note).focus({ preventScroll: true });
      }
    }
  });
  return { accept };
}
