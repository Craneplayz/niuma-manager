// Tours shown after a "开始使用" step is done: they walk the real path to that
// feature's entry, so the user can find it again later. Each tour starts from
// wherever the user is and asks them to press the entry themself.

const settingsEntry = mobile => (mobile ? '.tab-bar [data-nav="settings"]' : ".sidebar .account-entry");
const settingsRow = control => `.settings-page .settings-row:has(${control})`;

function openSettings(mobile, title, body) {
  return {
    target: () => settingsEntry(mobile), kind: "click", title,
    body: `${body}${mobile ? "点一下右下角的「我的」试试。" : "点一下左下角你的头像试试。"}`,
  };
}

export const GUIDE_TOURS = ["teaching", "mail", "task", "reminder"];

export function guideTour(key, { mobile = false } = {}) {
  if (key === "teaching") return [
    openSettings(mobile, "以后去哪儿找教学网？", "教学网的连接和同步都收在「设置」里。"),
    { target: () => settingsRow('[data-nav="teaching"]'), kind: "next", title: "教学网同步",
      body: "在这里查看最近一次同步结果、立即同步，或者调整自动同步。" },
    { target: () => settingsRow('[data-import-action="credentials"]'), kind: "done", title: "教学网账号",
      body: "改了密码或想换账号，点这里的「管理连接」就行。" },
  ];
  if (key === "mail") return [
    openSettings(mobile, "以后去哪儿管理邮箱？", "绑定的邮箱也收在「设置」里。"),
    { target: () => settingsRow('[data-nav="mail"]'), kind: "done", title: "邮箱",
      body: "在这里查看每个邮箱的检查状态、修改要识别的邮件类别、更新授权码或解绑。邮件里 AI 拿不准的事项会带「待核对」标签，有用就点一下标签保留，没用直接删除。" },
  ];
  if (key === "task") return [
    { target: () => (mobile ? ".tab-bar .tab-add" : ".sidebar .sidebar-add"), kind: "click", title: "以后从这里添加任务",
      body: `${mobile ? "底部中间的加号" : "左上角的「添加任务」"}随时都在。写一句话就行，也可以粘贴通知或拖入文件，日期会自动识别。`,
      hint: "点一下试试" },
  ];
  if (key === "reminder") return [
    openSettings(mobile, "提醒设置在哪儿？", "以后想修改或关闭作业提醒，都在「设置」里。"),
    { target: () => settingsRow('[data-account-action="system-push"]'), kind: "done", title: "作业提醒",
      body: "点「设置提醒」可以调整提醒时间、查看已连接的设备，或者关闭提醒。" },
  ];
  return [];
}
