// Mailbox import (contracts/docs/mail-import-v0.1.md): bind mailboxes, review the
// one-time trial on recent mail, and manage categories, ignored senders and pauses.
// New mail is checked hourly by the server; this page never reads mail itself.
import { api as storeApi, session, accountVersion, flushStore } from "./team-store.js";

const root = "/api/mail";
const STATES = {
  active: "每小时自动检查新邮件",
  paused_auth: "授权码已失效，检查已暂停",
  paused_volume: "今天新邮件过多，已暂停识别",
};
const REASONS = {
  auto_reply: "自动回复",
  ignored_sender: "已忽略的发件人",
  category_ignored: "已设为忽略的类别",
  no_items: "没有识别出事项",
  expired: "事项已过期",
};
export const CONSENT_TEXT = "绑定后，牛马管理器会每小时只读检查该邮箱新收到的邮件，不会标记已读、移动、删除或发送邮件。广告、验证码、安全提醒等邮件会先由程序过滤，验证码类邮件不会发送给 AI。其余邮件的正文会发送给 AI 识别服务（七牛），并保存在你的账号中，用于展示任务来源。为改进识别效果，系统会以自动化方式使用这些记录和你对识别结果的处理情况（保留、删除、修改）进行评测，维护人员不会查看你的邮件内容，也不会将其用于其他用途。你可以随时解绑，解绑后立即删除授权码。";

const zone = { timeZone: "Asia/Shanghai" };
export function timeLabel(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isFinite(date.getTime())
    ? date.toLocaleString("zh-CN", { ...zone, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
}
export function dueLabel(due, notice = false) {
  if (!due?.date) return notice ? "未注明时间" : "未注明截止时间";
  const [, month, day] = due.date.split("-").map(Number);
  return `${month}月${day}日${due.time ? " " + due.time : ""}${notice ? "" : " 截止"}`;
}

// The trial preselects every unexpired item (R36a); expired ones stay unchecked.
export function defaultSelection(trial) {
  return new Set((trial?.items || []).filter(item => !item.expired).map(item => item.item_id));
}

export function decisionBody(pick, skipped = false) {
  return skipped ? { add_item_ids: [], missed_mail_ids: [], skipped: true }
    : { add_item_ids: [...pick.items].sort(), missed_mail_ids: [...pick.missed].sort() };
}

// Mail tasks the server added since the user last looked (first visit only sets the mark).
export function mailAdditions(tasks, since) {
  if (!since) return null;
  const fresh = tasks.filter(task => task.mailOrigin && !task.recycleBin && task.createdAt > since);
  return { count: fresh.length, flagged: fresh.filter(task => task.reviewPending).length };
}

// Used by the task page when a flagged mail task is deleted.
export function ignoreSender(accountId, senderAddress, api = storeApi) {
  return api(root + "/ignored-senders", { account_id: accountId, sender_address: senderAddress });
}

// The guide step counts a bound mailbox whose trial is settled (decided or failed),
// so the tour does not pull the user away while the trial is waiting for them.
export function mailGuideDone(accounts) {
  if (!Array.isArray(accounts)) return null;
  return accounts.some(account => account.trial?.decided || account.trial?.state === "failed");
}

export function createMailUI(host) {
  const esc = host.escapeHtml, api = host.api || storeApi;
  let providers = [], consentVersion = "", categories = [], accounts = [], limit = 5, ignored = [];
  let bindWhenEmpty = false, loaded = false, summaryLoaded = false, reading = false, failure = "", busy = "", revision = 0, timer = null;
  const trials = new Map(), picks = new Map(), notes = new Map();

  const current = (epoch, generation) => generation === revision && epoch === accountVersion() &&
    Boolean(session.user) && !session.changing && !host.isDemo();
  const visible = () => host.isVisible() && current(accountVersion(), revision);
  const configurable = () => categories.filter(category => category.configurable);

  function schedule() {
    clearTimeout(timer);
    if (!visible()) return;
    const running = accounts.some(account => !account.trial.decided && trials.get(account.account_id)?.state !== "ready" &&
      trials.get(account.account_id)?.state !== "failed");
    timer = setTimeout(() => load(true), running ? 2000 : 60000);
  }

  async function load(background = false) {
    if (!visible() || reading || busy) return;
    const epoch = accountVersion(), generation = revision;
    reading = true;
    try {
      const [catalogue, groups, list, senders] = await Promise.all([
        providers.length ? null : api(root + "/providers", undefined, "GET"),
        categories.length ? null : api(root + "/categories", undefined, "GET"),
        api(root + "/accounts", undefined, "GET"),
        api(root + "/ignored-senders", undefined, "GET"),
      ]);
      if (!current(epoch, generation)) return;
      if (catalogue) { providers = catalogue.providers; consentVersion = catalogue.consent_version; }
      if (groups) categories = groups.categories;
      accounts = list.accounts;
      limit = list.limit ?? limit;
      ignored = senders.senders;
      const pending = accounts.filter(account => !account.trial.decided);
      const results = await Promise.all(pending.map(account =>
        api(`${root}/accounts/${encodeURIComponent(account.account_id)}/trial`, undefined, "GET").catch(() => null)));
      if (!current(epoch, generation)) return;
      for (const [index, account] of pending.entries()) {
        const trial = results[index];
        if (!trial) continue;
        const id = account.account_id;
        if (trial.state === "ready" && trials.get(id)?.state !== "ready" && !picks.has(id))
          picks.set(id, { items: defaultSelection(trial), missed: new Set() });
        trials.set(id, trial);
      }
      for (const id of trials.keys()) if (!accounts.some(account => account.account_id === id)) trials.delete(id);
      failure = "";
      loaded = true;
      if (bindWhenEmpty) {
        bindWhenEmpty = false;
        if (!accounts.length) queueMicrotask(openBind);
      }
    } catch (error) {
      if (current(epoch, generation) && !background) failure = error.message;
    } finally {
      if (current(epoch, generation)) {
        reading = false;
        host.render();
        schedule();
      }
    }
  }

  // The guide reads the account list from any page, without the page being open.
  async function ensureAccounts() {
    if (loaded || !session.user || session.changing || host.isDemo()) return;
    const epoch = accountVersion(), generation = revision;
    try {
      const list = await api(root + "/accounts", undefined, "GET");
      if (!current(epoch, generation) || loaded) return;
      accounts = list.accounts;
      limit = list.limit ?? limit;
      summaryLoaded = true;
      host.render();
    } catch {}
  }
  // From the guide: open the bind form straight away when there is no mailbox yet.
  async function connect() {
    if (loaded) {
      if (!accounts.length) openBind();
      return;
    }
    bindWhenEmpty = true;
    await load();
  }
  const guideDone = () => loaded || summaryLoaded ? mailGuideDone(accounts) : null;

  function reset() {
    summaryLoaded = bindWhenEmpty = false;
    revision++;
    clearTimeout(timer);
    providers = []; categories = []; accounts = []; ignored = [];
    consentVersion = failure = busy = "";
    loaded = reading = false;
    trials.clear(); picks.clear(); notes.clear();
  }

  function categoryFields(chosen = {}) {
    return configurable().map(category => {
      const on = (chosen[category.id] || category.default) === "recognize";
      return `<label class="mail-category"><input type="checkbox" name="category:${esc(category.id)}" ${on ? "checked" : ""}><span><strong>${esc(category.label)}</strong><small>${esc(category.description || "")}</small></span></label>`;
    }).join("");
  }
  function readCategories(form) {
    return Object.fromEntries(configurable().map(category =>
      [category.id, form.querySelector(`[name="category:${category.id}"]`)?.checked ? "recognize" : "ignore"]));
  }
  const header = title => `<header class="dialog-header"><h2>${esc(title)}</h2><button class="icon-button" type="button" data-mail-action="close" aria-label="关闭">${host.icon("close")}</button></header>`;
  const domains = () => providers.flatMap(provider => provider.domains).map(domain => "@" + domain).join("、");
  const helpLinks = () => providers.filter(provider => provider.help_url)
    .map(provider => `<a href="${esc(provider.help_url)}" target="_blank" rel="noopener noreferrer">${esc(provider.label)}授权码说明 ↗</a>`).join(" · ");

  function openBind() {
    host.openDialog(`<form class="mail-form" data-mail-form="bind">${header("绑定邮箱")}
      <label class="field">邮箱地址<input name="address" type="email" required maxlength="254" autocomplete="email" placeholder="学号@stu.pku.edu.cn"></label>
      <p class="field-hint">目前支持 ${esc(domains())}。</p>
      <label class="field">客户端授权密码<input name="password" type="password" required maxlength="200" autocomplete="off"></label>
      <p class="field-hint">不是网页登录密码：需要先在邮箱网页版的设置里开启 IMAP，并生成客户端授权密码。${helpLinks()}</p>
      <fieldset class="mail-categories"><legend>哪些邮件需要识别</legend>${categoryFields()}<p class="field-hint">任务和通知由 AI 判断；关掉的类别会直接跳过。之后可以随时修改。</p></fieldset>
      <section class="mail-consent"><p>${esc(CONSENT_TEXT)}</p><label><input type="checkbox" name="consent" required> 我已阅读并同意</label></section>
      <div class="error" data-mail-error hidden></div>
      <p class="field-hint">绑定后会先用最近 30 封邮件试跑一次，你确认后才会加入任务。</p>
      <div class="dialog-actions"><button class="btn primary" type="submit">绑定邮箱</button></div></form>`);
  }
  function openCategories(account) {
    host.openDialog(`<form class="mail-form" data-mail-form="categories" data-account="${esc(account.account_id)}">${header("识别哪些邮件")}
      <p class="status-note">${esc(account.address)} · 修改只影响之后收到的邮件。</p>
      <fieldset class="mail-categories"><legend class="sr-only">邮件类别</legend>${categoryFields(account.categories)}</fieldset>
      <div class="error" data-mail-error hidden></div>
      <div class="dialog-actions"><button class="btn primary" type="submit">保存</button></div></form>`);
  }
  function openCredentials(account) {
    host.openDialog(`<form class="mail-form" data-mail-form="credentials" data-account="${esc(account.account_id)}">${header("更新授权码")}
      <p class="status-note">${esc(account.address)}</p>
      <label class="field">客户端授权密码<input name="password" type="password" required maxlength="200" autocomplete="off"></label>
      <p class="field-hint">验证通过后，会从上次中断的位置继续检查，中间收到的邮件不会遗漏。</p>
      <div class="error" data-mail-error hidden></div>
      <div class="dialog-actions"><button class="btn primary" type="submit">验证并保存</button></div></form>`);
  }

  function formError(form, message) {
    const node = form.querySelector("[data-mail-error]");
    if (node) { node.textContent = message || ""; node.hidden = !message; }
  }
  function lock(form, locked, label) {
    form.querySelectorAll("input,button,select").forEach(field => { field.disabled = locked; });
    const submit = form.querySelector('[type="submit"]');
    if (!submit) return;
    if (locked && label) { submit.dataset.label ??= submit.textContent; submit.textContent = label; }
    else if (!locked && submit.dataset.label) submit.textContent = submit.dataset.label;
  }
  function describe(error) {
    if (error.code === "auth_failed") return "邮箱登录失败：请确认填写的是客户端授权密码，而不是网页登录密码，并且已在邮箱设置中开启 IMAP。";
    if (error.code === "imap_unreachable" || error.code === "busy") return "暂时连不上邮箱服务器，请稍后再试。";
    return error.message;
  }
  const accountById = id => accounts.find(account => account.account_id === id);
  function replace(account) {
    accounts = accounts.some(item => item.account_id === account.account_id)
      ? accounts.map(item => item.account_id === account.account_id ? account : item) : [...accounts, account];
  }

  async function submit(form) {
    const kind = form.dataset.mailForm;
    if (!kind) return false;
    if (busy || !current(accountVersion(), revision)) return true;
    const epoch = accountVersion(), generation = revision, id = form.dataset.account;
    // Read the fields before locking them: disabled inputs drop out of FormData.
    const values = new FormData(form), categoryChoice = kind === "credentials" ? null : readCategories(form);
    busy = kind;
    formError(form, "");
    lock(form, true, kind === "categories" ? "正在保存…" : "正在验证邮箱…");
    try {
      if (kind === "bind") {
        const account = await api(root + "/accounts", {
          address: String(values.get("address") || "").trim(), password: values.get("password"),
          consent_version: consentVersion, categories: categoryChoice,
        }, "POST", { timeoutMs: 45000 });
        if (!current(epoch, generation)) return true;
        replace(account);
        host.closeDialog();
        host.toast("邮箱已绑定，正在用最近 30 封邮件试跑");
      } else if (kind === "credentials") {
        const account = await api(`${root}/accounts/${encodeURIComponent(id)}/credentials`,
          { password: values.get("password") }, "POST", { timeoutMs: 45000 });
        if (!current(epoch, generation)) return true;
        replace(account);
        host.closeDialog();
        host.toast("授权码已更新");
      } else if (kind === "categories") {
        const account = await api(`${root}/accounts/${encodeURIComponent(id)}/categories`,
          { categories: categoryChoice }, "PUT");
        if (!current(epoch, generation)) return true;
        replace(account);
        host.closeDialog();
        host.toast("邮件类别已保存");
      }
    } catch (error) {
      if (current(epoch, generation)) formError(form, describe(error));
    } finally {
      if (current(epoch, generation)) {
        busy = "";
        if (form.isConnected) lock(form, false);
        host.render();
        schedule();
      }
    }
    return true;
  }

  function input(target) {
    const id = target.dataset?.account;
    if (!id || !(target.matches?.("[data-mail-trial-item]") || target.matches?.("[data-mail-trial-missed]"))) return false;
    const pick = picks.get(id);
    if (!pick || busy) return true;
    const set = target.matches("[data-mail-trial-item]") ? pick.items : pick.missed;
    const key = target.dataset.mailTrialItem ?? target.dataset.mailTrialMissed;
    if (target.checked) set.add(key); else set.delete(key);
    host.render();
    return true;
  }

  async function click(button) {
    const action = button.dataset.mailAction;
    if (!action) return false;
    if (action === "close") { if (!busy) host.closeDialog(); return true; }
    if (action === "retry") { failure = ""; await load(); return true; }
    if (busy || !current(accountVersion(), revision)) return true;
    const id = button.dataset.account, account = accountById(id);
    if (action === "add") { if (accounts.length < limit) openBind(); return true; }
    if (!account) return true;
    if (action === "categories") { openCategories(account); return true; }
    if (action === "credentials") { openCredentials(account); return true; }
    if (action === "remove" && !confirm(`解绑 ${account.address}？\n\n解绑后会停止检查并立即删除授权码，已加入的任务和通知会保留。`)) return true;
    const epoch = accountVersion(), generation = revision;
    busy = action;
    host.render();
    const path = `${root}/accounts/${encodeURIComponent(id)}`;
    try {
      if (action === "remove") {
        await api(path + "/remove", {});
        if (!current(epoch, generation)) return true;
        accounts = accounts.filter(item => item.account_id !== id);
        ignored = ignored.filter(item => item.account_id !== id);
        trials.delete(id); picks.delete(id); notes.delete(id);
        host.toast("邮箱已解绑，授权码已删除");
      } else if (action === "resume") {
        replace(await api(path + "/resume", {}));
        if (current(epoch, generation)) host.toast("已继续处理暂停的邮件");
      } else if (action === "unignore") {
        await api(root + "/ignored-senders/remove", { account_id: id, sender_address: button.dataset.sender });
        if (!current(epoch, generation)) return true;
        ignored = ignored.filter(item => !(item.account_id === id && item.sender_address === button.dataset.sender));
        host.toast("已恢复识别该发件人的新邮件");
      } else if (action === "decide" || action === "skip") {
        const pick = picks.get(id);
        if (!pick) return true;
        const skipped = action === "skip";
        await flushStore();
        if (!current(epoch, generation)) return true;
        const receipt = await api(path + "/trial/decision", decisionBody(pick, skipped));
        if (!current(epoch, generation)) return true;
        account.trial = { ...account.trial, decided: true };
        trials.delete(id); picks.delete(id);
        const added = receipt.added_task_ids.length, missed = receipt.decision.missed_mail_ids.length;
        if (missed) notes.set(id, `标记的 ${missed} 封邮件正在重新识别，识别出的事项会带“待核对”标记出现在任务里。`);
        host.toast(skipped ? "已跳过试跑结果，之后的新邮件仍会自动识别" : added ? `已加入 ${added} 项` : "已保存你的选择");
        await host.refresh();
      }
    } catch (error) {
      if (current(epoch, generation)) {
        if (error.code === "decision_conflict") { trials.delete(id); picks.delete(id); void load(true); }
        notes.set(id, describe(error));
      }
    } finally {
      if (current(epoch, generation)) {
        busy = "";
        host.render();
        schedule();
      }
    }
    return true;
  }

  function renderItem(account, item, pick) {
    const notice = item.content_type === "notice";
    const meta = [item.course, item.mail.sender_name || item.mail.sender_address, item.mail.subject].filter(Boolean);
    return `<li class="mail-trial-item${item.expired ? " is-expired" : ""}"><label>
      <input type="checkbox" data-mail-trial-item="${esc(item.item_id)}" data-account="${esc(account.account_id)}" ${pick.items.has(item.item_id) ? "checked" : ""} ${busy ? "disabled" : ""}>
      <span class="mail-trial-copy"><span class="mail-trial-title">${notice ? '<span class="notice-label">通知</span>' : ""}${esc(item.title)}</span>
      <span class="mail-trial-meta"><span>${esc(dueLabel(item.due, notice))}</span>${item.expired ? '<span class="mail-flag">已过期</span>' : ""}${item.needs_review ? '<span class="mail-flag">AI 不太确定</span>' : ""}</span>
      <span class="status-note">${meta.map(esc).join(" · ")}</span></span></label>
      ${item.evidence?.length ? `<details><summary>邮件原文依据</summary>${item.evidence.map(quote => `<blockquote>${esc(quote)}</blockquote>`).join("")}</details>` : ""}</li>`;
  }

  function renderTrial(account) {
    const trial = trials.get(account.account_id), id = esc(account.account_id);
    if (!trial || trial.state === "running") {
      const progress = trial?.progress;
      return `<section class="mail-trial" aria-live="polite"><h4>正在试跑最近 30 封邮件</h4><p class="status-note">${progress ? `已处理 ${progress.done} / ${progress.total} 封，` : ""}通常几分钟内完成，可以先离开这个页面。</p></section>`;
    }
    if (trial.state === "failed") {
      return `<section class="mail-trial"><h4>试跑没有完成</h4><p class="status-note">不影响之后每小时的自动检查。</p></section>`;
    }
    const pick = picks.get(account.account_id) || { items: defaultSelection(trial), missed: new Set() };
    const s = trial.summary;
    const counted = [`过滤 ${s.filtered} 封`, s.sensitive ? `其中 ${s.sensitive} 封验证码类邮件未读取内容` : ""].filter(Boolean).join("，");
    const items = trial.items.length
      ? `<ul class="mail-trial-list">${trial.items.map(item => renderItem(account, item, pick)).join("")}</ul>`
      : '<p class="status-note">这 30 封邮件里没有识别出任务或通知。</p>';
    const rest = trial.unextracted.length ? `<details class="mail-unextracted"><summary>未提取的 ${trial.unextracted.length} 封邮件</summary>
      <p class="status-note">如果其中有需要处理的事，勾选后会重新识别并加入任务。</p>
      <ul>${trial.unextracted.map(mail => `<li><label><input type="checkbox" data-mail-trial-missed="${esc(mail.mail_id)}" data-account="${id}" ${pick.missed.has(mail.mail_id) ? "checked" : ""} ${busy ? "disabled" : ""}>
        <span class="mail-trial-copy"><span>${esc(mail.subject || "（无主题）")}</span><span class="status-note">${[mail.sender_name || mail.sender_address, timeLabel(mail.received_at), REASONS[mail.reason]].filter(Boolean).map(esc).join(" · ")}</span><span class="mail-missed-hint">这封其实有事要做</span></span></label></li>`).join("")}</ul></details>` : "";
    const count = pick.items.size + pick.missed.size;
    return `<section class="mail-trial"><h4>试跑结果</h4>
      <p class="status-note">最近 ${s.scanned} 封邮件：${esc(counted)}，识别出 ${s.items} 项${s.expired_items ? `（${s.expired_items} 项已过期，默认不加入）` : ""}。看看效果，勾选要加入的内容。</p>
      ${items}${rest}
      <div class="import-form-actions"><button type="button" class="btn primary" data-mail-action="decide" data-account="${id}" ${busy || !count ? "disabled" : ""}>${pick.items.size ? `加入任务（${pick.items.size} 项）` : "提交标记"}</button>
      <button type="button" class="btn quiet" data-mail-action="skip" data-account="${id}" ${busy ? "disabled" : ""}>跳过</button></div></section>`;
  }

  function renderAccount(account) {
    const id = esc(account.account_id), c = account.counts;
    const senders = ignored.filter(item => item.account_id === account.account_id);
    const paused = account.state === "paused_auth"
      ? `<div class="mail-alert" role="alert"><p>邮箱授权码已失效（可能改过密码或关闭了 IMAP），新邮件暂停检查。更新后会从中断处继续。</p><button type="button" class="btn" data-mail-action="credentials" data-account="${id}">更新授权码</button></div>`
      : account.state === "paused_volume"
        ? `<div class="mail-alert" role="alert"><p>今天这个邮箱收到的新邮件超过 100 封，还有 ${c.held} 封暂停识别。确认后会继续处理。</p><button type="button" class="btn" data-mail-action="resume" data-account="${id}" ${busy ? "disabled" : ""}>继续处理</button></div>` : "";
    const trouble = account.state === "active" && account.last_error?.persistent
      ? `<p class="mail-warning" role="status">已经超过一天连不上这个邮箱，会继续自动重试。</p>` : "";
    const checked = account.last_checked_at ? `上次检查 ${timeLabel(account.last_checked_at)}` : "等待第一次检查";
    const note = notes.get(account.account_id);
    return `<article class="mail-account" data-mail-account="${id}">
      <div class="mail-account-heading"><div><h3>${esc(account.address)}</h3><p class="status-note">${esc(STATES[account.state] || "")} · ${esc(checked)}</p></div>
      <div class="mail-account-actions"><button type="button" class="btn quiet" data-mail-action="categories" data-account="${id}" ${busy ? "disabled" : ""}>识别类别</button><button type="button" class="btn quiet" data-mail-action="credentials" data-account="${id}" ${busy ? "disabled" : ""}>更新授权码</button><button type="button" class="btn quiet" data-mail-action="remove" data-account="${id}" ${busy ? "disabled" : ""}>解绑</button></div></div>
      ${paused}${trouble}
      <p class="mail-counts">绑定以来自动加入 ${c.added_tasks} 项任务、${c.added_notices} 条通知${c.filtered ? `，过滤 ${c.filtered} 封无关邮件` : ""}${c.failed ? `，${c.failed} 封识别失败` : ""}。</p>
      ${note ? `<p class="status-note" role="status">${esc(note)}</p>` : ""}
      ${account.trial.decided ? "" : renderTrial(account)}
      ${senders.length ? `<details class="mail-ignored"><summary>不再识别的发件人（${senders.length}）</summary><ul>${senders.map(item => `<li><span>${esc(item.sender_address)}</span><small>${item.source === "learned" ? "根据你的删除自动加入" : "你手动加入"}</small><button type="button" class="btn quiet" data-mail-action="unignore" data-account="${id}" data-sender="${esc(item.sender_address)}" ${busy ? "disabled" : ""}>恢复识别</button></li>`).join("")}</ul></details>` : ""}
    </article>`;
  }

  function render() {
    if (!session.user) return '<p class="status-note">登录后可以绑定邮箱，自动提取邮件里的任务与通知。</p>';
    if (visible() && !loaded && !reading && !failure) queueMicrotask(load);
    const add = `<button type="button" class="btn primary" data-mail-action="add" ${busy || !loaded || accounts.length >= limit ? "disabled" : ""}>${host.icon("plus")}添加邮箱</button>`;
    const empty = loaded && !accounts.length
      ? `<div class="empty-panel"><p class="empty-title">还没有绑定邮箱</p><p class="empty-copy">绑定后，系统每小时检查一次新邮件：广告和验证码会被过滤，课程作业、活动报名等事项会自动加入任务；AI 拿不准的会标上“待核对”。</p></div>` : "";
    return `<section class="mail-sources">
      ${failure ? `<div class="mail-alert" role="alert"><p>${esc(failure)}</p><button type="button" class="btn" data-mail-action="retry">重试</button></div>` : ""}
      ${!loaded && !failure ? '<p class="status-note" role="status">正在读取…</p>' : ""}
      ${empty}${accounts.map(renderAccount).join("")}
      ${loaded ? `<div class="import-form-actions">${add}${accounts.length >= limit ? `<span class="status-note">最多绑定 ${limit} 个邮箱</span>` : ""}</div>` : ""}
    </section>`;
  }

  return { render, click, submit, input, load, reset, schedule, ensureAccounts, connect, guideDone };
}
