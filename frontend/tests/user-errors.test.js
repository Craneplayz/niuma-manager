import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { describeUserError, userErrorMarkup, submitErrorFeedback, resetErrorFeedback, pruneErrorFeedback } from "../src/user-errors.js";
import { renderErrorReports } from "../src/error-reports-view.js";

const schema = JSON.parse(await readFile(new URL("../../contracts/schemas/error-report-v0.1.schema.json", import.meta.url)));
const examples = JSON.parse(await readFile(new URL("../../contracts/examples/error-reports-v01.json", import.meta.url))).reports;
const recognitionErrors = JSON.parse(await readFile(new URL("../../contracts/recognition-errors.json", import.meta.url)));
const diagnosticSchema = JSON.parse(await readFile(new URL("../../contracts/schemas/common-v0.3.1.schema.json", import.meta.url))).$defs.recognition_diagnostic;

test('all protocol validation rules remain visible in error details', () => {
  for (const rule of diagnosticSchema.properties.rule.enum) {
    const report = describeUserError({failure:{reason:'draft_schema'},diagnostic:{schema_path:'tasks',rule}});
    assert.ok(report.details.includes(`规则：${rule}。`), rule);
  }
});

test('every recognition reason has safe consistent messaging and a reportable code', () => {
  for (const [reason, spec] of Object.entries(recognitionErrors)) {
    const report = describeUserError({code:'invalid_agent_output', message:'PRIVATE-SENTINEL', failure:{reason}});
    assert.equal(report.kind, reason);
    assert.equal(report.message, spec.message);
    assert.equal(report.details, spec.action);
    assert.ok(schema.properties.code.enum.includes(report.kind));
    assert.ok(!JSON.stringify(report).includes('PRIVATE-SENTINEL'));
  }
  const diagnostic = {schema_path:'properties/tasks/items/required', rule:'required'};
  assert.match(describeUserError({failure:{reason:'draft_schema'}, diagnostic}).details, /校验位置/);
  assert.ok(!describeUserError({failure:{reason:'draft_schema'}, diagnostic:{...diagnostic,schema_path:'<script>PRIVATE'}}).details.includes('PRIVATE'));
});
const receipt = { contract_version: "error-report/0.1", saved: true, report_id: "abc123".repeat(4) };

test('test diagnostics survive friendly error mapping and are escaped without entering feedback payloads', () => {
  const diagnostics = '{"stage":"pdf_transcription","page_start":7,"code":"agent_timeout","test":"<script>"}';
  const report = describeUserError({code:'agent_timeout',message:'Timeout',diagnostics},'teaching_sync');
  assert.equal(report.diagnostics, diagnostics);
  const markup = userErrorMarkup(report,'teaching_sync');
  assert.match(markup,/识别诊断详情/);assert.match(markup,/page_start/);
  assert.ok(!markup.includes('<script>'));
  assert.ok(!userErrorMarkup({code:'agent_timeout'},'teaching_sync').includes('识别诊断详情'));
});

test('schema failures expose safe missing fields and bind feedback to the exact attempt', async () => {
  const diagnostic_id='a1'.repeat(12);
  const f=fixture({code:'invalid_agent_output',failure:{reason:'draft_schema'},diagnostic_id,
    diagnostic:{schema_path:'properties/tasks/items/required',rule:'required',instance_path:'tasks/0',missing_fields:['prerequisites'],expected_type:'array',actual_type:'null'},
    diagnostics:'{"stage":"validation","secret":"PRIVATE-DETAIL"}'});
  assert.match(f.html,/prerequisites/);
  assert.match(f.html,/tasks\/0/);
  assert.match(f.html,new RegExp(diagnostic_id));
  const calls=[];
  await submitErrorFeedback(f.button,{send:async payload=>{calls.push(payload);return receipt;}});
  assert.equal(calls[0].diagnostic_id,diagnostic_id);
  assert.doesNotMatch(JSON.stringify(calls),/PRIVATE-DETAIL|diagnostics|missing_fields/);
});

function fixture(error = { status: 503, message: "文本识别配置不可用，API_KEY=PRIVATE" }, action = "text_import") {
  resetErrorFeedback();
  const html = userErrorMarkup(error, action);
  const id = html.match(/data-error-feedback="([^"]+)"/)?.[1];
  const button = { dataset: { errorFeedback: id }, disabled: false, textContent: "反馈此问题" };
  const label = { dataset: { errorFeedbackStatus: id }, textContent: "" };
  globalThis.document = { querySelectorAll: selector => selector === "[data-error-feedback]" ? [button] : [label] };
  return { error, action, html, button, label, redraw: () => userErrorMarkup(error, action) };
}

for (const previousState of ["sent", "pending", "failed"]) {
  test(`a new diagnostic attempt does not inherit ${previousState} feedback for the same history record`, async () => {
    resetErrorFeedback();
    const context = JSON.stringify(["recognition", "same-request", "same-input"]);
    const error = diagnostic_id => ({ code: "invalid_agent_output", failure: { reason: "draft_schema" }, diagnostic_id });
    const mount = diagnostic_id => {
      const html = userErrorMarkup(error(diagnostic_id), "text_import", context);
      const id = html.match(/data-error-feedback="([^"]+)"/)[1];
      const button = { dataset: { errorFeedback: id }, disabled: false, textContent: "反馈此问题" };
      const label = { dataset: { errorFeedbackStatus: id }, textContent: "" };
      globalThis.document = { querySelectorAll: selector => selector === "[data-error-feedback]" ? [button] : [label] };
      return { html, button, label };
    };
    const firstId = "a1".repeat(12), nextId = "b2".repeat(12), calls = [];
    const first = mount(firstId);
    let resolveFirst;
    const sending = submitErrorFeedback(first.button, { send: async payload => {
      calls.push(structuredClone(payload));
      if (previousState === "pending") return new Promise(resolve => { resolveFirst = resolve; });
      if (previousState === "failed") throw new Error("offline");
      return receipt;
    } });
    if (previousState !== "pending") await sending;
    const redraw = userErrorMarkup(error(firstId), "text_import", context);
    assert.ok(redraw.includes(first.button.dataset.errorFeedback));
    assert.match(redraw, previousState === "pending" ? /正在提交/ : previousState === "sent" ? /已反馈/ : /重试反馈/);
    const next = mount(nextId);
    assert.notEqual(next.button.dataset.errorFeedback, first.button.dataset.errorFeedback);
    assert.doesNotMatch(next.html, /disabled|已反馈|正在提交|重试反馈/);
    if (previousState === "pending") {
      resolveFirst(receipt); await sending;
      assert.equal(next.button.disabled, false);
      assert.equal(next.label.textContent, "");
    }
    await submitErrorFeedback(next.button, { send: async payload => { calls.push(structuredClone(payload)); return receipt; } });
    assert.deepEqual(calls.map(call => call.diagnostic_id), [firstId, nextId]);
    assert.notEqual(calls[0].incident_id, calls[1].incident_id);
    assert.match(userErrorMarkup(error(nextId), "text_import", context), /已反馈/);
  });
}

test("missing or invalid diagnostic IDs preserve legacy occurrence identity", () => {
  resetErrorFeedback();
  const error = { code: "invalid_agent_output" };
  const first = userErrorMarkup(error, "text_import", "legacy-history");
  assert.equal(userErrorMarkup({ ...error, diagnostic_id: "untrusted-value" }, "text_import", "legacy-history"), first);
  const diagnosed = userErrorMarkup({ ...error, diagnostic_id: "c3".repeat(12) }, "text_import", "legacy-history");
  assert.notEqual(diagnosed.match(/data-error-feedback="([^"]+)"/)[1], first.match(/data-error-feedback="([^"]+)"/)[1]);
});

test("only a known backup export error can identify a task with an unreadable completion", () => {
  const message = "第 2 项任务「阅读讲义」的完成时间无法识别，请核对后再导出。";
  const error = { status: 409, message };
  const report = describeUserError(error, "backup_export");
  assert.equal(report.kind, "validation");
  assert.equal(report.message, message);
  assert.equal(describeUserError(error, "backup_restore").kind, "conflict");
  assert.equal(describeUserError({ ...error, message: "PRIVATE" }, "backup_export").kind, "conflict");
  assert.doesNotMatch(describeUserError({ ...error, status: 502 }, "backup_export").message, /阅读讲义/);
});

test("backup reports have distinct operation labels", () => {
  for (const [action, label] of [["backup_export", "导出备份"], ["backup_restore", "从备份恢复"]]) {
    assert.ok(schema.properties.action.enum.includes(action));
    assert.ok(renderErrorReports([{ ...examples[1], action }]).includes(label));
  }
});

test("system failures explain user actions and unknown errors never echo internals", () => {
  const cases = [
    ["文本识别配置不可用，密钥 PRIVATE", /维护人员处理.*手动添加任务/],
    ["教学网采集依赖未安装 crawler/ pnpm install", /暂时无法从教学网获取通知/],
    ["凭据加密依赖未安装 server/requirements.txt", /无法保存教学网连接/],
    ["unknown crash <script> PRIVATE-CONTENT password=PRIVATE", /操作未完成/],
  ];
  for (const [message, expected] of cases) {
    const html = userErrorMarkup({ status: 503, message });
    assert.match(html, expected);
    assert.match(html, /反馈此问题/);
    assert.doesNotMatch(html, /PRIVATE|pnpm|requirements|<script>|请安装|配置模型/);
  }
  const validation = userErrorMarkup("请填写任务名称");
  assert.match(validation, /请填写任务名称/);
  assert.doesNotMatch(validation, /data-error-feedback/);
});

test("every contract category keeps a user-visible error and report fallback", () => {
  for (const code of schema.properties.code.enum) {
    const html = userErrorMarkup({ code, status: 500, message: "PRIVATE-RAW" }, "general");
    assert.match(html, /class="user-error-message">[^<]+/);
    assert.match(html, /data-error-feedback=/);
    assert.doesNotMatch(html, /PRIVATE-RAW/);
    assert.ok(schema.properties.code.enum.includes(describeUserError({ code, status: 500 }).kind));
  }
});

test("clicking submits only the shared contract fields and keeps success after redraw", async () => {
  const f = fixture(), calls = [];
  await submitErrorFeedback(f.button, { send: async payload => { calls.push(structuredClone(payload)); return receipt; }, frontendRevision: "a7fe0a8", backendRevision: "a7fe0a8" });
  assert.equal(calls.length, 1);
  assert.deepEqual(Object.keys(calls[0]).sort(), Object.keys(examples[0]).sort());
  assert.equal(calls[0].code, examples[0].code);
  assert.equal(calls[0].action, examples[0].action);
  assert.doesNotMatch(JSON.stringify(calls), /PRIVATE|message|password|stack|url/);
  assert.equal(f.button.disabled, true);
  assert.equal(f.label.textContent, "已提交，感谢反馈。");
  assert.match(f.redraw(), /已反馈/);
  assert.match(f.redraw(), /data-error-feedback="[^"]+" disabled/);
});

test("concurrent clicks share one pending submission and preserve the incident on retry", async () => {
  const f = fixture(); let release, calls = [];
  const waiting = new Promise(resolve => release = resolve);
  const options = { send: async payload => { calls.push(structuredClone(payload)); await waiting; throw new TypeError("offline"); }, frontendRevision: "invalid/private", backendRevision: undefined };
  const first = submitErrorFeedback(f.button, options);
  assert.equal(f.button.disabled, true);
  await submitErrorFeedback(f.button, options);
  assert.equal(calls.length, 1);
  release(); await first;
  assert.equal(f.button.disabled, false);
  assert.match(f.label.textContent, /无法确认反馈是否已提交/);
  assert.doesNotMatch(f.redraw(), /已提交，感谢/);
  await submitErrorFeedback(f.button, { send: async payload => { calls.push(structuredClone(payload)); return receipt; }, frontendRevision: "deadbee" });
  assert.deepEqual(calls[1], calls[0]);
  assert.equal(calls[0].frontend_revision, "unknown");
  assert.equal(calls[0].backend_revision, "unknown");
});

test("missing or malformed acknowledgements never display submission success", async () => {
  for (const result of [{}, { saved: false }, { ...receipt, report_id: "invalid" }, { ...receipt, contract_version: "unsupported" }]) {
    const f = fixture();
    await submitErrorFeedback(f.button, { send: async () => result });
    assert.match(f.label.textContent, /无法确认反馈是否已提交/);
    assert.equal(f.button.disabled, false);
  }
});

test("account reset discards report UI state and old acknowledgements cannot change new errors", async () => {
  const f = fixture(); let release;
  const request = submitErrorFeedback(f.button, { send: () => new Promise(resolve => release = resolve) });
  const next = fixture();
  assert.notEqual(f.button.dataset.errorFeedback, next.button.dataset.errorFeedback);
  release(receipt); await request;
  assert.equal(next.button.disabled, false);
  assert.equal(next.label.textContent, "");
});

test("a later failure remains reportable while historical redraws retain their acknowledgement", async () => {
  const f = fixture();
  await submitErrorFeedback(f.button, { send: async () => receipt });
  const next = userErrorMarkup({ ...f.error }, f.action);
  assert.doesNotMatch(next, /已反馈/);
  assert.match(f.redraw(), /已反馈/);
  const stable = userErrorMarkup(f.error, f.action, "synthetic-run-record");
  const id = stable.match(/data-error-feedback="([^"]+)"/)[1];
  await submitErrorFeedback({ dataset: { errorFeedback: id } }, { send: async () => receipt });
  assert.match(userErrorMarkup({ ...f.error }, f.action, "synthetic-run-record"), /已反馈/);
});

test("large error lists keep every mounted feedback control usable", async () => {
  resetErrorFeedback();
  const buttons = Array.from({ length: 600 }, () => {
    const html = userErrorMarkup(new Error("synthetic failure"), "general");
    return { dataset: { errorFeedback: html.match(/data-error-feedback="([^"]+)"/)[1] } };
  });
  globalThis.document = { querySelectorAll: selector => selector === "[data-error-feedback]" ? buttons : [] };
  pruneErrorFeedback();
  let sent = 0;
  for (const button of [buttons[0], buttons.at(-1)])
    await submitErrorFeedback(button, { send: async () => { sent++; return receipt; } });
  assert.equal(sent, 2);
});

test("administrator reports render an empty state and escape received fields", () => {
  assert.match(renderErrorReports([]), /暂无错误报告/);
  const html = renderErrorReports([{ ...examples[0], report_id: '<img src=x onerror="alert(1)">', received_at: "2026-10-15T14:30:00+08:00" }]);
  assert.match(html, /用户错误报告|文本导入/);
  assert.match(html, /&lt;img/);
  assert.doesNotMatch(html, /<img/);
});

test("email errors use safe messages and service failures retain valid report controls", () => {
  for (const code of ["email_not_configured", "email_send_failed", "email_code_invalid", "email_code_expired", "email_code_rate_limited", "email_already_verified", "email_invalid", "email_registered"]) {
    const error = { code, status: code === "email_code_rate_limited" ? 429 : 503, message: "PRIVATE password=PRIVATE" }, html = userErrorMarkup(error, "account");
    assert.doesNotMatch(html, /PRIVATE/);
    if (["email_not_configured", "email_send_failed"].includes(code)) {
      assert.match(html, /data-error-feedback/);
      assert.ok(schema.properties.code.enum.includes(describeUserError(error, "account").kind));
    } else assert.doesNotMatch(html, /data-error-feedback/);
  }
});

test("all contract actions can be reported and displayed without private content", async () => {
  for (const action of schema.properties.action.enum) {
    const f = fixture(new Error("PRIVATE"), action);
    let sent;
    await submitErrorFeedback(f.button, { send: async payload => { sent = payload; return receipt; } });
    assert.equal(sent.action, action);
    assert.ok(schema.properties.action.enum.includes(sent.action));
    assert.doesNotMatch(JSON.stringify(sent), /PRIVATE/);
    if (action !== "general") assert.doesNotMatch(renderErrorReports([sent]), /其他操作/);
  }
});
