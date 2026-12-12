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
  const { counts, items, warnings } = preview;
  const summary = applied
    ? `<p class="backup-summary" role="status">已恢复 ${preview.imported.tasks} 项任务${preview.imported.timetables ? `和 ${preview.imported.timetables} 份课表` : ""}。${counts.duplicate + counts.conflict ? `另有 ${counts.duplicate + counts.conflict} 项未改动。` : ""}</p>`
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

export function createBackup({ api, esc, icon, flush, owner, refresh, toast }) {
  const dialog = document.createElement("dialog");
  dialog.className = "planner-dialog backup-dialog";
  dialog.setAttribute("aria-labelledby", "backup-title");
  document.body.append(dialog);
  let state = "pick", file = null, fileName = "", preview = null, error = null, token = 0, exporting = false;

  function render() {
    const busy = state === "previewing" || state === "applying";
    const body = state === "pick" || state === "previewing"
      ? `<p class="backup-copy">选择之前下载的备份文件。恢复只会添加还没有的任务和课表，不会改动或删除现有内容。</p><label class="backup-file"><input type="file" accept="application/json,.json" data-backup-file${busy ? " disabled" : ""}><span>${state === "previewing" ? "正在检查文件…" : fileName ? esc(fileName) : "选择文件"}</span></label>`
      : preview ? previewMarkup(preview, esc, { applied: state === "done" }) : "";
    const actions = state === "done"
      ? '<button type="button" class="btn primary" data-backup-close>完成</button>'
      : state === "ready" || state === "applying"
        ? `<button type="button" class="btn" data-backup-reset${busy ? " disabled" : ""}>换一个文件</button><button type="button" class="btn primary" data-backup-apply${busy || !preview?.counts.new ? " disabled" : ""}>${state === "applying" ? "正在恢复…" : preview?.counts.new ? `恢复 ${preview.counts.new} 项` : "没有可恢复的内容"}</button>`
        : '<button type="button" class="btn" data-backup-close>取消</button>';
    dialog.innerHTML = `<header class="planner-header"><h2 id="backup-title">从备份恢复</h2><button type="button" class="icon-button" data-backup-close aria-label="关闭"${busy ? " disabled" : ""}>${icon("close")}</button></header><div class="backup-body">${error ? userErrorMarkup(error, "backup_restore") : ""}${body}</div><footer class="planner-footer">${actions}</footer>`;
  }
  function reset() {
    token++; state = "pick"; file = null; fileName = ""; preview = null; error = null;
  }
  async function choose(input) {
    const picked = input.files?.[0];
    if (!picked) return;
    error = null; fileName = picked.name;
    if (picked.size > BACKUP_MAX_BYTES) {
      error = Object.assign(new Error("文件超过 2 MB，不是本应用导出的备份文件。"), { status: 413 });
      render(); return;
    }
    const mine = ++token;
    state = "previewing"; render();
    try {
      const text = new TextDecoder("utf-8", { fatal: true }).decode(await picked.arrayBuffer());
      await flush();
      const result = await api("/api/backup/preview", { owner: owner(), file: text });
      if (mine !== token) return;
      file = text; preview = result; state = "ready";
    } catch (cause) {
      if (mine !== token) return;
      error = cause instanceof TypeError && /decode/i.test(cause.message) ? new Error("文件不是 UTF-8 文本，无法读取。") : cause;
      state = "pick";
    }
    render();
  }
  async function apply() {
    if (state !== "ready" || !preview?.counts.new) return;
    const mine = ++token;
    state = "applying"; error = null; render();
    try {
      await flush();
      const result = await api("/api/backup/apply", { owner: owner(), file, previewToken: preview.previewToken });
      if (mine !== token) return;
      preview = result; state = "done"; file = null;
      await refresh();
    } catch (cause) {
      if (mine !== token) return;
      error = cause;
      // A changed workspace needs a fresh preview; never replay the old confirmation.
      if (cause.status === 409) { state = "pick"; preview = null; file = null; }
      else state = "ready";
    }
    render();
  }
  dialog.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (event.target === dialog && (state === "previewing" || state === "applying")) return;
    if (event.target === dialog || button?.hasAttribute("data-backup-close")) { dialog.close(); return; }
    if (button?.hasAttribute("data-backup-reset")) { reset(); render(); return; }
    if (button?.hasAttribute("data-backup-apply")) void apply();
  });
  dialog.addEventListener("change", event => {
    if (event.target.matches("[data-backup-file]")) void choose(event.target);
  });
  dialog.addEventListener("cancel", event => {
    if (state === "previewing" || state === "applying") event.preventDefault();
  });
  dialog.addEventListener("close", reset);

  async function download() {
    if (exporting) return;
    exporting = true;
    try {
      await flush();
      const data = await api("/api/backup/export", { owner: owner() });
      const url = URL.createObjectURL(new Blob([JSON.stringify(data)], { type: "application/json" }));
      const link = Object.assign(document.createElement("a"), { href: url, download: backupFileName() });
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast(`已下载备份：${data.tasks.length} 项任务${data.timetables?.length ? `、${data.timetables.length} 份课表` : ""}`);
    } catch (cause) {
      toast(cause, "backup_export");
    } finally {
      exporting = false;
    }
  }
  function open() {
    reset(); render(); dialog.showModal();
  }
  return { open, download, close: () => dialog.open && dialog.close() };
}
