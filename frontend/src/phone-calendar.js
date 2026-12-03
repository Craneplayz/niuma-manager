export function createPhoneCalendar(host, {api, session, accountVersion}) {
  const base = "/api/phone-calendar", esc = host.escapeHtml;
  let serial = 0, state = null, fresh = null, pairing = null, busy = false, error = "", errorAt = "", stale = false, confirm = "", platform = "";
  let syncDeletions = false, editingDeletion = "", editedSyncDeletions = false;
  let deletionPolicyVersion = 0;
  const same = (attempt, epoch) => attempt === serial && epoch === accountVersion() && host.isDialogOpen("[data-phone-calendar]");
  const owned = path => path + "?owner=" + encodeURIComponent(session.user.id);
  const when = value => new Date(value * 1000).toLocaleString("zh-CN", {month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"});
  const loopback = () => /^(?:localhost|127\.0\.0\.1|\[::1\]|.*\.localhost)$/.test(location.hostname);
  const appleNeedsHttps = () => platform !== "android" && location.protocol !== "https:";
  function reset() {
    serial++;
    state = fresh = pairing = null;
    busy = false;
    stale = false;
    confirm = error = errorAt = "";
    syncDeletions = editedSyncDeletions = false;
    deletionPolicyVersion = 0;
    editingDeletion = "";
  }
  function button(action, label, style = "", extra = "") {
    return `<button type="button" class="btn ${style}" data-account-action="phone-${action}" ${extra} ${busy ? "disabled" : ""}>${label}</button>`;
  }
  function field(key, label, value) {
    return `<div class="phone-field"><label>${label}<input readonly ${key === "password" ? 'type="password" autocomplete="off"' : ''} data-phone-value="${key}" value="${esc(value)}"></label>${button("copy", "复制", "quiet", `data-field="${key}" aria-label="复制${label}"`)}</div>`;
  }
  function feedback(region) {
    return error && errorAt === region ? `<p class="error phone-error" role="alert">${esc(error)}</p>` : "";
  }
  function steps() {
    if (platform === "apple") return "用 Safari 下载配置描述文件，然后在系统设置中打开「已下载描述文件」。按系统提示粘贴日历专用密码。";
    if (platform === "mac") return "下载描述文件后，在「系统设置」中搜索「描述文件」并安装，按提示输入日历专用密码。也可以在「日历 → 添加账户」中选择 CalDAV。";
    return "在系统日历的账户设置中添加 CalDAV，填写服务器、用户名和专用密码。改期回写需要系统日历支持编辑外部日历。如果日历只显示作业，可以在网页改期。";
  }
  function deletionOptions(name, enabled, disabled, legend = "从设备日历删除作业时") {
    return `<fieldset class="phone-deletion" ${disabled || busy ? "disabled" : ""}>
      <legend>${legend}</legend>
      <label><input type="radio" name="${name}" value="keep" ${enabled ? "" : "checked"}>
        <span>保留站内作业<small>删除不会同步，后续同步时日历可能再次显示这项作业。</small></span></label>
      <label><input type="radio" name="${name}" value="trash" ${enabled ? "checked" : ""}>
        <span>移到站内回收站<small>删除会同步到网站，可以在网站的回收站恢复。</small></span></label>
    </fieldset>`;
  }
  function connectionForm() {
    const platforms = [["android","安卓"],["apple","iPhone / iPad"],["mac","Mac"]];
    const tabs = platforms.map(([key,label]) => button("platform", label, "", `data-platform="${key}" aria-pressed="${platform === key}"`)).join("");
    let body = button("dav", "生成日历专用密码", "primary", state?.secure ? "" : "disabled");
    if (fresh?.kind === "dav") {
      const apple = platform !== "android";
      const recorded = state.connections.find(connection => connection.id === fresh.id)?.lastRead;
      body = `<div class="phone-setup">${field("password","专用密码",fresh.password)}
        ${apple ? `<a class="btn primary" href="${esc(fresh.profile)}">下载日历描述文件</a>` : ""}
        <details data-phone-fold="manual" ${apple ? "" : "open"}><summary>手动填写服务器和用户名</summary>
        ${field("server","服务器",fresh.server)}${field("username","用户名",fresh.username)}</details>
        <p class="status-note">密码仅在此处显示一次。设置失败时可继续使用这些信息。</p>
        <div class="phone-row phone-link-status"><small role="status">${recorded ? "日历已读取 · " + when(recorded) : "等待日历首次读取"}</small>${button("refresh","刷新状态","quiet")}</div>
        ${feedback("list")}
        <p class="status-note">首次连接可能需要等一会。看到读取时间后，可以在设备日历里查看「牛马作业」。</p></div>`;
    }
    const setup = appleNeedsHttps()
      ? '<p class="status-note">Apple 日历需要 HTTPS 才会发送登录凭据。请从本站的 HTTPS 地址设置双向连接。当前可以下载 .ics 导入。</p>'
      : `<p class="phone-instruction">${steps()}</p>${body}${feedback("dav")}`;
    const choices = fresh?.kind === "dav" ? "" :
      deletionOptions("phone-create-deletion", syncDeletions, !state?.secure || appleNeedsHttps());
    return `<section class="phone-section"><h3>双向连接</h3><p>本站改期会同步到日历。在日历里移动作业的开始时间，也会更新本站截止时间。</p>
      <div class="phone-platform" role="group" aria-label="选择设备">${tabs}</div>
      ${choices}${setup}</section>`;
  }
  function subscriptionPairing() {
    if (!state?.secure || loopback() || location.protocol !== "https:" || /Android|iPhone|iPad|iPod|HarmonyOS/i.test(navigator.userAgent)) return "";
    if (!pairing) return button("pair", "扫码订阅");
    const claimed = state.connections.find(key => key.id === pairing.id);
    if (claimed) return `<p class="status-note">手机已领取订阅。${claimed.lastRead ? "日历已读取 · " + when(claimed.lastRead) : "等待日历首次读取。"}</p>${button("pair", "生成新订阅码", "quiet")}`;
    return `<div class="phone-subscribe-code"><canvas data-phone-subscribe-code aria-label="只读日历订阅二维码"></canvas>
      <p>用手机相机扫码，确认后打开日历。二维码 10 分钟内限用一次。</p>
      ${button("pair", "更新订阅码", "quiet")}${!state.connections.length ? button("refresh", "查看订阅状态", "quiet") : ""}</div>`;
  }
  function alternatives() {
    let feed = button("feed","创建只读订阅","", state?.secure ? "" : "disabled");
    if (fresh?.kind === "feed") {
      let start;
      if (platform === "android") {
        const webcal = fresh.url.replace(/^https:/, "webcals:").replace(/^http:/, "webcal:");
        start = `<a class="btn primary" href="${esc(webcal)}">在支持订阅的日历中打开</a><p>复制完整地址，在日历中选择「订阅日历」或「URL 日历」。若该入口无法读取，可下载下方 .ics 文件一次导入。</p>`;
      } else {
        const menu = platform === "mac" ? "日历 → 文件 → 新建日历订阅" : "日历 → 日历 → 添加日历 → 添加订阅日历";
        start = `<p>复制完整地址后，打开「${menu}」，粘贴并确认。${platform === "mac" ? "测试私有网络地址时，位置请选择「Mac」。" : ""}</p>`;
      }
      feed = `${start}${field("url","订阅地址",fresh.url)}<p class="status-note">持有此地址即可读取作业，请保存在自己的日历中。</p>`;
    }
    return `<details data-phone-fold="alternatives" class="phone-disclosure"><summary>只读订阅或一次导入</summary>
      <p>没有 CalDAV 入口时，可订阅本站更新。手机端修改不会回写，刷新间隔由日历应用决定。</p>${feed}${feedback("feed")}
      ${subscriptionPairing()}${feedback("pair")}
      <div class="phone-download"><a class="btn" href="${esc(owned(base + "/export.ics"))}" download="assignments.ics">下载 .ics 文件</a><small>仅导入当前作业。可导入到一个单独的日历，以后需要时可整组移除。重复导入有时会产生副本。</small></div></details>`;
  }
  function connections() {
    if (!state?.connections.length) return "";
    const checkingNewConnection = fresh?.kind === "dav" && !appleNeedsHttps();
    return `<section class="phone-connections"><div class="phone-row"><h3>已有连接</h3>${checkingNewConnection ? "" : button("refresh","刷新状态","quiet")}</div>${checkingNewConnection ? "" : feedback("list")}
      ${state.connections.map(key => {
        const attrs = `data-key="${esc(key.id)}"`;
        const isDav = key.kind === "dav";
        const editing = editingDeletion === key.id;
        const confirming = confirm === key.id;
        const removalNote = `phone-remove-${esc(key.id)}`;
        const cleanup = isDav
          ? "在手机的系统账号设置或日历账号列表，移除这次添加的 CalDAV 账号。"
          : "在手机日历的日历列表中取消「牛马作业」订阅。如果只有显示开关，可以先隐藏这一项。";
        const label = key.syncDeletions ? "日历删除会移到站内回收站" : "日历删除时保留站内作业";
        return `<div class="phone-key"><div><strong>${isDav ? "双向日历" : "只读订阅"} · ${esc(key.id.slice(-4))}</strong><small>${key.lastRead ? "上次读取 " + when(key.lastRead) : "尚无读取记录"} · 创建于 ${when(key.created)}</small>${isDav ? `<small>${label}</small>` : ""}</div>
          <div class="phone-key-actions">${confirming ?
            button("remove","确认撤销","",`${attrs} aria-describedby="${removalNote}"`) + button("cancel","取消","quiet",attrs) :
            (isDav && !editing ? button("edit-deletion","更改删除行为","quiet",attrs + (state.secure ? "" : " disabled")) : "") + button("confirm","撤销","quiet",attrs)}</div>
          ${confirming ? `<p class="status-note phone-key-confirm" id="${removalNote}">撤销后会停止同步。处理设备上已同步的作业时，请${cleanup}</p>` : ""}
          ${editing ? `<div class="phone-key-deletion">${deletionOptions("phone-edit-deletion", editedSyncDeletions, !state.secure, "此连接的删除行为")}
            ${button("save-deletion","保存删除设置","primary",attrs)}${button("cancel-deletion","取消","quiet",attrs)}</div>` : ""}
          ${feedback(key.id)}</div>`;
      }).join("")}</section>`;
  }
  function cleanupHelp() {
    const subscription = platform === "mac"
      ? "在 Mac 日历列表里按住 Control 点按「牛马作业」，选择「取消订阅」。"
      : "在日历列表里取消「牛马作业」订阅。如果只有显示开关，可以先隐藏它。";
    return `<details data-phone-fold="cleanup" class="phone-disclosure"><summary>移除设备上的作业</summary>
      <p><strong>用服务器、用户名和专用密码连接</strong> 在设备的系统账号设置或日历账号列表，移除这次添加的 CalDAV 账号。</p>
      <p><strong>用网址订阅</strong> ${subscription}</p>
      <p><strong>导入 .ics 文件</strong> 如果导入时选了独立日历，可以移除该日历。导入到已有日历的作业需要逐条处理。</p>
    </details>`;
  }
  function focusKey(element) {
    if (!element?.closest?.("[data-phone-calendar]")) return null;
    if (element.dataset.accountAction) {
      return {action:element.dataset.accountAction, platform:element.dataset.platform, key:element.dataset.key, field:element.dataset.field};
    }
    return element.matches("summary") ? {fold:element.parentElement.dataset.phoneFold} : null;
  }
  function paint(focus = focusKey(document.activeElement), openFold) {
    const previous = document.querySelector("[data-phone-calendar]");
    const folds = new Map(Array.from(previous?.querySelectorAll("[data-phone-fold]") || [], el => [el.dataset.phoneFold,el.open]));
    const errorText = feedback("panel");
    host.openDialog(`<div class="phone-calendar" data-phone-calendar><header class="dialog-header"><h2 tabindex="-1">手机日历</h2><button type="button" class="icon-button" data-account-action="close" aria-label="关闭">${host.icon("close")}</button></header>
      <div class="phone-intro"><span class="phone-calendar-icon">${host.icon("calendar")}</span><div><strong>牛马作业</strong><small>同步有截止时间的待办作业</small></div></div>
      ${loopback() ? '<p class="phone-local-note"><strong>当前是本机预览。</strong> 这里生成的连接和订阅地址只在本机可用。要连手机，请先在手机浏览器打开可访问的站点 HTTPS 地址，再到「手机日历」生成地址。直接下载 .ics 文件可转到其他设备导入。</p>' : ""}
      ${errorText}${state ? `${!state.secure ? '<p class="error">请使用本站 HTTPS 地址创建连接。当前仍可下载 .ics 文件。</p>' : ""}${connectionForm()}${alternatives()}${connections()}${cleanupHelp()}
        <details data-phone-fold="coverage" class="phone-disclosure"><summary>哪些变更会同步？</summary><p>发布标题和任务时间。只有日期的显示为全天，明确时段保留起止。有时刻的作业按北京时间换算。作业完成、取消或移入回收站后，下次同步会移除。通知和无日期事项不进入日历。</p>
        <p>请在本站新增或改名。日历可写回开始日期或时刻。开启删除同步后，从日历删除会将作业移到站内回收站。遇到版本冲突，请先重新同步再操作。</p></details>`
        : busy ? '<p class="status-note" role="status">正在读取日历连接…</p>' : stale ? button("reload","刷新页面") : button("refresh","重新读取")}
      <span data-phone-status class="status-note" role="status"></span></div>`);
    const panel = document.querySelector("[data-phone-calendar]");
    panel.addEventListener("change", ({target}) => {
      if (target.name === "phone-create-deletion") syncDeletions = target.value === "trash";
      if (target.name === "phone-edit-deletion") editedSyncDeletions = target.value === "trash";
    });
    for (const details of panel.querySelectorAll("[data-phone-fold]")) {
      if (details.dataset.phoneFold === openFold) details.open = true;
      else if (folds.has(details.dataset.phoneFold)) details.open = folds.get(details.dataset.phoneFold);
    }
    if (focus) {
      const control = focus.fold ? panel.querySelector(`[data-phone-fold="${focus.fold}"] summary`) :
        Array.from(panel.querySelectorAll("button:not(:disabled)")).find(el => el.dataset.accountAction === focus.action &&
          (!focus.platform || el.dataset.platform === focus.platform) && (!focus.key || el.dataset.key === focus.key) &&
          (!focus.field || el.dataset.field === focus.field));
      (control || panel.querySelector("h2")).focus({preventScroll:true});
    } else if (!panel.contains(document.activeElement)) {
      panel.querySelector("h2").focus({preventScroll:true});
    }
    const canvas = panel.querySelector("[data-phone-subscribe-code]");
    if (canvas) {
      const url = pairing.url;
      import("qrcode").then(({default: QRCode}) => QRCode.toCanvas(canvas, url, {width:176, margin:4})).catch(() => {
        if (canvas.isConnected) canvas.replaceWith("二维码未能显示，请更新订阅码或复制订阅地址。");
      });
    }
  }
  async function perform(action, key, trigger) {
    if (busy) return;
    const attempt = ++serial, epoch = accountVersion();
    const previousFocus = focusKey(trigger || document.activeElement);
    busy = true;
    error = errorAt = "";
    paint();
    try {
      if (action === "refresh") {
        const result = await api(owned(base));
        if (same(attempt,epoch)) {
          state = result;
          if (fresh && !result.connections.some(item => item.id === fresh.id)) fresh = null;
          if (editingDeletion) {
            const updated = result.connections.find(item => item.id === editingDeletion);
            if (updated && updated.deletionPolicyVersion !== deletionPolicyVersion) {
              error = "删除设置已变化，请重新打开后选择。";
              errorAt = editingDeletion;
            }
            if (!updated || error) editingDeletion = "";
          }
        }
      } else if (action === "pair") {
        const result = await api(owned(base + "/pair"), {});
        if (same(attempt,epoch)) pairing = result;
      } else if (action === "remove") {
        await api(owned(base + "/revoke"), {id:key});
        if (same(attempt,epoch)) {
          state.connections = state.connections.filter(item => item.id !== key);
          if (fresh?.id === key) fresh = null;
          if (pairing?.id === key) pairing = null;
          confirm = "";
        }
      } else if (action === "save-deletion") {
        const updated = await api(owned(base + "/deletion-policy"), {
          id:key, syncDeletions:editedSyncDeletions, expectedPolicyVersion:deletionPolicyVersion,
        });
        if (same(attempt,epoch)) {
          state.connections = state.connections.map(item => item.id === key ? updated : item);
          editingDeletion = "";
        }
      } else {
        const result = await api(owned(base),action === "dav" ? {kind:action, syncDeletions} : {kind:action});
        if (same(attempt,epoch)) {
          fresh = result;
          state.connections.unshift(result);
          if (action === "dav") syncDeletions = false;
        }
      }
    } catch (e) {
      if (same(attempt,epoch)) {
        if (e.status === 401 || e.status === 409 && e.message.includes("账号")) {
          fresh = state = pairing = null;
          stale = true;
          confirm = editingDeletion = "";
        }
        error = e.message || "连接失败，请重试。";
        errorAt = !state ? "panel" : key || (action === "refresh" ? "list" : action);
      }
    } finally {
      if (same(attempt,epoch)) {
        busy = false;
        const focus = error ? previousFocus : action === "dav" || action === "feed" ?
          {action:"phone-copy", field:action === "dav" ? "password" : "url"} :
          action === "remove" ? {fold:"cleanup"} :
          action === "save-deletion" ? {action:"phone-edit-deletion", key} : previousFocus;
        const showFold = action === "feed" || action === "pair" ? "alternatives" : action === "remove" && !error ? "cleanup" : null;
        paint(focus, showFold);
      }
    }
  }
  function open() {
    reset();
    const ua = navigator.userAgent;
    platform = /iPhone|iPad|iPod/.test(ua) || /Mac/.test(ua) && navigator.maxTouchPoints > 1 ? "apple" :
      /Mac/.test(ua) ? "mac" : "android";
    return perform("refresh");
  }
  async function click(buttonEl) {
    const action = buttonEl.dataset.accountAction.slice("phone-".length);
    if (action === "open") return open();
    if (action === "reload") return location.reload();
    if (busy) return;
    if (action === "copy") {
      const input = document.querySelector(`[data-phone-value="${buttonEl.dataset.field}"]`);
      if (!input) return;
      const status = document.querySelector("[data-phone-status]");
      try { await navigator.clipboard.writeText(input.value); status.textContent = "已复制"; }
      catch { input.type = "text"; input.select(); status.textContent = "已选中，请手动复制"; }
      if (status.isConnected) host.toast(status.textContent);
      return;
    }
    if (action === "platform") platform = buttonEl.dataset.platform;
    else if (action === "edit-deletion") {
      editingDeletion = buttonEl.dataset.key;
      const connection = state.connections.find(item => item.id === editingDeletion);
      editedSyncDeletions = Boolean(connection.syncDeletions);
      deletionPolicyVersion = connection.deletionPolicyVersion;
      if (errorAt === editingDeletion) error = errorAt = "";
      confirm = "";
    }
    else if (action === "cancel-deletion") {
      if (errorAt === editingDeletion) error = errorAt = "";
      editingDeletion = "";
    }
    else if (action === "confirm") {
      confirm = buttonEl.dataset.key;
      editingDeletion = "";
    }
    else if (action === "cancel") confirm = "";
    else return perform(action,buttonEl.dataset.key,buttonEl);
    const focus = focusKey(buttonEl);
    if (action === "confirm") paint({action:"phone-remove", key:confirm});
    else if (action === "cancel") paint({action:"phone-confirm", key:buttonEl.dataset.key});
    else if (action === "edit-deletion") {
      paint();
      document.querySelector('[name="phone-edit-deletion"]:checked')?.focus();
    }
    else if (action === "cancel-deletion") paint({action:"phone-edit-deletion", key:buttonEl.dataset.key});
    else paint(focus);
  }
  return {open, click, reset};
}
