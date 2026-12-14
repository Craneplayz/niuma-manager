import test from "node:test";
import assert from "node:assert/strict";

globalThis.window = new EventTarget();
globalThis.sessionStorage = { getItem: () => null };
const { session } = await import("../src/team-store.js");
const { createMailUI, mailGuideDone, defaultSelection, decisionBody, mailAdditions, dueLabel, profileBody, mailPauseAlert } = await import("../src/mail-ui.js");
const { renderTaskRow } = await import("../src/task-views.js");
const { renderTaskDrawer } = await import("../src/task-drawer.js");

const esc = value => String(value ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const tick = () => new Promise(resolve => setImmediate(resolve));
const types = [
  { id: "course_work", label: "课程作业、考试、选课", description: "作业、考试", default: true, kind: "task", configurable: true },
  { id: "talk", label: "讲座、论坛、学术报告", description: "", default: true, kind: "notice", configurable: true },
  { id: "survey", label: "问卷调查", description: "", default: false, kind: "task", configurable: true },
  { id: "blocked", label: "广告推广、验证码、登录与安全提醒", description: "", default: false, kind: null, configurable: false },
  { id: "other", label: "其他", description: "", default: true, kind: "task", configurable: false },
];
const profile = { contract_version: "mail-import/0.2", identity: { stage: null, entry_year: null, department: null },
  types: { course_work: true, talk: true, survey: false }, notes: "", consent_version: null, updated_at: null };
const mail = { mail_id: "m1", subject: "第五次作业", sender_name: "张老师", sender_address: "t@pku.edu.cn", received_at: "2026-12-08T03:12:00Z" };
const trial = {
  contract_version: "mail-import/0.2", account_id: "ma_1", state: "ready", progress: { total: 30, done: 30 }, run: 1, reruns_left: 2,
  summary: { scanned: 30, filtered: 20, sensitive: 2, recognized: 10, items: 2, expired_items: 1 },
  items: [
    { item_id: "fresh", type: "course_work", content_type: "task", title: "交作业", due: { date: "2026-12-12", precision: "datetime", time: "23:59" }, course: "数据结构", expired: false, needs_review: true, evidence: ["12 月 12 日前提交"], mail },
    { item_id: "old", content_type: "notice", title: "旧讲座", due: { date: "2026-11-01", precision: "date" }, course: null, expired: true, needs_review: false, evidence: [], mail },
  ],
  unextracted: [{ ...mail, mail_id: "m2", subject: "本周讲座预告", reason: "no_items" }],
  decision: null,
};
const account = {
  account_id: "ma_1", address: "s@stu.pku.edu.cn", provider: "pku_stu", state: "active", bound_at: "2026-12-09T08:00:00Z",
  last_checked_at: null, next_check_at: null, last_error: null,
  counts: { processed: 0, filtered: 0, recognized: 0, added_tasks: 0, added_notices: 0, failed: 0, held: 0 },
  trial: { state: "ready", decided: false },
};

function fixture(t, overrides = {}, refresh) {
  session.user = { id: "owner" };
  session.changing = false;
  const calls = [];
  let html = "", refreshes = 0;
  t.mock.method(globalThis, "fetch", async (path, options = {}) => {
    calls.push({ path, method: options.method || "GET", body: options.body ? JSON.parse(options.body) : undefined });
    const routes = {
      "/api/mail/providers": { providers: [{ id: "pku_stu", label: "北大学生邮箱", domains: ["stu.pku.edu.cn"], password_label: "客户端授权密码", help_url: "" }], consent_version: "mail-2026-12b" },
      "/api/mail/types": { types },
      "/api/mail/profile": profile,
      "/api/mail/accounts": { accounts: [account], limit: 5 },
      "/api/mail/ignored-senders": { senders: [] },
      "/api/mail/accounts/ma_1/trial": trial,
      "/api/mail/accounts/ma_1/trial/decision": { decision: { added_item_ids: ["fresh"], missed_mail_ids: [], skipped: false, selection_changed: false, decided_at: "x" }, added_task_ids: ["t1"], tasks_version: 2 },
      ...overrides,
    };
    const value = routes[path];
    if (!value) throw new Error("Unexpected request: " + path);
    return { ok: true, status: 200, json: async () => structuredClone(value) };
  });
  const toasts = [], dialogs = [], confirms = [];
  let answer = false;
  const ui = createMailUI({
    escapeHtml: esc, icon: () => "", isVisible: () => true, isDemo: () => false,
    render: () => { html = ui.render(); }, refresh: async () => { refreshes++; await refresh?.(); }, toast: message => toasts.push(message),
    openDialog: html => dialogs.push(html), closeDialog() {}, confirm: async options => { confirms.push(options); return answer; },
  });
  t.after(() => { ui.reset(); session.user = null; });
  return { ui, calls, toasts, dialogs, confirms, answer: value => { answer = value; }, get html() { return html; }, get refreshes() { return refreshes; } };
}
const button = (data) => ({ dataset: data });
// A detached form whose FormData, like the browser's, skips disabled controls.
function fakeForm(t, kind, fields) {
  const submitButton = { type: "submit", disabled: false, textContent: "保存", dataset: {} };
  const error = { textContent: "", hidden: true };
  const form = {
    dataset: { mailForm: kind }, isConnected: true, error, submitButton,
    querySelector: sel => sel === '[type="submit"]' ? submitButton : sel === "[data-mail-error]" ? error : fields.find(item => sel === `[name="${item.name}"]`) || null,
    querySelectorAll: () => [...fields, submitButton],
  };
  t.mock.property(globalThis, "FormData", class { constructor(target) { this.map = new Map(target.querySelectorAll().filter(item => item.name && !item.disabled && (item.checked ?? true)).map(item => [item.name, item.value])); } get(name) { return this.map.get(name) ?? null; } });
  return form;
}
const field = (name, value, extra = {}) => ({ name, value, disabled: false, ...extra });

test("trial preselects unexpired items and leaves expired ones unchecked", () => {
  assert.deepEqual([...defaultSelection(trial)], ["fresh"]);
  const pick = { run: 3, items: new Set(["b", "a"]), missed: new Set(["m"]) };
  assert.deepEqual(decisionBody(pick), { run: 3, add_item_ids: ["a", "b"], missed_mail_ids: ["m"] });
  assert.deepEqual(decisionBody(pick, true), { run: 3, add_item_ids: [], missed_mail_ids: [], skipped: true });
  assert.equal(dueLabel({ date: "2026-12-12", time: "23:59" }), "12月12日 23:59 截止");
  assert.equal(dueLabel(null, true), "未注明时间");
  assert.equal(dueLabel(null, true, "2026-12-11T08:30:00Z"), "有效至 12月11日 16:30");
});

test("the mail page loads the pending trial and adds the default selection", async t => {
  const f = fixture(t);
  await f.ui.load();
  await tick();
  assert.match(f.html, /data-mail-trial-item="fresh"[^>]*checked/);
  assert.doesNotMatch(f.html, /data-mail-trial-item="old"[^>]*checked/);
  assert.match(f.html, /没有提取任务的 3 封邮件/);
  assert.match(f.html, /另有 2 封验证码、登录与安全提醒类邮件，已由系统筛除，未发送给 AI/);
  assert.match(f.html, /从最近 30 封邮件里找到 2 项任务或通知，其中 1 项已过期，默认不加入/);
  assert.doesNotMatch(f.html, /过滤|送入|未读取内容/);
  assert.ok(f.html.indexOf('class="mail-toolbar"') < f.html.indexOf('data-mail-account="ma_1"'), "page actions sit above the mailboxes");
  assert.match(f.html, /加入任务（1 项）/);
  await f.ui.click(button({ mailAction: "decide", account: "ma_1" }));
  const decision = f.calls.find(call => call.path.endsWith("/trial/decision"));
  assert.deepEqual(decision.body, { run: 1, add_item_ids: ["fresh"], missed_mail_ids: [] });
  assert.equal(f.refreshes, 1);
  assert.deepEqual(f.toasts, ["已加入 1 项"]);
  assert.doesNotMatch(f.ui.render(), /试跑结果/);
});

test("skipping the trial sends skipped and marking a missed mail is submitted", async t => {
  const f = fixture(t);
  await f.ui.load();
  f.ui.input({ dataset: { account: "ma_1", mailTrialMissed: "m2" }, checked: true, matches: sel => sel === "[data-mail-trial-missed]" });
  f.ui.input({ dataset: { account: "ma_1", mailTrialItem: "fresh" }, checked: false, matches: sel => sel === "[data-mail-trial-item]" });
  assert.match(f.html, /提交标记/);
  await f.ui.click(button({ mailAction: "skip", account: "ma_1" }));
  const decision = f.calls.find(call => call.path.endsWith("/trial/decision"));
  assert.deepEqual(decision.body, { run: 1, add_item_ids: [], missed_mail_ids: [], skipped: true });
});

test("paused mailboxes explain the pause and offer the matching action", async t => {
  const f = fixture(t, { "/api/mail/accounts": { accounts: [
    { ...account, account_id: "a1", state: "paused_auth", trial: { state: "ready", decided: true } },
    { ...account, account_id: "a2", state: "paused_volume", counts: { ...account.counts, held: 7 }, trial: { state: "ready", decided: true } },
  ], limit: 2 } });
  await f.ui.load();
  assert.match(f.html, /授权码已失效/);
  assert.match(f.html, /还有 7 封暂停识别/);
  assert.match(f.html, /data-mail-action="resume" data-account="a2"/);
  assert.match(f.html, /最多绑定 2 个邮箱/);
  assert.match(f.html, /data-mail-action="add" disabled/);
  assert.match(f.html, /data-nav="history:mail:a1">导入记录/);
  assert.match(f.html, /data-nav="history:mail:a2">导入记录/);
});

test("flagged mail tasks show a keep chip until they are done, and the drawer names the mail", () => {
  const task = { id: "t1", title: "交作业", status: "todo", content_type: "task", source: "邮箱", reviewPending: true,
    mailOrigin: { accountId: "ma_1", senderName: "张老师", senderAddress: "t@pku.edu.cn", subject: "第五次作业", receivedAt: "2026-12-08T03:12:00Z" } };
  assert.match(renderTaskRow(task), /data-task-keep="t1"[^>]*>待核对</);
  assert.match(renderTaskRow(task), /has-review/);
  assert.doesNotMatch(renderTaskRow({ ...task, status: "done" }), /待核对/);
  assert.doesNotMatch(renderTaskRow({ ...task, reviewPending: undefined }), /待核对/);
  const drawer = renderTaskDrawer({ task, escapeHtml: esc, icon: () => "", deadlineLabel: () => "" });
  assert.match(drawer, /来自邮件/);
  assert.match(drawer, /第五次作业/);
  assert.match(drawer, /data-task-keep="t1"/);
});

test("mail additions count only mail tasks created after the last visit", () => {
  const tasks = [
    { mailOrigin: {}, createdAt: "2026-12-09T10:00:00Z", reviewPending: true },
    { mailOrigin: {}, createdAt: "2026-12-09T11:00:00Z" },
    { mailOrigin: {}, createdAt: "2026-12-08T10:00:00Z" },
    { createdAt: "2026-12-09T12:00:00Z" },
  ];
  assert.equal(mailAdditions(tasks, null), null);
  assert.deepEqual(mailAdditions(tasks, "2026-12-09T00:00:00Z"), { count: 2, flagged: 1 });
});

test("the guide counts a mailbox once its trial is settled", () => {
  assert.equal(mailGuideDone(undefined), null);
  assert.equal(mailGuideDone([]), false);
  assert.equal(mailGuideDone([{ trial: { state: "ready", decided: false } }]), false);
  assert.equal(mailGuideDone([{ trial: { state: "ready", decided: true } }]), true);
  assert.equal(mailGuideDone([{ trial: { state: "failed", decided: false } }]), true);
});

test("binding sends the typed fields even though the form is locked while it waits", async t => {
  const f = fixture(t, { "/api/mail/accounts": { accounts: [], limit: 5 } });
  await f.ui.load();
  const fields = [field("address", " s@stu.pku.edu.cn "), field("password", "app-code"), field("consent", "on", { checked: true })];
  const submitButton = { type: "submit", disabled: false, textContent: "绑定邮箱", dataset: {} };
  const form = {
    dataset: { mailForm: "bind" }, isConnected: true,
    querySelector: sel => sel === '[type="submit"]' ? submitButton : fields.find(item => sel === `[name="${item.name}"]`) || null,
    querySelectorAll: () => [...fields, submitButton],
  };
  // Browser FormData skips disabled controls.
  t.mock.property(globalThis, "FormData", class { constructor(target) { this.map = new Map(target.querySelectorAll().filter(item => item.name && !item.disabled).map(item => [item.name, item.value])); } get(name) { return this.map.get(name) ?? null; } });
  t.mock.method(globalThis, "fetch", async (path, options = {}) => {
    if (path === "/api/mail/accounts" && options.method === "POST") {
      const body = JSON.parse(options.body);
      assert.equal(body.address, "s@stu.pku.edu.cn");
      assert.equal(body.password, "app-code");
      assert.deepEqual(Object.keys(body).sort(), ["address", "consent_version", "password"]);
      assert.equal(body.consent_version, "mail-2026-12b");
      return { ok: false, status: 401, json: async () => ({ error: "x", code: "auth_failed" }) };
    }
    throw new Error("Unexpected request: " + path);
  });
  await f.ui.submit(form);
  assert.equal(submitButton.textContent, "绑定邮箱");
  assert.equal(submitButton.disabled, false);
});

test("the trial labels each item's type and offers a limited rerun", async t => {
  const f = fixture(t);
  await f.ui.load();
  assert.match(f.html, /课程作业、考试、选课/);
  assert.match(f.html, /今天还能重跑 2 次/);
  assert.doesNotMatch(f.html, /data-mail-action="rerun"[^>]*disabled/);
  assert.doesNotMatch(f.html, /识别类别/);
  t.mock.method(globalThis, "fetch", async (path, options = {}) => {
    assert.equal(path, "/api/mail/accounts/ma_1/trial/rerun");
    assert.equal(options.method, "POST");
    return { ok: true, status: 202, json: async () => ({ ...trial, state: "running", run: 2, items: [], reruns_left: 1, progress: { total: 30, done: 4 } }) };
  });
  await f.ui.click(button({ mailAction: "rerun", account: "ma_1" }));
  assert.match(f.html, /正在按当前偏好重新识别/);
  assert.match(f.html, /已处理 4 \/ 30 封/);
});

test("a used-up rerun is disabled and the server's limit is explained", async t => {
  const f = fixture(t, { "/api/mail/accounts/ma_1/trial": { ...trial, run: 4, reruns_left: 0 } });
  await f.ui.load();
  assert.match(f.html, /第 4 次识别/);
  assert.match(f.html, /今天的重跑次数已用完/);
  assert.match(f.html, /data-mail-action="rerun"[^>]*disabled/);
});

test("the rerun limit error is shown on the mailbox", async t => {
  const f = fixture(t);
  await f.ui.load();
  t.mock.method(globalThis, "fetch", async () => ({ ok: false, status: 429, json: async () => ({ error: "x", code: "rerun_limited" }) }));
  await f.ui.click(button({ mailAction: "rerun", account: "ma_1" }));
  assert.match(f.html, /今天的重跑次数已用完，明天再试/);
});

test("the profile form becomes a full PUT body and rejects bad input", () => {
  const values = new Map([["stage", "master"], ["entry_year", " 2024 "], ["department", ""], ["notes", " 实验室的邮件都要 "], ["type:course_work", "on"]]);
  const get = { get: name => values.get(name) ?? null };
  const configurable = types.filter(type => type.configurable);
  assert.deepEqual(profileBody(get, configurable, "mail-2026-12b").body, {
    identity: { stage: "master", entry_year: 2024, department: null },
    types: { course_work: true, talk: false, survey: false }, notes: "实验室的邮件都要", consent_version: "mail-2026-12b",
  });
  values.set("entry_year", "24");
  assert.match(profileBody(get, configurable, "v").error, /入学年份/);
  values.set("entry_year", ""); values.set("stage", "teacher");
  assert.equal(profileBody(get, configurable, "v").body.identity.stage, null);
  values.set("notes", "字".repeat(301));
  assert.match(profileBody(get, configurable, "v").error, /300/);
});

test("saving the profile sends identity, types, notes and the current consent", async t => {
  const f = fixture(t);
  await f.ui.load();
  const form = fakeForm(t, "profile", [field("stage", "undergraduate"), field("entry_year", "2025"), field("department", "信息学院"),
    field("type:course_work", "on", { checked: true }), field("type:talk", "on", { checked: false }), field("type:survey", "on", { checked: true }),
    field("notes", "不要讲座"), field("consent", "on", { checked: true })]);
  let sent;
  t.mock.method(globalThis, "fetch", async (path, options = {}) => {
    assert.equal(path, "/api/mail/profile");
    assert.equal(options.method, "PUT");
    sent = JSON.parse(options.body);
    return { ok: true, status: 200, json: async () => ({ ...profile, ...sent, consent_version: "mail-2026-12b", updated_at: "x" }) };
  });
  await f.ui.submit(form);
  assert.deepEqual(sent, { identity: { stage: "undergraduate", entry_year: 2025, department: "信息学院" },
    types: { course_work: true, talk: false, survey: true }, notes: "不要讲座", consent_version: "mail-2026-12b" });
  assert.deepEqual(f.toasts, ["识别偏好已保存，可以在试跑结果里按新偏好重跑"]);
  assert.equal(form.submitButton.disabled, false);
});

test("an invalid profile is caught before anything is sent", async t => {
  const f = fixture(t);
  await f.ui.load();
  const form = fakeForm(t, "profile", [field("entry_year", "1999")]);
  t.mock.method(globalThis, "fetch", async () => { throw new Error("should not send"); });
  await f.ui.submit(form);
  assert.equal(form.error.hidden, false);
  assert.match(form.error.textContent, /入学年份/);
});

test("the preference dialog shows saved values and asks for the new consent only when it is missing", async t => {
  for (const [consent, asked] of [[null, true], ["mail-2026-12", true], ["mail-2026-12b", false]]) {
    const f = fixture(t, { "/api/mail/profile": { ...profile, consent_version: consent, notes: "实验室", identity: { stage: "phd", entry_year: 2023, department: null } } });
    await f.ui.load();
    await f.ui.click(button({ mailAction: "profile" }));
    const dialog = f.dialogs.at(-1);
    assert.match(dialog, /<option value="phd" selected>/);
    assert.match(dialog, /value="2023"/);
    assert.match(dialog, /name="type:survey" >/);
    assert.match(dialog, /name="type:talk" checked/);
    assert.doesNotMatch(dialog, /type:blocked|type:other/);
    assert.match(dialog, />实验室<\/textarea>/);
    assert.equal(/name="consent"/.test(dialog), asked);
  }
});

test("paused mailboxes become one task-page alert until each pause is dismissed", () => {
  const a = { account_id: "a1", address: "a@qq.com", state: "paused_auth" };
  const b = { account_id: "a2", address: "b@163.com", state: "paused_volume" };
  assert.equal(mailPauseAlert([{ ...a, state: "active" }]), null);
  assert.match(mailPauseAlert([a]).message, /a@qq\.com 的授权码已失效/);
  assert.match(mailPauseAlert([b]).message, /b@163\.com 短时间内新邮件太多/);
  const both = mailPauseAlert([a, b]);
  assert.match(both.message, /a@qq\.com、b@163\.com 已暂停检查新邮件/);
  assert.deepEqual(both.keys, ["a1:paused_auth", "a2:paused_volume"]);
  assert.equal(mailPauseAlert([a], new Set(["a1:paused_auth"])), null);
  assert.ok(mailPauseAlert([a], new Set(["a1:paused_volume"])), "a new kind of pause alerts again");
});

test("the page-level alert waits for the account list", async t => {
  const f = fixture(t, { "/api/mail/accounts": { accounts: [{ ...account, state: "paused_auth" }], limit: 5 } });
  assert.equal(f.ui.pauseAlert(new Set()), null);
  await f.ui.ensureAccounts();
  assert.match(f.ui.pauseAlert(new Set()).message, /授权码已失效/);
});

test("deleting a flagged mail task can turn its type off with the saved preferences", async t => {
  const saved = { ...profile, identity: { stage: "master", entry_year: 2024, department: "数学" }, notes: "要讲座", consent_version: "mail-2026-12b" };
  const f = fixture(t, { "/api/mail/profile": saved });
  assert.deepEqual(await f.ui.typeChoice("talk"), { id: "talk", label: "讲座、论坛、学术报告" });
  assert.equal(await f.ui.typeChoice("survey"), null, "a type already off is not offered");
  assert.equal(await f.ui.typeChoice("other"), null, "a fixed type is not offered");
  assert.equal(await f.ui.typeChoice(undefined), null);
  let sent;
  t.mock.method(globalThis, "fetch", async (path, options = {}) => {
    assert.equal(path, "/api/mail/profile"); assert.equal(options.method, "PUT");
    sent = JSON.parse(options.body);
    return { ok: true, status: 200, json: async () => ({ ...saved, ...sent }) };
  });
  assert.equal(await f.ui.disableType("talk"), true);
  assert.deepEqual(sent, { consent_version: "mail-2026-12b", types: { talk: false } });
});

test("turning a type off without the current consent opens the preferences instead", async t => {
  const f = fixture(t);
  assert.equal(await f.ui.disableType("talk"), false);
  assert.equal(f.calls.filter(call => call.method === "PUT").length, 0);
  assert.match(f.dialogs.at(-1), /识别偏好/);
});

test("binding failures name the fix for a wrong code, IMAP switched off and an unreachable server", async t => {
  const f = fixture(t, { "/api/mail/accounts": { accounts: [], limit: 5 } });
  await f.ui.load();
  const form = fakeForm(t, "bind", [field("address", "me@qq.com"), field("password", "x"), field("consent", "on", { checked: true })]);
  let reply;
  t.mock.method(globalThis, "fetch", async () => reply);
  for (const [code, status, pattern] of [["auth_failed", 401, /不是邮箱登录密码/], ["imap_disabled", 401, /还没开启 IMAP/], ["imap_unreachable", 502, /网络问题/]]) {
    reply = { ok: false, status, json: async () => ({ error: "x", code }) };
    await f.ui.submit(form);
    assert.match(form.error.textContent, pattern, code);
  }
});

test("typing a supported address shows only that mailbox's own steps and names its code", async t => {
  const f = fixture(t, { "/api/mail/providers": { consent_version: "mail-2026-12b", providers: [
    { id: "qq", label: "QQ邮箱", domains: ["qq.com"], password_label: "授权码", help_url: "https://q" },
    { id: "gmail", label: "Gmail", domains: ["gmail.com"], password_label: "应用专用密码", help_url: "https://g" },
  ] } });
  await f.ui.load();
  await f.ui.click(button({ mailAction: "add" }));
  const dialog = f.dialogs.at(-1);
  assert.match(dialog, /怎么获取QQ邮箱的授权码<\/p><ol><li>/);
  assert.doesNotMatch(dialog, /href="https:\/\/q"/, "an unchecked help page is not linked");
  assert.match(dialog, /href="https:\/\/g"[^>]*>Gmail的官方说明/);
  assert.equal((dialog.match(/class="mail-guide"[^>]*hidden/g) || []).length, 2, "every guide starts hidden");
  const guides = [{ dataset: { mailHelp: "qq.com" }, hidden: true }, { dataset: { mailHelp: "gmail.com" }, hidden: true }];
  const label = { textContent: "授权码" }, pending = { hidden: false };
  const form = { querySelectorAll: () => guides, querySelector: sel => sel === "[data-mail-help-pending]" ? pending : label };
  const address = value => ({ name: "address", value, dataset: {}, closest: () => form });
  assert.equal(f.ui.input(address(" Me@Gmail.com ")), true);
  assert.deepEqual(guides.map(guide => guide.hidden), [true, false]);
  assert.equal(label.textContent, "应用专用密码");
  assert.equal(pending.hidden, true);
  f.ui.input(address("me@example.org"));
  assert.deepEqual(guides.map(guide => guide.hidden), [true, true]);
  assert.equal(label.textContent, "授权码");
  assert.equal(pending.hidden, false);
});

test("a mail left out by a closed type names that type", async t => {
  const f = fixture(t, { "/api/mail/accounts/ma_1/trial": { ...trial, items: [], summary: { ...trial.summary, items: 0, sensitive: 0 },
    unextracted: [{ ...mail, mail_id: "a", reason: "category_ignored", type: "talk" }, { ...mail, mail_id: "b", reason: "category_ignored", type: "blocked" },
      { ...mail, mail_id: "c", reason: "category_ignored" }, { ...mail, mail_id: "d", reason: "no_items" }] } });
  await f.ui.load();
  await tick();
  assert.match(f.html, /讲座、论坛、学术报告，你在识别偏好里关闭了/);
  assert.match(f.html, /广告推广、验证码、登录与安全提醒，不会提取/);
  assert.match(f.html, /按你的识别偏好不需要提取/);
  assert.match(f.html, /没有需要你处理的事/);
  assert.match(f.html, /最近 30 封邮件里没有找到需要加入的任务或通知/);
  assert.doesNotMatch(f.html, /已由系统筛除/);
});

test("without a mailbox the add button stays the main action under the empty state", async t => {
  const f = fixture(t, { "/api/mail/accounts": { accounts: [], limit: 5 } });
  await f.ui.load();
  assert.ok(f.html.indexOf("还没有绑定邮箱") < f.html.indexOf('class="mail-toolbar"'));
  assert.match(f.html, /class="btn primary" data-mail-action="add"/);
});

test("unbinding asks in the app's own dialog and only removes after confirming", async t => {
  const f = fixture(t, { "/api/mail/accounts/ma_1/remove": {} });
  await f.ui.load();
  await f.ui.click(button({ mailAction: "remove", account: "ma_1" }));
  assert.equal(f.confirms.length, 1);
  assert.match(f.confirms[0].title, /解绑/);
  assert.equal(f.confirms[0].danger, true);
  assert.ok(!f.calls.some(call => call.path.endsWith("/remove")), "cancel keeps the mailbox");
  assert.match(f.confirms[0].option, /移入回收站/);
  f.answer({ checked: false });
  await f.ui.click(button({ mailAction: "remove", account: "ma_1" }));
  const call = f.calls.find(call => call.path === "/api/mail/accounts/ma_1/remove");
  assert.deepEqual(call.body, {});
  assert.match(f.toasts.at(-1), /已解绑/);
});

test("unbinding can move the mailbox's tasks to the trash", async t => {
  const f = fixture(t, { "/api/mail/accounts/ma_1/remove": { trashed: 3 } });
  await f.ui.load();
  f.answer({ checked: true });
  await f.ui.click(button({ mailAction: "remove", account: "ma_1" }));
  assert.deepEqual(f.calls.find(call => call.path === "/api/mail/accounts/ma_1/remove").body, { delete_tasks: true });
  assert.equal(f.toasts.at(-1), "邮箱已解绑，3 项任务和通知已移入回收站");
  assert.ok(f.refreshes >= 1, "the task list reloads");
});

test("a failed trial offers a rerun while today's reruns last", async t => {
  const failed = { ...trial, state: "failed", items: [], unextracted: [], reruns_left: 2 };
  const f = fixture(t, { "/api/mail/accounts/ma_1/trial": failed,
    "/api/mail/accounts/ma_1/trial/rerun": { ...trial, state: "running", run: 2, items: [], unextracted: [], progress: { done: 0, total: 30 } } });
  await f.ui.load();
  f.ui.render();
  let html = f.ui.render();
  assert.match(html, /试跑没有完成/);
  assert.match(html, /今天还能重新试跑 2 次/);
  assert.match(html, /data-mail-action="rerun"[^>]*>重新试跑/);
  await f.ui.click(button({ mailAction: "rerun", account: "ma_1" }));
  assert.ok(f.calls.some(call => call.path === "/api/mail/accounts/ma_1/trial/rerun" && call.method === "POST"));
  assert.match(f.ui.render(), /正在按当前偏好重新识别/);
});

test("a failed trial with no reruns left says so and disables the button", async t => {
  const f = fixture(t, { "/api/mail/accounts/ma_1/trial": { ...trial, state: "failed", items: [], unextracted: [], reruns_left: 0 } });
  await f.ui.load();
  const html = f.ui.render();
  assert.match(html, /今天的重跑次数已用完/);
  assert.match(html, /data-mail-action="rerun"[^>]*disabled[^>]*>重新试跑/);
});
test("mailbox status uses this check only and exposes the matching receipt", async t => {
  const receipt = { import_id: "mc_current", run: "check", imported_at: "2026-12-09T09:00:00Z",
    listed: true, added: 3, updated: 1, failed: 1, failure_reason: "model_timeout" };
  const f = fixture(t, { "/api/mail/accounts": { accounts: [{ ...account, last_import: receipt,
    counts: { ...account.counts, added_tasks: 102 } }] } });
  await f.ui.load();
  assert.match(f.html, /data-history-focus="mail:ma_1" data-history-target="mc_current"/);
  assert.match(f.html, /新增 3 项 · 修改 1 项 · 1 条失败，模型未在规定时间内完成识别/);
  assert.match(f.html, /绑定以来自动加入 102/);
  assert.equal(f.ui.findReceipt("ma_1", "mc_old"), null);
  assert.equal(f.ui.findReceipt("ma_2", "mc_current"), null);
});

test("a failed mailbox refresh cannot turn an accepted decision into a failed submission", async t => {
  const f = fixture(t);
  await f.ui.load();
  await tick();
  const fetchWithReceipts = globalThis.fetch;
  t.mock.method(globalThis, "fetch", (path, ...args) => path === "/api/mail/accounts"
    ? Promise.reject(new TypeError("offline")) : fetchWithReceipts(path, ...args));
  await f.ui.click(button({ mailAction: "decide", account: "ma_1" }));
  assert.match(f.html, /选择已保存，最新结果暂时无法显示/);
  assert.doesNotMatch(f.html, /加入任务（1 项）/);
  assert.equal(f.calls.filter(call => call.path.endsWith("/trial/decision")).length, 1);
});


test("another tab's rerun replaces stale choices while a same-run refresh preserves edits", async t => {
  const latest = structuredClone(trial);
  const f = fixture(t, { "/api/mail/accounts/ma_1/trial": latest });
  await f.ui.load();
  f.ui.input({ dataset: { account: "ma_1", mailTrialItem: "fresh" }, checked: false, matches: s => s === "[data-mail-trial-item]" });
  f.ui.input({ dataset: { account: "ma_1", mailTrialMissed: "m2" }, checked: true, matches: s => s === "[data-mail-trial-missed]" });
  await f.ui.load(true);
  assert.doesNotMatch(f.html, /data-mail-trial-item="fresh"[^>]*checked/);
  assert.match(f.html, /data-mail-trial-missed="m2"[^>]*checked/);
  latest.run++;
  latest.items[0].item_id = "second";
  latest.unextracted = [];
  await f.ui.load(true);
  assert.match(f.html, /data-mail-trial-item="second"[^>]*checked/);
  await f.ui.click(button({ mailAction: "decide", account: "ma_1" }));
  const decision = f.calls.find(call => call.path.endsWith("/trial/decision"));
  assert.deepEqual(decision.body, { run: 2, add_item_ids: ["second"], missed_mail_ids: [] });
});

test("a stale decision never retries the write, even if reloading the mailbox fails", async t => {
  const latest = structuredClone(account);
  const f = fixture(t, { "/api/mail/accounts": { accounts: [latest], limit: 5 } });
  await f.ui.load();
  const previous = globalThis.fetch;
  let writes = 0, offline = true;
  t.mock.method(globalThis, "fetch", async (path, options) => {
    if (path.endsWith("/decision")) {
      writes++;
      return { ok: false, status: 409, json: async () => ({ error: { code: "trial_changed", message: "stale" } }) };
    }
    if (offline && path.endsWith("/accounts")) throw new Error("offline");
    return previous(path, options);
  });
  await f.ui.click(button({ mailAction: "skip", account: "ma_1" }));
  assert.match(f.html, /试跑结果已更新/);
  assert.match(f.html, /data-mail-action="retry"/);
  assert.doesNotMatch(f.html, /data-mail-action="skip"/);
  offline = false;
  latest.trial.decided = true;
  await f.ui.click(button({ mailAction: "retry" }));
  assert.doesNotMatch(f.html, /data-mail-action="(?:retry|decide|skip)"/);
  assert.deepEqual(f.toasts, []);
  assert.equal(writes, 1);
});

test("an older background trial cannot replace a rerun that already started", async t => {
  const f = fixture(t);
  await f.ui.load();
  let release, entered;
  const deferred = new Promise(resolve => { release = resolve; });
  const start = new Promise(resolve => { entered = resolve; });
  const previous = globalThis.fetch;
  t.mock.method(globalThis, "fetch", async (path, options) => {
    if (path.endsWith("/trial")) { entered(); await deferred; }
    if (path.endsWith("/rerun")) return { ok: true, json: async () => ({ ...trial, run: 2, state: "running" }) };
    return previous(path, options);
  });
  const reading = f.ui.load(true);
  await start;
  try { await f.ui.click(button({ mailAction: "rerun", account: "ma_1" })); }
  finally { release(); }
  await reading;
  assert.match(f.html, /正在按当前偏好重新识别/);
  assert.doesNotMatch(f.html, /data-mail-trial-item="fresh"/);
});

test("a trial read failure is distinct from a running trial and can be retried", async t => {
  const f = fixture(t);
  const previous = globalThis.fetch;
  let failed = true;
  t.mock.method(globalThis, "fetch", async (path, options) => {
    if (failed && path.endsWith("/trial")) return { ok: false, status: 503, json: async () => ({ error: "private fixture" }) };
    return previous(path, options);
  });
  await f.ui.load();
  assert.match(f.html, /暂时无法读取试跑结果/);
  assert.doesNotMatch(f.html, /正在试跑最近|private fixture/);
  failed = false;
  await f.ui.click(button({ mailAction: "retry", account: "ma_1" }));
  assert.match(f.html, /data-mail-trial-item="fresh"/);
  assert.doesNotMatch(f.html, /暂时无法读取试跑结果/);
});

test("the checklist and mailbox page share an in-flight account summary read", async t => {
  const f = fixture(t);
  await Promise.all([f.ui.ensureAccounts(), f.ui.load()]);
  assert.equal(f.calls.filter(call => call.path === "/api/mail/accounts").length, 1);
});

test("unlinking a shared source refreshes the task even when no task moved to trash", async t => {
  const f = fixture(t, { "/api/mail/accounts/ma_1/remove": { trashed: 0 } });
  await f.ui.load();
  f.answer({ checked: true });
  await f.ui.click(button({ mailAction: "remove", account: "ma_1" }));
  assert.equal(f.refreshes, 1);
  assert.equal(f.ui.boundAccounts().length, 0);
});

test("a failed list refresh after unlinking does not suggest removing the account again", async t => {
  const f = fixture(t, { "/api/mail/accounts/ma_1/remove": { trashed: 1 } }, () => { throw new Error("offline"); });
  await f.ui.load();
  f.answer({ checked: true });
  await f.ui.click(button({ mailAction: "remove", account: "ma_1" }));
  assert.equal(f.ui.boundAccounts().length, 0);
  assert.match(f.toasts.at(-1), /已解绑.*刷新/);
});
