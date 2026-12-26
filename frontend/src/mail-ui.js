// Mailbox import (contracts/docs/mail-import-v0.2.md): bind mailboxes, review and rerun the
// one-time trial on recent mail, and manage the account-wide profile, ignored senders and pauses.
// New mail is checked hourly by the server; this page never reads mail itself.
import { api as storeApi, session, accountVersion, flushStore } from "./team-store.js";

import { describeUserError, mailErrorMessage as describe } from "./user-errors.js";

const root = "/api/mail";
const STATES = {
  active: "每小时自动检查新邮件",
  paused_auth: "授权码已失效，检查已暂停",
  paused_volume: "今天新邮件过多，已暂停识别",
};
// Why a mail added nothing, in the user's terms: whether it reached the AI does not matter to them.
const REASONS = {
  auto_reply: "自动回复",
  ignored_sender: "你忽略了这个发件人",
  category_ignored: "按你的识别偏好不需要提取",
  no_items: "没有需要你处理的事",
  expired: "里面的事已经过期",
  failed: "这封没有识别成功",
};
// How to get each mailbox's code, in our own words: a help link is shown only where it was
// checked to lead straight to that page (2026-12-10), since a dead or generic page helps no one.
export const PASSWORD_STEPS = {
  pku: { steps: ["用浏览器登录北大邮箱网页版，点左下角的「设置」。", "进入「安全设置」→「客户端专用密码」，点「生成专用密码」。",
    "给密码起个名字（例如“牛马管理器”）后生成，复制那 16 位密码填到这里。它只显示一次。"], link: true },
  pku_stu: { steps: ["用浏览器登录 mail.stu.pku.edu.cn，点顶部的「设置」，在「账号与安全」里找到「客户端设置」，点「进入设置」。",
    "确认已勾选「IMAP / SMTP 协议」，并打开「客户端授权密码」开关（已打开就跳过）。", "点「生成客户端授权密码」，复制生成的密码填到这里。它只显示一次。"], link: false },
  qq: { steps: ["用浏览器登录 QQ 邮箱网页版，打开「设置」→「账号」（新版在「账号与安全」→「安全设置」）。",
    "找到「POP3/IMAP/SMTP/Exchange/CardDAV 服务」，开启 IMAP/SMTP 服务。", "按提示完成验证后会显示一串授权码，复制填到这里。"], link: false },
  163: { steps: ["用浏览器登录 163 邮箱网页版，点顶部的「设置」→「POP3/SMTP/IMAP」。", "开启「IMAP/SMTP 服务」，按提示完成验证。",
    "页面会显示授权码（也可以点「新增授权密码」再生成一个），复制填到这里。"], link: true },
  126: { steps: ["用浏览器登录 126 邮箱网页版，点顶部的「设置」→「POP3/SMTP/IMAP」。", "开启「IMAP/SMTP 服务」，按提示完成验证。",
    "页面会显示授权码（也可以点「新增授权密码」再生成一个），复制填到这里。"], link: true },
  gmail: { steps: ["先给 Google 账号开启两步验证。", "在 Google 账号的「安全性」里搜索「应用专用密码」，新建一个，名称随意。",
    "复制显示的 16 位密码填到这里，中间的空格可以不填。"], link: true },
};

export const CONSENT_TEXT = "绑定后，牛马管理器会每小时只读检查该邮箱新收到的邮件，不会标记已读、移动、删除或发送邮件。广告、验证码、安全提醒等邮件会先由程序过滤，验证码类邮件不会发送给 AI。其余邮件的正文会发送给 AI 识别服务（七牛），并保存在你的账号中，用于展示任务来源。你填写的身份信息和识别偏好会和邮件一起发送给 AI 识别服务，仅用于判断哪些内容与你有关。为改进识别效果，系统会以自动化方式使用这些记录和你对识别结果的处理情况（保留、删除、修改）进行评测，维护人员不会查看你的邮件内容，也不会将其用于其他用途。你可以随时解绑，解绑后立即删除授权码。";

const zone = { timeZone: "Asia/Shanghai" };
export function timeLabel(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isFinite(date.getTime())
    ? date.toLocaleString("zh-CN", { ...zone, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
}
// Without a deadline, an item's activity time (R64 valid_until) is still worth showing.
export function dueLabel(due, notice = false, validUntil = null) {
  if (!due?.date) {
    const until = validUntil ? new Date(validUntil) : null;
    if (until && Number.isFinite(until.getTime())) {
      const parts = Object.fromEntries(new Intl.DateTimeFormat("en-US", { ...zone, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
        .formatToParts(until).map(part => [part.type, part.value]));
      return `有效至 ${parts.month}月${parts.day}日 ${parts.hour}:${parts.minute}`;
    }
    return notice ? "未注明时间" : "未注明截止时间";
  }
  const [, month, day] = due.date.split("-").map(Number);
  return `${month}月${day}日${due.time ? " " + due.time : ""}${notice ? "" : " 截止"}`;
}

// The trial preselects every unexpired item (R36a); expired ones stay unchecked.
export function defaultSelection(trial) {
  return new Set((trial?.items || []).filter(item => !item.expired).map(item => item.item_id));
}

export function decisionBody({ run, items, missed }, skipped = false) {
  return skipped ? { run, add_item_ids: [], missed_mail_ids: [], skipped: true }
    : { run, add_item_ids: [...items].sort(), missed_mail_ids: [...missed].sort() };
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

export const STAGES = { undergraduate: "本科生", master: "硕士生", phd: "博士生", other: "其他" };

// One alert for every paused mailbox the user has not dismissed in this state.
// dismissed: Set of "accountId:state" keys.
export function mailPauseAlert(accounts, dismissed = new Set()) {
  const paused = (accounts || []).filter(account => ["paused_auth", "paused_volume"].includes(account.state)
    && !dismissed.has(account.account_id + ":" + account.state));
  if (!paused.length) return null;
  const auth = paused.filter(account => account.state === "paused_auth");
  const names = list => list.map(account => account.address).join("、");
  const message = auth.length === paused.length
    ? `${names(auth)} 的授权码已失效，新邮件暂停检查。更新授权码后会从中断处继续。`
    : !auth.length
      ? `${names(paused)} 短时间内新邮件太多，已暂停识别，需要你确认后继续。`
      : `${names(paused)} 已暂停检查新邮件，需要你处理。`;
  return { message, keys: paused.map(account => account.account_id + ":" + account.state) };
}

// Reads the preference form into a PUT /api/mail/profile body; returns an error message instead when invalid.
export function profileBody(values, types, consentVersion) {
  const text = name => String(values.get(name) ?? "").trim();
  const year = text("entry_year");
  if (year && !(/^\d{4}$/.test(year) && Number(year) >= 2000 && Number(year) <= 2100)) return { error: "入学年份请填写 2000–2100 之间的四位数字。" };
  const department = text("department"), notes = text("notes");
  if (department.length > 40) return { error: "院系最多 40 个字。" };
  if (notes.length > 300) return { error: "补充说明最多 300 个字。" };
  const stage = text("stage");
  return { body: {
    identity: { stage: stage in STAGES ? stage : null, entry_year: year ? Number(year) : null, department: department || null },
    types: Object.fromEntries(types.map(type => [type.id, values.get("type:" + type.id) === "on"])),
    notes, consent_version: consentVersion,
  } };
}

export function createMailUI(host) {
  const esc = host.escapeHtml, api = host.api || storeApi;
  let providers = [], consentVersion = "", types = [], profile = null, accounts = [], limit = 5, ignored = [];
  let bindWhenEmpty = false, loaded = false, summaryLoaded = false, reading = false, failure = "", busy = "", revision = 0, timer = null;
  const trials = new Map(), picks = new Map(), notes = new Map(), trialErrors = new Set();
  let summaryRequest = null;

  function readAccounts() {
    if (summaryRequest) return summaryRequest;
    const pending = api(root + "/accounts", undefined, "GET").finally(() => {
      if (summaryRequest === pending) summaryRequest = null;
    });
    summaryRequest = pending;
    return pending;
  }

  // A write supersedes reads started before it, even within the same account.
  function invalidateReads() {
    revision++;
    reading = false;
    summaryRequest = null;
    clearTimeout(timer);
  }

  const current = (epoch, generation) => generation === revision && epoch === accountVersion() &&
    Boolean(session.user) && !session.changing && !host.isDemo();
  const visible = () => host.isVisible() && current(accountVersion(), revision);
  const configurable = () => types.filter(type => type.configurable);
  const typeLabel = id => types.find(type => type.id === id)?.label || "";
  // A closed type is named when the server says which one (mail-import 0.2, unextracted[].type).
  function reasonLabel(mail) {
    const type = mail.reason === "category_ignored" && types.find(item => item.id === mail.type);
    if (!type) return REASONS[mail.reason];
    return type.configurable ? `${type.label}，你在识别偏好里关闭了` : `${type.label}，不会提取`;
  }

  function schedule() {
    clearTimeout(timer);
    if (!visible()) return;
    const running = !failure && accounts.some(account => !account.trial.decided &&
      !trialErrors.has(account.account_id) && trials.get(account.account_id)?.state !== "ready" &&
      trials.get(account.account_id)?.state !== "failed");
    timer = setTimeout(() => load(true), running ? 2000 : 60000);
  }

  async function load(background = false) {
    if (!visible() || reading || busy) return;
    const epoch = accountVersion(), generation = revision;
    reading = true;
    try {
      const [catalogue, catalogueTypes, savedProfile, list, senders] = await Promise.all([
        providers.length ? null : api(root + "/providers", undefined, "GET"),
        types.length ? null : api(root + "/types", undefined, "GET"),
        profile ? null : api(root + "/profile", undefined, "GET"),
        readAccounts(),
        api(root + "/ignored-senders", undefined, "GET"),
      ]);
      if (!current(epoch, generation)) return;
      if (catalogue) { providers = catalogue.providers; consentVersion = catalogue.consent_version; }
      if (catalogueTypes) types = catalogueTypes.types;
      if (savedProfile) profile = savedProfile;
      const pending = list.accounts.filter(account => !account.trial.decided);
      const results = await Promise.all(pending.map(account =>
        api(`${root}/accounts/${encodeURIComponent(account.account_id)}/trial`, undefined, "GET").catch(() => null)));
      if (!current(epoch, generation)) return;
      accounts = list.accounts;
      limit = list.limit ?? limit;
      ignored = senders.senders;
      trialErrors.clear();
      for (const [index, account] of pending.entries()) {
        const trial = results[index], id = account.account_id;
        if (!trial) { trialErrors.add(id); continue; }
        if (trial.decision) { account.trial.decided = true; continue; }
        // Another tab can complete a rerun between polls, without us seeing "running".
        if (trials.get(id)?.run !== trial.run || trial.state !== "ready") picks.delete(id);
        if (trial.state === "ready" && !picks.has(id))
          picks.set(id, { run: trial.run, items: defaultSelection(trial), missed: new Set() });
        trials.set(id, trial);
      }
      for (const id of trials.keys()) {
        if (!accounts.some(account => account.account_id === id && !account.trial.decided)) {
          trials.delete(id);
          picks.delete(id);
        }
      }
      failure = "";
      loaded = true;
      if (bindWhenEmpty) {
        bindWhenEmpty = false;
        if (!accounts.length) queueMicrotask(openBind);
      }
    } catch (error) {
      if (current(epoch, generation) && !background) failure = describe(error);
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
    if (loaded || busy || !session.user || session.changing || host.isDemo()) return;
    const epoch = accountVersion(), generation = revision;
    try {
      const list = await readAccounts();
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
  // Deleting a flagged mail task can turn its type off without opening the mail page.
  async function ensurePreferences() {
    const epoch = accountVersion(), generation = revision;
    const [catalogue, catalogueTypes, savedProfile] = await Promise.all([
      consentVersion ? null : api(root + "/providers", undefined, "GET"),
      types.length ? null : api(root + "/types", undefined, "GET"),
      profile ? null : api(root + "/profile", undefined, "GET"),
    ]);
    if (!current(epoch, generation)) return false;
    if (catalogue) { providers = catalogue.providers; consentVersion = catalogue.consent_version; }
    if (catalogueTypes) types = catalogueTypes.types;
    if (savedProfile) profile = savedProfile;
    return true;
  }
  async function typeChoice(id) {
    if (!id || !await ensurePreferences()) return null;
    const type = configurable().find(item => item.id === id);
    return type && (profile.types[type.id] ?? type.default) ? { id: type.id, label: type.label } : null;
  }
  // Returns false when the saved preferences predate the current consent: the dialog then asks for it.
  async function disableType(id) {
    if (!await ensurePreferences()) return false;
    if (profile.consent_version !== consentVersion) { openProfile(); return false; }
    // The API accepts partial changes. Leave other tabs' edits to identity and notes intact.
    const epoch = accountVersion(), generation = revision;
    const saved = await api(root + "/profile", { types: { [id]: false }, consent_version: consentVersion }, "PUT");
    if (!current(epoch, generation)) return false;
    profile = saved;
    host.render();
    return true;
  }
  // The task page warns about paused mailboxes, so a stale code is noticed without opening the mail page.
  const pauseAlert = dismissed => loaded || summaryLoaded ? mailPauseAlert(accounts, dismissed) : null;

  function reset() {
    summaryLoaded = bindWhenEmpty = false;
    invalidateReads();
    trialErrors.clear();
    providers = []; types = []; profile = null; accounts = []; ignored = [];
    consentVersion = failure = busy = "";
    loaded = reading = false;
    trials.clear(); picks.clear(); notes.clear();
  }

  const header = title => `<header class="dialog-header"><h2>${esc(title)}</h2><button class="icon-button" type="button" data-mail-action="close" aria-label="关闭">${host.icon("close")}</button></header>`;
  const domains = () => providers.flatMap(provider => provider.domains).map(domain => "@" + domain).join("、");
  // One guide per mailbox, all hidden until the typed address names one of them.
  const helpGuides = () => providers.map(provider => {
    const guide = PASSWORD_STEPS[provider.id];
    const link = provider.help_url && (!guide || guide.link)
      ? `<a href="${esc(provider.help_url)}" target="_blank" rel="noopener noreferrer">${esc(provider.label)}的官方说明 ↗</a>` : "";
    if (!guide && !link) return "";
    return `<div class="mail-guide" data-mail-help="${esc(provider.domains.join(" "))}" hidden><p class="mail-guide-title">怎么获取${esc(provider.label)}的${esc(provider.password_label || "授权码")}</p>${guide ? `<ol>${guide.steps.map(step => `<li>${esc(step)}</li>`).join("")}</ol>` : ""}${link}</div>`;
  }).join("");

  function openBind() {
    host.openDialog(`<form class="mail-form" data-mail-form="bind">${header("绑定邮箱")}
      <label class="field">邮箱地址<input name="address" type="email" required maxlength="254" autocomplete="email" placeholder="name@example.com"></label>
      <p class="field-hint">目前支持 ${esc(domains())}。</p>
      <label class="field"><span data-mail-password-label>授权码</span><input name="password" type="password" required maxlength="200" autocomplete="off"></label>
      <p class="field-hint">不是邮箱的登录密码，而是在邮箱设置里开启 IMAP 后生成的一串专用密码。<span data-mail-help-pending>填好邮箱地址后，这里会告诉你怎么获取。</span></p>${helpGuides()}
      <p class="field-hint">会按你的识别偏好挑出需要处理的邮件，偏好可以随时在本页的“识别偏好”里修改。</p>
      <section class="mail-consent"><p>${esc(CONSENT_TEXT)}</p><label><input type="checkbox" name="consent" required> 我已阅读并同意</label></section>
      <div class="error" data-mail-error hidden></div>
      <p class="field-hint">绑定后会先用最近 30 封邮件试跑一次，你确认后才会加入任务。</p>
      <div class="dialog-actions"><button class="btn primary" type="submit">绑定邮箱</button></div></form>`);
  }
  function openProfile() {
    if (!profile || !types.length) return;
    const id = profile.identity, consented = profile.consent_version === consentVersion;
    const typeFields = configurable().map(type => `<label class="mail-category"><input type="checkbox" name="type:${esc(type.id)}" ${profile.types[type.id] ?? type.default ? "checked" : ""}><span><strong>${esc(type.label)}</strong>${type.description ? `<small>${esc(type.description)}</small>` : ""}</span></label>`).join("");
    host.openDialog(`<form class="mail-form" data-mail-form="profile">${header("识别偏好")}
      <p class="status-note">对你绑定的所有邮箱生效，只影响之后收到的邮件；试跑结果可以按新偏好重跑。</p>
      <fieldset class="mail-identity"><legend>你的身份（选填）</legend>
        <div class="mail-identity-fields"><label class="field">身份<select name="stage"><option value="">不填写</option>${Object.entries(STAGES).map(([key, label]) => `<option value="${key}" ${id.stage === key ? "selected" : ""}>${label}</option>`).join("")}</select></label>
        <label class="field">入学年份<input name="entry_year" inputmode="numeric" maxlength="4" placeholder="例如 2025" value="${esc(id.entry_year ?? "")}"></label>
        <label class="field mail-identity-wide">院系<input name="department" maxlength="40" value="${esc(id.department ?? "")}"></label></div>
        <p class="field-hint">用来判断“仅限某年级、某院系”的通知和你有没有关系。</p></fieldset>
      <fieldset class="mail-categories"><legend>提取哪些内容</legend>${typeFields}
        <p class="field-hint">广告推广、验证码、登录与安全提醒始终过滤。提取后是任务还是通知，由内容自动决定。</p></fieldset>
      <label class="field">补充说明（选填）<textarea name="notes" rows="3" maxlength="300" placeholder="用一两句话说明你特别想要或不想要的邮件">${esc(profile.notes)}</textarea></label>
      <p class="field-hint mail-notes-count" data-mail-notes-count>${profile.notes.length} / 300</p>
      ${consented ? "" : `<section class="mail-consent"><p>${esc(CONSENT_TEXT)}</p><label><input type="checkbox" name="consent" required> 我已阅读并同意</label></section>`}
      <div class="error" data-mail-error hidden></div>
      <div class="dialog-actions"><button class="btn primary" type="submit">保存</button></div></form>`);
  }
  function openCredentials(account) {
    host.openDialog(`<form class="mail-form" data-mail-form="credentials" data-account="${esc(account.account_id)}">${header("更新授权码")}
      <p class="status-note">${esc(account.address)}</p>
      <label class="field">授权码<input name="password" type="password" required maxlength="200" autocomplete="off"></label>
      <p class="field-hint">验证通过后，会从上次中断的位置继续检查，中间收到的邮件不会遗漏。</p>
      <div class="error" data-mail-error hidden></div>
      <div class="dialog-actions"><button class="btn primary" type="submit">验证并保存</button></div></form>`);
  }

  function formError(form, message) {
    const node = form.querySelector("[data-mail-error]");
    if (node) { node.textContent = message || ""; node.hidden = !message; }
  }
  function lock(form, locked, label) {
    form.querySelectorAll("input,button,select,textarea").forEach(field => { field.disabled = locked; });
    const submit = form.querySelector('[type="submit"]');
    if (!submit) return;
    if (locked && label) { submit.dataset.label ??= submit.textContent; submit.textContent = label; }
    else if (!locked && submit.dataset.label) submit.textContent = submit.dataset.label;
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
    const id = form.dataset.account;
    // Read the fields before locking them: disabled inputs drop out of FormData.
    const values = new FormData(form);
    const choice = kind === "profile" ? profileBody(values, configurable(), consentVersion) : null;
    if (choice?.error) { formError(form, choice.error); return true; }
    invalidateReads();
    const epoch = accountVersion(), generation = revision;
    busy = kind;
    formError(form, "");
    lock(form, true, kind === "profile" ? "正在保存…" : "正在验证邮箱…");
    try {
      if (kind === "bind") {
        const account = await api(root + "/accounts", {
          address: String(values.get("address") || "").trim(), password: values.get("password"),
          consent_version: consentVersion,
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
      } else if (kind === "profile") {
        const saved = await api(root + "/profile", choice.body, "PUT");
        if (!current(epoch, generation)) return true;
        profile = saved;
        host.closeDialog();
        const rerunnable = accounts.some(account => trials.get(account.account_id)?.state === "ready" && !account.trial.decided);
        host.toast(rerunnable ? "识别偏好已保存，可以在试跑结果里按新偏好重跑" : "识别偏好已保存，之后收到的邮件按新偏好识别");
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
    // Once the address names a supported mailbox, show only that mailbox's guide and wording.
    if (target.name === "address" && target.closest?.('[data-mail-form="bind"]')) {
      const form = target.closest('[data-mail-form="bind"]');
      const domain = String(target.value).trim().toLowerCase().split("@")[1] || "";
      const provider = providers.find(item => item.domains.includes(domain));
      let shown = false;
      for (const guide of form.querySelectorAll("[data-mail-help]")) {
        guide.hidden = !provider || !guide.dataset.mailHelp.split(" ").includes(domain);
        shown ||= !guide.hidden;
      }
      const pending = form.querySelector("[data-mail-help-pending]");
      if (pending) pending.hidden = shown;
      const label = form.querySelector("[data-mail-password-label]");
      if (label) label.textContent = provider?.password_label || "授权码";
      return true;
    }
    if (target.name === "notes" && target.closest?.('[data-mail-form="profile"]')) {
      const counter = target.closest('[data-mail-form="profile"]').querySelector("[data-mail-notes-count]");
      if (counter) counter.textContent = `${target.value.length} / 300`;
      return true;
    }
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
    if (action === "profile") { openProfile(); return true; }
    if (!account) return true;
    if (action === "credentials") { openCredentials(account); return true; }
    let deleteTasks = false;
    if (action === "remove") {
      const generation = revision;
      const answer = await host.confirm?.({ title: `解绑 ${account.address}？`, message: "解绑后会停止检查并立即删除授权码。已加入的任务和通知默认保留。",
        option: "同时把来自这个邮箱的任务和通知移入回收站", confirmLabel: "解绑", danger: true });
      if (!answer) return true;
      deleteTasks = answer.checked === true;
      if (busy || revision !== generation || !accountById(id) || !current(accountVersion(), revision)) return true;
    }
    invalidateReads();
    const epoch = accountVersion(), generation = revision;
    let reload = false;
    busy = action;
    host.render();
    const path = `${root}/accounts/${encodeURIComponent(id)}`;
    try {
      if (action === "remove") {
        if (deleteTasks) {
          await flushStore();
          if (!current(epoch, generation)) return true;
        }
        const removed = await api(path + "/remove", deleteTasks ? { delete_tasks: true } : {});
        if (!current(epoch, generation)) return true;
        accounts = accounts.filter(item => item.account_id !== id);
        ignored = ignored.filter(item => item.account_id !== id);
        trials.delete(id); picks.delete(id); notes.delete(id);
        const trashed = Number(removed?.trashed) || 0;
        host.toast(deleteTasks ? `邮箱已解绑，${trashed} 项任务和通知已移入回收站` : "邮箱已解绑，授权码已删除");
        // A mixed-source task can lose a mail link without entering the trash.
        if (deleteTasks) {
          try { await host.refresh?.(); }
          catch {
            if (current(epoch, generation)) host.toast("邮箱已解绑，任务清单暂时无法更新。请刷新页面查看。");
          }
        }
      } else if (action === "resume") {
        const resumed = await api(path + "/resume", {});
        if (!current(epoch, generation)) return true;
        replace(resumed);
        host.toast("已继续处理暂停的邮件");
      } else if (action === "unignore") {
        await api(root + "/ignored-senders/remove", { account_id: id, sender_address: button.dataset.sender });
        if (!current(epoch, generation)) return true;
        ignored = ignored.filter(item => !(item.account_id === id && item.sender_address === button.dataset.sender));
        host.toast("已恢复识别该发件人的新邮件");
      } else if (action === "rerun") {
        const trial = await api(path + "/trial/rerun", {});
        if (!current(epoch, generation)) return true;
        trials.set(id, trial); picks.delete(id); notes.delete(id); trialErrors.delete(id);
        account.trial = { ...account.trial, state: trial.state };
      } else if (action === "decide" || action === "skip") {
        const pick = picks.get(id);
        if (!pick) return true;
        const skipped = action === "skip";
        await flushStore();
        if (!current(epoch, generation)) return true;
        const receipt = await api(path + "/trial/decision", decisionBody(pick, skipped));
        if (!current(epoch, generation)) return true;
        account.trial = { ...account.trial, decided: true };
        trials.delete(id); picks.delete(id); notes.delete(id);
        const added = receipt.added_task_ids.length, missed = receipt.decision.missed_mail_ids.length;
        if (missed) notes.set(id, `标记的 ${missed} 封邮件正在重新识别，识别出的事项会带“待核对”标记出现在任务里。`);
        host.toast(skipped ? "已跳过试跑结果，之后的新邮件仍会自动识别" : added ? `已加入 ${added} 项` : "已保存你的选择");
        // The decision is already committed. Refresh both views in parallel.
        // A failed status read must not make the user submit it again.
        const [workspace, summary] = await Promise.allSettled([
          Promise.resolve().then(() => host.refresh()), skipped ? null : readAccounts(),
        ]);
        if (!current(epoch, generation)) return true;
        if (summary.value?.accounts) accounts = summary.value.accounts;
        if (workspace.status === "rejected" || summary.status === "rejected")
          notes.set(id, "选择已保存，最新结果暂时无法显示，请刷新页面查看。");
      }
    } catch (error) {
      if (current(epoch, generation)) {
        if (["trial_changed", "decision_conflict", "trial_not_ready"].includes(error.code)) {
          trials.delete(id); picks.delete(id);
          reload = true;
        }
        notes.set(id, describe(error));
      }
    } finally {
      if (current(epoch, generation)) {
        busy = "";
        host.render();
        if (reload) await load();
        else schedule();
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
      <span class="mail-trial-meta"><span>${esc(dueLabel(item.due, notice, item.valid_until))}</span>${typeLabel(item.type) ? `<span class="mail-flag">${esc(typeLabel(item.type))}</span>` : ""}${item.expired ? '<span class="mail-flag">已过期</span>' : ""}${item.needs_review ? '<span class="mail-flag">AI 不太确定</span>' : ""}</span>
      <span class="status-note">${meta.map(esc).join(" · ")}</span></span></label>
      ${item.evidence?.length ? `<details><summary>邮件原文依据</summary>${item.evidence.map(quote => `<blockquote>${esc(quote)}</blockquote>`).join("")}</details>` : ""}</li>`;
  }

  function renderTrial(account) {
    const trial = trials.get(account.account_id), id = esc(account.account_id);
    if (trialErrors.has(account.account_id))
      return `<section class="mail-trial" role="status"><p>暂时无法读取试跑结果，请稍后重试。</p><button type="button" class="btn quiet" data-mail-action="retry" data-account="${id}">重试</button></section>`;
    if (!trial || trial.state === "running") {
      const progress = trial?.progress;
      return `<section class="mail-trial" aria-live="polite"><h4>${trial?.run > 1 ? "正在按当前偏好重新识别" : "正在试跑最近 30 封邮件"}</h4><p class="status-note">${progress ? `已处理 ${progress.done} / ${progress.total} 封，` : ""}通常几分钟内完成，可以先离开这个页面。</p></section>`;
    }
    if (trial.state === "failed") {
      const left = trial.reruns_left ?? 0;
      return `<section class="mail-trial"><h4>试跑没有完成</h4><p class="status-note">大部分邮件这次没能识别，通常是识别服务暂时不稳定，稍后重新试跑一般就好。不影响之后每小时的自动检查。</p>
        <div class="mail-rerun"><span class="status-note">${left ? `今天还能重新试跑 ${left} 次。` : "今天的重跑次数已用完，明天再试。"}</span>
        <button type="button" class="btn" data-mail-action="rerun" data-account="${id}" ${busy || !left ? "disabled" : ""}>重新试跑</button></div></section>`;
    }
    const pick = picks.get(account.account_id) || { items: defaultSelection(trial), missed: new Set() };
    const s = trial.summary;
    const items = trial.items.length
      ? `<ul class="mail-trial-list">${trial.items.map(item => renderItem(account, item, pick)).join("")}</ul>` : "";
    const quiet = trial.unextracted.length + (s.sensitive || 0);
    const privateNote = s.sensitive ? `<p class="status-note">另有 ${s.sensitive} 封验证码、登录与安全提醒类邮件，已由系统筛除，未发送给 AI。</p>` : "";
    const rest = quiet ? `<details class="mail-unextracted"><summary>没有提取任务的 ${quiet} 封邮件</summary>
      <p class="status-note">如果其中有需要处理的事，勾选“这封其实有事要做”，提交后会重新识别并加入任务。</p>${privateNote}
      <ul>${trial.unextracted.map(mail => `<li><label><input type="checkbox" data-mail-trial-missed="${esc(mail.mail_id)}" data-account="${id}" ${pick.missed.has(mail.mail_id) ? "checked" : ""} ${busy ? "disabled" : ""}>
        <span class="mail-trial-copy"><span>${esc(mail.subject || "（无主题）")}</span><span class="status-note">${[mail.sender_name || mail.sender_address, timeLabel(mail.received_at), reasonLabel(mail)].filter(Boolean).map(esc).join(" · ")}</span><span class="mail-missed-hint">这封其实有事要做</span></span></label></li>`).join("")}</ul></details>` : "";
    const count = pick.items.size + pick.missed.size, left = trial.reruns_left ?? 0;
    const rerun = `<div class="mail-rerun"><span class="status-note">结果不理想？可以先调整<button type="button" class="mail-link" data-mail-action="profile" ${busy ? "disabled" : ""}>识别偏好</button>，再按新偏好重跑。${left ? `今天还能重跑 ${left} 次。` : "今天的重跑次数已用完。"}</span>
      <button type="button" class="btn quiet" data-mail-action="rerun" data-account="${id}" ${busy || !left ? "disabled" : ""}>按当前偏好重跑</button></div>`;
    return `<section class="mail-trial"><h4>${trial.run > 1 ? `试跑结果（第 ${trial.run} 次识别）` : "试跑结果"}</h4>
      <p class="status-note">${s.items ? `从最近 ${s.scanned} 封邮件里找到 ${s.items} 项任务或通知${s.expired_items ? `，其中 ${s.expired_items} 项已过期，默认不加入` : ""}。勾选要加入的内容。` : `最近 ${s.scanned} 封邮件里没有找到需要加入的任务或通知。可以展开下面的邮件看看有没有漏掉的。`}</p>
      ${items}${rest}${rerun}
      <div class="import-form-actions"><button type="button" class="btn primary" data-mail-action="decide" data-account="${id}" ${busy || !count ? "disabled" : ""}>${pick.items.size ? `加入任务（${pick.items.size} 项）` : "提交标记"}</button>
      <button type="button" class="btn quiet" data-mail-action="skip" data-account="${id}" ${busy ? "disabled" : ""}>跳过</button></div></section>`;
  }

  function receiptSummary(receipt) {
    const parts = [];
    if (receipt.added) parts.push(`新增 ${receipt.added} 项`);
    if (receipt.updated) parts.push(`修改 ${receipt.updated} 项`);
    if (receipt.failed) {
      const reason = receipt.failure_reason ? describeUserError({ failure: { reason: receipt.failure_reason } }).message : "邮件识别未完成。";
      parts.push(`${receipt.failed} 条失败，${reason}`);
    }
    if (receipt.error_code) parts.push(describe({ code: receipt.error_code }));
    return parts.join(" · ") || "没有新增任务或通知";
  }
  function findReceipt(accountId, importId) {
    const account = accountById(accountId), receipt = account?.last_import;
    return receipt?.import_id === importId ? { ...receipt, address: account.address, summary: receiptSummary(receipt) } : null;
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
    const receipt = account.last_import;
    const status = receipt?.import_id
      ? `<button type="button" class="import-status-link" data-history-focus="mail:${id}" data-history-target="${esc(receipt.import_id)}"><span>${esc(STATES[account.state] || "")} · ${receipt.run === "trial" ? "上次试跑" : "上次检查"} ${esc(timeLabel(receipt.imported_at))}</span><small>${esc(receiptSummary(receipt))}</small></button>`
      : `<p class="status-note">${esc(STATES[account.state] || "")} · ${esc(checked)}</p>`;
    const note = notes.get(account.account_id);
    return `<article class="mail-account" data-mail-account="${id}">
      <div class="mail-account-heading"><div><h3>${esc(account.address)}</h3>${status}</div>
      <div class="mail-account-actions"><button type="button" class="btn quiet" data-nav="history:mail:${id}">导入记录</button><button type="button" class="btn quiet" data-mail-action="credentials" data-account="${id}" ${busy ? "disabled" : ""}>更新授权码</button><button type="button" class="btn quiet" data-mail-action="remove" data-account="${id}" ${busy ? "disabled" : ""}>解绑</button></div></div>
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
    // With mailboxes bound the page-wide actions sit above them, not after the last trial.
    const add = `<button type="button" class="btn ${accounts.length ? "" : "primary"}" data-mail-action="add" ${busy || !loaded || accounts.length >= limit ? "disabled" : ""}>${host.icon("plus")}添加邮箱</button>`;
    const toolbar = `<div class="mail-toolbar">${add}<button type="button" class="btn" data-mail-action="profile" ${busy || !profile ? "disabled" : ""}>识别偏好</button>${accounts.length >= limit ? `<span class="status-note">最多绑定 ${limit} 个邮箱</span>` : ""}</div>`;
    const empty = loaded && !accounts.length
      ? `<div class="empty-panel"><p class="empty-title">还没有绑定邮箱</p><p class="empty-copy">绑定后，系统每小时检查一次新邮件：广告和验证码会被过滤，课程作业、活动报名等事项会自动加入任务；AI 拿不准的会标上“待核对”。</p></div>` : "";
    return `<section class="mail-sources">
      ${failure ? `<div class="mail-alert" role="alert"><p>${esc(failure)}</p><button type="button" class="btn" data-mail-action="retry">重试</button></div>` : ""}
      ${!loaded && !failure ? '<p class="status-note" role="status">正在读取…</p>' : ""}
      ${loaded && accounts.length ? toolbar : ""}${empty}${accounts.map(renderAccount).join("")}
      ${loaded && !accounts.length ? toolbar : ""}
    </section>`;
  }

  // Other pages (import history) list bound mailboxes even before they have records; null until read.
  const boundAccounts = () => loaded || summaryLoaded ? accounts.map(account => ({ accountId: account.account_id, address: account.address })) : null;
  return { render, click, submit, input, load, reset, schedule, ensureAccounts, connect, guideDone, pauseAlert, typeChoice, disableType, boundAccounts, findReceipt };
}
