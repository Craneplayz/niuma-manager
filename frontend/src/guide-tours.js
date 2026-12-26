// Tours shown after a "开始使用" step is done: they walk the real path to that
// feature's entry, so the user can find it again later. Each tour starts from
// wherever the user is and asks them to press the entry themself.

const settingsEntry = mobile => (mobile ? '.tab-bar [data-nav="settings"]' : ".sidebar .account-entry");
const settingsRow = control => `.settings-page .settings-row:has(${control})`;

function openSettings(mobile, title, body) {
  return {
    target: () => settingsEntry(mobile), kind: "click", responsive: true, title,
    body: `${body}${mobile ? "点一下右下角的「我的」试试。" : "点一下左下角你的头像试试。"}`,
  };
}

export const GUIDE_TOURS = ["teaching", "mail", "task", "reminder"];

export function guideTour(key, { mobile = false, setup = null } = {}) {
  // Right after the account is saved the service is not running yet: first
  // help start it on the page the user is on, then show where it lives.
  if (key === "teaching" && setup) return [
    { target: () => ".teaching-controls", kind: "click", until: setup.started, title: "最后一步：开启同步",
      // The schedule can be saved even when the initial run fails. Leave the
      // error visible instead of inviting the user to disable their schedule.
      cancelWhen: controls => controls?.querySelector('[data-sync-intent="stop"]:enabled'),
      body: "先选同步频率：「单次」只读取这一次；选「每天」等频率会在后台定时同步，需要勾选下面的同意。选好后点旁边的按钮开启。",
      hint: "开启后自动进入下一步" },
    { target: () => ".teaching-source", kind: "next", title: "同步已开启",
      body: "正在读取教学网的课程作业和通知，识别出的任务会自动出现在清单里，不用守在这个页面。" },
    ...guideTour("teaching", { mobile }),
  ];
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
      body: "在这里查看每个邮箱的检查状态、调整识别偏好、更新授权码或解绑。邮件里 AI 拿不准的事项会带「待核对」标签，有用就点一下标签保留，没用直接删除。" },
  ];
  if (key === "task") return [
    { target: () => (mobile ? ".tab-bar .tab-add" : ".sidebar .sidebar-add"), kind: "click", responsive: true, title: "以后从这里添加任务",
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
