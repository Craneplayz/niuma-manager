// Task steps in the drawer: the saved checklist and the AI decomposition flow
// (clarifying questions, preview, confirming replacements).
import { userErrorMarkup } from "./user-errors.js";

const minutesText = minutes => {
  if (!Number.isFinite(minutes) || minutes <= 0) return "";
  if (minutes < 60) return `${minutes} 分钟`;
  const hours = Math.floor(minutes / 60), rest = minutes % 60;
  return rest ? `${hours} 小时 ${rest} 分钟` : `${hours} 小时`;
};
const isDone = step => step.status === "completed";

export function canDecompose(task) {
  return Boolean(task?.id) && task.content_type !== "notice" && !task.recycleBin &&
    !["done", "completed", "cancelled"].includes(task.status);
}

// Damaged or older data must never break the drawer: drop entries without an id and repair dependency lists.
export function usableSteps(subtasks) {
  return (Array.isArray(subtasks) ? subtasks : [])
    .filter(step => step && typeof step === "object" && typeof step.id === "string" && step.id)
    .map(step => ({ ...step, title: typeof step.title === "string" && step.title ? step.title : "未命名步骤",
      dependsOn: Array.isArray(step.dependsOn) ? step.dependsOn.filter(id => typeof id === "string") : [] }));
}

// Older or damaged step lists are shown but not changed in place, so the server never receives a guess.
function damagedSteps(subtasks) {
  return Array.isArray(subtasks) && subtasks.some(step => !step || typeof step !== "object" || typeof step.id !== "string" || !step.id ||
    step.dependsOn != null && !Array.isArray(step.dependsOn));
}

export function stepsMarkup(task, esc) {
  const steps = usableSteps(task.subtasks);
  const damaged = damagedSteps(task.subtasks);
  if (!steps.length) {
    if (!canDecompose(task)) return "";
    return `<div class="steps-empty"><div><strong>拆成小步骤</strong><span>AI 会根据任务要求列出步骤和预计用时，确认后才保存。</span></div><div class="steps-empty-actions">${task.due && !task.eventOnly ? '<button type="button" class="btn quiet" data-planner-task>安排时间</button>' : ""}<button type="button" class="btn quiet" data-steps-start>AI 拆解</button></div></div>`;
  }
  const byId = new Map(steps.map(step => [step.id, step]));
  const done = steps.filter(isDone).length;
  const remaining = steps.filter(step => !isDone(step)).reduce((sum, step) => {
    const minutes = Number(step.estimatedMinutes);
    return sum + (Number.isFinite(minutes) && minutes > 0 ? minutes : 0);
  }, 0);
  const completedByDependency = new Map();
  for (const other of steps) {
    if (!isDone(other)) continue;
    for (const id of new Set(other.dependsOn)) {
      if (!completedByDependency.has(id)) completedByDependency.set(id, []);
      completedByDependency.get(id).push(other);
    }
  }
  const rows = steps.map(step => {
    const blockers = step.dependsOn.map(id => byId.get(id)).filter(dep => dep && !isDone(dep));
    const dependents = completedByDependency.get(step.id) || [];
    const locked = !isDone(step) ? blockers.length > 0 : dependents.length > 0;
    const hint = !isDone(step) && blockers.length ? `先完成：${blockers.map(dep => dep.title).join("、")}`
      : isDone(step) && dependents.length ? `后续步骤已完成：${dependents.map(dep => dep.title).join("、")}` : "";
    return `<li class="step-row${isDone(step) ? " is-done" : ""}">
      <label><input type="checkbox" data-step-toggle="${esc(step.id)}" ${isDone(step) ? "checked" : ""} ${locked || damaged || !canDecompose(task) ? "disabled" : ""}${hint ? ` title="${esc(hint)}"` : ""}>
      <span class="step-text"><strong>${esc(step.title)}</strong>${step.outcome && step.outcome !== step.title ? `<span>${esc(step.outcome)}</span>` : ""}${hint ? `<span class="step-hint">${esc(hint)}</span>` : ""}</span></label>
      ${minutesText(Number(step.estimatedMinutes)) ? `<span class="step-minutes">${esc(minutesText(Number(step.estimatedMinutes)))}</span>` : ""}
    </li>`;
  }).join("");
  const damagedNote = damaged ? '<p class="step-hint" role="note">这些步骤来自旧数据，暂时不能直接勾选；需要的话可以重新拆解。</p>' : "";
  const summary = `已完成 ${done}/${steps.length}${remaining && done < steps.length ? ` · 剩余约 ${minutesText(remaining)}` : ""}`;
  return `<h3 class="steps-title">步骤</h3><div class="steps-head"><span class="steps-progress" role="progressbar" aria-valuemin="0" aria-valuemax="${steps.length}" aria-valuenow="${done}" aria-label="步骤进度"><span style="width:${Math.round(done / steps.length * 100)}%"></span></span><span class="steps-summary">${summary}</span></div>
    ${damagedNote}<ul class="step-list">${rows}</ul>
    ${canDecompose(task) ? `<div class="steps-foot">${task.due && !task.eventOnly && remaining ? '<button type="button" class="btn quiet small" data-planner-task>安排时间</button>' : ""}<button type="button" class="btn quiet small" data-steps-start>重新拆解</button></div>` : ""}`;
}

function sourceText(source, esc) {
  if (source === "task") return "任务说明";
  if (source?.startsWith("conversation:")) return "你的补充";
  if (source?.startsWith("source:")) return "原通知";
  return esc(source || "");
}

export function proposalMarkup(flow, task, esc) {
  if (flow.loading) return `<div class="steps-flow is-loading" aria-live="polite"><p>正在分析任务并生成步骤…</p><button type="button" class="btn quiet small" data-steps-cancel>取消</button></div>`;
  if (flow.error) return `<div class="steps-flow">${userErrorMarkup(flow.error, flow.action || "task_decompose")}<div class="steps-actions"><button type="button" class="btn quiet" data-steps-cancel>关闭</button>${flow.retryable ? '<button type="button" class="btn primary" data-steps-retry>重试</button>' : ""}</div></div>`;
  const proposal = flow.proposal;
  if (!proposal) return "";
  const facts = proposal.assessment?.known_facts?.length
    ? `<ul class="steps-facts">${proposal.assessment.known_facts.map(fact => `<li>${esc(fact.text)}<span>${sourceText(fact.source, esc)}</span></li>`).join("")}</ul>` : "";
  const assumptions = proposal.assessment?.assumptions?.length
    ? `<p class="steps-note">按以下假设安排：${proposal.assessment.assumptions.map(esc).join("；")}</p>` : "";
  const extra = `<label class="field steps-extra">补充说明<textarea name="steps-extra" rows="2" maxlength="4000" placeholder="例如：初稿已经写完，只剩检查格式">${esc(flow.draft || "")}</textarea></label>`;
  if (proposal.status === "needs_clarification") {
    const questions = proposal.questions.map(question => `<fieldset class="steps-question" data-question="${esc(question.id)}">
      <legend>${esc(question.prompt)}</legend>${question.why ? `<p class="field-hint">${esc(question.why)}</p>` : ""}
      ${question.answer_options?.length ? `<div class="steps-options">${question.answer_options.map(option => `<label><input type="radio" name="q-${esc(question.id)}" value="${esc(option)}" ${flow.answers?.[question.id] === option ? "checked" : ""}>${esc(option)}</label>`).join("")}</div>` : ""}
      <input type="text" name="qtext-${esc(question.id)}" maxlength="500" placeholder="${question.answer_options?.length ? "或写下你的情况" : "写下你的情况"}" value="${esc(flow.texts?.[question.id] || "")}">
    </fieldset>`).join("");
    return `<div class="steps-flow"><p class="steps-lead">还需要了解一点情况</p>${questions}<div class="steps-actions"><button type="button" class="btn quiet" data-steps-cancel>取消</button><button type="button" class="btn primary" data-steps-answer>继续拆解</button></div></div>`;
  }
  const steps = proposal.plan?.subtasks || [];
  const reused = proposal.completedMatches || {};
  const byId = new Map(steps.map(step => [step.id, step]));
  const total = steps.filter(step => !reused[step.id]).reduce((sum, step) => sum + (step.duration_minutes || 0), 0);
  const replaced = proposal.replacedSteps || [];
  const replaceBox = replaced.length
    ? `<div class="steps-replace"><strong>确认后会移除这些未完成的步骤</strong><ul>${replaced.map(step => `<li>${esc(step.title)}</li>`).join("")}</ul><p>已完成的步骤会保留。</p></div>` : "";
  if (proposal.status === "no_split" && !proposal.requestId) {
    const step = steps[0];
    return `<div class="steps-flow"><p class="steps-lead">这项任务不需要拆分</p><p class="steps-single">${esc(step?.title || proposal.assessment?.summary || "")}${step?.duration_minutes ? `<span>约 ${esc(minutesText(step.duration_minutes))}</span>` : ""}</p>${step?.outcome ? `<p class="field-hint">完成标准：${esc(step.outcome)}</p>` : ""}${facts}${extra}<div class="steps-actions"><button type="button" class="btn quiet" data-steps-cancel>知道了</button><button type="button" class="btn quiet" data-steps-refine>按补充重新拆解</button></div></div>`;
  }
  const rows = steps.map((step, index) => {
    // A plain chain reads naturally from the numbering; only call out other orderings.
    const previous = steps[index - 1]?.id;
    const chained = step.depends_on?.length === 1 && step.depends_on[0] === previous;
    const deps = chained ? [] : (step.depends_on || []).map(id => byId.get(id)?.title).filter(Boolean);
    return `<li class="${reused[step.id] ? "is-done" : ""}"><span class="step-index">${reused[step.id] ? "✓" : index + 1}</span><div><strong>${esc(step.title)}</strong>${step.outcome && step.outcome !== step.title ? `<span>${esc(step.outcome)}</span>` : ""}${deps.length ? `<span class="step-hint">在「${deps.map(esc).join("」「")}」之后</span>` : ""}${step.assumption ? '<span class="step-hint">基于假设</span>' : ""}</div><span class="step-minutes">${reused[step.id] ? "已完成" : esc(minutesText(step.duration_minutes))}</span></li>`;
  }).join("");
  const warnings = proposal.plan?.warnings?.length ? `<p class="steps-note">${proposal.plan.warnings.map(esc).join("；")}</p>` : "";
  return `<div class="steps-flow"><p class="steps-lead">${steps.length > 1 ? `共 ${steps.length} 步` : "剩下一个行动"}${total ? ` · 约 ${esc(minutesText(total))}` : ""}</p>${proposal.plan?.strategy ? `<p class="field-hint">${esc(proposal.plan.strategy)}</p>` : ""}
    <ol class="steps-preview">${rows}</ol>${warnings}${assumptions}${replaceBox}${extra}
    <div class="steps-actions"><button type="button" class="btn quiet" data-steps-cancel>取消</button><button type="button" class="btn quiet" data-steps-refine>按补充重新拆解</button><button type="button" class="btn primary" data-steps-apply>${replaced.length ? "替换并保存" : "保存这些步骤"}</button></div></div>`;
}

export function createStepsController({ api, apply, esc, flush, guard, refresh, currentTask, saveStep, notify }) {
  let flow = null; // { taskId, loading, proposal, error, conversation, answers, texts, draft }
  let visit = 0;
  let container = null, drawnPanel = null, drawnFlow = null;
  let stepError = null;
  const pending = new Set();
  function preview(task) {
    if (!pending.size || !Array.isArray(task.subtasks)) return task;
    const states = new Map();
    for (const op of pending) if (op.taskId === task.id) states.set(op.stepId, op.status);
    return { ...task, subtasks: task.subtasks.map(step => states.has(step?.id) ? { ...step, status: states.get(step.id) } : step) };
  }

  // A workspace refresh redraws the drawer; whatever was typed or picked must survive it.
  const captureInputs = () => [...drawnPanel.querySelectorAll("input, textarea")]
    .filter(input => input.name && !input.dataset.stepToggle)
    .map(input => ({ name: input.name, value: input.value, checked: input.checked, type: input.type, focused: input === document.activeElement }));
  const paint = () => {
    if (!container?.isConnected) return;
    const task = currentTask();
    if (!task) return;
    if (savedNote && guard().version !== savedNote.version) savedNote = null;
    const showingFlow = flow && flow.taskId === task.id;
    // A parent redraw patches the panel's attributes, but preserves its contents.
    // Keep the same live controls, including IME, caret and selection.
    if (showingFlow && flow === drawnFlow && drawnPanel === container && container.querySelector(".steps-flow")) return;
    const kept = showingFlow && drawnFlow?.taskId === task.id ? captureInputs() : [];
    drawnFlow = showingFlow ? flow : null;
    drawnPanel = showingFlow ? container : null;
    container.innerHTML = showingFlow ? proposalMarkup(flow, task, esc)
      : `${savedNote?.taskId === task.id ? '<p class="status-note" role="status">步骤已保存，但页面没能刷新，请稍后重新读取。</p>' : ""}${stepError?.taskId === task.id ? userErrorMarkup(stepError.error, "task_steps") : ""}${stepsMarkup(preview(task), esc)}`;
    container.hidden = !container.innerHTML.trim();
    for (const entry of kept) {
      const input = [...container.querySelectorAll(`[name="${CSS.escape(entry.name)}"]`)]
        .find(item => item.type !== "radio" && item.type !== "checkbox" || item.value === entry.value);
      if (!input) continue;
      if (entry.type === "radio" || entry.type === "checkbox") input.checked = entry.checked;
      else input.value = entry.value;
      if (entry.focused) input.focus();
    }
    if (showingFlow && flow.applying) {
      container.querySelectorAll("button, textarea, input").forEach(control => { control.disabled = true; });
      const save = container.querySelector("[data-steps-apply]");
      if (save) save.textContent = "正在保存…";
    }
  };
  let savedNote = null;

  async function propose(conversation) {
    const task = currentTask();
    if (!task) return;
    const mine = ++visit;
    flow = { taskId: task.id, loading: true, conversation, draft: flow?.draft || "" };
    paint();
    try {
      await flush();
      if (mine !== visit || currentTask()?.id !== task.id) return;
      const pinned = guard();
      const proposal = await api("/api/decomposition/proposals", { contract_version: "0.2", taskId: task.id, ...pinned, conversation }, "POST", { timeoutMs: 45000 });
      if (mine !== visit || currentTask()?.id !== task.id) return;
      if (proposal.taskId !== task.id) throw new Error("拆解结果不匹配，请重新读取任务");
      flow = { taskId: task.id, proposal, conversation, pinned, answers: {}, texts: {}, draft: "" };
    } catch (error) {
      if (mine !== visit) return;
      flow = { taskId: task.id, error, conversation, retryable: error.status !== 400 && error.status !== 404 };
      // A changed workspace is read again now, so a manual retry starts from the latest version.
      if (error.status === 409) await refresh().catch(() => {});
      if (mine !== visit) return;
    }
    paint();
    // The button that started this is gone; move focus to the first thing to answer or confirm.
    container?.querySelector(".steps-question input, [data-steps-apply], [data-steps-retry], button")?.focus();
  }

  function collectAnswers() {
    const proposal = flow.proposal;
    const lines = [];
    for (const question of proposal.questions) {
      const picked = container.querySelector(`input[name="q-${CSS.escape(question.id)}"]:checked`)?.value;
      const text = container.querySelector(`input[name="qtext-${CSS.escape(question.id)}"]`)?.value.trim();
      const answer = [picked, text].filter(Boolean).join("；");
      if (answer) lines.push(`${question.prompt} ${answer}`);
    }
    return lines;
  }

  async function handle(button) {
    const data = button.dataset;
    const task = currentTask();
    if (!task || flow?.applying) return false;
    if ("stepsStart" in data) await propose([]);
    else if ("stepsCancel" in data) { visit++; flow = null; paint(); }
    else if ("stepsRetry" in data) await propose(flow?.conversation || []);
    else if ("stepsAnswer" in data) {
      const lines = collectAnswers();
      if (!lines.length) {
        container.querySelector(".steps-question input")?.focus();
        return true;
      }
      const asked = flow.proposal.questions.map(question => question.prompt).join("\n");
      await propose([...(flow.conversation || []), { role: "assistant", content: asked }, { role: "user", content: lines.join("\n") }]);
    } else if ("stepsRefine" in data) {
      const extra = container.querySelector('[name="steps-extra"]')?.value.trim();
      if (!extra) {
        container.querySelector('[name="steps-extra"]')?.focus();
        return true;
      }
      await propose([...(flow?.conversation || []), { role: "user", content: extra }]);
    } else if ("stepsApply" in data) {
      if (!flow?.proposal || flow.taskId !== task.id || flow.applying) return true;
      const mine = visit, mineFlow = flow;
      const { proposal, pinned } = flow;
      flow = { ...flow, applying: true };
      paint();
      // Only the flow that sent this request may be cleared or changed by its answer.
      const ours = () => mine === visit && flow?.taskId === mineFlow.taskId;
      try {
        const accepted = await apply({ contract_version: "0.2", taskId: task.id, ...pinned, requestId: proposal.requestId,
          replaceStepIds: (proposal.replacedSteps || []).map(step => step.id) });
        if (ours()) {
          flow = null;
          savedNote = stepError = null;
        }
        if (!accepted) {
          // An incomplete success receipt is still a committed write. Never resubmit it.
          await refresh().catch(() => { if (mine === visit) savedNote = { taskId: task.id, version: guard().version }; });
        }
        paint();
      } catch (error) {
        if (!ours()) return true;
        if (!error.status || error.status >= 500) {
          // The server may have consumed this proposal. Only read back, never replay it.
          const read = await refresh().then(() => true, () => false);
          if (!ours()) return true;
          flow = null;
          savedNote = null;
          stepError = { taskId: task.id, error: {
            code: read ? "steps_save_reloaded" : "steps_save_unknown",
            status: error.status, diagnostic_id: error.diagnostic_id,
          } };
        } else {
          flow = { ...flow, applying: false, proposal: null, error, retryable: false, action: "task_steps" };
          if (error.status === 409) await refresh().catch(() => {});
        }
        paint();
      }
    } else if (data.stepToggle) {
      const step = usableSteps(preview(task).subtasks).find(item => item.id === data.stepToggle);
      if (!step || button.disabled) return true;
      stepError = null;
      const op = { taskId: task.id, stepId: step.id, status: isDone(step) ? "pending" : "completed" };
      pending.add(op);
      paint();
      try {
        await saveStep(task.id, step.id, op.status);
      } catch (error) {
        if (!pending.has(op)) return true;
        if (currentTask()?.id === task.id) stepError = { taskId: task.id, error };
        else notify("步骤未能保存，请重新打开任务核对。");
        if (!error.status || error.status === 409) void refresh().catch(() => {});
      } finally {
        pending.delete(op);
        paint();
      }
    } else return false;
    return true;
  }

  function reset() {
    visit++;
    container = drawnPanel = drawnFlow = flow = stepError = null;
  }
  return {
    mount(element) { container = element; paint(); },
    repaint: paint,
    handle,
    reset,
    forget() { reset(); savedNote = null; pending.clear(); },
    busy: () => Boolean(flow),
  };
}
