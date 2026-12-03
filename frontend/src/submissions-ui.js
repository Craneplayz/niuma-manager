import { api, session, accountVersion, flushStore } from "./team-store.js";
import { newId } from "./id.js";
import { updateDOM } from "./dom-update.js";
import { sourceLink } from "./task-evidence.js";

const root = "/api/sources/submissions";
const version = "submission-operations/0.1";
const states = { submitted: "已提交", active: "未提交", unknown: "状态待确认" };
const decisions = { pending: "待核对", confirmed: "未完成", edited: "已编辑", completed: "已完成", ignored: "已忽略", deleted: "已删除" };
const reading = { complete: "已读取", partial: "部分读取", unread: "未读取", failed: "读取失败", unsupported: "格式不支持" };
const relationships = [["unknown", "尚未确认"], ["assignment_submission", "随作业提交"], ["other", "独立任务"]];
const scopes = [["unknown", "尚未确认"], ["submission_only", "全部任务都随作业提交"], ["mixed", "还包含其他独立任务"]];

export async function mountSubmissions(panel, { escapeHtml: esc, refreshResults }) {
  const epoch = accountVersion();
  const current = () => epoch === accountVersion() && session.user && !session.changing && panel.isConnected && panel.closest("dialog")?.open;
  let sourceId, cursor, rows = [], detail, original, busy = false, message = "", error = "", operation;
  let scope, relationshipsById;
  const recordPath = id => root + "/" + encodeURIComponent(id);
  const disabled = () => busy ? "disabled" : "";

  function listOptions(values, selected, omitSubmissionOnly = false) {
    return values.map(([value, label]) => `<option value="${value}" ${value === selected ? "selected" : ""}
      ${omitSubmissionOnly && value === "submission_only" ? "disabled" : ""}>${label}</option>`).join("");
  }

  function originalMarkup() {
    return `<details><summary>查看原文与附件</summary>${original.records.map(record =>
      `<p>${esc(record.text || "暂未取得正文")}</p>${sourceLink(record.source_url)}
        ${(record.upstream_hints?.references ?? []).map(ref =>
          `<p><strong>${esc(ref.label)}</strong> · ${esc(reading[ref.read_state] ?? "读取待确认")}</p>
            ${ref.text ? `<pre>${esc(ref.text)}</pre>` : ""}`).join("")}`).join("")}</details>`;
  }

  function renderDetail() {
    const observation = detail.observation;
    const labels = new Map((detail.action_labels ?? []).map(action => [action.action_id, action.label]));
    const complete = original.records.every(record => record.text_quality === "complete" &&
      (record.upstream_hints?.references ?? []).every(ref => ref.read_state === "complete"));
    return `<button type="button" class="btn quiet" data-submission-action="back" ${disabled()}>返回作业列表</button>
      <h3>${esc(detail.label)}</h3><p class="status-note">${esc([detail.course_or_project, states[observation.snapshot.state]].filter(Boolean).join(" · "))}</p>
      ${originalMarkup()}
      ${observation.review_pending ? `<p class="status-note">提交状态发生变化。核对原文后可确认当前状态。</p>
        <button type="button" class="btn quiet" data-submission-action="resolve_source_review" ${disabled()}>确认当前状态</button>` : ""}
      ${observation.actions.map(action => {
        const label = labels.get(action.action_id) ?? "待核对任务";
        const associated = action.relation === "assignment_submission";
        const control = action.source_completion_paused ? "resume_source_completion" : "reopen_actions";
        const canControl = associated && !["ignored", "deleted"].includes(action.decision)
          && (action.source_completion_paused || action.kind === "task");
        const controlLabel = action.source_completion_paused ? "恢复自动完成"
          : action.decision === "completed" ? "重新打开并暂停自动完成" : "暂停自动完成";
        return `<div class="submission-entry">
          <strong>${esc(label)}</strong><p class="status-note">${esc(decisions[action.decision])}${action.source_completion_paused ? " · 已暂停自动完成" : ""}</p>
          <label class="field">提交关系<select data-submission-relation="${esc(action.action_id)}" aria-label="${esc(label)}的提交关系" ${disabled()}>
            ${listOptions(relationships, relationshipsById.get(action.action_id))}</select></label>
          ${canControl ? `<button type="button" class="btn quiet" data-submission-action="${control}" data-submission-id="${esc(action.action_id)}" ${disabled()}>
            ${controlLabel}</button>` : ""}
        </div>`;
      }).join("")}
      <label class="field">通知范围<select data-submission-scope ${disabled()}>${listOptions(scopes, scope, !complete)}</select></label>
      ${complete ? "" : '<p class="status-note">原文或附件未读全，可逐项关联任务。</p>'}
      <div class="dialog-actions"><button type="button" class="btn primary" data-submission-action="associate_actions" ${disabled()}>保存关联</button></div>`;
  }

  function render() {
    updateDOM(panel, `${busy ? '<p class="status-note" role="status">正在处理…</p>' : ""}
      ${error ? `<p class="error" role="alert">${esc(error)}</p>` : ""}
      ${message ? `<p class="status-note" role="status">${esc(message)}</p>` : ""}
      ${detail && original ? renderDetail() : `
        <div class="submission-list">${rows.map(record => `<button type="button" class="btn quiet" data-submission-action="detail" data-submission-id="${esc(record.record_id)}" ${disabled()}>
          ${esc(record.label)} <span class="status-note">${esc(record.course_or_project ?? "")}</span></button>`).join("")}</div>
        ${!rows.length && sourceId && !busy && !error ? '<p class="empty-state">同步后可在这里查看作业。</p>' : ""}
        <div class="dialog-actions"><button type="button" class="btn quiet" data-submission-action="refresh" ${disabled()}>刷新作业列表</button>
        ${cursor ? `<button type="button" class="btn quiet" data-submission-action="more" ${disabled()}>加载更多作业</button>` : ""}</div>`}`);
  }

  async function loadDirectory(more = false) {
    if (!more) {
      const credentials = await api("/api/sources/credentials");
      if (!current()) return;
      sourceId = credentials.source_account_id;
      rows = [];
      cursor = null;
      if (!sourceId) throw new Error("连接教学网并同步后，可在这里查看作业。");
    }
    const parameters = new URLSearchParams({ source_account_id: sourceId });
    if (more && cursor) parameters.set("cursor", cursor);
    const page = await api(root + "?" + parameters);
    if (!current()) return;
    rows.push(...page.records);
    cursor = page.next_cursor;
  }

  async function readDetail(id, preserveDraft = false) {
    const path = recordPath(id);
    const next = await api(path);
    if (!current()) return;
    const expected = new URLSearchParams({
      expected_snapshot_id: next.observation.snapshot.snapshot_id,
      expected_control_revision: next.observation.control_revision,
    });
    const source = await api(path + "/source?" + expected);
    if (!current()) return;
    const previous = detail?.observation;
    const keepDraft = preserveDraft && previous?.snapshot.snapshot_id === next.observation.snapshot.snapshot_id;
    const nextScope = next.observation.scope;
    const priorRelations = new Map(previous?.actions.map(action => [action.action_id, action.relation]));
    scope = keepDraft && previous.scope === nextScope ? scope : nextScope;
    relationshipsById = new Map(next.observation.actions.map(({ action_id, relation }) => [
      action_id, keepDraft && priorRelations.get(action_id) === relation ? relationshipsById.get(action_id) : relation,
    ]));
    detail = next;
    original = source;
    operation = null;
  }

  async function change(kind, id) {
    const observation = detail.observation, recordId = detail.record_id;
    const body = {
      contract_version: version, record_id: recordId, kind,
      expected_snapshot_id: observation.snapshot.snapshot_id,
      expected_control_revision: observation.control_revision,
      ...(kind === "associate_actions" ? { scope, links: [...relationshipsById].map(([action_id, relation]) => ({ action_id, relation })) }
        : { action_ids: kind === "resolve_source_review" ? [] : [id] }),
    };
    await flushStore();
    if (!current()) return;
    const signature = JSON.stringify(body);
    if (operation?.signature !== signature) operation = { signature, id: newId() };
    try {
      await api(recordPath(recordId) + "/operations", { ...body, operation_id: operation.id });
    } catch (cause) {
      if (cause.status !== 409 || !current()) throw cause;
      detail = original = operation = null;
      await readDetail(recordId);
      if (current()) message = "来源或提交关联已更新，请核对最新内容后再次确认。";
      return;
    }
    if (!current()) return;
    operation = null;
    if (kind === "reopen_actions") {
      const target = observation.actions.find(action => action.action_id === id);
      message = target?.decision === "completed" ? "任务已重新打开，自动完成已暂停。" : "自动完成已暂停。";
    } else {
      message = {
        resolve_source_review: "提交状态已确认。",
        associate_actions: "提交关联已保存。",
        resume_source_completion: "自动完成已恢复。",
      }[kind];
    }
    await readDetail(recordId, kind !== "associate_actions");
    if (current()) await refreshResults(current);
  }

  async function operate(action, id) {
    if (!current() || busy) return;
    busy = true;
    error = message = "";
    render();
    try {
      if (action === "refresh" || action === "more") await loadDirectory(action === "more");
      else if (action === "back") detail = original = operation = null;
      else if (action === "detail") await readDetail(id);
      else if (detail && original) await change(action, id);
    } catch (cause) {
      if (current()) error = cause.message;
    } finally {
      busy = false;
      if (current()) render();
    }
  }

  panel.addEventListener("click", event => {
    const button = event.target.closest("[data-submission-action]");
    if (button) void operate(button.dataset.submissionAction, button.dataset.submissionId);
  });
  panel.addEventListener("change", ({ target }) => {
    if (!current() || busy || !detail) return;
    if (target.matches("[data-submission-scope]")) scope = target.value;
    else if (target.dataset.submissionRelation) relationshipsById.set(target.dataset.submissionRelation, target.value);
  });
  await operate("refresh");
}
