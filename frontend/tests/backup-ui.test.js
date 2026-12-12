import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { previewMarkup, backupFileName } from "../src/backup-ui.js";

const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => `&#${ch.charCodeAt(0)};`);
const examples = JSON.parse(readFileSync(new URL("../../contracts/task-backup/api-examples-v0.1.json", import.meta.url)));

test("preview groups new, conflicting and existing items and shows warnings", () => {
  const html = previewMarkup(examples.previewResponse, esc);
  assert.match(html, /有 <b>2<\/b> 项可以恢复，1 项已经存在，1 项与现有内容不同（保留现有）/);
  assert.match(html, /is-new" open><summary>将新增 <span>2/);
  assert.match(html, /<span class="backup-kind">课表<\/span>/);
  assert.match(html, /相同编号的内容已变化，保留现有记录/);
  assert.match(html, /备份不含来源证据/);
  assert.doesNotMatch(html, /is-same" open/);
});

test("applied result reports what was restored", () => {
  const html = previewMarkup(examples.applyResponse, esc, { applied: true });
  assert.match(html, /已恢复 \d+ 项任务/);
  assert.match(html, /<summary>已恢复 <span>/);
  assert.doesNotMatch(html, /备份不含来源证据/);
});

test("file name uses the date the user sees", () => {
  assert.equal(backupFileName(new Date(2026, 11, 11, 23, 30)), "牛马管理器备份-2026-12-11.json");
});

test("completion prompt asks once with skip and a settings hint", async () => {
  const { completionCardMarkup } = await import("../src/completion-minutes.js");
  const html = completionCardMarkup({ title: "<报告>", esc });
  assert.match(html, /「&#60;报告&#62;」大概用了多久/);
  assert.match(html, /data-completion-skip/);
  assert.match(html, /可在设置里关闭/);
  assert.match(completionCardMarkup({ title: "x", saving: true, esc }), /保存中…/);
});
