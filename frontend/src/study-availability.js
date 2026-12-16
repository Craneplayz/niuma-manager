import { accountVersion, api, session } from "./team-store.js";

const weekdays = [[1, "一"], [2, "二"], [3, "三"], [4, "四"], [5, "五"], [6, "六"], [0, "日"]];
const defaults = { startTime: "19:00", endTime: "22:00", weekdays: [1, 2, 3, 4, 5] };

export async function mountStudyAvailability(panel) {
  const owner = session.user.id, epoch = accountVersion();
  const current = () => panel.isConnected && panel.closest("dialog")?.open && epoch === accountVersion();
  const form = panel.querySelector("form"), fields = form.querySelector("fieldset");
  const status = panel.querySelector("[role=status]"), reload = panel.querySelector("[data-read-availability]");
  let version;

  async function load() {
    fields.disabled = reload.disabled = true;
    status.textContent = "正在读取…";
    try {
      const workspace = await api("/api/workspace?panel=availability");
      if (!current()) return;
      if (workspace.taskWriteOwner !== owner) throw new Error("账号已切换，请重新打开设置");
      const stored = workspace.availability?.value ?? defaults;
      version = workspace.availability?.version ?? 0;
      form.elements.startTime.value = stored.startTime;
      form.elements.endTime.value = stored.endTime;
      for (const input of fields.querySelectorAll('[name="weekday"]')) {
        input.checked = stored.weekdays.includes(Number(input.value));
      }
      status.textContent = "";
      fields.disabled = false;
      reload.hidden = true;
    } catch (cause) {
      if (current()) {
        status.textContent = cause.message;
        reload.hidden = false;
      }
    } finally {
      reload.disabled = false;
    }
  }

  reload.addEventListener("click", load);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!current() || fields.disabled) return;
    const data = new FormData(form);
    const startTime = data.get("startTime"), endTime = data.get("endTime");
    const weekdays = data.getAll("weekday").map(Number);
    if (!weekdays.length || startTime >= endTime) {
      status.textContent = "请选择至少一个学习日，结束时间须晚于开始时间。";
      return;
    }
    fields.disabled = true;
    status.textContent = "正在保存…";
    try {
      const result = await api("/api/data/availability", { owner, version, value: { startTime, endTime, weekdays } }, "PUT");
      if (!current()) return;
      version = result.version;
      status.textContent = "已保存学习时间";
    } catch (cause) {
      if (!current()) return;
      if (cause.status === 409) {
        status.textContent = "设置版本已变化。请重新读取，再确认学习时间。";
        reload.hidden = false;
      } else {
        status.textContent = cause.message;
      }
    } finally {
      if (current()) fields.disabled = false;
    }
  });
  await load();
}

export function studyAvailabilityForm() {
  return `<div data-study-availability><p class="status-note">使用北京时间，作为生成学习规划时的默认设置。</p>
    <form><fieldset disabled><legend>每周可用时间</legend>
      <div class="study-days">${weekdays.map(([day, label]) => `<label><input type="checkbox" name="weekday" value="${day}"> 周${label}</label>`).join("")}</div>
      <label class="field">开始时间<input type="time" name="startTime" required></label>
      <label class="field">结束时间<input type="time" name="endTime" required></label>
      <div class="dialog-actions"><button type="submit" class="btn primary">保存学习时间</button></div>
    </fieldset></form>
    <p class="status-note" role="status"></p>
    <button type="button" class="btn quiet" data-read-availability hidden>重新读取</button></div>`;
}
