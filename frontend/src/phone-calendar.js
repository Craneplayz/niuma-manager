export function createPhoneCalendar(host, {api, session, accountVersion}) {
  const base = "/api/phone-calendar", esc = host.escapeHtml;
  let serial = 0, state = null, dav = null, feedKey = null, pairing = null, busy = false, error = "", errorAt = "", stale = false, confirm = "", platform = "";
  let syncDeletions = false, editingDeletion = "", editedSyncDeletions = false;
  // What a new connection carries besides deadlines; both stay off unless the person turns them on.
  let includeStudyPlans = false, includeActivities = false;
  let editingScope = "", editedScope = { includeStudyPlans: false, includeActivities: false }, scopeVersion = 0;
  let deletionPolicyVersion = 0, mode = "dav", expiryTimer, pageListeners;
  const isIPad = () => /iPad/.test(navigator.userAgent) || /Mac/.test(navigator.userAgent) && navigator.maxTouchPoints > 1;
  function returnedToPage() {
    if (!document.hidden && !busy && state && (dav || pairing || state.connections.length) &&
        host.isDialogOpen("[data-phone-calendar]")) void perform("refresh");
  }
  const same = (attempt, epoch) => attempt === serial && epoch === accountVersion() && host.isDialogOpen("[data-phone-calendar]");
  const owned = path => path + "?owner=" + encodeURIComponent(session.user.id);
  const when = value => new Date(value * 1000).toLocaleString("zh-CN", {month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"});
  const loopback = () => /^(?:localhost|127\.0\.0\.1|\[::1\]|.*\.localhost)$/.test(location.hostname);
  const appleNeedsHttps = () => platform !== "android" && location.protocol !== "https:";
  function reset() {
    serial++;
    clearTimeout(expiryTimer);
    pageListeners?.abort();
    state = dav = feedKey = pairing = null;
    mode = "dav";
    busy = false;
    stale = false;
    confirm = error = errorAt = "";
    syncDeletions = editedSyncDeletions = false;
    includeStudyPlans = includeActivities = false;
    deletionPolicyVersion = 0;
    editingDeletion = editingScope = "";
    scopeVersion = 0;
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
    if (platform === "mac") return "下载描述文件后，在「系统设置 → 通用 → 设备管理」安装，按提示输入日历专用密码。也可以在「日历 → 添加账户」中选择 CalDAV。";
    return '在系统日历的账户设置中添加 CalDAV。华为鸿蒙 6/7 可从「添加 → 导入日程 → 添加 CalDAV 日历」进入。其他机型请查看日历的账户设置。';
  }
  function readStatus(key) {
    if (key?.writeProblem) return "上次写回未完成 · " + when(key.writeProblem.at);
    if (key?.lastWrite) return "日历已写回 · " + when(key.lastWrite);
    if (key?.lastRead) return "日历已读取 · " + when(key.lastRead);
    return key?.lastContact ? "设备已连接，等待日历读取事项" : "等待日历首次读取";
  }
  function writeIssue(key) {
    const problem = key?.writeProblem;
    if (!problem) return "";
    const advice = {
      deleteDisabled: "这次删除已被保留设置拦下。要同步删除，请在此连接选择「移到站内回收站」，再让设备刷新。",
      versionRequired: "设备未回传可核对的版本。请在设备上刷新，重新打开这条事项后再试。若持续失败，可在网页编辑任务或通知。",
      changed: "这条事项的版本已变化。请在设备刷新，核对最新内容后再修改。",
      dateRequired: "请在设备上给新待办填上日期，再同步一次。也可以先把它记在网页清单里。",
      unsupported: "请使用带标题的单次事项。只有时刻的任务请移动开始时间。",
      readOnlyStudy: "学习安排在设备上只读。要调整时间，请回到网页的日历里修改或重新安排。",
    }[problem.reason];
    return advice ? `<p class="status-note" role="status">${advice}</p>` : "";
  }
  function macGuide() {
    if (platform !== "mac") return "";
    return mode === "dav" ? `<details class="phone-disclosure" data-phone-fold="mac-refresh"><summary>Mac 怎样刷新、写回已有日程？</summary>
      <p>在 Mac「日历」按 <kbd>⌘R</kbd>，或选「显示 → 刷新日历」。自动间隔在「日历 → 设置 → 账户 → 牛马账户 → 刷新日历」中设置。</p>
      <p>编辑左栏牛马 CalDAV 账户下的「牛马作业」。已有的普通日程可单独拷贝（⌘C），点选「牛马作业」再粘贴（⌘V）。两份日程之后各自更新。重复日程和会议邀请暂不支持。</p>
      <p>看到重影时，可在左栏只勾选这本日历，区分其他账户、网址订阅和曾经导入的副本。</p></details>` :
      '<p class="status-note">在 Mac「日历」按 ⌘R 可以刷新。按住 Control 点选订阅 → 显示简介 → 自动刷新，可调整间隔。</p>';
  }
  function platformChoices() {
    const platforms = [["android","安卓"],["apple","iPhone / iPad"],["mac","Mac"]];
    return `<div class="phone-platform" role="group" aria-label="选择设备">${platforms.map(([key,label]) =>
      button("platform", label, "", `data-platform="${key}" aria-pressed="${platform === key}"`)).join("")}</div>`;
  }
  function deletionOptions(name, enabled, disabled, legend = "从设备日历删除事项时") {
    return `<fieldset class="phone-deletion" ${disabled || busy ? "disabled" : ""}>
      <legend>${legend}</legend>
      <label><input type="radio" name="${name}" value="keep" ${enabled ? "" : "checked"}>
        <span>保留站内事项<small>删除不会同步，后续同步时日历可能再次显示这条事项。</small></span></label>
      <label><input type="radio" name="${name}" value="trash" ${enabled ? "checked" : ""}>
        <span>移到站内回收站<small>删除的事项可从网页回收站恢复。有单列活动时段的通知，删活动只收起该时段。</small></span></label>
    </fieldset>`;
  }
  function scopeOptions(prefix, value, disabled, legend = "除了截止日期，还要显示") {
    return `<fieldset class="phone-scope" ${disabled || busy ? "disabled" : ""}><legend>${legend}</legend>
      <label><input type="checkbox" name="${prefix}-study" ${value.includeStudyPlans ? "checked" : ""}>
        <span>学习安排<small>已采纳的学习时间段，以「学习 · 任务名」显示，设备上只读。</small></span></label>
      <label><input type="checkbox" name="${prefix}-activities" ${value.includeActivities ? "checked" : ""}>
        <span>活动时段和未排期通知<small>讲座、活动等通知的举办时间，以及没有日期的通知。</small></span></label>
    </fieldset>`;
  }
  const scopeLabel = key => ["截止日期", key.includeStudyPlans && "学习安排", key.includeActivities && "活动"].filter(Boolean).join(" · ");
  const scopeBody = () => ({ includeStudyPlans, includeActivities });
  // A computer shows a one-time code; the phone opens it and claims its own read-only address.
  function subscriptionPairing() {
    if (!pairing) return button("pair", "扫码订阅", "primary", state?.secure ? "" : "disabled");
    const claimed = state.connections.find(key => key.id === pairing.id);
    if (claimed) return `<p class="status-note" role="status">手机已领取订阅（${esc(scopeLabel(claimed))}）。${readStatus(claimed)}</p>${button("pair", "生成新订阅码", "quiet")}${button("refresh","查看订阅状态","quiet")}`;
    const expired = pairing.expires * 1000 <= Date.now();
    return `<div class="phone-subscribe-code">${expired ? '<p role="status">订阅码已过期，请更新后再扫码。</p>' :
      '<canvas data-phone-subscribe-code role="img" aria-label="只读日历订阅二维码"></canvas><p>用手机相机扫码，在手机上领取订阅地址。订阅码 10 分钟内有效，只能用一次。</p>'}
      ${button("pair", "更新订阅码", "quiet")}${button("refresh","查看订阅状态","quiet")}</div>`;
  }
  const exportUrl = () => owned(base + "/export.ics") + `&includeStudyPlans=${includeStudyPlans ? 1 : 0}&includeActivities=${includeActivities ? 1 : 0}`;
  function connectionForm() {
    const apple = platform !== "android";
    let body = button("dav", "生成日历专用密码", "primary", state?.secure ? "" : "disabled");
    if (dav) {
      const key = state.connections.find(connection => connection.id === dav.id);
      const credentials = field("server","服务器",dav.server) + field("username","用户名",dav.username);
      body = `<div class="phone-setup"><div class="phone-row phone-link-status"><strong role="status">${readStatus(key)}</strong>${button("refresh","查看连接状态","quiet")}</div>
        ${writeIssue(key)}${feedback("list")}
        ${apple ? `${field("password","专用密码",dav.password)}<a class="btn primary" href="${esc(dav.profile)}">下载日历描述文件</a>
          <details data-phone-fold="manual"><summary>手动填写服务器和用户名</summary>${credentials}</details>` :
          credentials + field("password","专用密码",dav.password)}
        <p class="status-note">关闭设置后无法再查看专用密码。首次连接可能需要等一会，返回此页可查看进度。</p></div>`;
    }
    const choices = dav || appleNeedsHttps() ? "" : scopeOptions("phone-create-scope", scopeBody(), !state?.secure) + deletionOptions("phone-create-deletion", syncDeletions, !state?.secure);
    const setup = appleNeedsHttps()
      ? '<p class="status-note">Apple 日历需要 HTTPS 才会发送登录凭据。请从本站的 HTTPS 地址设置双向连接。当前可以下载 .ics 导入。</p>'
      : `${dav ? body : ""}<p class="phone-instruction">${steps()}</p>${choices}${dav ? "" : body}${feedback("dav")}`;
    return `<section class="phone-section" aria-label="双向连接"><p>在系统的「牛马作业」日历中新增、改名或改期，可同步到本站。</p>
      ${setup}${macGuide()}${!apple ? '<p class="phone-edit-help">详情里没有编辑按钮？先核对所属日历是 CalDAV 账户下的「牛马作业」。也可在网页编辑<a href="/?page=tasks&amp;scope=all&amp;view=list">任务</a>或<a href="/?page=tasks&amp;scope=notices&amp;view=list">通知</a>。</p>' : ""}</section>`;
  }
  function alternatives() {
    let feed = button("feed","创建只读订阅","", state?.secure ? "" : "disabled");
    if (feedKey) {
      let start;
      if (platform === "android") {
        const webcal = feedKey.url.replace(/^https:/, "webcals:").replace(/^http:/, "webcal:");
        start = `<p>复制地址，在日历中选择「订阅日历」或「URL 日历」。也可以<a href="${esc(webcal)}">尝试打开系统日历</a>。</p>`;
      } else if (platform === "apple" && !appleNeedsHttps()) {
        start = `<a class="btn primary" href="${esc(feedKey.url)}?profile=1">下载只读订阅描述文件</a><p>在 Safari 下载后，前往系统设置安装。也可以复制地址，在日历中添加订阅。</p>`;
      } else {
        start = platform === "mac"
          ? '<p>复制地址，在「日历 → 文件 → 新建日历订阅」中粘贴并确认。测试私有网络地址时，位置请选择「我的 Mac」。</p>'
          : '<p>复制地址，在「日历 → 日历 → 添加日历 → 添加订阅日历」中粘贴。</p>';
      }
      feed = `${start}${field("url","订阅地址",feedKey.url)}<p class="status-note">持有此地址即可读取订阅中的任务和通知。</p>`;
    }
    return `<section class="phone-section" aria-label="只读订阅或一次导入">
      <p>订阅后，任务和通知会随本站更新。刷新间隔由日历应用决定。</p>
      ${macGuide()}${feedKey || pairing ? "" : scopeOptions("phone-create-scope", scopeBody(), !state?.secure)}<div class="phone-subscribe-actions">${feedKey ? "" : subscriptionPairing()}${feed}</div>${feedback("pair")}${feedback("feed")}${pairing ? feedback("list") : ""}
      <div class="phone-download"><strong>无法添加网址订阅？</strong><a class="btn" data-phone-export href="${esc(exportUrl())}" download="assignments.ics">下载 .ics 文件</a><small>按上面勾选的范围导入当前内容。可导入到一个单独的日历，以后需要时可整组移除。重复导入可能产生副本。</small></div></section>`;
  }
  function connections() {
    if (!state?.connections.length) return "";
    const checkingNewConnection = mode === "dav" && dav && !appleNeedsHttps() || mode === "feed" && pairing;
    return `<section class="phone-connections"><div class="phone-row"><h3>已有连接</h3>${checkingNewConnection ? "" : button("refresh","查看连接状态","quiet")}</div>${checkingNewConnection ? "" : feedback("list")}
      ${state.connections.map(key => {
        const attrs = `data-key="${esc(key.id)}"`;
        const isDav = key.kind === "dav";
        const editing = editingDeletion === key.id, scoping = editingScope === key.id;
        const confirming = confirm === key.id;
        const removalNote = `phone-remove-${esc(key.id)}`;
        const cleanup = isDav
          ? "在设备的系统账号设置或日历账号列表，移除这次添加的 CalDAV 账号。"
          : "在设备的日历列表中取消「牛马作业」订阅。如果只有显示开关，可以先隐藏这一项。";
        const label = key.syncDeletions ? "日历删除会移到站内回收站" : "日历删除时保留站内事项";
        return `<div class="phone-key"><div><strong>${isDav ? "双向日历" : "只读订阅"} · ${esc(key.id.slice(-4))}</strong><small>${esc(scopeLabel(key))}</small><small>${key.lastRead ? "上次读取 " + when(key.lastRead) : key.lastContact ? "设备已连接，尚未读取事项" : "尚无读取记录"} · 创建于 ${when(key.created)}</small>${key.lastWrite ? `<small>上次写回 ${when(key.lastWrite)}</small>` : ""}${isDav ? `<small>${label}</small>${key.usesTodos ? "<small>此设备已使用「牛马待办」</small>" : ""}` : ""}</div>
          <div class="phone-key-actions">${confirming ?
            button("remove","确认撤销","",`${attrs} aria-describedby="${removalNote}"`) + button("cancel","取消","quiet",attrs) :
            (!scoping ? button("edit-scope","更改范围","quiet",attrs + (state.secure ? "" : " disabled")) : "") + (isDav && !editing ? button("edit-deletion","更改删除行为","quiet",attrs + (state.secure ? "" : " disabled")) : "") + button("confirm","撤销","quiet",attrs)}</div>
          ${scoping ? `<div class="phone-key-deletion">${scopeOptions("phone-edit-scope", editedScope, !state.secure, "此连接显示的内容")}<p class="status-note">更改后等设备下一次同步生效，不需要重新连接。</p>
            ${button("save-scope","保存范围","primary",attrs)}${button("cancel-scope","取消","quiet",attrs)}</div>` : ""}
          ${confirming ? `<p class="status-note phone-key-confirm" id="${removalNote}">撤销后会停止同步。处理设备上已同步的事项时，请${cleanup}</p>` : ""}
          ${editing ? `<div class="phone-key-deletion">${deletionOptions("phone-edit-deletion", editedSyncDeletions, !state.secure, "此连接的删除行为")}
            ${button("save-deletion","保存删除设置","primary",attrs)}${button("cancel-deletion","取消","quiet",attrs)}</div>` : ""}
          ${key.writeProblem && (key.id !== dav?.id || mode !== "dav") ? `<div class="phone-key-confirm"><small>上次写回未完成 · ${when(key.writeProblem.at)}</small>${writeIssue(key)}</div>` : ""}${feedback(key.id)}</div>`;
      }).join("")}</section>`;
  }
  function cleanupHelp() {
    const subscription = platform === "mac"
      ? "在 Mac 日历列表里按住 Control 点按「牛马作业」，选择「取消订阅」。"
      : "在日历列表里取消「牛马作业」订阅。如果只有显示开关，可以先隐藏它。";
    return `<details data-phone-fold="cleanup" class="phone-disclosure"><summary>移除设备上的事项</summary>
      <p><strong>用服务器、用户名和专用密码连接</strong> 在设备的系统账号设置或日历账号列表，移除这次添加的 CalDAV 账号。</p>
      <p><strong>用网址订阅</strong> ${subscription}</p>
      <p><strong>导入 .ics 文件</strong> 如果导入时选了独立日历，可以移除该日历。导入到已有日历的作业需要逐条处理。</p>
    </details>`;
  }
  function focusKey(element) {
    if (!element?.closest?.("[data-phone-calendar]")) return null;
    if (element.dataset.accountAction) {
      return {action:element.dataset.accountAction, platform:element.dataset.platform, key:element.dataset.key, field:element.dataset.field, mode:element.dataset.mode};
    }
    return element.matches("summary") ? {fold:element.parentElement.dataset.phoneFold} : null;
  }
  function paint(focus = focusKey(document.activeElement), openFold) {
    const previous = document.querySelector("[data-phone-calendar]");
    const folds = new Map(Array.from(previous?.querySelectorAll("[data-phone-fold]") || [], el => [el.dataset.phoneFold,el.open]));
    const errorText = feedback("panel");
    host.openDialog(`<div class="phone-calendar" data-phone-calendar><header class="dialog-header"><h2 tabindex="-1">手机日历</h2><button type="button" class="icon-button" data-account-action="close" aria-label="关闭">${host.icon("close")}</button></header>
      <div class="phone-intro"><span class="phone-calendar-icon">${host.icon("calendar")}</span><div><strong>牛马作业</strong><small>默认只同步任务和通知的截止日期</small></div></div>
      ${loopback() ? '<p class="phone-local-note"><strong>当前是本机预览。</strong> 这里生成的连接和订阅地址只在本机可用。要连手机，请先在手机浏览器打开可访问的站点 HTTPS 地址，再到「手机日历」生成地址。直接下载 .ics 文件可转到其他设备导入。</p>' : ""}
      ${errorText}${state ? `${!state.secure ? '<p class="error">请使用本站 HTTPS 地址创建连接。当前仍可下载 .ics 文件。</p>' : ""}${state.skippedStudyPlans > 0 ? `<p class="status-note">有 ${Math.floor(Number(state.skippedStudyPlans)) || 0} 段学习安排的时间不完整，没有同步到设备。可以在日历里重新安排这些任务。</p>` : ""}<div class="phone-modes" role="group" aria-label="连接方式">${button("mode","双向连接","",`data-mode="dav" aria-pressed="${mode === "dav"}"`)}${button("mode","只读订阅或一次导入","",`data-mode="feed" aria-pressed="${mode === "feed"}"`)}</div>${platformChoices()}${mode === "dav" ? connectionForm() : alternatives()}${connections()}${cleanupHelp()}
        <details data-phone-fold="coverage" class="phone-disclosure"><summary>哪些变更会同步？</summary><p>任务和通知按各自的关键日期显示。只有日期时显示全天，单个时刻显示在同一分钟，明确的时段保留起止。任务完成或移入回收站后，下次同步会移除；通知标为已读后仍可查看。</p>
        <p>没有日期的任务只保留在网页清单，填上日期后就会同步。清空日期后，设备会在下次同步时移除该任务。设备上新建的待办也需要填写日期。没有日期的通知会标为「未排期」，放在创建日；启用「牛马待办」的设备会在待办列表显示这类通知。</p><p>在可编辑的「牛马作业」日历中新增、改名或移动开始时间，本站同步更新。单个时刻始终保持为一个时间点，已有时段可以调整结束时间。每台设备可分别创建连接。开启删除同步后，删除事项会移到站内回收站。通知同时有关键日期和活动时，单独删除「（活动）」只收起该时段，可在网页通知详情恢复。遇到版本冲突，请先重新同步再操作。</p></details>`
        : busy ? '<p class="status-note" role="status">正在读取日历连接…</p>' : stale ? button("reload","刷新页面") : button("refresh","重新读取")}
      <span data-phone-status class="status-note" role="status"></span></div>`);
    const panel = document.querySelector("[data-phone-calendar]");
    drawPairing(panel);
    panel.addEventListener("change", ({target}) => {
      if (target.name === "phone-create-deletion") syncDeletions = target.value === "trash";
      if (target.name === "phone-edit-deletion") editedSyncDeletions = target.value === "trash";
      if (target.name === "phone-create-scope-study") includeStudyPlans = target.checked;
      if (target.name === "phone-create-scope-activities") includeActivities = target.checked;
      // The download link follows the boxes as they are ticked, without a redraw.
      if (target.name?.startsWith("phone-create-scope-")) {
        const link = panel.querySelector("[data-phone-export]");
        if (link) link.href = exportUrl();
      }
      if (target.name === "phone-edit-scope-study") editedScope = { ...editedScope, includeStudyPlans: target.checked };
      if (target.name === "phone-edit-scope-activities") editedScope = { ...editedScope, includeActivities: target.checked };
    });
    for (const details of panel.querySelectorAll("[data-phone-fold]")) {
      if (details.dataset.phoneFold === openFold) details.open = true;
      else if (folds.has(details.dataset.phoneFold)) details.open = folds.get(details.dataset.phoneFold);
    }
    if (focus) {
      const control = focus.fold ? panel.querySelector(`[data-phone-fold="${focus.fold}"] summary`) :
        Array.from(panel.querySelectorAll("button:not(:disabled)")).find(el => el.dataset.accountAction === focus.action &&
          (!focus.platform || el.dataset.platform === focus.platform) && (!focus.key || el.dataset.key === focus.key) &&
          (!focus.field || el.dataset.field === focus.field) && (!focus.mode || el.dataset.mode === focus.mode));
      (control || panel.querySelector("h2")).focus({preventScroll:true});
    } else if (!panel.contains(document.activeElement)) {
      panel.querySelector("h2").focus({preventScroll:true});
    }
  }
  function drawPairing(panel) {
    clearTimeout(expiryTimer);
    if (!pairing || state?.connections.some(key => key.id === pairing.id)) return;
    if (pairing.expires * 1000 <= Date.now()) return;
    watchPairing(pairing);
    const canvas = panel.querySelector("[data-phone-subscribe-code]");
    if (!canvas) return;
    const shown = pairing;
    import("qrcode").then(({default: QRCode}) => QRCode.toCanvas(canvas, shown.url, {width:176, margin:4})).catch(() => {
      if (!canvas.isConnected || pairing !== shown) return;
      error = "二维码没能显示，请刷新页面后重试。";
      errorAt = "pair";
      paint();
    });
  }
  // While the code shows, quietly look for the phone's claim and redraw when the code expires.
  function watchPairing(shown) {
    clearTimeout(expiryTimer);
    const left = shown.expires * 1000 - Date.now();
    expiryTimer = setTimeout(async () => {
      if (pairing !== shown || !host.isDialogOpen("[data-phone-calendar]")) return;
      if (shown.expires * 1000 <= Date.now()) { if (!busy) paint(); return; }
      if (busy || document.hidden) { watchPairing(shown); return; }
      const attempt = serial, epoch = accountVersion();
      try {
        const result = await api(owned(base));
        if (!same(attempt, epoch) || pairing !== shown || busy) return;
        if (result.connections.some(key => key.id === shown.id)) { state = result; paint(); return; }
      } catch {}
      if (same(attempt, epoch) && pairing === shown) watchPairing(shown);
    }, Math.max(0, Math.min(left, 5000)));
  }
  let refreshAfter = false;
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
          if (dav && !result.connections.some(item => item.id === dav.id)) dav = null;
          if (feedKey && !result.connections.some(item => item.id === feedKey.id)) feedKey = null;
          if (editingDeletion) {
            const updated = result.connections.find(item => item.id === editingDeletion);
            if (updated && updated.deletionPolicyVersion !== deletionPolicyVersion) {
              error = "删除设置已变化，请重新打开后选择。";
              errorAt = editingDeletion;
            }
            if (!updated || error) editingDeletion = "";
          }
          if (editingScope) {
            const updated = result.connections.find(item => item.id === editingScope);
            if (updated && updated.scopeVersion !== scopeVersion) {
              error = "这个连接的范围已在别处更改，请重新打开后选择。";
              errorAt = editingScope;
            }
            if (!updated || errorAt === editingScope) editingScope = "";
          }
        }
      } else if (action === "pair") {
        const result = await api(owned(base + "/pair"), scopeBody());
        if (same(attempt,epoch)) pairing = result;
      } else if (action === "save-scope") {
        const updated = await api(owned(base + "/scope"), { id:key, ...editedScope, expectedScopeVersion:scopeVersion });
        if (same(attempt,epoch)) {
          state.connections = state.connections.map(item => item.id === key ? { ...item, ...updated } : item);
          editingScope = "";
        }
      } else if (action === "remove") {
        await api(owned(base + "/revoke"), {id:key});
        if (same(attempt,epoch)) {
          state.connections = state.connections.filter(item => item.id !== key);
          if (dav?.id === key) dav = null;
          if (feedKey?.id === key) feedKey = null;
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
        const result = await api(owned(base),action === "dav" ? {kind:action, ...scopeBody(), syncDeletions, timeZone:Intl.DateTimeFormat().resolvedOptions().timeZone} : {kind:action, ...scopeBody()});
        if (same(attempt,epoch)) {
          if (action === "dav") dav = result;
          else feedKey = result;
          state.connections.unshift(result);
          if (action === "dav") syncDeletions = false;
        }
      }
    } catch (e) {
      if (same(attempt,epoch)) {
        if (e.status === 401 || e.status === 409 && e.message.includes("账号")) {
          dav = feedKey = state = pairing = null;
          stale = true;
          confirm = editingDeletion = editingScope = "";
        }
        error = e.message || "连接失败，请重试。";
        if (action === "save-scope" && e.status === 409) { editingScope = ""; error = "这个连接的范围已在别处更改，已重新读取，请核对后再改。"; refreshAfter = true; }
        errorAt = !state ? "panel" : key || (action === "refresh" ? "list" : action);
      }
    } finally {
      if (same(attempt,epoch)) {
        busy = false;
        const focus = error ? previousFocus : action === "dav" || action === "feed" ?
          {action:"phone-copy", field:action === "dav" ? platform === "android" ? "server" : "password" : "url"} :
          action === "remove" ? {fold:"cleanup"} :
          action === "save-deletion" ? {action:"phone-edit-deletion", key} :
          action === "save-scope" ? {action:"phone-edit-scope", key} :
          action === "pair" ? {action:"phone-pair"} : previousFocus;
        const showFold = action === "remove" && !error ? "cleanup" : null;
        paint(focus, showFold);
        if (refreshAfter) {
          refreshAfter = false;
          // Keep the message about the change visible after the reread.
          const [kept, keptAt] = [error, errorAt];
          await perform("refresh");
          if (!error) { error = kept; errorAt = keptAt; paint(); }
        }
      }
    }
  }
  function open() {
    reset();
    pageListeners = new AbortController();
    document.addEventListener("visibilitychange", returnedToPage, {signal:pageListeners.signal});
    const ua = navigator.userAgent;
    platform = /iPhone|iPod/.test(ua) || isIPad() ? "apple" :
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
    if (action === "mode") mode = buttonEl.dataset.mode;
    else if (action === "platform") platform = buttonEl.dataset.platform;
    else if (action === "edit-deletion") {
      editingDeletion = buttonEl.dataset.key;
      const connection = state.connections.find(item => item.id === editingDeletion);
      editedSyncDeletions = Boolean(connection.syncDeletions);
      deletionPolicyVersion = connection.deletionPolicyVersion;
      if (errorAt === editingDeletion) error = errorAt = "";
      confirm = "";
    }
    else if (action === "edit-scope") {
      editingScope = buttonEl.dataset.key;
      const connection = state.connections.find(item => item.id === editingScope);
      editedScope = { includeStudyPlans: Boolean(connection.includeStudyPlans), includeActivities: Boolean(connection.includeActivities) };
      scopeVersion = connection.scopeVersion;
      if (errorAt === editingScope) error = errorAt = "";
      confirm = editingDeletion = "";
    }
    else if (action === "cancel-scope") {
      if (errorAt === editingScope) error = errorAt = "";
      editingScope = "";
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
    else if (action === "edit-scope") {
      paint();
      document.querySelector('[name="phone-edit-scope-study"]')?.focus();
    }
    else if (action === "cancel-scope") paint({action:"phone-edit-scope", key:buttonEl.dataset.key});
    else paint(focus);
  }
  return {open, click, reset};
}
