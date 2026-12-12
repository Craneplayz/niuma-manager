import test from "node:test";
import assert from "node:assert/strict";
import { batchKind, buildSections, renderSections, focusKeys, historyTime, PAGE_SIZE } from "../src/import-history-view.js";

const esc = value => String(value).replace(/[&<>"']/g, ch => `&#${ch.charCodeAt(0)};`);
const entry = (id, time, extra = {}) => ({ id, time, render: () => `<i>${id}</i>`, ...extra });
const render = (entries, open = new Map(), shown = new Map()) => renderSections(buildSections(entries), { esc, open, shown });

test("batches fall back to a source when the server sends no importKind", () => {
  assert.equal(batchKind({ importKind: "public" }), "public");
  assert.equal(batchKind({ request: { records: [{ platform: "email" }] } }), "mail");
  assert.equal(batchKind({ request: { records: [{ platform: "teaching_web" }] } }), "teaching");
  assert.equal(batchKind({ importSource: "教学网", request: { records: [] } }), "teaching");
  assert.equal(batchKind({ request: { records: [{ platform: "wechat" }] } }), "text");
  assert.equal(batchKind({ importKind: "nonsense", request: {} }), "text");
});

test("four sections always render in order, empty ones point to their source", () => {
  const html = render([entry("t1", "2026-12-10T06:00:00Z", { kind: "text" })]);
  const order = [...html.matchAll(/data-history-group="([a-z]+)"/g)].map(match => match[1]);
  assert.deepEqual(order, ["teaching", "mail", "text", "public"]);
  assert.match(html, /还没有邮件导入记录。 <button type="button" class="mail-link" data-nav="mail">去绑定邮箱<\/button>/);
  assert.doesNotMatch(html, /还没有粘贴识别/);
  assert.match(html, /文本与文件<\/span><span class="history-meta">最近 12月10日 14:00 · 共 1 次<\/span>/);
});

test("mail records group by mailbox, newest mailbox first, with run labels", () => {
  const html = render([
    entry("a1", "2026-12-09T01:00:00Z", { kind: "mail", mail: { accountId: "ma_a", address: "a@qq.com", run: "trial" } }),
    entry("b1", "2026-12-10T01:00:00Z", { kind: "mail", mail: { accountId: "ma_b", address: "b@163.com", run: "check" } }),
    entry("a2", "2026-12-09T05:00:00Z", { kind: "mail", error: true, mail: { accountId: "ma_a", address: "a@qq.com", run: "check", unbound: true } }),
  ], new Map([["mail", true]]));
  const mailbox = [...html.matchAll(/data-history-group="mail:(ma_[ab])"/g)].map(match => match[1]);
  assert.deepEqual(mailbox, ["ma_b", "ma_a"]);
  assert.match(html, /a@qq\.com<\/span><span class="mail-flag">已解绑<\/span>/);
  assert.match(html, /data-history-group="mail:ma_a" open/, "a mailbox with a problem opens by itself");
  assert.match(html, /data-history-group="mail:ma_b" >/);
  assert.ok(html.indexOf("<i>a2</i>") < html.indexOf("<i>a1</i>"), "newest record first");
  assert.match(html, /history-entry-label">定时检查<\/span><\/p><div class="history-entry-body"><i>a2/);
  assert.match(html, /history-entry-label">试跑<\/span><\/p><div class="history-entry-body"><i>a1/);
  assert.match(html, /邮箱<\/span><span class="history-meta">最近 [^<]+ · 共 3 次 · <span class="history-error-count">1 次有问题/);
});

test("sections with errors open by default but the user's choice wins", () => {
  const entries = [entry("x", "2026-12-10T01:00:00Z", { kind: "teaching", error: true })];
  assert.match(render(entries), /data-history-group="teaching" open/);
  assert.match(render(entries, new Map([["teaching", false]])), /data-history-group="teaching" >/);
});

test("long sections show a page at a time and keep pinned records", () => {
  const entries = Array.from({ length: PAGE_SIZE + 3 }, (_, i) =>
    entry("e" + i, new Date(Date.UTC(2026, 11, 1, i)).toISOString(), { kind: "text", pinned: i === 0 }));
  const html = render(entries);
  assert.match(html, /<i>e0<\/i>/, "pinned record stays visible although it is the oldest");
  assert.equal((html.match(/<i>e\d+<\/i>/g) || []).length, PAGE_SIZE + 1);
  assert.match(html, /data-history-more="text">显示更早的 2 次/);
  const more = render(entries, new Map(), new Map([["text", 30]]));
  assert.doesNotMatch(more, /data-history-more/);
});

test("focus keys open the section and the mailbox", () => {
  assert.deepEqual(focusKeys("mail:ma_1"), ["mail", "mail:ma_1"]);
  assert.deepEqual(focusKeys("teaching"), ["teaching"]);
  assert.deepEqual(focusKeys("bogus"), []);
  assert.deepEqual(focusKeys(""), []);
  assert.equal(historyTime("nope"), "");
});

test("a closed section or mailbox does not build any record cards", () => {
  let calls = 0;
  const rows = [entry("a", "2026-12-01T01:00:00Z", {
    kind: "mail", mail: { accountId: "box" }, render() { calls++; return "card"; },
  })];
  render(rows);
  render(rows, new Map([["mail", true]]));
  assert.equal(calls, 0);
  render(rows, new Map([["mail", true], ["mail:box", true]]));
  assert.equal(calls, 1);
});
