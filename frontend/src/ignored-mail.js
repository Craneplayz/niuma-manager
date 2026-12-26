// Some skipped trials and quiet checks have candidates but no import receipt.
// Fetch these only on request, independently of the ordinary batch list.
export function createIgnoredMail({ api, esc, render, add, busy }) {
  let open = false, reading = false, failure = false, items = [], revision = 0;
  let filter = "", limit = 10;

  function reset() {
    revision++;
    reading = open = failure = false;
    items = [];
    filter = "";
    limit = 10;
  }

  async function load() {
    if (!open) return;
    const request = ++revision;
    reading = true;
    failure = false;
    render();
    try {
      const result = await api("/api/mail/ignored-items");
      if (request !== revision) return;
      if (!Array.isArray(result.items)) throw new Error();
      items = result.items.filter(item => item?.state === "ignored" && item.id && item.candidate);
      if (!items.some(item => item.importMail?.accountId === filter)) filter = "";
    } catch {
      if (request === revision) { failure = true; items = []; }
    } finally {
      if (request === revision) { reading = false; render(); }
    }
  }

  function input(target) {
    if (target.id !== "mail-recovery-filter") return false;
    filter = target.value;
    limit = 10;
    render();
    return true;
  }

  async function click({ mailRecovery, candidateId }) {
    if (busy()) return;
    if (mailRecovery === "toggle") {
      if (open) { reset(); render(); return; }
      open = true;
      return load();
    }
    if (!open || reading) return;
    if (mailRecovery === "reload") return load();
    if (mailRecovery === "more") { limit += 20; render(); return; }
    if (mailRecovery === "add") {
      const selected = items.find(item => item.id === candidateId);
      if (selected) await add(selected);
    }
  }

  function row(item) {
    const { title, deadline, course_or_project, evidence } = item.candidate;
    const when = deadline?.value || deadline?.raw;
    const context = [item.importMail?.address || "历史邮箱", course_or_project].filter(Boolean);
    const quote = evidence?.find(entry => entry.quote)?.quote;
    return `<li><div><strong>${esc(title)}</strong><span class="status-note">${esc(context.join(" · "))}${when ? ` · <time>${esc(when)}</time>` : ""}</span>
      ${quote ? `<details data-recovery-evidence="${esc(item.id)}"><summary>邮件原文依据</summary><blockquote>${esc(quote)}</blockquote></details>` : ""}</div>
      <button type="button" class="btn quiet" data-mail-recovery="add" data-candidate-id="${esc(item.id)}" aria-label="加入${esc(title)}" ${busy() ? "disabled" : ""}>加入</button></li>`;
  }

  function body() {
    if (reading) return '<p class="status-note" role="status">正在读取可补加事项…</p>';
    if (failure) return '<p class="status-note" role="alert">暂时无法读取可补加事项。 <button type="button" class="mail-link" data-mail-recovery="reload">重试</button></p>';
    if (!items.length) return '<p class="status-note" role="status">没有可补加的邮件事项。</p>';
    const accounts = new Map();
    for (const { importMail } of items) {
      if (importMail?.accountId) accounts.set(importMail.accountId, importMail.address || "历史邮箱");
    }
    const matching = filter ? items.filter(item => item.importMail?.accountId === filter) : items;
    const selector = accounts.size > 1 ? `<select id="mail-recovery-filter" aria-label="按邮箱筛选可补加事项">
      <option value="">全部邮箱</option>${[...accounts].map(([id, name]) =>
        `<option value="${esc(id)}" ${id === filter ? "selected" : ""}>${esc(name)}</option>`).join("")}</select>` : "";
    return `<p class="status-note">包含试跑时跳过或已过期的事项。加入时保留原来的时间和依据。</p>${selector}
      <ul>${matching.slice(0, limit).map(row).join("")}</ul>
      ${matching.length > limit ? '<button type="button" class="mail-link" data-mail-recovery="more">显示更多</button>' : ""}`;
  }

  function markup() {
    return `<div class="mail-recovery"><button type="button" class="mail-link" data-mail-recovery="toggle" aria-expanded="${open}" aria-controls="mail-recovery-items" ${busy() ? "disabled" : ""}>${open ? "收起" : "查看"}可补加事项</button>
      <div id="mail-recovery-items" ${open ? "" : "hidden"}>${open ? body() : ""}</div></div>`;
  }
  return { reset, load, input, click, markup };
}
