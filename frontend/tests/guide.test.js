import test from "node:test";
import assert from "node:assert/strict";
import { renderGuide, manualTask } from "../src/guide.js";

const icon = name => `<i>${name}</i>`, escapeHtml = value => value;

test("only tasks the user entered count as trying the task step", () => {
  for (const source of [undefined, "", "手动添加", "一句话添加"]) assert.equal(manualTask({ source }), true, String(source));
  for (const source of ["教学网", "微信", "文本识别", "PKU 新闻"]) assert.equal(manualTask({ source }), false, source);
});

test("the task step opens the example until it is done, then a blank entry", () => {
  const html = done => renderGuide({ status: { teaching: false, task: done, reminder: false }, mode: "full", escapeHtml, icon });
  assert.match(html(false), /data-action="guide-task"[^>]*>.*试着添加一个任务/s);
  assert.doesNotMatch(html(false), /data-action="task-new"/);
  assert.match(html(true), /data-action="task-new"[^>]*>.*再添加一个/s);
  assert.doesNotMatch(html(false), /data-action="guide-tour"/);
  assert.match(html(true), /data-action="guide-tour" data-tour="task"/);
});

test("every tour starts from a real entry and ends on a read-only step", async () => {
  const { guideTour, GUIDE_TOURS } = await import("../src/guide-tours.js");
  for (const mobile of [false, true]) for (const key of GUIDE_TOURS) {
    const steps = guideTour(key, { mobile });
    assert.ok(steps.length > 0, key);
    assert.equal(steps[0].kind, "click", key);
    assert.match(steps[0].target(), mobile ? /\.tab-bar/ : /\.sidebar/, key);
    if (steps.length > 1) assert.equal(steps.at(-1).kind, "done", key);
  }
});

test("the mail step opens binding until a trial is settled, then manages mailboxes", async () => {
  const html = done => renderGuide({ status: { teaching: false, mail: done, task: false, reminder: false }, mode: "full", escapeHtml, icon });
  assert.match(html(false), /data-action="guide-mail"[^>]*>.*绑定邮箱/s);
  assert.match(html(true), /data-nav="mail"[^>]*>.*管理邮箱/s);
  assert.match(html(true), /data-tour="mail"/);
});
