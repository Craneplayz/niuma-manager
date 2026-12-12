// Personal backup: download every task, notice and timetable as one JSON file,
// and restore a file by adding only what is new. Nothing is overwritten.
import { userErrorMarkup } from "./user-errors.js";

export const BACKUP_MAX_BYTES = 2_000_000;
const STATUS = {
  new: ["将新增", "is-new"],
  duplicate: ["已有，跳过", "is-same"],
  conflict: ["内容不同，保留现有", "is-conflict"],
};

export function backupFileName(now = new Date()) {
  const pad = value => String(value).padStart(2, "0");
  const day = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
  return `牛马管理器备份-${day}.json`;
}

export function previewMarkup(preview, esc, { applied = false } = {}) {
  const { items = [], warnings } = preview;
  const n = value => Number.isFinite(value) && value >= 0 ? Math.floor(value) : 0;
  const counts = { new: n(preview.counts?.new), duplicate: n(preview.counts?.duplicate), conflict: n(preview.counts?.conflict) };
  const imported = { tasks: n(preview.imported?.tasks), timetables: n(preview.imported?.timetables) };
  const summary = applied
    ? `<p class="backup-summary" role="status">已恢复 ${imported.tasks} 项任务${imported.timetables ? `和 ${imported.timetables} 份课表` : ""}。${counts.duplicate + counts.conflict ? `另有 ${counts.duplicate + counts.conflict} 项未改动。` : ""}</p>`
    : `<p class="backup-summary">这份备份里有 <b>${counts.new}</b> 项可以恢复${counts.duplicate ? `，${counts.duplicate} 项已经存在` : ""}${counts.conflict ? `，${counts.conflict} 项与现有内容不同（保留现有）` : ""}。</p>`;
  const groups = ["new", "conflict", "duplicate"].map(status => {
    const list = items.filter(item => item.status === status);
    if (!list.length) return "";
    const [pending, cls] = STATUS[status];
    const label = applied ? { new: "已恢复", duplicate: "已有，未改动", conflict: "内容不同，未改动" }[status] : pending;
    const open = status !== "duplicate" && list.length <= 30 ? " open" : "";
    return `<details class="backup-group ${cls}"${open}><summary>${label} <span>${list.length}</span></summary><ul>${list.map(item => `<li><span class="backup-kind">${item.kind === "timetable" ? "课表" : "任务"}</span><span class="backup-title">${esc(item.title || item.id)}</span>${item.reason && status !== "new" ? `<small>${esc(item.reason)}</small>` : ""}</li>`).join("")}</ul></details>`;
  }).join("");
  const notes = warnings?.length ? `<ul class="backup-warnings">${warnings.map(text => `<li>${esc(text)}</li>`).join("")}</ul>` : "";
  return `${summary}${groups}${applied ? "" : notes}`;
}

export function createBackup({ api, esc, icon, flush, owner, account, refresh, toast }) {
  const dialog = document.createElement("dialog");
  dialog.className = "planner-dialog backup-dialog";
  dialog.setAttribute("aria-labelledby", "backup-title");
  document.body.append(dialog);
  // state: pick → previewing → ready → applying → done (or saved: written but the page could not refresh)
  let state = "pick", file = null, fileName = "", preview = null, error = null, token = 0, exporting = false, pinned = null;
  const count = value => Number.isFinite(value) && value >= 0 ? Math.floor(value) : 0;

  function render(focus) {
    const busy = state === "previewing" || state === "applying";
    const body = state === "pick" || state === "previewing"
      ? `<p class="backup-copy">选择之前下载的备份文件。恢复只会添加还没有的任务和课表，不会改动或删除现有内容。</p><label class="backup-file"><input type="file" accept="application/json,.json" data-backup-file${busy ? " disabled" : ""}><span>${state === "previewing" ? "正在检查文件…" : fileName ? esc(fileName) : "选择文件"}</span></label>`
      : preview ? previewMarkup(preview, esc, { applied: state === "done" || state === "saved" }) : "";
    const note = state === "saved" ? '<p class="backup-copy" role="status">内容已恢复，但页面没能刷新，请重新读取。</p>' : "";
    const fresh = count(preview?.counts?.new);
    const actions = state === "done"
      ? '<button type="button" class="btn primary" data-backup-close>完成</button>'
      : state === "saved"
        ? '<button type="button" class="btn" data-backup-close>关闭</button><button type="button" class="btn primary" data-backup-reload>重新读取</button>'
        : state === "ready" || state === "applying"
          ? `<button type="button" class="btn" data-backup-reset${busy ? " disabled" : ""}>换一个文件</button><button type="button" class="btn primary" data-backup-apply${busy || !fresh ? " disabled" : ""}>${state === "applying" ? "正在恢复…" : fresh ? `恢复 ${fresh} 项` : "没有可恢复的内容"}</button>`
          : '<button type="button" class="btn" data-backup-close>取消</button>';
    dialog.innerHTML = `<header class="planner-header"><h2 id="backup-title" tabindex="-1">从备份恢复</h2><button type="button" class="icon-button" data-backup-close aria-label="关闭"${state === "applying" ? " disabled" : ""}>${icon("close")}</button></header><div class="backup-body" aria-live="polite">${error ? userErrorMarkup(error, "backup_restore") : ""}${note}${body}</div><footer class="planner-footer">${actions}</footer>`;
    if (focus) dialog.querySelector(focus)?.focus();
  }
  function reset() {
    token++; state = "pick"; file = null; fileName = ""; preview = null; error = null; pinned = null;
  }
  // An operation stays valid only while the dialog is open for the same account it started with.
  const valid = (mine, who) => mine === token && dialog.open && who && who === pinned && owner() === who.owner && account() === who.epoch;
  async function choose(input) {
    const picked = input.files?.[0];
    if (!picked || state === "previewing" || state === "applying") return;
    error = null; fileName = picked.name; preview = null; file = null;
    if (picked.size > BACKUP_MAX_BYTES) {
      error = Object.assign(new Error("文件超过 2 MB，不是本应用导出的备份文件。"), { status: 413 });
      render("#backup-title"); return;
    }
    const mine = ++token, who = pinned;
    state = "previewing"; render();
    try {
      const text = new TextDecoder("utf-8", { fatal: true }).decode(await picked.arrayBuffer());
      if (!valid(mine, who)) return;
      await flush();
      if (!valid(mine, who)) return;
      const result = await api("/api/backup/preview", { owner: who.owner, file: text });
      if (!valid(mine, who)) return;
      file = text; preview = result; state = "ready";
    } catch (cause) {
      if (!valid(mine, who)) return;
      error = cause instanceof TypeError && /decode/i.test(cause.message) ? new Error("文件不是 UTF-8 文本，无法读取。") : cause;
      state = "pick";
    }
    render(state === "ready" ? "[data-backup-apply]" : "#backup-title");
  }
  async function apply() {
    if (state !== "ready" || !count(preview?.counts?.new) || !file) return;
    const mine = ++token, who = pinned;
    state = "applying"; error = null; render();
    let written = false;
    try {
      await flush();
      if (!valid(mine, who)) return;
      const result = await api("/api/backup/apply", { owner: who.owner, file, previewToken: preview.previewToken });
      written = true; file = null;
      if (mine === token) { preview = result; state = "done"; }
      await refresh();
    } catch (cause) {
      if (written) { if (mine === token) state = "saved"; }
      else {
        if (!valid(mine, who)) return;
        error = cause;
        // A changed workspace needs a fresh preview; never replay the old confirmation.
        if (cause.status === 409) { state = "pick"; preview = null; file = null; }
        else state = "ready";
      }
    }
    if (mine === token && dialog.open) render(state === "done" ? "[data-backup-close]" : state === "saved" ? "[data-backup-reload]" : "#backup-title");
  }
  dialog.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (event.target === dialog && state === "applying") return;
    if (event.target === dialog || button?.hasAttribute("data-backup-close")) { if (state !== "applying") dialog.close(); return; }
    if (!button || button.disabled) return;
    if (button.hasAttribute("data-backup-reset")) { const who = pinned; reset(); pinned = who; render("#backup-title"); return; }
    if (button.hasAttribute("data-backup-apply")) void apply();
    if (button.hasAttribute("data-backup-reload")) void refresh().then(() => { if (dialog.open) dialog.close(); }, cause => { error = cause; render(); });
  });
  dialog.addEventListener("change", event => {
    if (event.target.matches("[data-backup-file]")) void choose(event.target);
  });
  dialog.addEventListener("cancel", event => {
    if (state === "applying") event.preventDefault();
  });
  dialog.addEventListener("close", () => { reset(); dialog.innerHTML = ""; });

  async function download() {
    if (exporting) return;
    exporting = true;
    const who = owner(), epoch = account();
    try {
      await flush();
      if (owner() !== who || account() !== epoch) return;
      const data = await api("/api/backup/export", { owner: who });
      if (owner() !== who || account() !== epoch) return;
      const url = URL.createObjectURL(new Blob([JSON.stringify(data)], { type: "application/json" }));
      const link = Object.assign(document.createElement("a"), { href: url, download: backupFileName() });
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast(`已下载备份：${count(data.tasks?.length)} 项任务${data.timetables?.length ? `、${count(data.timetables.length)} 份课表` : ""}`);
    } catch (cause) {
      if (owner() === who && account() === epoch) toast(cause, "backup_export");
    } finally {
      exporting = false;
    }
  }
  function open() {
    reset();
    pinned = { owner: owner(), epoch: account() };
    render(); dialog.showModal();
  }
  return { open, download, close: () => { token++; if (dialog.open) dialog.close(); } };
}
