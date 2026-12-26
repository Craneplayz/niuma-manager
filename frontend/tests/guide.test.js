import test from "node:test";
import assert from "node:assert/strict";
import { renderGuide, manualTask } from "../src/guide.js";

const icon = name => `<i>${name}</i>`, escapeHtml = value => value;

test("unknown connection states keep their entries available without counting them as incomplete", () => {
  const status = { teaching: null, mail: null, task: false, reminder: true };
  const render = mode => renderGuide({ status, mode, expanded: true, escapeHtml, icon });
  for (const mode of ["compact", "full"]) {
    const html = render(mode);
    assert.equal(html.match(/aria-busy="true"/g).length, 2);
    assert.equal(html.match(/>查看</g).length, 2);
    assert.doesNotMatch(html, /去连接|去绑定|guide-count|guide-progress/);
    assert.match(html, /试一试/);
    assert.match(html, /管理提醒/);
  }
  status.mail = true;
  assert.match(render("compact"), /管理邮箱/);
  assert.doesNotMatch(render("compact"), /guide-count/);
  status.teaching = false;
  assert.match(render("compact"), /去连接/);
  assert.match(render("compact"), /2\/4/);
});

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
