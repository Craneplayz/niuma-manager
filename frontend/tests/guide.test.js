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
});
