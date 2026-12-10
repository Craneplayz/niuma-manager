// "开始使用" checklist. New accounts see large cards in place of the empty list;
// once tasks exist it folds into one line above the list until every step is
// done or the user closes it. Steps are data so later features (task
// scheduling, task breakdown) can join the list without touching the layout.
const STEPS = [
  { key: "teaching", icon: "import", title: "连接教学网", copy: "填写教学网账号，课程作业与通知会自动同步进清单", action: 'data-action="guide-teaching"', cta: "去连接", doneCta: "管理连接" },
  { key: "mail", icon: "mail", title: "绑定邮箱", copy: "邮件里的作业、讲座和通知每小时自动整理进清单，先用最近 30 封试试效果", action: 'data-action="guide-mail"', doneAction: 'data-nav="mail"', cta: "去绑定", doneCta: "管理邮箱" },
  { key: "task", icon: "plus", title: "试着添加一个任务", copy: "示例已经写好，提交一下就能看到效果，也可以改成自己的事", action: 'data-action="guide-task"', doneAction: 'data-action="task-new"', cta: "试一试", doneCta: "再添加一个" },
  { key: "reminder", icon: "bell", title: "开启作业提醒", copy: "截止前通过系统通知提醒你，关闭网页也能收到", action: 'data-account-action="system-push" aria-haspopup="dialog"', cta: "去开启", doneCta: "管理提醒" },
];

// Pre-filled into the quick entry when the user opens the "task" step, so a
// first try is one click. A relative date shows the deadline recognition.
export const GUIDE_TASK_EXAMPLE = "今天只做简单尝试，明天早晨8点我想仔细瞅瞅这个牛马管理器究竟有什么厉害的功能";

// The "task" step counts only a task the user entered themself: teaching-web
// or public-source sync filling the list must not tick it.
const MANUAL_SOURCES = new Set(["", "手动添加", "一句话添加"]);
export const manualTask = task => MANUAL_SOURCES.has(task.source || "");

const storageKey = userId => `niuma.guide.v1:${userId}`;
export function readGuide(userId) {
  try { return { dismissed: false, finished: false, ...JSON.parse(localStorage.getItem(storageKey(userId)) || "{}") }; }
  catch { return { dismissed: false, finished: false }; }
}
export function writeGuide(userId, value) {
  try { localStorage.setItem(storageKey(userId), JSON.stringify(value)); } catch {}
}

export async function reminderEnabled(env = globalThis) {
  try {
    if (env.Notification?.permission !== "granted" || !env.navigator?.serviceWorker) return false;
    const registration = await env.navigator.serviceWorker.getRegistration();
    return Boolean(await registration?.pushManager?.getSubscription());
  } catch { return false; }
}

// A finished step keeps a way back to its tour, so "where was that?" has an answer.
function card(step, done, icon) {
  const where = done ? `<button type="button" class="guide-where" data-action="guide-tour" data-tour="${step.key}" aria-label="${step.title}：入口在哪">入口在哪？</button>` : "";
  return `<li class="guide-step${done ? " is-done" : ""}"><button type="button" class="guide-card" ${done && step.doneAction || step.action}><span class="guide-icon" aria-hidden="true">${icon(done ? "check" : step.icon)}</span><span class="guide-copy"><strong>${step.title}</strong><span>${done ? "已完成" : step.copy}</span></span><span class="guide-cta">${done ? step.doneCta : step.cta}</span></button>${where}</li>`;
}

// status: { teaching, mail, task, reminder } booleans (null while unknown, treated as not done).
export function renderGuide({ status, mode, expanded = false, mobile = false, mascot = "", escapeHtml: esc, icon }) {
  const done = STEPS.filter(step => status[step.key] === true).length;
  const cards = `<ol class="guide-steps">${STEPS.map(step => card(step, status[step.key] === true, icon)).join("")}</ol>`;
  const settingsHint = mobile ? "右下角「我的」" : "左下角的账号与设置";
  if (mode === "finished") {
    return `<section class="guide guide-finished" role="status"><span class="guide-icon" aria-hidden="true">${icon("check")}</span><p><strong>都设置好了。</strong>以后想修改教学网、邮箱、提醒或学习时间，都可以在${settingsHint}里找到。</p><button type="button" class="btn quiet" data-action="guide-close">知道了</button></section>`;
  }
  if (mode === "full") {
    return `<section class="guide guide-full" aria-labelledby="guide-title">${mascot ? `<img class="onboarding-mascot" src="${esc(mascot)}" width="156" height="84" alt="" aria-hidden="true" decoding="async">` : ""}<h2 id="guide-title">当前还没有任务</h2><p class="guide-lead">试试下面几件事，让牛马管理器帮你盯住截止日期：</p>${cards}<p class="guide-foot">这些设置以后都可以在${settingsHint}里修改。</p></section>`;
  }
  return `<section class="guide guide-compact${expanded ? " is-open" : ""}" aria-label="开始使用"><div class="guide-bar"><button type="button" class="guide-toggle" data-action="guide-toggle" aria-expanded="${expanded}">${icon("chevron")}<strong>开始使用</strong><span class="guide-progress"><span style="--guide-done:${done / STEPS.length}"></span></span><span class="guide-count">${done}/${STEPS.length}</span></button><button type="button" class="icon-button" data-action="guide-close" aria-label="关闭开始使用">${icon("close")}</button></div>${expanded ? cards : ""}</section>`;
}

export const guideComplete = status => STEPS.every(step => status[step.key] === true);
