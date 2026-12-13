import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import { cue, frame, header, history, memory, performanceMs, settings, wechat } from "../src/butler-view.js";
import { Element } from "./harness/dom.js";

const contract = name => JSON.parse(readFileSync(new URL("../../contracts/" + name, import.meta.url), "utf8"));
const { state, pairResult } = contract("examples/butler-v01.json");
const schema = contract("schemas/butler-v0.1.schema.json");
const esc = text => String(text).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
function view(markup) {
  const root = new Element("div");
  root.innerHTML = markup;
  return root;
}

test("the same conversation renders ordered Weixin replies, addressable choices and deep links", () => {
  const page = view(history(state, esc));
  assert.equal(page.querySelectorAll(".nm-origin").length, 2);
  assert.deepEqual(page.querySelectorAll("[data-nm-item]").map(b => b.dataset.nmItem), ["a", "b"]);
  assert.equal(page.querySelector('[data-nm-link="history"]').dataset.nmRecord, "example-import");
  assert.equal(page.querySelector("[data-nm-say]").dataset.nmSay, "把第一项标为完成");
  assert.match(page.textContent, /进行中/);
  assert.match(page.querySelector('[data-nm-item="a"]').textContent, /预计 25 分钟/);
  assert.doesNotMatch(page.textContent, /null|undefined/);
  const next = { ...state, cursor: 3, messages: [...state.messages,
    { ...state.messages[1], id: 3, kind: "done", undo: true, suggestions: ["继续"] }] };
  const done = view(history(next, esc));
  assert.equal(done.querySelectorAll("[data-nm-say]").length, 1);
  assert.equal(done.querySelector("[data-nm-undo]").dataset.nmUndo, "3");
  const pending = view(history(state, esc, { text: "下一步", hint: "正在处理" }));
  assert.equal(pending.querySelectorAll("[data-nm-say]").length, 0);
  assert.match(pending.textContent, /下一步正在处理/);
});

test("reply references display only the selected card summary, including while sending and retrying", () => {
  const question = contract("examples/butler-v01.json").turn;
  const sent = { ...state.messages[0], id: 3, text: question.text, replyTo: question.replyTo };
  const exchange = { ...state, messages: [...state.messages, sent] };
  const page = view(history(exchange, esc, { ...sent, hint: "发送" }, [{ ...sent, files: [], turnId: "retry" }]));
  assert.equal(page.querySelector("[data-nm-reply]").dataset.nmReply, "2");
  assert.deepEqual(page.querySelectorAll("[data-nm-jump]").map(b => b.dataset.nmJump), ["2", "2", "2"]);
  assert.match(page.querySelector(".nm-reference").textContent, /交报告 等 2 项/);
  const expired = view(history({ ...state, messages: [sent] }, esc));
  assert.equal(expired.querySelector("[data-nm-jump]"), null);
  assert.match(expired.textContent, /较早的消息/);
});

test("quotes keep the saved clock and subject before long class or edit explanations", () => {
  const alarm = { ...state.messages[0], text: "已把 07:40 的提醒改到 07:30。", reminderTime: "07:30",
    reminderLabel: "2026-12-16 07:30 · 带书 · 上午八点上课", details: ["带书"] };
  const sent = { ...state.messages[0], id: 5, role: "user", replyTo: alarm.id, text: "改到七点" };
  function label(receipt) {
    const page = view(history({ ...state, messages: [receipt, sent] }, esc));
    return page.querySelector(".nm-reference").textContent;
  }
  // The reply remains identifiable after the previous time is superseded.
  assert.equal(label(alarm), "回复　" + alarm.reminderLabel);
  assert.equal(label({ ...alarm, reminderLabel: undefined }), "回复　07:30 · 带书");
  assert.equal(label({ ...alarm, reminderLabel: undefined, details: [] }), "回复　" + alarm.text);
  assert.match(label({ ...alarm, kind: "ask" }), /已把 07:40/);
  assert.match(label({ ...alarm, items: state.messages[1].items }), /交报告 等 2 项/);
});

test("only a retriable teaching result with an identified import can be cited to retry", () => {
  const link = { target: "history", focus: "teaching", record: "example-run", label: "查看这次导入" };
  const receipt = {
    id: 1, role: "assistant", channel: "system", createdAt: 1, kind: "event", text: "教学网响应超时",
    suggestions: ["重试教学网失败项"], links: [link],
  };
  for (const [patch, enabled] of [[{}, true], [{ kind: "answer" }, true], [{ kind: "queued" }, false],
    [{ suggestions: [] }, false], [{ role: "user" }, false], [{ links: [{ ...link, record: "" }] }, false],
    [{ links: [{ ...link, focus: "text" }] }, false]]) {
    const page = view(history({ ...state, messages: [{ ...receipt, ...patch }] }, esc));
    assert.equal(Boolean(page.querySelector("[data-nm-reply]")), enabled);
  }
});

test("only a live single-alarm receipt can be quoted and its restore reports the actual time", () => {
  const saved = { ...state.messages[0], undo: true };
  const restore = { ...saved, gesture: "undo", reminderTime: "07:40", text: "撤回 19:00 的变更", undo: false };
  assert.deepEqual(cue(restore).facts, { clock: "07:40" });
  for (const invalid of [{ reminderTime: "31:55" }, { changed: ["tasks"] }, { changed: ["rules", "tasks"] },
    { kind: "ask" }, { kind: "error" }]) assert.equal(cue({ ...restore, ...invalid }).facts, undefined);
  for (const [message, enabled] of [[saved, true], [restore, false], [{ ...saved, undo: false }, false],
    [{ ...saved, reminderTime: undefined }, false], [{ ...saved, role: "user" }, false]]) {
    const root = view(history({ ...state, messages: [message] }, esc));
    assert.equal(Boolean(root.querySelector("[data-nm-reply]")), enabled);
  }
});

test("task titles, rule labels and account preferences render only as text", () => {
  const extra = '"><strong id="unexpected">示例</strong>';
  const data = structuredClone(state);
  data.messages[1].items[0].title = data.messages[1].text = extra;
  data.messages[1].links[0].label = extra;
  data.messages[1].suggestions.push(extra);
  data.rules[0].label = extra;
  Object.assign(data.preferences, { address: extra, notes: [extra], split: extra });
  for (const markup of [history(data, esc), memory(data, esc), settings(data, esc)]) {
    assert.ok(markup.includes("&lt;strong"));
    assert.equal(view(markup).querySelector("#unexpected"), null);
  }
});

test("empty page, mobile controls and preference forms use accessible controls", () => {
  const root = view(frame() + header("chat") + history({ ...state, messages: [] }, esc));
  assert.equal(root.querySelector(".nm-launch").getAttribute("aria-controls"), "nm-panel");
  assert.equal(root.querySelector(".nm-draft textarea").getAttribute("maxlength"), "4000");
  assert.equal(root.querySelectorAll(".nm-starts button").length, 3);
  const prefs = view(memory(state, esc) + settings(state, esc));
  for (const field of Object.keys(state.preferences)) assert.ok(prefs.querySelector('[name="' + field + '"]'), field);
  assert.equal(prefs.querySelector("[data-nm-remove]").dataset.nmRemove, "reminder-1");
  assert.ok(prefs.querySelector("[data-nm=wechat]"));
});

test("only servers with category support expose Weixin forwarding choices", () => {
  const fields = ["wechatMorning", "wechatEvening", "wechatDeadline", "wechatTips", "wechatCustom", "wechatResult"];
  const preferences = { ...state.preferences };
  for (const field of fields) delete preferences[field];
  assert.equal(view(settings({ ...state, preferences }, esc)).querySelector(".nm-forwarding"), null);
  for (const field of fields) preferences[field] = field !== "wechatEvening";
  const form = view(settings({ ...state, preferences }, esc));
  assert.equal(form.querySelectorAll(".nm-forwarding input").length, 6);
  for (const field of fields)
    assert.equal(form.querySelector('[name="' + field + '"]').hasAttribute("checked"), preferences[field]);
});

test("each proactive message shows its own transport receipt, never device delivery", () => {
  const example = state.messages[1];
  const messages = [example.wechatDelivery, { status: "queued" }, { status: "unconfirmed" }, undefined]
    .map((wechatDelivery, i) => ({ ...example, id: i + 1, channel: "system", kind: "event", wechatDelivery }));
  const elements = view(history({ ...state, messages }, esc)).querySelectorAll(".nm-receipt");
  assert.equal(elements.length, 3);
  assert.match(elements[0].textContent, /微信已接受 · .+\d\d:\d\d/);
  assert.match(elements[1].textContent, /等待微信接受/);
  assert.match(elements[2].textContent, /微信发送未确认/);
  for (const label of elements) {
    assert.equal(label.dataset.nm, "wechat");
    assert.doesNotMatch(label.textContent, /已送达|已读/);
  }
  assert.equal(view(history(state, esc)).querySelectorAll(".nm-receipt").length, 0);
});

test("Weixin linking and blocked delivery never claim device receipt", () => {
  const active = view(wechat(state, null, esc));
  assert.match(active.textContent, /微信接受发送/);
  assert.match(active.querySelector(".nm-notices").textContent, /距上次微信发言 25 小时/);
  const samples = ["accepted", "queued", "unconfirmed"].map(status =>
    ({ status, createdAt: 1800000001, summary: "复查 <img>" }));
  const recent = view(wechat({ wechat: { ...state.wechat, recentNotices: samples } }, null, esc));
  assert.equal(recent.querySelectorAll(".nm-notices li").length, 3);
  assert.equal(recent.querySelectorAll(".nm-notices small").length, 1);
  assert.match(recent.textContent, /当时还没收到你的微信/);
  assert.match(recent.textContent, /未确认/);
  assert.ok(!recent.querySelector(".nm-notices img"));
  const full = view(wechat({ wechat: { ...state.wechat, recentNotices: samples.concat(samples) } }, null, esc));
  assert.equal(full.querySelectorAll(".nm-notices > ol li").length, 3);
  assert.equal(full.querySelectorAll(".nm-notices details li").length, 3);
  assert.match(full.querySelector(".nm-notices summary").textContent, /再看 3 条/);
  assert.match(active.textContent, /未提供各设备的送达/);
  assert.ok(active.querySelector("[data-nm=unlink]"));
  assert.ok(active.querySelector("[data-nm=probe]"));
  assert.match(active.textContent, /微信已接受测试消息，请核对手机和电脑/);
  const queued = view(wechat({ wechat: { ...state.wechat, probeStatus: "queued" } }, null, esc));
  assert.ok(queued.querySelector("[data-nm=probe]").hasAttribute("disabled"));
  const blocked = wechat({ wechat: { ...state.wechat, status: "blocked", pending: 2 } }, null, esc);
  assert.match(blocked, /2 条/);
  assert.doesNotMatch(blocked, /data-nm="probe"/);
  assert.match(blocked, /暂未接收/);
  assert.doesNotMatch(wechat({ wechat: { status: "disabled" } }, null, esc), /data-nm="pair"/);
  const free = { wechat: { enabled: true, status: "unlinked", linked: false } };
  const code = view(wechat(free, pairResult, esc));
  assert.ok(code.querySelector("img"));
  assert.ok(code.querySelector("[data-nm=cancel-pair]"));
  assert.ok(view(wechat(free, { ...pairResult, status: "need_verifycode" }, esc)).querySelector("[name=code]"));
  assert.doesNotMatch(wechat(free, { ...pairResult, status: "expired" }, esc), /<img/);
});

test("every semantic cue is recognized, without parsing titles or treating an error as success", () => {
  for (const gesture of schema.$defs.message.properties.gesture.enum) {
    const action = cue({ kind: "event", gesture, text: "《撤回办法》已完成" });
    assert.equal(action.action, gesture);
    assert.ok(action.state);
  }
  assert.equal(cue({ kind: "done", text: "《撤回》已完成" }).action, "nod");
  assert.equal(cue({ kind: "error", gesture: "celebrate" }).action, "explain");
  assert.equal(cue({ kind: "event", gesture: "explain" }).state, "oops");
  assert.equal(cue({ kind: "event", gesture: "constructor" }).action, "announce");
  assert.equal(cue({ role: "user", text: "完成" }).action, "listen");
  assert.ok(performanceMs("很长的提醒，".repeat(30)) <= 9000);
  assert.ok(performanceMs("好") < performanceMs("很长的提醒，".repeat(8)));
});

test("a single lesson points to the requested bell, never a classroom number or an alert", () => {
  const answer = { role: "assistant", kind: "answer", gesture: "point", text: "《21:30 讨论》08:00–09:50，101 教室", reminderTime: "07:30" };
  for (const [edge, at] of [["start", "08:00"], ["end", "09:50"]]) {
    const message = { ...answer, lessonTime: { edge, at } };
    assert.deepEqual(cue(message).facts, { clock: at, lesson: edge });
    for (const change of [{ kind: "guide" }, { kind: "event" }, { role: "user" }, { gesture: "show" },
      { lessonTime: null }, { lessonTime: { edge, at: "08:72" } }, { lessonTime: { edge: "other", at } }])
      assert.equal(cue({ ...message, ...change }).facts, undefined);
  }
  assert.equal(cue(answer).facts, undefined);
});

test("a fired alarm shows its own saved time even when the app opens late", () => {
  const event = { kind: "event", channel: "system", gesture: "remind", text: "23:45 前交作业", reminderTime: "00:02" };
  assert.deepEqual(cue(event).facts, { clock: "00:02" });
  for (const change of [{ channel: "wechat" }, { gesture: "announce" }, { kind: "ask" },
    { kind: "error" }, { reminderTime: "26:10" }, { reminderTime: null }, { reminderTime: undefined }]) {
    assert.equal(cue({ ...event, ...change }).facts, undefined);
  }
});

test("result presentation uses the booked day, verified timer and associated changes only", () => {
  const task = { date: "2026-12-21", title: "《完成》提前 15 分钟，改到 12 月 20 日" };
  const moved = { role: "assistant", kind: "done", gesture: "calendar", items: [task], changed: ["tasks"] };
  assert.deepEqual(cue(moved).facts, { day: 21 });
  assert.deepEqual(cue({ ...moved, links: [{ target: "calendar", date: "2026-12-13" }] }).facts, { day: 13 });
  assert.deepEqual(cue({ ...moved, changed: ["tasks", "rules"] }).facts, { day: 21, reminderAdded: true });
  assert.equal(cue({ ...moved, items: [task, { date: "2026-12-13" }] }).facts, undefined);
  assert.equal(cue({ ...moved, kind: "ask" }).facts, undefined);
  assert.equal(cue({ ...moved, kind: "error" }).facts, undefined);
  const timer = { ...moved, gesture: "timer", changed: ["focus"], text: "已开始专注 90 分钟。" };
  assert.deepEqual(cue({ ...timer, focusMinutes: 27 }).facts, { minutes: 27 });
  assert.deepEqual(cue({ ...timer, focusMinutes: 25, changed: ["focus", "rules"] }).facts,
    { minutes: 25, reminderAdded: true });
  assert.equal(cue({ ...timer, changed: ["focus", "rules"] }).facts, undefined);
  for (const invalid of [undefined, "27", 0, -1, 100, 2.5]) {
    assert.equal(cue({ ...timer, focusMinutes: invalid }).facts, undefined);
  }
  const done = { ...moved, gesture: "celebrate", changed: ["tasks", "feedback"] };
  assert.deepEqual(cue(done).facts, { minutesRecorded: true });
  assert.deepEqual(cue(state.messages[0]).facts, { clock: "20:30" });
  assert.deepEqual(cue({ ...moved, changed: ["tasks", "rules"], reminderTime: "00:00" }).facts,
    { day: 21, reminderAdded: true, clock: "00:00" });
  for (const changed of [[], ["tasks"], ["focus"]]) {
    assert.equal(cue({ ...state.messages[0], changed }).facts, undefined);
  }
  for (const reminderTime of ["24:00", "10:60", "15:00:00", 17, null, undefined]) {
    assert.equal(cue({ ...state.messages[0], reminderTime }).facts, undefined);
  }
  assert.equal(cue({ ...done, gesture: "undo" }).facts, undefined);
});
