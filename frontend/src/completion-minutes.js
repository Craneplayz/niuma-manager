import { accountVersion, api, session } from "./team-store.js";

export async function mountCompletionMinutes(panel, taskId, initialWorkspace) {
  const owner = session.user.id, epoch = accountVersion();
  const current = () => epoch === accountVersion() && panel.isConnected && panel.closest("dialog")?.open;
  const form = panel.querySelector("form"), fields = form.querySelector("fieldset");
  const status = panel.querySelector("[role=status]"), reload = panel.querySelector("[data-reload-minutes]");
  let record;

  async function load(workspace) {
    fields.disabled = reload.disabled = true;
    reload.hidden = true;
    status.textContent = "正在读取…";
    try {
      workspace ??= await api("/api/workspace");
      if (!current()) return;
      if (workspace.taskWriteOwner !== owner) throw new Error("账号已切换，请重新打开");
      if (taskId) {
        if (!workspace.tasks.value.some(task => task.id === taskId && task.status === "completed" && !task.recycleBin && task.content_type !== "notice")) {
          status.textContent = "仅可填写已完成任务的实际用时。";
          return;
        }
        record = workspace.feedback ?? { value: [], version: 0 };
        form.elements.minutes.value = record.value.find(entry => entry.taskId === taskId)?.actualMinutes ?? "";
      } else {
        record = workspace.preferences ?? { value: { askCompletionMinutes: false }, version: 0 };
        form.elements.ask.checked = record.value.askCompletionMinutes;
      }
      fields.disabled = false;
      status.textContent = "";
    } catch (error) {
      if (current()) {
        status.textContent = error.message;
        reload.hidden = false;
      }
    } finally {
      reload.disabled = false;
    }
  }

  reload.addEventListener("click", () => load());
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!current() || fields.disabled) return;
    const value = taskId
      ? [...record.value.filter(entry => entry.taskId !== taskId), {
          taskId, actualMinutes: Number(form.elements.minutes.value), recordedAt: new Date().toISOString(),
        }]
      : { askCompletionMinutes: form.elements.ask.checked };
    fields.disabled = true;
    status.textContent = "正在保存…";
    try {
      const receipt = await api("/api/data/" + (taskId ? "feedback" : "preferences"),
        { value, version: record.version, owner }, "PUT");
      if (!current()) return;
      record = { value, version: receipt.version };
      status.textContent = taskId ? "已保存实际用时" : "已保存用时设置";
    } catch (error) {
      if (!current()) return;
      status.textContent = error.status === 409 ? "其他窗口已更新，请重新读取后确认。" : error.message;
      reload.hidden = error.status !== 409;
    } finally {
      if (current()) fields.disabled = false;
    }
  });
  await load(initialWorkspace);
}

export function completionMinutesForm(task, escape) {
  return `<div data-completion-minutes>
    <p class="status-note">${task ? escape(task.title) : "默认关闭。开启后，手动完成单项任务时可以填写用时。"}</p>
    <form><fieldset disabled>
      ${task ? '<label class="field">实际用时（分钟）<input name="minutes" type="number" min="1" max="100000" step="any" required></label>'
        : '<label><input type="checkbox" name="ask"> 完成任务后提示填写实际用时</label>'}
      <div class="dialog-actions"><button type="button" data-action="dialog-close" class="btn quiet">${task ? "关闭" : "返回"}</button>
      <button type="submit" class="btn primary">${task ? "保存实际用时" : "保存设置"}</button></div>
    </fieldset></form>
    <p class="status-note" role="status"></p>
    <button type="button" class="btn quiet" data-reload-minutes hidden>重新读取</button></div>`;
}
