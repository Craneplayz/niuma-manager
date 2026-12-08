// The settings page gathers every account-level entry that used to live in the
// account dialog: profile, reminders, study time, timetable, teaching account,
// environment tools, feedback and sign-out. Each row reuses the existing
// action attributes so the underlying flows stay unchanged.
function row({ icon, name, title, copy, action, label }) {
  return `<div class="settings-row"><span class="settings-row-icon" aria-hidden="true">${icon(name)}</span><div class="settings-row-copy"><h3>${title}</h3><p>${copy}</p></div><button type="button" class="btn" ${action}>${label}</button></div>`;
}

export function renderSettingsPage({ heading, escapeHtml: esc, icon, mascot, demo, user, profile, tools, feedback, signingOut, readingCredentials = false }) {
  if (!user) {
    return `<section class="settings-page">${heading({ title: "我的" })}<div class="settings-signin"><img src="${esc(mascot)}" width="156" height="84" alt="" aria-hidden="true" decoding="async"><h2>${demo ? "示例预览不会保存任何修改" : "登录后使用全部功能"}</h2><p>同步教学网、保存任务、设置作业提醒和专注计时都需要账号。</p><div class="settings-signin-actions"><button type="button" class="btn primary" data-account-action="open">登录</button><button type="button" class="btn" data-account-action="register">注册账号</button>${demo ? "" : '<a class="btn quiet" href="/?demo=1">先看示例 ↗</a>'}</div></div></section>`;
  }
  const study = [
    row({ icon, name: "bell", title: "作业提醒", copy: "截止前通过系统通知提醒，关闭网页也能收到", action: 'data-account-action="system-push" aria-haspopup="dialog"', label: "设置提醒" }),
    row({ icon, name: "clock", title: "学习时间", copy: "设置你通常可以学习的日子和时段", action: 'data-action="open-study-availability" aria-haspopup="dialog"', label: "设置时间" }),
    row({ icon, name: "grid", title: "课表", copy: "上传教务系统导出的 XLS，课程与考试显示在日历中", action: 'data-timetable-open aria-haspopup="dialog"', label: "导入课表" }),
    row({ icon, name: "timer", title: "专注计时", copy: "25 或 50 分钟专注，可关联一项任务", action: 'data-action="open-focus" aria-haspopup="dialog"', label: "开始专注" }),
  ].join("");
  const sources = [
    row({ icon, name: "import", title: "教学网账号", copy: "管理用于获取课程作业与通知的账号", action: `data-import-action="credentials" aria-haspopup="dialog"${readingCredentials ? " disabled" : ""}`, label: readingCredentials ? "正在读取…" : "管理连接" }),
    row({ icon, name: "tasks", title: "同步与导入记录", copy: "教学网同步进度、公开活动和每次导入的结果", action: 'data-nav="teaching"', label: "查看" }),
  ].join("");
  const extra = tools();
  return `<section class="settings-page">${heading({ title: "设置" })}<div class="settings-layout">
    <section class="settings-section" aria-labelledby="settings-account"><h2 id="settings-account">账号</h2>${profile()}</section>
    <section class="settings-section" aria-labelledby="settings-study"><h2 id="settings-study">学习与提醒</h2>${study}</section>
    <section class="settings-section" aria-labelledby="settings-sources"><h2 id="settings-sources">导入来源</h2>${sources}</section>
    ${extra ? `<section class="settings-section settings-tools">${extra}</section>` : ""}
    ${feedback() ? `<section class="settings-section">${feedback()}</section>` : ""}
    <div class="settings-footer"><button type="button" class="btn quiet" data-account-action="logout" ${signingOut ? "disabled" : ""}>${icon("logout")}${signingOut ? "正在退出…" : "退出登录"}</button></div>
  </div></section>`;
}
