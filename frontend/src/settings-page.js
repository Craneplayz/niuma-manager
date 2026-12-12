// The settings page holds everything that is configured rather than used day to day:
// the account, data sources (teaching site, public activities, import history),
// reminders and study preferences, the onboarding guide, feedback and sign-out.
// Each row reuses existing action attributes so the underlying flows stay unchanged.
function row({ icon, name, title, copy, action, label }) {
  return `<div class="settings-row"><span class="settings-row-icon" aria-hidden="true">${icon(name)}</span><div class="settings-row-copy"><h3>${title}</h3><p>${copy}</p></div><button type="button" class="btn" ${action}>${label}</button></div>`;
}

export function renderSettingsPage({ heading, escapeHtml: esc, icon, mascot, demo, user, profile, tools, feedback, signingOut, accountBusy = signingOut, teaching = null, feedbackOpen = false, readingCredentials = false, completionPrompt = null }) {
  if (!user) {
    return `<section class="settings-page">${heading({ title: "我的" })}<div class="settings-signin"><img src="${esc(mascot)}" width="156" height="84" alt="" aria-hidden="true" decoding="async"><h2>${demo ? "示例预览不会保存任何修改" : "登录后使用全部功能"}</h2><p>同步教学网、保存任务和设置作业提醒都需要账号。</p><div class="settings-signin-actions"><button type="button" class="btn primary" data-account-action="open">登录</button><button type="button" class="btn" data-account-action="register">注册账号</button>${demo ? "" : '<a class="btn quiet" href="/?demo=1">先看示例 ↗</a>'}</div></div></section>`;
  }
  const teachingCopy = teaching === true ? "已连接，课程作业与通知会自动同步" : teaching === false ? "尚未连接，连接后自动获取课程作业与通知" : "管理教学网账号与同步频率";
  const sources = [
    row({ icon, name: "import", title: "教学网同步", copy: teachingCopy, action: 'data-nav="teaching"', label: teaching === false ? "去连接" : "管理" }),
    row({ icon, name: "settings", title: "教学网账号", copy: "修改或移除用于获取课程作业与通知的账号", action: `data-import-action="credentials" aria-haspopup="dialog"${readingCredentials ? " disabled" : ""}`, label: readingCredentials ? "正在读取…" : "管理连接" }),
    row({ icon, name: "megaphone", title: "公开活动", copy: "获取学校公开讲座与活动，加入任务清单", action: 'data-nav="public"', label: "打开" }),
    row({ icon, name: "mail", title: "邮箱", copy: "绑定邮箱后，每小时自动从新邮件中提取任务与通知", action: 'data-nav="mail"', label: "管理" }),
    row({ icon, name: "tasks", title: "导入记录", copy: "教学网、邮箱、文本与文件和公开活动的每次导入结果", action: 'data-nav="history"', label: "查看" }),
  ].join("");
  const study = [
    row({ icon, name: "chart", title: "周回顾", copy: "看看每周完成了什么、哪些还逾期，以及各门课花了多少时间", action: 'data-nav="review"', label: "查看" }),
    row({ icon, name: "bell", title: "作业提醒", copy: "截止前通过系统通知提醒，关闭网页也能收到", action: 'data-account-action="system-push" aria-haspopup="dialog"', label: "设置提醒" }),
    row({ icon, name: "clock", title: "学习时间", copy: "设置你通常可以学习的日子和时段，「安排学习」只会在这些时间里排", action: 'data-action="open-study-availability" aria-haspopup="dialog"', label: "设置时间" }),
    completionPrompt ? row({ icon, name: "timer", title: "完成后记录用时", copy: completionPrompt.error && !completionPrompt.loaded ? "暂时无法读取这项设置，请稍后重试" : completionPrompt.enabled ? "已开启：完成任务后问一句大概用了多久，用于周回顾和以后的用时估算" : "完成任务后问一句大概用了多久，用于周回顾和以后的用时估算", action: `data-action="completion-ask-toggle" aria-pressed="${completionPrompt.enabled}"${completionPrompt.busy || (!completionPrompt.loaded && !completionPrompt.error) ? " disabled" : ""}`, label: completionPrompt.busy ? "保存中…" : !completionPrompt.loaded && !completionPrompt.error ? "读取中…" : completionPrompt.enabled ? "关闭" : "开启" }) : "",
    row({ icon, name: "calendar", title: "手机日历", copy: "把截止日期同步到手机或电脑的系统日历；学习安排可另外选择", action: 'data-account-action="phone-open" aria-haspopup="dialog"', label: "连接" }),
    row({ icon, name: "grid", title: "课表", copy: "上传教务系统导出的 XLS，课程与考试显示在日历中", action: 'data-timetable-open aria-haspopup="dialog"', label: "导入课表" }),
  ].join("");
  const data = [
    row({ icon, name: "import", title: "下载备份", copy: "把全部任务、通知、步骤、学习安排和课表保存成一个文件，请私下保管", action: 'data-action="backup-export"', label: "下载" }),
    row({ icon, name: "tasks", title: "从备份恢复", copy: "只添加还没有的内容，不会改动或删除现有任务", action: 'data-action="backup-import" aria-haspopup="dialog"', label: "选择文件" }),
  ].join("");
  const guide = row({ icon, name: "info", title: "开始使用引导", copy: "重新显示任务页顶部的「开始使用」清单", action: 'data-action="guide-reset"', label: "重新查看" });
  const extra = tools();
  const box = feedback();
  return `<section class="settings-page">${heading({ title: "设置" })}<div class="settings-layout">
    <section class="settings-section" aria-labelledby="settings-account"><h2 id="settings-account">账号</h2>${profile()}</section>
    <section class="settings-section" aria-labelledby="settings-sources"><h2 id="settings-sources">数据来源</h2>${sources}</section>
    <section class="settings-section" aria-labelledby="settings-study"><h2 id="settings-study">提醒与学习</h2>${study}</section>
    <section class="settings-section" aria-labelledby="settings-data"><h2 id="settings-data">数据与备份</h2>${data}</section>
    <section class="settings-section" aria-labelledby="settings-help"><h2 id="settings-help">帮助</h2>${guide}${box ? `<details class="settings-feedback"${feedbackOpen ? " open" : ""}><summary><span class="settings-row-icon" aria-hidden="true">${icon("megaphone")}</span><span class="settings-row-copy"><strong>反馈建议</strong><span>告诉我们哪里可以改进</span></span>${icon("chevron")}</summary>${box}</details>` : ""}</section>
    ${extra ? `<section class="settings-section settings-tools">${extra}</section>` : ""}
    <div class="settings-footer"><button type="button" class="btn quiet" data-account-action="logout" ${accountBusy ? "disabled" : ""}>${icon("logout")}${signingOut ? "正在退出…" : "退出登录"}</button></div>
  </div></section>`;
}
