import { newId } from "./id.js";
import { updateDOM } from "./dom-update.js";
import { frame, header, history, memory, settings, wechat, cue, performanceMs, referenceLabel } from "./butler-view.js";
import "./butler.css";

const internal = new Set(["chat", "butler", "memory", "wechat"]);
const url = "/api/butler";
const valid = state => state?.contract_version === "butler/0.1" && Array.isArray(state.messages)
  && typeof state.revision === "string" && typeof state.owner === "string";
const maxFiles = 10;

export function createButler({ api, esc, flushStore, refresh, navigate, onClose }) {
  const root = document.createElement("div");
  root.id = "niuma-butler";
  root.hidden = true;
  root.innerHTML = frame();
  document.body.append(root);
  const mobile = matchMedia("(max-width: 700px)");
  const workspace = document.getElementById("app");
  const el = selector => root.querySelector(selector);
  const launcher = el(".nm-launch"), panel = el(".nm-panel"), head = el(".nm-head"), body = el(".nm-body");
  const status = el(".nm-status"), draft = el(".nm-draft"), input = el(".nm-draft textarea");
  const picker = el(".nm-picker"), add = el('[data-nm="file"]'), peek = el(".nm-peek"), send = el(".nm-send");
  let user = null, epoch = -1, accountAbort, data, page = "chat", files = [], waiting, retry;
  const undelivered = new Map();
  const replying = el(".nm-replying");
  let replyTo;
  let pairing, pairTimer, pollTimer, peekTimer, gestureTimer, updateSeq = 0, seen = 0;
  let draftRevision, typingRevision, lastCue = 0, queuedDeepLink, stale = false;
  const params = new URLSearchParams(location.search);
  if (params.has("butler")) {
    queuedDeepLink = { target: params.get("butler"), date: params.get("date"), taskId: params.get("task"),
      focus: params.get("focus"), record: params.get("record") };
    const clean = new URL(location.href);
    ["butler", "task", "focus", "record"].forEach(k => clean.searchParams.delete(k));
    window.history.replaceState(window.history.state, "", clean);
  }

  let blocked = false;
  function isolate() {
    const modal = mobile.matches && !panel.hidden;
    panel.setAttribute("aria-modal", String(modal));
    if (modal && workspace && !workspace.inert) {
      workspace.inert = true;
      blocked = true;
    } else if (!modal && blocked) {
      workspace.inert = false;
      blocked = false;
    }
  }
  mobile.addEventListener("change", isolate);
  function notice(text = "") {
    status.hidden = !text;
    status.textContent = text;
  }
  function express({ state, action, facts }, duration = 0, messageId) {
    clearTimeout(gestureTimer);
    root.dataset.petState = state;
    root.dataset.petAction = action;
    root.dispatchEvent(new CustomEvent("niuma:butler-expression", { detail: { state, action, duration, messageId, facts } }));
    if (duration) gestureTimer = setTimeout(() => express({ state: "idle", action: "rest" }), duration);
  }
  function compose() {
    send.disabled = Boolean(waiting || !data || (!files.length && !input.value.trim()));
    add.hidden = !data?.materials;
    add.disabled = Boolean(waiting || replyTo);
    replying.hidden = !replyTo;
    replying.querySelector("span").textContent = replyTo
      ? "回复　" + referenceLabel(data?.messages.find(m => m.id === replyTo)) : "";
    input.disabled = !data;
    input.style.height = "auto";
    if (!draft.hidden) input.style.height = Math.min(112, input.scrollHeight) + "px";
    el(".nm-files").innerHTML = files.map((file, i) =>
      `<button type="button" data-nm-file="${i}" aria-label="移除 ${esc(file.name)}"><span>${esc(file.name)}</span> ×</button>`).join("");
  }
  function dismiss() {
    peek.hidden = true;
    clearTimeout(peekTimer);
  }
  function indicate() {
    const count = data?.unread || 0;
    el(".nm-launch i").hidden = !count;
    launcher.setAttribute("aria-label", "打开牛马管家" + (count ? `，${count} 条未读` : ""));
    if (!data || !count) return dismiss();
    // Leave the cue pending until the user is back from the last stacked dialog.
    if (!panel.hidden || document.hidden || document.querySelector("dialog[open]")) return;
    const last = data.messages.at(-1);
    if (last?.silent || last?.id <= lastCue || last?.role !== "assistant") return;
    lastCue = last.id;
    express(cue(last), performanceMs(last.text), last.id);
    if (last.channel !== "system") return;
    peek.querySelector("button").textContent = last.text;
    peek.hidden = false;
    clearTimeout(peekTimer);
    peekTimer = setTimeout(dismiss, 10000);
  }
  function request(path, payload, options = {}) {
    return api(url + path, payload, "POST", { signal: accountAbort.signal, ...options });
  }
  function markRead() {
    if (panel.hidden || page !== "chat" || !data?.unread || document.hidden || seen >= data.cursor) return;
    const cursor = data.cursor, current = epoch;
    seen = cursor;
    void request("/seen", { owner: user, cursor }).then(() => {
      if (current === epoch && data?.cursor === cursor) { data.unread = 0; data.seen = cursor; indicate(); }
    }).catch(() => { if (current === epoch) seen = 0; });
  }
  function draw({ bottom = false, reset = false } = {}) {
    if (panel.hidden) return;
    if (reset) head.innerHTML = header(page);
    body.classList.toggle("nm-history", page === "chat");
    draft.hidden = page !== "chat";
    const nearEnd = body.scrollHeight - body.scrollTop - body.clientHeight < 60;
    if (!data) {
      body.innerHTML = `<div class="nm-settings"><p>${stale ? "暂时连不上管家" : "正在读取对话…"}</p>${stale ? '<button type="button" class="nm-primary" data-nm="reload">重新连接</button>' : ""}</div>`;
    } else if (page === "chat") {
      body.setAttribute("role", "log");
      body.setAttribute("aria-label", "与管家的对话");
      updateDOM(body, history(data, esc, waiting, undelivered.values()), { reset });
    } else {
      body.removeAttribute("role");
      body.removeAttribute("aria-label");
      if (reset) draftRevision = data.revision;
      const expanded = !reset && body.querySelector(".nm-notices details[open]");
      body.innerHTML = page === "wechat" ? wechat(data, pairing, esc) :
        page === "memory" ? memory(data, esc) : settings(data, esc);
      if (expanded) body.querySelector(".nm-notices details")?.setAttribute("open", "");
    }
    compose();
    if (page === "chat" && (bottom || nearEnd)) body.scrollTop = body.scrollHeight;
    else if (reset) body.scrollTop = 0;
    // If a choice disappears after being used, keep Escape and Tab inside
    // the full-screen panel without summoning the on-screen keyboard.
    if (mobile.matches && !panel.contains(document.activeElement))
      head.querySelector('[data-nm="close"]')?.focus({ preventScroll: true });
    markRead();
  }
  function accept(next, { bottom = false, reset = false, initial = false } = {}) {
    if (!valid(next) || next.owner !== user) throw new Error("请重新读取当前账号的管家消息。");
    const previous = data;
    data = next;
    stale = false;
    const fresh = next.messages.filter(m => m.id > (previous?.cursor || 0) && m.role === "assistant");
    if (!initial && previous && fresh.length) {
      const changed = [...new Set(fresh.flatMap(m => m.changed || []))];
      const current = epoch;
      if (changed.length) void refresh(changed).catch(() => {
        if (epoch === current) notice("操作已经保存。页面尚未刷新，请稍后重新读取。");
      });
      const last = fresh.at(-1);
      if (!last.silent && (!panel.hidden || !next.unread)) express(cue(last), performanceMs(last.text), last.id);
    }
    indicate();
    if (page === "chat" || !previous || reset || page === "wechat" && !pairing && previous.wechat.tag !== next.wechat.tag)
      draw({ bottom, reset });
    else if (!panel.hidden && previous.revision !== data.revision)
      notice("另一端刚有新消息，重新打开设置后再保存。");
  }

  function schedule(ms) {
    clearTimeout(pollTimer);
    if (user && !document.hidden) pollTimer = setTimeout(() => void poll(), ms ?? (panel.hidden ? 15000 : 4000));
  }
  async function poll(first = false) {
    if (!user || waiting || document.hidden && !first) return;
    const current = epoch, seq = ++updateSeq;
    const query = new URLSearchParams({ owner: user });
    if (data && !first) {
      query.set("revision", data.revision);
      query.set("cursor", String(data.cursor));
      query.set("wechat", data.wechat.tag || "");
      query.set("seen", String(data.seen || 0));
    }
    try {
      const next = first ? await request("/open", { owner: user }) : await request("?" + query);
      if (current !== epoch || seq !== updateSeq || waiting) return;
      if (!next?.unchanged) accept(next, { initial: first });
      else indicate();
      if (stale) { stale = false; notice(); }
      if (queuedDeepLink) {
        const destination = queuedDeepLink;
        queuedDeepLink = null;
        await go(destination);
      }
    } catch (err) {
      if (epoch !== current || seq !== updateSeq) return;
      stale = true;
      if (!data) draw();
      if (!panel.hidden) notice(err.message);
    } finally {
      if (current === epoch && seq === updateSeq) schedule(stale ? 20000 : undefined);
    }
  }
  function sync(id, version) {
    const next = id || null;
    if (next === user && epoch === version) return;
    accountAbort?.abort();
    clearTimeout(pollTimer);
    clearTimeout(pairTimer);
    updateSeq++;
    typingRevision = undefined;
    user = next;
    epoch = version;
    seen = lastCue = 0;
    data = waiting = retry = pairing = null;
    replyTo = undefined;
    replying.hidden = true;
    replying.querySelector("span").textContent = "";
    undelivered.clear();
    stale = false;
    files = [];
    input.value = picker.value = "";
    head.textContent = body.textContent = el(".nm-files").textContent = peek.querySelector("button").textContent = "";
    page = "chat";
    panel.hidden = true;
    isolate();
    root.hidden = !user;
    launcher.hidden = false;
    launcher.setAttribute("aria-expanded", "false");
    dismiss();
    express({ state: "idle", action: "rest" });
    notice();
    indicate();
    if (user) {
      accountAbort = new AbortController();
      void poll(true);
    }
  }
  function open(next = "chat") {
    if (!user || !internal.has(next)) return;
    if (page === "wechat" && next !== page) cancelPair();
    page = next;
    notice();
    dismiss();
    panel.hidden = false;
    isolate();
    launcher.hidden = true;
    launcher.setAttribute("aria-expanded", "true");
    draw({ bottom: true, reset: true });
    if (page === "chat" && data && !mobile.matches) input.focus({ preventScroll: true });
    else head.querySelector("button")?.focus({ preventScroll: true });
    if (retry && page === "chat") notice("上次发送没有收到回执，再次发送相同内容可以安全重试。");
    schedule(200);
  }
  function close(focus = true) {
    if (pairing) cancelPair();
    panel.hidden = true;
    isolate();
    launcher.hidden = false;
    onClose?.();
    launcher.setAttribute("aria-expanded", "false");
    if (focus) launcher.focus({ preventScroll: true });
    if (!waiting) express({ state: "idle", action: "rest" });
    schedule();
  }
  async function go(destination) {
    if (internal.has(destination.target)) return open(destination.target);
    close(false);
    await navigate(destination);
  }
  function attach(incoming) {
    if (!data?.materials) return;
    if (replyTo) return notice("请先发送或取消引用，再发附件。");
    const next = [...files, ...incoming];
    const sheet = next.find(f => /\.xls$/i.test(f.name));
    if (sheet && (next.length !== 1 || sheet.size > 512 * 1024 || !sheet.size)) {
      notice("教务 XLS 课表请单独发送，每份最大 512 KB。");
      return;
    }
    if (!sheet && (next.length > maxFiles || next.some(f => !f.size || f.size > 20 * 1024 * 1024 || !/\.(png|jpe?g|pdf|docx)$/i.test(f.name)))) {
      notice("最多 10 个附件，支持 PNG、JPG、PDF 和 DOCX，每份上限 20 MB。");
      return;
    }
    files = next;
    typingRevision ??= data.revision;
    retry = null;
    notice();
    compose();
  }
  async function submit({ text, undo, update, fromInput = false, recover }) {
    if (!data || waiting || !user) return;
    const selected = recover?.files || (fromInput ? files : []);
    const repeat = recover || (retry?.fromInput === fromInput && retry.text === text && retry.undo === undo && !update ? retry : null);
    if (!text && !selected.length && !undo && !update) return;
    if (update && draftRevision !== data.revision) {
      notice("设置已变化，请返回再重新打开。");
      return;
    }
    if (fromInput && !repeat && typingRevision && typingRevision !== data.revision) {
      typingRevision = data.revision;
      notice("你打字时有新消息，请核对要处理的任务后再发送。");
      body.scrollTop = body.scrollHeight;
      return;
    }
    const current = epoch;
    const pending = repeat || { text, undo, replyTo: fromInput ? replyTo : undefined, fromInput, turnId: newId(), revision: data.revision, receipts: [], files: selected };
    if (recover) undelivered.delete(recover.turnId);
    const payload = { owner: user, turnId: pending.turnId, revision: pending.revision };
    if (pending.replyTo) payload.replyTo = pending.replyTo;
    if (update) payload.update = update;
    else Object.assign(payload, { text: text || "", undo });
    waiting = { replyTo: pending.replyTo, text: text || (selected.length ? `发送 ${selected.length} 个附件` : undo ? "撤回这次改动" : ""),
      hint: selected.length ? "正在上传" : "正在处理" };
    updateSeq++;
    notice();
    express({ state: "thinking", action: selected.length ? "read" : "think" });
    if (fromInput) { input.value = ""; files = []; replyTo = typingRevision = undefined; retry = null; }
    if (page === "chat") draw({ bottom: true });
    else body.querySelectorAll("button").forEach(b => b.disabled = true);
    try {
      await flushStore();
      if (epoch !== current) return;
      for (const file of selected.slice(pending.receipts.length)) {
        if (/\.xls$/i.test(file.name)) {
          const bytes = new Uint8Array(await file.arrayBuffer());
          if (epoch !== current) return;
          let source = "";
          for (let i = 0; i < bytes.length; i += 8192) source += String.fromCharCode(...bytes.subarray(i, i + 8192));
          payload.timetable = btoa(source);
          continue;
        }
        const form = new FormData();
        form.append("file", file);
        const receipt = await api("/api/materials/assets", form, "POST", { formData: true, signal: accountAbort.signal, headers: { "X-Niuma-Owner": user } });
        if (epoch !== current) return;
        if (receipt.contract_version !== "manual-materials/0.1") throw new Error("文件接口版本不匹配。");
        pending.receipts.push(receipt.file_ref);
      }
      if (pending.receipts.length) payload.files = [...new Set(pending.receipts)];
      const next = await request(update ? "/change" : "/turn", payload, { timeoutMs: 240000 });
      if (current !== epoch) return;
      if (retry === pending) retry = null;
      waiting = null;
      if (update && !panel.hidden) page = "chat";
      accept(next, { bottom: true, reset: Boolean(update) });
      const last = next.messages.at(-1);
      if (!panel.hidden && !update && last?.kind === "guide" && last.links?.length === 1 &&
          /打开|跳到|进入|跳转|带我去|前往|定位到|改密码|修改密码|修改邮箱|删除账号|教学网凭据/.test(text || "")) {
        await go(last.links[0]);
      } else if (!panel.hidden && page === "chat" && !mobile.matches) input.focus({ preventScroll: true });
    } catch (err) {
      if (current !== epoch) return;
      const unresolved = Boolean(waiting);
      waiting = null;
      if (unresolved && !update) {
        // A new draft can be typed while the previous request is in flight.
        // Never splice an earlier upload into it, or retry with its newer revision.
        const retryable = !err.status || err.status >= 500;
        if (fromInput && !input.value && !files.length && !replyTo) {
          input.value = text;
          replyTo = pending.replyTo;
          files = selected;
          typingRevision = pending.revision;
          retry = retryable ? pending : null;
        } else if (fromInput || recover) {
          undelivered.set(pending.turnId, { ...pending, retryable });
        } else if (retryable && !retry) {
          retry = pending;
        }
      }
      if (err.status === 409) void poll();
      if (page === "chat") draw();
      else body.querySelectorAll("button").forEach(b => b.disabled = false);
      notice(err.message || "暂时未取得回执，请稍后重试。");
      express({ state: "oops", action: "explain" }, 4000);
    } finally {
      if (current === epoch) { compose(); schedule(1500); }
    }
  }


  function cancelPair() {
    const ticket = pairing?.ticket;
    pairing = null;
    clearTimeout(pairTimer);
    if (ticket && user) void request("/wechat", { owner: user, operation: "cancel", ticket }).catch(() => {});
  }
  async function pair(operation, code) {
    if (operation === "start") { cancelPair(); pairing = { status: "loading" }; draw(); }
    const active = pairing, current = epoch;
    notice();
    try {
      const result = await request("/wechat", { owner: user, operation, ticket: active?.ticket, code }, { timeoutMs: 40000 });
      if (epoch !== current || pairing !== active) return;
      if (["confirmed", "unlinked"].includes(result.status)) {
        pairing = null;
        await poll();
        return;
      }
      pairing = { ...active, ...result };
      draw();
      if (["wait", "scaned"].includes(result.status)) {
        clearTimeout(pairTimer);
        pairTimer = setTimeout(() => void pair("poll"), 750);
      }
    } catch (err) {
      if (epoch !== current || pairing !== active) return;
      cancelPair();
      draw();
      notice(err.message);
    }
  }
  function acceptPreferences(form) {
    const prefs = { ...data.preferences };
    for (const control of form.elements) {
      if (!control.name || !Object.hasOwn(prefs, control.name)) continue;
      const key = control.name;
      if (key === "snoozeUntil") {
        if (!control.checked) prefs.snoozeUntil = 0;
        continue;
      }
      prefs[key] = control.type === "checkbox" ? control.checked : control.type === "number" ? control.valueAsNumber :
        key === "notes" ? control.value.split("\n").map(line => line.trim()).filter(Boolean) : control.value.trim();
    }
    if (prefs.quiet && prefs.quietStart === prefs.quietEnd) {
      notice("免打扰的开始和结束时间不能相同。");
      form.elements.quietEnd?.focus();
      return;
    }
    if (prefs.morningAt >= prefs.eveningAt) {
      notice("收尾时间应晚于开场。请按北京时间调整。");
      form.elements.eveningAt?.focus();
      return;
    }
    return submit({ update: { preferences: prefs } });
  }

  root.addEventListener("submit", e => {
    e.preventDefault();
    e.stopPropagation();
    const key = e.target.dataset.nmForm;
    if (key === "chat") void submit({ text: input.value.trim(), fromInput: true });
    else if (key === "pair") void pair("poll", e.target.elements.code.value);
    else if (key) void acceptPreferences(e.target);
  });
  root.addEventListener("click", async e => {
    e.stopPropagation();
    const button = e.target.closest("button");
    if (!button || button.disabled) return;
    if (button === launcher) return open();
    const { nm, nmItem, nmSay, nmLink, nmUndo, nmFile, nmRemove, date, nmFocus, nmRecord, nmTask } = button.dataset;
    if (internal.has(nm)) open(nm);
    else if (nm === "close") close();
    else if (nm === "dismiss") dismiss();
    else if (nm === "file") picker.click();
    else if (button.dataset.nmJump) {
      const original = el("#nm-msg-" + Number(button.dataset.nmJump));
      original?.scrollIntoView({ block: "center" });
      const target = original?.querySelector("[data-nm-reply]") || original?.querySelector("[data-nm-item]");
      target?.focus({ preventScroll: true });
    }
    else if (button.dataset.nmReply || nm === "cancel-reply") {
      if (files.length) return notice("请先发送或移除附件，再引用任务。");
      replyTo = Number(button.dataset.nmReply) || undefined;
      if (!input.value.trim()) typingRevision = replyTo ? data.revision : undefined;
      retry = null;
      notice();
      compose();
      input.focus({ preventScroll: true });
    }
    else if (nm === "probe") {
      const current = epoch;
      button.disabled = true;
      notice();
      try {
        await request("/wechat", { owner: user, operation: "probe", tag: data.wechat.tag });
        if (current === epoch) await poll();
      } catch (err) {
        if (current === epoch && page === "wechat") {
          notice(err.message);
          void poll();
        }
      } finally {
        if (current === epoch && button.isConnected) button.disabled = false;
      }
    }
    else if (nm === "pair") void pair("start");
    else if (nm === "cancel-pair") { cancelPair(); draw(); }
    else if (nm === "unlink" && window.confirm("断开后，这个微信不能再访问本账号。确定断开吗？")) void pair("unlink");
    else if (nm === "clear" && window.confirm("清空网页与微信共用的管家对话和撤回记录？已产生的任务、偏好以及微信本机聊天记录会保留。"))
      void submit({ update: { clear: "history" } });
    else if (nm === "new-rule") { open(); if (!input.value) input.value = "以后"; compose(); input.focus(); }
    else if (nm === "reload") void poll(true);
    else if (nm === "discard") { undelivered.delete(button.dataset.turn); draw(); }
    else if (nm === "recover") {
      const prior = undelivered.get(button.dataset.turn);
      if (prior?.retryable) void submit({ text: prior.text, recover: prior });
      else if (prior) {
        if (input.value || files.length || replyTo) return notice("有一条新草稿，请先发出或移走它。");
        undelivered.delete(prior.turnId);
        input.value = prior.text;
        replyTo = prior.replyTo;
        files = prior.files;
        typingRevision = data.revision;
        retry = null;
        draw({ bottom: true });
        notice("请核对消息和附件后再发送。");
        input.focus();
      }
    }
    else if (nmSay) void submit({ text: nmSay });
    else if (nmUndo) void submit({ undo: Number(nmUndo) });
    else if (nmRemove) void submit({ update: { removeRule: nmRemove } });
    else if (nmFile) {
      files.splice(Number(nmFile), 1);
      retry = null;
      if (!files.length && !input.value.trim()) typingRevision = undefined;
      compose();
    }
    else if (nmLink || nmItem) {
      try { await go({ target: nmLink || "tasks", taskId: nmItem || nmTask, date, focus: nmFocus, record: nmRecord }); }
      catch (err) { open(); notice(err.message); }
    }
  });
  picker.addEventListener("change", () => { attach(picker.files); picker.value = ""; });
  input.addEventListener("paste", e => {
    if (e.clipboardData.files.length && data?.materials) { e.preventDefault(); attach(e.clipboardData.files); }
  });
  input.addEventListener("input", () => {
    if (!input.value.trim() && !files.length && !replyTo) typingRevision = undefined;
    else typingRevision ??= data?.revision;
    if (!waiting) express({ state: "listening", action: "listen" }, 6000);
    compose();
  });
  root.addEventListener("keydown", e => {
    if (e.isComposing || e.keyCode === 229) return;
    e.stopPropagation();
    if (e.key === "Escape") { e.preventDefault(); if (page === "chat") close(); else open("chat"); }
    if (e.target === input && e.key === "Enter" && !e.shiftKey && !e.altKey) {
      e.preventDefault();
      if (!send.disabled) input.form.requestSubmit();
    }
  });
  document.addEventListener("close", event => {
    if (user && event.target instanceof HTMLDialogElement) indicate();
  }, true);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(pollTimer);
    else if (user) { indicate(); markRead(); void poll(); }
  });
  // Mobile browsers shrink the visual viewport when the on-screen keyboard appears.
  function fit() {
    if (!window.visualViewport) return;
    root.style.setProperty("--nm-height", window.visualViewport.height + "px");
    root.style.setProperty("--nm-top", window.visualViewport.offsetTop + "px");
  }
  window.visualViewport?.addEventListener("resize", fit);
  window.visualViewport?.addEventListener("scroll", fit);
  fit();
  return { sync, open, isOpen: () => !panel.hidden };
}
