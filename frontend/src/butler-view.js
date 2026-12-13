import { icon } from "./icons.js";

const clock = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Shanghai" });
const date = new Intl.DateTimeFormat("zh-CN", { day: "numeric", month: "numeric", timeZone: "Asia/Shanghai" });
const messages = {
  connected: "已连接", unlinked: "未连接", disabled: "当前环境未开启", retrying: "正在重连",
  expired: "需要重新连接", blocked: "消息暂未送达",
};
const titles = { chat: "牛马管家", butler: "管家设置", memory: "我的记忆", wechat: "微信直聊" };
const starts = [["calendar", "今天要做什么"], ["tasks", "下周有哪些截止"], ["timer", "开始专注 25 分钟"]];

export function frame() {
  return `<button type="button" class="nm-launch" aria-label="打开牛马管家" aria-expanded="false" aria-controls="nm-panel">
    ${icon("chat")}<span><b>牛马</b>管家</span><i hidden></i></button>
    <aside class="nm-peek" aria-live="polite" hidden>
      <button type="button" data-nm="chat"></button><button class="nm-plain" data-nm="dismiss" aria-label="收起提醒">${icon("close")}</button>
    </aside>
    <section id="nm-panel" class="nm-panel" role="dialog" aria-labelledby="nm-title" hidden>
      <header class="nm-head"></header>
      <div class="nm-body"></div>
      <div class="nm-status" role="status" hidden></div>
      <div class="nm-draft">
        <div class="nm-replying" hidden>
          <span></span><button type="button" class="nm-plain" data-nm="cancel-reply" aria-label="取消引用">${icon("close")}</button>
        </div>
        <div class="nm-files"></div>
        <form class="nm-form" data-nm-form="chat">
          <button type="button" class="nm-plain" data-nm="file" aria-label="发送截图或文件" title="发送图片、PDF、DOCX 或 XLS 课表">${icon("attach")}</button>
          <input type="file" class="nm-picker" hidden multiple accept=".png,.jpg,.jpeg,.pdf,.docx,.xls">
          <textarea aria-label="给牛马管家发消息" rows="1" maxlength="4000" placeholder="说说想办的事…" enterkeyhint="send"></textarea>
          <button class="nm-send" type="submit" aria-label="发送" disabled>${icon("send")}</button>
        </form>
      </div>
    </section>`;
}

export function header(page) {
  const main = page === "chat";
  return `${main ? `<span class="nm-mark">${icon("chat")}</span>` :
    `<button type="button" class="nm-plain nm-back" data-nm="${page === "butler" ? "chat" : "butler"}" aria-label="返回">${icon("back")}</button>`}
    <h2 id="nm-title">${titles[page]}</h2>
    ${main ? `<button type="button" class="nm-plain" data-nm="butler" aria-label="管家设置" title="管家设置">${icon("settings")}</button>` : ""}
    <button type="button" class="nm-plain" data-nm="close" aria-label="关闭管家">${icon("close")}</button>`;
}

// Typed receipts decide the gesture. A title, a nickname or a quotation cannot
// turn a refusal into a celebration. Older histories retain neutral fallbacks.
const gestures = {
  compare: "listening", ask: "listening", read: "thinking", explain: "oops",
  write: "done", calendar: "done", celebrate: "done", timer: "done", stretch: "done", undo: "done", nod: "done",
  remind: "speaking", announce: "speaking", point: "speaking", show: "speaking", speak: "speaking",
};

export function cue(message) {
  if (!message || message.role === "user") return { state: "listening", action: "listen" };
  const { kind, gesture, items } = message;
  const fallback = { ask: "ask", event: "announce", queued: "read", guide: "point", done: "nod" };
  const action = kind === "error" ? "explain" : Object.hasOwn(gestures, gesture) ? gesture :
    fallback[kind] || (items?.length ? "show" : "speak");
  const cue = { state: gestures[action], action };
  const isClock = time => typeof time === "string" && /^([01]\d|2[0-3]):[0-5]\d$/.test(time);
  const hasClock = isClock(message.reminderTime);
  const { edge, at } = message.lessonTime || {};
  if (kind === "answer" && action === "point" && ["start", "end"].includes(edge) && isClock(at))
    cue.facts = { clock: at, lesson: edge };
  if (kind === "event" && message.channel === "system" && action === "remind" && hasClock)
    cue.facts = { clock: message.reminderTime };
  if (kind !== "done") return cue;

  // Only forward the small set of result values needed to present an action.
  // A booked block can fall on a different day from the task's deadline.
  const changes = new Set(message.changed);
  const facts = {};
  if (action === "calendar") {
    const link = message.links?.find(link => link.target === "calendar");
    const dates = new Set(items?.map(task => task.date));
    const date = link ? link.date : dates.size === 1 ? items[0].date : null;
    if (/^\d{4}-\d{2}-(0[1-9]|[12]\d|3[01])$/.test(date)) facts.day = Number(date.slice(-2));
  }
  const minutes = message.focusMinutes;
  if (action === "timer" && changes.has("focus") && Number.isInteger(minutes) && minutes > 0 && minutes < 100)
    facts.minutes = minutes;
  if (changes.has("rules") && (facts.minutes || (changes.has("tasks") && ["calendar", "write"].includes(action))))
    facts.reminderAdded = true;
  if ((action === "remind" || (action === "undo" && changes.size === 1) || facts.reminderAdded) && changes.has("rules") && hasClock)
    facts.clock = message.reminderTime;
  if (action === "celebrate" && changes.has("feedback")) facts.minutesRecorded = true;
  if (Object.keys(facts).length) cue.facts = facts;
  return cue;
}

export function performanceMs(text) {
  // Match the length of the opening line. Pause slightly longer at punctuation.
  const length = Array.from(text || "").slice(0, 60)
    .reduce((total, ch) => total + (/[。！？,，、…]/.test(ch) ? 200 : /[a-z0-9]/i.test(ch) ? 85 : 128), 1050);
  return Math.max(4100, Math.min(9000, length));
}

// Keep a timestamp together even when a receipt wraps on a narrow screen.
function prose(text, esc) {
  return esc(text).replace(/(?:\d{4}-\d{2}-\d{2}|\d{1,2}月\d{1,2}日)(?: \d{2}:\d{2})?/g,
    '<span class="nm-date">$&</span>');
}

function taskList(items, esc) {
  if (!items?.length) return "";
  return `<ol class="nm-items">${items.map((task, i) => {
    const due = [task.date, task.time].filter(Boolean).join(" ");
    const meta = [task.course, task.dateChange || (due && "截止 " + due),
      task.annotation, ({ completed: "已完成", trash: "回收站", in_progress: "进行中" })[task.status]].filter(Boolean);
    return `<li><button type="button" data-nm-item="${esc(task.id)}"><span>${i + 1}</span>
      <span><strong>${esc(task.title)}</strong>${meta.length ? `<small>${prose(meta.join(" · "), esc)}</small>` : ""}</span>${icon("chevron")}</button></li>`;
  }).join("")}</ol>`;
}

function deliveryLabel(receipt) {
  if (!receipt) return "";
  const accepted = receipt.status === "accepted" && Number.isFinite(receipt.acceptedAt);
  const label = accepted ? "微信已接受 · " + contactTime(receipt.acceptedAt) :
    receipt.status === "queued" ? "等待微信接受" : "微信发送未确认";
  return `<button type="button" data-nm="wechat" class="nm-receipt" title="查看连接状态。微信未提供设备送达回执。">${label}${icon("chevron")}</button>`;
}

export function referenceLabel(source) {
  if (!source) return "先前的消息";
  const items = source.items || [];
  if (!items.length && source.kind === "done" && source.gesture === "remind" && source.reminderTime) {
    if (source.reminderLabel) return source.reminderLabel;
    if (source.details?.[0]) return source.reminderTime + " · " + source.details[0];
  }
  if (!items.length || source.kind === "ask") return source.text.split("\n")[0];
  const name = [items[0].course, items[0].title].filter(Boolean).join(" · ");
  return items.length === 1 ? name : `${name} 等 ${items.length} 项`;
}

function reference(m, lookup, esc) {
  if (!m.replyTo) return "";
  const source = lookup.get(m.replyTo);
  if (!source) return '<small class="nm-reference">回复了较早的消息</small>';
  return `<button type="button" data-nm-jump="${source.id}" class="nm-reference">回复　${esc(referenceLabel(source))}</button>`;
}

function bubble(m, esc, last, lookup) {
  const user = m.role === "user";
  const actions = (last ? m.suggestions || [] : []).map(label =>
    `<button type="button" data-nm-say="${esc(label)}" class="nm-option${label === "确认" ? " is-confirm" : ""}">${esc(label)}</button>`);
  const links = (m.links || []).map(l =>
    `<button type="button" data-nm-link="${esc(l.target)}" data-date="${esc(l.date || "")}" data-nm-task="${esc(l.taskId || "")}" data-nm-focus="${esc(l.focus || "")}" data-nm-record="${esc(l.record || "")}" class="nm-link">${esc(l.label)}${icon("chevron")}</button>`);
  if (m.undo) {
    const undoLabel = m.changed?.includes("focus") && m.changed.includes("rules") ? "撤回提醒" : "撤回";
    links.push(`<button type="button" data-nm-undo="${m.id}" class="nm-link">${icon("undo")}${undoLabel}</button>`);
  }
  const alarm = m.kind === "done" && m.undo && m.gesture === "remind" && m.reminderTime &&
    m.changed?.length === 1 && m.changed[0] === "rules";
  const retry = ["answer", "event"].includes(m.kind) && m.suggestions?.includes("重试教学网失败项") &&
    m.links?.some(l => l.target === "history" && l.focus === "teaching" && l.record);
  const cite = !user && (alarm || retry || (m.items?.length && m.kind !== "ask"));
  const info = m.details?.length ? `<div class="nm-details">${m.details.map(line => `<p>${prose(line, esc)}</p>`).join("")}</div>` : "";
  return `<article id="nm-msg-${m.id}" class="nm-message${user ? " is-me" : ""}" data-kind="${m.kind}">
    ${reference(m, lookup, esc)}
    ${cite ? '<div class="nm-quotable">' : ""}<div class="nm-text">${m.silent ? '<small class="nm-origin">免打扰</small>' : m.channel === "wechat" ? '<small class="nm-origin">微信</small>' : ""}${prose(m.text, esc)}</div>${cite ? `<button type="button" data-nm-reply="${m.id}">引用</button></div>` : ""}
    ${taskList(m.items, esc)}${info}
    ${m.kind === "event" ? deliveryLabel(m.wechatDelivery) : ""}
    ${links.length ? `<div class="nm-links">${links.join("")}</div>` : ""}
    ${actions.length ? `<div class="nm-options">${actions.join("")}</div>` : ""}
  </article>`;
}

export function history(state, esc, waiting, undelivered = []) {
  const greeting = state.preferences.address ? `${esc(state.preferences.address)}，想先办哪件事？` : "想先办哪件事？";
  const intro = `<div class="nm-welcome">
    <h3>${greeting}</h3>
    <p>我可以查任务、改时间、安排学习。<br>没听准的事，我会先和你核对。</p>
    <div class="nm-starts">${starts.map(([symbol,label]) =>
      `<button type="button" data-nm-say="${label}">${icon(symbol)}${label}${icon("chevron")}</button>`).join("")}</div>
    <button type="button" data-nm="wechat" class="nm-link">${state.wechat.linked ? "查看微信连接" : "在微信里继续聊"}${icon("chevron")}</button>
  </div>`;
  let prev;
  const lookup = new Map(state.messages.map(m => [m.id, m]));
  const rows = state.messages.map(m => {
    const dt = new Date(m.createdAt * 1000);
    const separate = !prev || m.createdAt - prev > 600;
    prev = m.createdAt;
    return (separate ? `<time datetime="${dt.toISOString()}">${date.format(dt)}　${clock.format(dt)}</time>` : "") +
      bubble(m, esc, m.id === state.cursor && !waiting, lookup);
  });
  for (const prior of undelivered) {
    const did = esc(prior.turnId);
    const files = prior.files.map(file => esc(file.name)).join("、");
    rows.push(`<article class="nm-message is-me nm-failure">
      ${reference(prior, lookup, esc)}
      <div class="nm-text">${esc(prior.text || "")}${files ? "<div>" + files + "</div>" : ""}</div>
      <div class="nm-options"><span>${prior.retryable ? "未收到回执" : "未发出"}</span>
        <button type="button" data-nm="recover" data-turn="${did}" class="nm-option" ${waiting ? "disabled" : ""}>${prior.retryable ? "重试上条" : "恢复草稿"}</button>
        <button type="button" data-nm="discard" data-turn="${did}" class="nm-option">忽略</button>
      </div></article>`);
  }
  if (waiting) {
    if (waiting.text) rows.push(`<article class="nm-message is-me">${reference(waiting, lookup, esc)}<div class="nm-text">${esc(waiting.text)}</div></article>`);
    rows.push(`<p class="nm-thinking" role="status">${esc(waiting.hint)}<i></i><i></i><i></i></p>`);
  }
  return rows.join("") || intro;
}

const check = (label, k, prefs, at) => `<div class="nm-check">
  <label><input name="${k}" type="checkbox" ${prefs[k] ? "checked" : ""}><span>${label}</span></label>
  ${at ? `<input type="time" aria-label="${label}时间" name="${at}" required value="${prefs[at]}">` : ""}</div>`;
const save = `<button class="nm-primary" type="submit">保存设置</button>`;
const go = (label, k, desc) => `<button type="button" class="nm-go" data-nm="${k}">${label}<small>${desc}</small>${icon("chevron")}</button>`;

const forwards = {
  wechatMorning: "每日开场", wechatEvening: "每日收尾", wechatDeadline: "临期提醒",
  wechatTips: "主动建议", wechatCustom: "自定义提醒", wechatResult: "网页导入结果",
};

function forwarding(p) {
  if (!Object.hasOwn(p, "wechatMorning")) return "";
  return `<details class="nm-forwarding">
    <summary>选择微信接收的消息</summary>
    <p>上方已开启的提醒才会转发。微信里的提问和导入结果始终直接回复。</p>
    <div>${Object.entries(forwards).map(([key, label]) => check(label, key, p)).join("")}</div>
  </details>`;
}

export function settings(state, esc) {
  const p = state.preferences;
  return `<div class="nm-settings">
    ${go("我的记忆", "memory", "称呼、语气和习惯")}
    ${go("微信直聊", "wechat", messages[state.wechat.status] || "检查连接")}
    <form data-nm-form="butler">
      <h3>主动消息 <small>北京时间</small></h3>
      ${check("每日开场", "morning", p, "morningAt")}
      ${check("每日收尾", "evening", p, "eveningAt")}
      ${check("临期未开始的任务", "deadline", p)}
      ${check("积压与同步异常建议", "tips", p)}
      ${check("自定义提醒", "custom", p)}
      ${check("同时发到微信", "wechat", p)}
      ${forwarding(p)}
      <p>临期提醒沿用作业提醒时间。暂停自定义提醒会保留规则，恢复时跳过错过的提醒。</p>
      ${check("每日免打扰", "quiet", p)}
      <div class="nm-pair">
        <label>开始时间<input name="quietStart" type="time" required value="${esc(p.quietStart || "23:00")}"></label>
        <label>结束时间<input name="quietEnd" type="time" required value="${esc(p.quietEnd || "08:00")}"></label>
      </div>
      ${p.snoozeUntil > Date.now() / 1000 ? check("临时免打扰至 " + contactTime(p.snoozeUntil), "snoozeUntil", p) : ""}
      <p>支持跨夜。时段内主动提醒只留在对话里，不弹出也不发微信。系统作业通知需单独设置。</p>
      ${save}
    </form>
    <h3>自定义提醒</h3>
    ${state.rules.length ? state.rules.map(r => `<div class="nm-rule"><span>${esc(r.label)}</span><button type="button" data-nm-remove="${esc(r.id)}">移除</button></div>`).join("") :
      '<p>试着说“每周一早上八点提醒我查课表”。</p>'}
    <button type="button" class="nm-link" data-nm="new-rule">添加提醒${icon("plus")}</button>
    <div class="nm-clear"><button type="button" class="nm-link" data-nm="clear">清空对话记录</button></div>
    </div>`;
}

export function memory(state, esc) {
  const p = state.preferences;
  return `<form class="nm-settings" data-nm-form="memory">
    <label>怎么称呼你<input name="address" type="text" placeholder="不填就叫你“你”" value="${esc(p.address)}" maxlength="24"></label>
    <label>说话方式<select name="tone">${["自然", "简短", "温柔"].map(v => `<option ${v === p.tone ? "selected" : ""}>${v}</option>`).join("")}</select></label>
    <div class="nm-pair">
      <label>专注时长（分钟）<input type="number" required name="focusMinutes" value="${p.focusMinutes}" min="1" max="99"></label>
      <label>每步用时（分钟）<input type="number" required name="stepMinutes" value="${p.stepMinutes}" min="1" max="240"></label>
    </div>
    <label>怎么拆任务<textarea rows="2" maxlength="200" name="split" placeholder="比如先列阅读材料，再开始动笔">${esc(p.split)}</textarea></label>
    <label>其他偏好<textarea name="notes" rows="4" maxlength="4020" placeholder="一行一条，最多 20 条">${esc(p.notes.join("\n"))}</textarea></label>
    <p>记忆在网页和微信共用。清空相应字段再保存，就能忘掉对应内容。</p>
    ${save}<button type="button" class="nm-link" data-nm-link="availability">设置学习时段${icon("chevron")}</button>
  </form>`;
}

function contactTime(timestamp) {
  if (!Number.isFinite(timestamp)) return "暂无";
  const moment = new Date(timestamp * 1000);
  return date.format(moment) + " " + clock.format(moment);
}

function priorContact(seconds) {
  if (!Number.isFinite(seconds)) return "当时还没收到你的微信";
  if (seconds < 60) return "距上次微信发言不到 1 分钟";
  const hours = Math.floor(seconds / 3600), minutes = Math.floor(seconds / 60) % 60;
  return "距上次微信发言 " + [hours && hours + " 小时", minutes && minutes + " 分钟"].filter(Boolean).join(" ");
}

function recentNotices(entries, esc) {
  if (!entries?.length) return "";
  const rows = entries.map(entry => {
    const accepted = entry.status === "accepted";
    const label = accepted ? "微信已接受" : entry.status === "queued" ? "待发送" : "未确认";
    const moment = contactTime(accepted ? entry.acceptedAt : entry.createdAt);
    return `<li>
      <div><time>${moment}</time><b${accepted ? ' class="nm-accepted"' : ""}>${label}</b></div>
      <span>${esc(entry.summary)}</span>
      ${accepted ? `<small>${priorContact(entry.silentSeconds)}</small>` : ""}
    </li>`;
  });
  return `<section class="nm-notices" aria-label="最近主动提醒">
    <strong>最近主动提醒</strong>
    <ol>${rows.slice(0, 3).join("")}</ol>
    ${rows.length > 3 ? `<details><summary>再看 ${rows.length - 3} 条</summary><ol>${rows.slice(3).join("")}</ol></details>` : ""}
  </section>`;
}

export function wechat(state, pairing, esc) {
  const { status, linked, enabled, probeStatus, probeAt } = state.wechat;
  const probe = { queued: "等待微信接受", accepted: "微信已接受测试消息，请核对手机和电脑", expired: "未能确认发送，请再测试一次" };
  const label = { wait: "用自己的微信扫描，确认连接", scaned: "已扫码，请在微信确认", expired: "二维码已失效，请重新获取",
    need_verifycode: "请输入微信显示的配对码", loading: "正在获取二维码…" };
  return `<div class="nm-settings nm-wechat">
    <div class="nm-connection">
      <h3>${esc(messages[status] || "微信直聊")}</h3>
      ${linked ? '<button type="button" class="nm-link" data-nm="unlink">断开微信连接</button>' : ""}
    </div>
    <p>网页与微信共用同一份对话、任务和偏好。连接后，这个微信就可以替当前账号执行操作。</p>
    ${!enabled ? "<p>此环境尚未开通微信直聊，请联系管理员。</p>" : ""}
    ${enabled && linked ? `<p>从微信消息列表点开 ClawBot 就能继续聊。可以长按会话置顶。</p>
      ${status === "connected" ? `<button type="button" class="nm-primary" data-nm="probe"${probeStatus === "queued" ? " disabled" : ""}>发一条微信测试消息</button>` : ""}
      ${probeStatus ? `<p class="nm-probe" role="status">${contactTime(probeAt)} · ${esc(probe[probeStatus])}</p>` : ""}
      <dl class="nm-delivery">
        <dt>收到你的微信</dt><dd>${contactTime(state.wechat.lastReceived)}</dd>
        <dt>微信接受发送</dt><dd>${contactTime(state.wechat.lastAccepted)}</dd>
        <dt>待发送</dt><dd>${Number(state.wechat.pending || 0)} 条</dd>
      </dl>
      <p>北京时间。微信未提供各设备的送达和已读状态。提醒也会留在这里。</p>` : ""}
    ${pairing ? `<div class="nm-qr">${pairing.qr && pairing.status !== "expired" ?
       `<img src="${esc(pairing.qr)}" width="220" height="220" alt="牛马管家微信配对二维码">` : ""}
      <p role="status">${label[pairing.status] || ""}</p>
      ${pairing.status === "need_verifycode" ? `<form data-nm-form="pair"><input type="text" name="code" aria-label="微信配对码" pattern="[0-9]{4,10}" inputmode="numeric" autocomplete="one-time-code" required><button class="nm-primary">确认配对</button></form>` : ""}
      ${pairing.status === "expired" ? '<button type="button" class="nm-primary" data-nm="pair">重新获取</button>' :
        '<button type="button" class="nm-link" data-nm="cancel-pair">取消配对</button>'}
      </div>` : enabled && (!linked || status === "expired") ?
      '<button type="button" class="nm-primary" data-nm="pair">获取配对二维码</button>' : ""}
    ${enabled && linked && status === "blocked" ? '<p>微信暂未接收消息，请先打开对话发一句“你好”。</p>' : ""}
    ${enabled && (!linked || status === "expired") ? "<p>仅限本人扫码。手机上可保存二维码，从微信扫一扫的相册里选择。请勿转发，也不要在聊天里发送密码或配对码。</p>" : ""}
    ${enabled && linked && !pairing ? recentNotices(state.wechat.recentNotices, esc) : ""}
  </div>`;
}
