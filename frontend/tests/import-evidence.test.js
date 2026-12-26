import test from "node:test";
import assert from "node:assert/strict";
import { failureSources } from "../src/import-evidence.js";

const record = (input_id, overrides = {}) => ({
  input_id,
  text: "请提交报告。\n格式要求：PDF，附件中还有完整评分标准。",
  source_label: "第二次作业通知",
  source_url: "https://course.example.test/notice/2",
  platform: "teaching_web",
  course_or_project: "概率论",
  ...overrides,
});
test("partial failures show only affected source identities and safe links", () => {
  const rows = failureSources({
    request: { records: [record("ok", { source_label: "已成功通知", course_or_project: "成功课程" }), record('failed-<1>', { source_label: "原通知 <报告>", course_or_project: "概率 & 统计" })] },
    result: {
      status: "partial_success",
      errors: [{ input_id: 'failed-<1>', message: "private-token /private/backend/path" }],
      record_results: [{ input_id: "ok", status: "success" }, { input_id: 'failed-<1>', status: "failed" }],
    },
  });
  assert.equal(rows.length, 1);
  const [{ input_id, label, course, links }] = rows;
  assert.deepEqual([input_id, label, course], ['failed-<1>', '原通知 <报告>', '概率 & 统计']);
  assert.match(links, /href="https:\/\/course\.example\.test\/notice\/2"/);
  assert.equal((links.match(/<a /g) || []).length, 1);
  assert.doesNotMatch(JSON.stringify(rows), /已成功通知|成功课程|private-token|private\/backend/);
});

test("incomplete source rows retain course, notification identity, and URL", () => {
  const rows = failureSources({
    request: { records: [record("incomplete")] },
    result: { status: "partial_success", errors: [{ input_id: "incomplete", code: "incomplete_source" }], record_results: [{ input_id: "incomplete", status: "failed" }] },
  });
  assert.deepEqual(rows.map(row => [row.input_id, row.course, row.label]), [['incomplete', '概率论', '第二次作业通知']]);
  assert.match(rows[0].links, /href="https:\/\/course\.example\.test\/notice\/2"/);
});

test("batch failures without row IDs identify every original notification", () => {
  const rows = failureSources({
    request: { records: [record("first"), record("second", { source_label: "另一份通知" })] },
    result: { status: "failed", errors: [{ input_id: null, message: "internal exception" }], record_results: [] },
  });
  assert.deepEqual(rows.map(row => [row.input_id, row.label]), [['first', '第二次作业通知'], ['second', '另一份通知']]);
  assert.doesNotMatch(JSON.stringify(rows), /internal exception/);
});

test("unknown failed IDs use candidate source identity without leaking error objects", () => {
  const rows = failureSources({
    request: { records: [] },
    result: { status: "failed", errors: [{ input_id: "unknown", message: "API_KEY=private" }], tasks: [] },
    items: [{ candidate: { input_id: "unknown", course_or_project: "算法", sources: [{ input_id: "unknown", label: "来源通知", url: "https://course.example.test/another", platform: "teaching_web" }] } }],
  });
  assert.deepEqual(rows.map(row => [row.input_id, row.course, row.label]), [['unknown', '算法', '来源通知']]);
  assert.match(rows[0].links, /打开教学网原页面/);
  assert.doesNotMatch(JSON.stringify(rows), /API_KEY|private|\[object Object\]/);
  assert.deepEqual(failureSources({ result: { status: "failed", errors: [{ input_id: "missing" }] } }),
    [{ input_id: "missing", label: "通知", course: "", links: "" }]);
});

test("fallback names are concise and ignore reference paths and upstream metadata", () => {
  const rows = failureSources({
    request: { records: [record("fallback", {
      source_label: null,
      source_url: "file:///private/secret.json",
      text: "\n" + "通知".repeat(100) + "\n正文不应显示在失败身份卡",
      upstream_hints: { references: [{ file_ref: "/private/hidden.pdf" }], password: "private-password" },
    })] },
    result: { status: "failed" },
  });
  assert.deepEqual(rows, [{ input_id: "fallback", label: "通知".repeat(60), course: "概率论", links: "" }]);
});
