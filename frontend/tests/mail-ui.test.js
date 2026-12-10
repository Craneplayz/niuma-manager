import test from "node:test";
import assert from "node:assert/strict";

globalThis.window = new EventTarget();
globalThis.sessionStorage = { getItem: () => null };
const { session } = await import("../src/team-store.js");
const { createMailUI, mailGuideDone, defaultSelection, decisionBody, mailAdditions, dueLabel } = await import("../src/mail-ui.js");
const { renderTaskRow } = await import("../src/task-views.js");
const { renderTaskDrawer } = await import("../src/task-drawer.js");

const esc = value => String(value ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const tick = () => new Promise(resolve => setImmediate(resolve));
const mail = { mail_id: "m1", subject: "第五次作业", sender_name: "张老师", sender_address: "t@pku.edu.cn", received_at: "2026-12-08T03:12:00Z" };
const trial = {
  contract_version: "mail-import/0.1", account_id: "ma_1", state: "ready", progress: { total: 30, done: 30 },
  summary: { scanned: 30, filtered: 20, sensitive: 2, recognized: 10, items: 2, expired_items: 1 },
  items: [
    { item_id: "fresh", content_type: "task", title: "交作业", due: { date: "2026-12-12", precision: "datetime", time: "23:59" }, course: "数据结构", expired: false, needs_review: true, evidence: ["12 月 12 日前提交"], mail },
    { item_id: "old", content_type: "notice", title: "旧讲座", due: { date: "2026-11-01", precision: "date" }, course: null, expired: true, needs_review: false, evidence: [], mail },
  ],
  unextracted: [{ ...mail, mail_id: "m2", subject: "本周讲座预告", reason: "no_items" }],
  decision: null,
};
const account = {
  account_id: "ma_1", address: "s@stu.pku.edu.cn", provider: "pku_stu", state: "active", bound_at: "2026-12-09T08:00:00Z",
  last_checked_at: null, next_check_at: null, last_error: null, categories: { course_admin: "recognize" },
  counts: { processed: 0, filtered: 0, recognized: 0, added_tasks: 0, added_notices: 0, failed: 0, held: 0 },
  trial: { state: "ready", decided: false },
};

function fixture(t, overrides = {}) {
  session.user = { id: "owner" };
  session.changing = false;
  const calls = [];
  let html = "", refreshes = 0;
  t.mock.method(globalThis, "fetch", async (path, options = {}) => {
    calls.push({ path, method: options.method || "GET", body: options.body ? JSON.parse(options.body) : undefined });
    const routes = {
      "/api/mail/providers": { providers: [{ id: "pku_stu", label: "北大学生邮箱", domains: ["stu.pku.edu.cn"], password_label: "客户端授权密码", help_url: "" }], consent_version: "mail-2026-12" },
      "/api/mail/categories": { categories: [{ id: "course_admin", label: "课程与教务", description: "", default: "recognize", configurable: true }, { id: "other", label: "其他", default: "recognize", configurable: false }] },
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
  const toasts = [];
  const ui = createMailUI({
    escapeHtml: esc, icon: () => "", isVisible: () => true, isDemo: () => false,
    render: () => { html = ui.render(); }, refresh: async () => { refreshes++; }, toast: message => toasts.push(message),
    openDialog() {}, closeDialog() {},
  });
  t.after(() => { ui.reset(); session.user = null; });
  return { ui, calls, toasts, get html() { return html; }, get refreshes() { return refreshes; } };
}
const button = (data) => ({ dataset: data });

test("trial preselects unexpired items and leaves expired ones unchecked", () => {
  assert.deepEqual([...defaultSelection(trial)], ["fresh"]);
  assert.deepEqual(decisionBody({ items: new Set(["b", "a"]), missed: new Set(["m"]) }), { add_item_ids: ["a", "b"], missed_mail_ids: ["m"] });
  assert.deepEqual(decisionBody({ items: new Set(["a"]), missed: new Set() }, true), { add_item_ids: [], missed_mail_ids: [], skipped: true });
  assert.equal(dueLabel({ date: "2026-12-12", time: "23:59" }), "12月12日 23:59 截止");
  assert.equal(dueLabel(null, true), "未注明时间");
});

test("the mail page loads the pending trial and adds the default selection", async t => {
  const f = fixture(t);
  await f.ui.load();
  await tick();
  assert.match(f.html, /data-mail-trial-item="fresh"[^>]*checked/);
  assert.doesNotMatch(f.html, /data-mail-trial-item="old"[^>]*checked/);
  assert.match(f.html, /未提取的 1 封邮件/);
  assert.match(f.html, /加入任务（1 项）/);
  await f.ui.click(button({ mailAction: "decide", account: "ma_1" }));
  const decision = f.calls.find(call => call.path.endsWith("/trial/decision"));
  assert.deepEqual(decision.body, { add_item_ids: ["fresh"], missed_mail_ids: [] });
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
  assert.deepEqual(decision.body, { add_item_ids: [], missed_mail_ids: [], skipped: true });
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
  const field = (name, value, extra = {}) => ({ name, value, disabled: false, checked: false, ...extra });
  const fields = [field("address", " s@stu.pku.edu.cn "), field("password", "app-code"), field("consent", "on", { checked: true }),
    field("category:course_admin", "on", { checked: false })];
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
      assert.deepEqual(body.categories, { course_admin: "ignore" });
      return { ok: false, status: 401, json: async () => ({ error: "x", code: "auth_failed" }) };
    }
    throw new Error("Unexpected request: " + path);
  });
  await f.ui.submit(form);
  assert.equal(submitButton.textContent, "绑定邮箱");
  assert.equal(submitButton.disabled, false);
});
