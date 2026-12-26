// The import history page grouped by source (contracts/docs/import-history-v0.1.md):
// teaching site, mailboxes (one group per mailbox), text and files, public activities.
export const SECTIONS = [
  { key: "teaching", title: "教学网", empty: "还没有教学网同步记录。", nav: "teaching", navLabel: "去连接教学网" },
  { key: "mail", title: "邮箱", empty: "还没有邮件导入记录。", nav: "mail", navLabel: "去绑定邮箱" },
  { key: "text", title: "文本与文件", empty: "还没有粘贴识别或文件导入记录。" },
  { key: "public", title: "公开活动", empty: "还没有导入过公开活动。", nav: "public", navLabel: "去看公开活动" },
];
const KINDS = new Set(SECTIONS.map(section => section.key));
const RUNS = { trial: "试跑", check: "定时检查", legacy: "早期记录" };
export const PAGE_SIZE = 10;

// Older servers send no importKind: mail batches still carry their platform.
export function batchKind(batch) {
  if (KINDS.has(batch?.importKind)) return batch.importKind;
  if (batch?.request?.records?.some?.(record => record.platform === "email")) return "mail";
  if (batch?.importSource === "教学网" || batch?.request?.records?.some?.(record => record.platform === "teaching_web")) return "teaching";
  return "text";
}

const stamp = value => Date.parse(value) || 0;
const formatter = new Intl.DateTimeFormat("en-US", {
  timeZone: "Asia/Shanghai", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
// "12月11日 11:40", the way dates read elsewhere in the app.
export function historyTime(value) {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "";
  const parts = Object.fromEntries(formatter.formatToParts(date).map(part => [part.type, part.value]));
  return `${parts.month}月${parts.day}日 ${parts.hour}:${parts.minute}`;
}

// entries: { id, time, render, error?, pinned?, kind, mail?, label? }
// bound: what is connected even without records yet — { teaching: boolean, mail: [{ accountId, address }] }.
export function buildSections(entries, bound = {}) {
  const sections = new Map(SECTIONS.map(section => [section.key, { ...section, entries: [], accounts: new Map() }]));
  for (const entry of entries) {
    const section = sections.get(KINDS.has(entry.kind) ? entry.kind : "text");
    const label = entry.label ?? (entry.mail ? RUNS[entry.mail.run] || "" : "");
    const row = { ...entry, label, timestamp: stamp(entry.time) };
    section.entries.push(row);
    if (section.key !== "mail") continue;
    const key = entry.mail?.accountId || "unknown";
    if (!section.accounts.has(key)) section.accounts.set(key, { key, address: entry.mail?.address || "", unbound: false, entries: [] });
    const account = section.accounts.get(key);
    account.entries.push(row);
    account.unbound ||= Boolean(entry.mail?.unbound);
    account.address ||= entry.mail?.address || "";
  }
  // A mailbox without records still gets its group, so "no records" never reads as "not bound".
  const mail = sections.get("mail");
  for (const account of bound.mail || []) {
    const group = mail.accounts.get(account.accountId);
    if (group) group.address ||= account.address;
    else mail.accounts.set(account.accountId, { key: account.accountId, address: account.address, unbound: false, entries: [] });
  }
  if (bound.teaching) Object.assign(sections.get("teaching"), { empty: "已连接教学网，还没有同步记录。", navLabel: "去同步" });
  const summarize = group => {
    group.entries.sort((a, b) => b.timestamp - a.timestamp);
    group.latest = group.entries[0]?.time || null;
    group.errors = group.entries.filter(entry => entry.error).length;
    return group;
  };
  return [...sections.values()].map(section => {
    summarize(section);
    section.accounts = [...section.accounts.values()].map(summarize).sort((a, b) => stamp(b.latest) - stamp(a.latest));
    return section;
  });
}

function meta(group, esc) {
  if (group.unavailable) return '<span class="history-error-count">读取失败</span>';
  if (!group.entries.length) return group.accounts?.length ? `已绑定 ${group.accounts.length} 个邮箱 · 暂无记录` : "暂无记录";
  const parts = [`最近 ${esc(historyTime(group.latest))}`, `共 ${group.entries.length} 次`];
  if (group.errors) parts.push(`<span class="history-error-count">${group.errors} 次有问题</span>`);
  return parts.join(" · ");
}

// open: Map of section key / "mail:<accountId>" → boolean, as the user left it; unset groups open when they hold an error.
export function renderSections(sections, { esc, open, shown, recovery, publicFailed = false }) {
  const isOpen = (key, group) => open.get(key) ?? (group.errors > 0 || group.entries.some(entry => entry.pinned));
  const list = (key, entries) => {
    const limit = Math.max(PAGE_SIZE, shown.get(key) || 0);
    const visible = entries.filter((entry, index) => index < limit || entry.pinned);
    const rest = entries.length - visible.length;
    return visible.map(entry => `<div class="history-entry" data-history-entry="${esc(entry.id)}"${entry.selected ? ' id="history-target" data-history-highlight tabindex="-1" aria-label="本次导入结果"' : ""}><p class="history-entry-time"><time datetime="${esc(entry.time || "")}">${esc(historyTime(entry.time))}</time>${entry.label ? `<span class="history-entry-label">${esc(entry.label)}</span>` : ""}</p><div class="history-entry-body">${entry.render()}</div></div>`).join("")
      + (rest > 0 ? `<button type="button" class="btn quiet history-more" data-history-more="${esc(key)}">显示更早的 ${rest} 次</button>` : "");
  };
  return sections.map(section => {
    const unavailable = section.key === "public" && publicFailed;
    const expanded = unavailable ? open.get(section.key) ?? true : isOpen(section.key, section);
    const body = unavailable
      ? '<p class="history-empty" role="alert">公开活动记录暂时无法读取。 <button type="button" class="mail-link" data-import-action="retry-history">重试</button></p>'
      : !section.entries.length && !section.accounts.length
      ? `<p class="history-empty">${esc(section.empty)}${section.nav ? ` <button type="button" class="mail-link" data-nav="${section.nav}">${esc(section.navLabel)}</button>` : ""}</p>`
      : section.key === "mail"
        ? section.accounts.map(account => {
          const key = "mail:" + account.key;
          const accountOpen = isOpen(key, account);
          const content = !account.entries.length
            ? '<p class="history-empty">还没有导入记录。确认试跑结果，或者定时检查加入了任务后，会记录在这里。</p>'
            : expanded && accountOpen ? list(key, account.entries) : "";
          return `<details class="history-account" data-history-group="${esc(key)}" ${accountOpen ? "open" : ""}><summary><span class="history-account-name">${esc(account.address || "未知邮箱")}</span>${account.unbound ? '<span class="mail-flag">已解绑</span>' : ""}<span class="history-meta">${meta(account, esc)}</span></summary><div class="history-group-body">${content}</div></details>`;
        }).join("")
        : expanded ? list(section.key, section.entries) : "";
    return `<details class="history-section history-section-${section.key}" data-history-group="${section.key}" ${expanded ? "open" : ""}><summary><span class="history-section-title">${esc(section.title)}</span><span class="history-meta">${meta(unavailable ? { unavailable } : section, esc)}</span></summary><div class="history-group-body">${section.key === "mail" && expanded && recovery ? recovery() : ""}${body}</div></details>`;
  }).join("");
}

// "mail:ma_1" opens the mail section and that mailbox; a bare key opens that section.
export function focusKeys(focus) {
  if (typeof focus !== "string" || !focus) return [];
  const [section] = focus.split(":");
  return KINDS.has(section) ? (focus === section ? [section] : [section, focus]) : [];
}
