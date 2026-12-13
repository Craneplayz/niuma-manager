import { test as base, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createInterface } from "node:readline";
import { delimiter, join, resolve } from "node:path";

// Run the app's actual authenticated HTTP routes on a temporary two-account
// workspace. Only the Tencent transport is simulated. No public service is called.
const fixture = String.raw`
import json, sys, time
# Keep threaded API logs out of the line-delimited fixture responses.
responses, sys.stdout = sys.stdout, sys.stderr
from datetime import datetime, timedelta
from unittest.mock import patch
import app
from butler import events, ilink, store, weixin
from test_event_publication import PublicationTests

def emit(value):
    print('BUTLER ' + json.dumps(value), file=responses, flush=True)

case=PublicationTests()
case.setUp()
# server_close must join the HTTP handlers still recording the last response.
case.server.daemon_threads = False
try:
    now=datetime.now(store.TZ)
    day=(now+timedelta(days=2)).date().isoformat()
    case.put([dict(case.task,id=key,title='第六次作业',course=label,
                   due=dict(date=day,precision='datetime',time='19:00'))
              for key,label in (('math','线代'),('cs','数算'))])
    emit([case.url[:-4],app.runtime_environment.cookie_name()])
    fake=dict(status='confirmed',ilink_user_id='peer',ilink_bot_id='bot',bot_token='fixture',baseurl=ilink.BASE)
    with patch.object(ilink,'start',return_value={'qrcode':'local','qrcode_img_content':'https://example.invalid/local'}), \
         patch.object(ilink,'poll',return_value=fake),patch.object(ilink,'send') as send, \
         patch.object(ilink,'updates') as updates:
        send.side_effect=lambda *args: dict(ret=0,message_id=2**63+send.call_count)
        for index,line in enumerate(sys.stdin,1):
            request=json.loads(line)
            if request=='prepareLogin':
                import secrets
                password=secrets.token_urlsafe(18)
                with app.connection() as db:
                    db.execute("UPDATE users SET hash=? WHERE id='alice'",(app.password_hash(password,'00'*16),))
                emit(password)
            elif request=='history':
                with app.connection() as db:
                    for key,account in [('old','ma_old'),('new','ma_new')]:
                        db.execute("INSERT INTO mail_import_runs VALUES(?,?,?,?,?,?,?,0)",
                            ('alice','trial:'+key,account,'a@example.test','trial',
                             '2026-12-0'+('1' if key=='old' else '2')+'T08:00:00Z',int(key=='old')))
                    db.execute("INSERT INTO public_import_history VALUES(?,?,?,?,?)",
                        ('alice','pi_demo','2026-12-01T08:15:00Z','公开讲座',
                        json.dumps([dict(task_id='gone',title='天文系公开课')])))
                emit(True)
            elif request=='xls':
                from test_timetable import xls
                emit(xls())
            elif request=='earlyClass':
                from test_butler import ROOT
                table=json.loads((ROOT/'contracts/timetable/examples.json').read_text())['value'][0]
                date=now.date()+timedelta(days=2)
                lesson=dict(table["meetings"][0],weekday=date.isoweekday())
                table.update(firstMonday=(date-timedelta(days=date.weekday())).isoformat(),
                             lastDate=(date+timedelta(days=14)).isoformat(),meetings=[lesson])
                with app.connection() as db:
                    db.execute("INSERT OR REPLACE INTO workspace VALUES(?,?,?,1)",("alice","timetable",store.encode([table])))
                emit(date.isoformat())
            elif request=='tables':
                import timetable
                with app.connection() as db:
                    emit(timetable.read(db,'alice')['value'])
            elif request=='state':
                with app.connection() as db:
                    emit({'tasks':store.workspace(db,'alice','tasks',[])[0],
                          'feedback':store.workspace(db,'alice','feedback',[])[0],
                          'state':store.read_state(db,'alice')})
            elif request=="deliver":
                while weixin.deliver(app.DB,app.ApiError):
                    pass
                emit([call.args[2] for call in send.call_args_list])
            elif request in ('tick','now'):
                future=datetime.now(store.TZ)
                if request=='tick':
                    future+=timedelta(hours=1,minutes=1)
                with patch.object(time,'time',return_value=future.timestamp()):
                    with app.connection() as db:
                        events.tick(db,'alice',now=future,force=True)
                    while weixin.deliver(app.DB,app.ApiError):
                        pass
                emit([call.args[2] for call in send.call_args_list])
            else:
                with app.connection() as db:
                    key=db.execute("SELECT binding FROM butler_wechat WHERE user_id='alice'").fetchone()[0]
                part=dict(type=1,text_item=dict(text=request['chat']))
                if 'replyTo' in request:
                    part['ref_msg']=dict(svr_id=str(2**63+request['replyTo']))
                updates.return_value={'msgs':[dict(message_id=index,message_type=1,message_state=2,
                    from_user_id='peer',to_user_id='bot',create_time_ms=int(time.time()*1000),
                    item_list=[part])]}
                weixin.receive(app.DB,'alice',key,app.ApiError)
                while weixin.deliver(app.DB,app.ApiError):
                    pass
                emit(send.call_args.args[2])
finally:
    case.tearDown()
`;

const test = base.extend({
  student: async ({ page, context, baseURL }, use) => {
    const root = resolve("..");
    const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !/^(NIUMA_|DDL_|VITE_|WECHAT_)/.test(key)));
    Object.assign(env, { PYTHONPATH: [root, join(root, "server")].join(delimiter), NIUMA_ALLOWED_ORIGINS: baseURL,
      NIUMA_BUTLER_MODEL: "0", NIUMA_ENABLE_BUTLER: "1", NIUMA_BUTLER_WEIXIN: "1", NIUMA_ENABLE_MANUAL_MATERIALS: "1" });
    const child = spawn(process.env.NIUMA_TEST_PYTHON || "python3", ["-u", "-c", fixture], { cwd: root, env });
    const exited = once(child, "exit");
    let errors = "";
    child.stderr.on("data", chunk => { errors += chunk; });
    const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
    const command = async value => {
      if (value !== undefined) child.stdin.write(JSON.stringify(value) + "\n");
      for (;;) {
        const row = await lines.next();
        if (row.done) throw new Error("Fixture exited. " + errors);
        if (row.value.startsWith("BUTLER ")) return JSON.parse(row.value.slice(7));
      }
    };
    try {
      const [origin, name] = await command();
      const login = value => context.addCookies([{ name, value, url: baseURL }]);
      await login("alice");
      const target = route => {
        const { pathname, search } = new URL(route.request().url());
        return origin + pathname + search;
      };
      await context.route("**/api/**", route => route.continue({ url: target(route) }));
      await page.addInitScript(() => {
        window.expressions = [];
        window.receipts = {};
        document.addEventListener("niuma:butler-expression", ({ detail }) => {
          window.expressions.push(detail.action);
          if (detail.messageId) window.receipts[detail.messageId] = detail.facts;
        }, true);
      });
      await page.goto("/");
      const ui = page.locator("#niuma-butler");
      const entry = ui.locator(".nm-launch");
      const input = ui.getByRole("textbox", { name: "给牛马管家发消息" });
      const last = ui.locator("article").last();
      const say = async text => {
        await input.fill(text);
        const result = page.waitForResponse(r => r.url().endsWith("/api/butler/turn"));
        await ui.locator(".nm-send").click();
        const response = await result;
        expect(response.status()).toBe(200);
        const message = (await response.json()).messages.at(-1);
        await expect(ui.locator("#nm-msg-" + message.id)).toBeAttached();
        return message;
      };
      await expect(entry).toBeVisible();
      await use({ command, target, login, ui, entry, input, last, say });
    } finally {
      child.stdin.end();
      const [code] = await exited;
      expect(code, errors).toBe(0);
    }
  },
});

test("import receipts and Weixin links open just the named run, including an unbound mailbox", async ({ page, student }) => {
  const { command, entry, say, last } = student;
  await command("history");
  await entry.click();
  const results = await say("查看邮箱导入记录");
  expect(results.links[0].record).toBe("trial:new");
  const second = await say("看看第2条");
  expect(second.links[0]).toMatchObject({ focus: "mail", record: "trial:old" });
  await last.locator('[data-nm-link="history"]').click();
  const row = page.locator("#history-target");
  await expect(row).toBeInViewport();
  await expect(row).toHaveAttribute("data-history-entry", "trial:old");
  await expect(page.locator('[data-history-group="mail:ma_old"]')).toHaveAttribute("open", "");
  await page.goto("/?butler=history&focus=public&record=pi_demo");
  await expect(row).toBeInViewport();
  await expect(row).toHaveAttribute("data-history-entry", "pi_demo");
  await expect(row).toContainText("天文系公开课");
  expect(new URL(page.url()).searchParams.has("record")).toBe(false);
  await page.goto("/?butler=history&focus=mail&record=trial%3Agone");
  await expect(page.getByText(/这次导入记录已无法查看/)).toBeVisible();
  await expect(row).toHaveCount(0);
});

test("the fixed launcher opens on every screen, a task is persisted, moved and undone", async ({ page, student }, info) => {
  const { command, ui, entry, last, say, input } = student;
  await entry.click();
  await expect(input).toBeEnabled();
  await expect(ui.getByRole("dialog")).toBeInViewport();
  const created = await say("新建任务《准备物理报告》，明晚九点截止");
  expect(created.gesture).toBe("write");
  const id = created.items[0].id;
  const inStore = async () => (await command("state")).tasks.find(t => t.id === id);
  const before = await inStore();
  expect(before.due.time).toBe("21:00");
  await expect(page.locator('#app [data-task-id="' + id + '"]')).toBeAttached();
  const changed = await say("把它改到后天晚上八点半");
  expect(changed.gesture).toBe("calendar");
  await expect(last.locator(".nm-text .nm-date")).toHaveCount(2);
  if (page.viewportSize().width >= 1260) {
    const panel = await ui.getByRole("dialog").boundingBox();
    const task = await page.locator('#app [data-task-id="' + id + '"]').first().boundingBox();
    expect(panel.x + panel.width).toBeLessThanOrEqual(task.x);
  }
  await expect(last).toContainText("20:30");
  expect((await inStore()).due.time).toBe("20:30");
  await last.locator("[data-nm-undo]").click();
  await expect(last).toContainText("已撤回");
  expect(await inStore()).toEqual(before);
  await say("把第六次作业勾掉");
  await expect(last.locator("[data-nm-item]")).toHaveCount(2);
  await expect(last).toContainText("线代");
  await expect(last).toContainText("数算");
  await page.screenshot({ path: info.outputPath("choose.png"), animations: "disabled" });
  await last.locator("[data-nm-say='第1项']").click();
  await expect(last).toContainText("已将");
  expect((await command("state")).tasks.filter(t => t.status === "completed")).toHaveLength(1);
  expect(await page.evaluate(() => document.querySelector(".nm-panel").scrollWidth <= document.querySelector(".nm-panel").clientWidth)).toBeTruthy();
  expect(await page.evaluate(() => window.expressions)).toEqual(expect.arrayContaining([
    "listen", "think", "write", "calendar", "undo", "compare", "celebrate",
  ]));
  await page.keyboard.press("Escape");
  await expect(entry).toBeVisible();
  await page.reload();
  await entry.click();
  await expect(last).toContainText("已将");
  await say("打开日历");
  await expect(page).toHaveURL(/view=calendar/);
  await expect(entry).toBeVisible();
  await entry.click();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  await say("帮我修改密码");
  await expect(page.locator("[data-account-form=password]")).toBeVisible();
});

test("Weixin and web can return to different older cards without borrowing the latest task", async ({ page, student }, info) => {
  const { command, ui, entry, say, last } = student;
  await entry.click();
  await ui.getByRole("button", { name: "管家设置" }).click();
  await ui.locator('[data-nm="wechat"]').click();
  await ui.locator('[data-nm="pair"]').click();
  await expect(ui.locator(".nm-wechat h3")).toHaveText("已连接");
  await ui.locator(".nm-back").click();
  await ui.locator(".nm-back").click();
  expect(await command({ chat: "查看线代的任务" })).toContain("线代");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(last).toContainText("线代");
  const source = await say("查看数算的任务");
  expect(await command({ chat: "把它勾掉", replyTo: 1 })).toContain("标为完成");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(last).toContainText("标为完成");
  await expect(ui.locator(".nm-reference").last()).toContainText("线代");
  const tasks = (await command("state")).tasks;
  expect(tasks.find(t => t.id === "math").status).toBe("completed");
  expect(tasks.find(t => t.id === "cs").status).toBe("not_started");
  const cite = ui.locator('[data-nm-reply="' + source.id + '"]');
  await cite.click();
  await expect(ui.locator(".nm-replying")).toContainText("数算");
  await expect(ui.locator("[data-nm=file]")).toBeDisabled();
  await ui.getByRole("button", { name: "取消引用" }).click();
  await expect(ui.locator(".nm-replying")).toBeHidden();
  await cite.click();
  await page.screenshot({ path: info.outputPath("quoting.png"), animations: "disabled" });
  const result = await say("那就往后推一天吧");
  expect(result.items.map(t => t.id)).toEqual(["cs"]);
  expect(result.items[0].date).not.toBe(source.items[0].date);
  await expect(ui.locator(".nm-replying")).toBeHidden();
  const jump = ui.locator('[data-nm-jump="' + source.id + '"]');
  await expect(jump).toContainText("数算");
  await page.screenshot({ path: info.outputPath("quoted.png"), animations: "disabled" });
  await jump.click();
  await expect(cite).toBeFocused();
  expect((await command("state")).tasks.find(t => t.id === "math")).toEqual(tasks.find(t => t.id === "math"));
});

test("an early class, a time change and a spoken undo refer to the same receipt on both channels", async ({ page, student }) => {
  const { command, ui, entry, last, say } = student;
  const date = await command("earlyClass");
  await entry.click();
  await ui.getByRole("button", { name: "管家设置" }).click();
  await ui.locator('[data-nm="wechat"]').click();
  await ui.locator('[data-nm="pair"]').click();
  await expect(ui.locator(".nm-wechat h3")).toHaveText("已连接");
  await ui.locator(".nm-back").click();
  await ui.locator(".nm-back").click();
  const receive = async (chat, expected) => {
    const result = await command({ chat });
    expect(result).toContain(expected);
    const latest = (await command("state")).state.messages.at(-1);
    expect(latest.channel).toBe("wechat");
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await expect(last).toHaveAttribute("id", "nm-msg-" + latest.id);
    await expect(last).toContainText(expected);
    return latest;
  };
  const fact = id => page.evaluate(key => window.receipts[key], id);
  const rules = async () => (await command("state")).state.rules;
  await say(date + "早八前20分钟提醒我带卡");
  const lesson = await say(date + "早八是什么课");
  await expect.poll(() => fact(lesson.id)).toEqual({ clock: "08:00", lesson: "start" });
  const reminder = await receive("早八前二十分钟叫我带书。", "07:40");
  expect(reminder.reminderLabel).toContain("带书");
  const initial = await rules();
  expect(initial).toHaveLength(2);
  const moved = await say("把刚才的提醒改到七点十分");
  await expect.poll(() => fact(moved.id)).toEqual({ clock: "07:10" });
  const after = await rules();
  expect(after.some(r => r.label.includes("07:40") && r.label.includes("带卡"))).toBeTruthy();
  expect(after.some(r => r.label.includes("07:10") && r.label.includes("带书"))).toBeTruthy();
  const undo = await receive("撤回刚才那次改时间。", "07:40");
  expect(undo.gesture).toBe("undo");
  await expect.poll(() => fact(undo.id)).toEqual({ clock: "07:40" });
  expect(await rules()).toEqual(initial);
  await say("撤回？");
  expect(await rules()).toEqual(initial);
  const started = await say("学不进去，先专注十分钟吧。");
  await expect.poll(() => fact(started.id)).toEqual({ minutes: 10 });
  await receive("结束专注", "结束");
  expect(await rules()).toEqual(initial);
});

test("quoting an earlier reminder changes only that time and undo reactivates its receipt", async ({ page, student }) => {
  const { ui, entry, say, last } = student;
  await entry.click();
  const first = await say("明天早上七点提醒我带书");
  const second = await say("明天早上七点提醒我带卡");
  const cite = ui.locator('[data-nm-reply="' + first.id + '"]');
  await cite.click();
  const draft = ui.locator(".nm-replying span");
  await expect(draft).toContainText("07:00 · 带书");
  expect(await draft.evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBeTruthy();
  const updated = await say("改到七点半");
  await expect(ui.locator('[data-nm-jump="' + first.id + '"]')).toContainText("07:00 · 带书");
  await ui.locator('[data-nm-reply="' + updated.id + '"]').click();
  await expect(draft).toContainText("07:30 · 带书");
  await ui.getByRole("button", { name: "取消引用" }).click();
  await ui.locator('[data-nm-reply="' + second.id + '"]').click();
  await expect(draft).toContainText("07:00 · 带卡");
  await ui.getByRole("button", { name: "取消引用" }).click();
  expect(updated.reminderTime).toBe("07:30");
  await expect(cite).toHaveCount(0);
  await expect(ui.locator('[data-nm-reply="' + second.id + '"]')).toBeVisible();
  const rules = () => page.evaluate(async () => (await (await fetch("/api/butler")).json()).rules);
  const current = await rules();
  expect(current).toHaveLength(2);
  expect(current.some(r => r.label.includes("07:30") && r.label.includes("带书"))).toBeTruthy();
  await ui.locator('[data-nm-undo="' + updated.id + '"]').click();
  await expect(last).toContainText("恢复到");
  await expect(cite).toBeVisible();
  await expect.poll(() => page.evaluate(() => Object.values(window.receipts).at(-1)?.clock)).toBe("07:00");
  const restored = await rules();
  expect(restored).toHaveLength(2);
  expect(restored.every(r => !r.label.includes("07:30"))).toBeTruthy();
  expect(restored.some(r => r.label.includes("带卡"))).toBeTruthy();
});

test("one Weixin observation schedule has three times and undo only cancels future reminders", async ({ page, student }) => {
  const { command, ui, entry, last, say } = student;
  await entry.click();
  await ui.getByRole("button", { name: "管家设置" }).click();
  await ui.locator('[data-nm="wechat"]').click();
  await ui.locator('[data-nm="pair"]').click();
  await expect(ui.locator(".nm-wechat h3")).toHaveText("已连接");
  await ui.locator(".nm-back").click();
  await ui.locator(".nm-back").click();
  const proposed = await say("1 小时、25 小时、73 小时后分别提醒我核对微信消息");
  expect(proposed.kind).toBe("ask");
  await expect(last.locator(".nm-details p")).toHaveCount(3);
  expect((await command("state")).state.rules).toHaveLength(0);
  const saved = await say("确认");
  expect(saved.details).toEqual(proposed.details);
  expect(saved.reminderTime).toBeUndefined();
  expect((await command("state")).state.rules).toHaveLength(3);
  const sent = await command("tick");
  expect(sent).toContain("第 1/3 次提醒 · 到时间了，核对微信消息。");
  expect((await command("state")).state.rules).toHaveLength(2);
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(ui.locator("article").filter({ hasText: "第 1/3 次提醒" })).toContainText("微信已接受");
  await ui.locator("#nm-msg-" + saved.id + " [data-nm-undo]").click();
  await expect(last).toContainText("已撤回剩余的 2 次提醒");
  expect((await command("state")).state.rules).toHaveLength(0);
});

test("a follow-up reminder is attached to one task and reads its own confirmed time", async ({ page, student }) => {
  const { command, entry, say, last } = student;
  await entry.click();
  const original = await command("state");
  const first = await say("查看线代的任务");
  const nudge = await say("明天晚上八点半再提醒我");
  expect(nudge.items.map(t => t.id)).toEqual(first.items.map(t => t.id));
  expect(nudge.reminderTime).toBe("20:30");
  expect(await page.evaluate(id => window.receipts[id], nudge.id)).toEqual({ clock: "20:30" });
  expect((await command("state")).tasks).toEqual(original.tasks);
  await last.locator("[data-nm-undo]").click();
  await expect(last).toContainText("已撤回");
  expect((await command("state")).state.rules).toEqual(original.state.rules);
  const later = await say("半小时后再提醒我");
  expect(later.kind).toBe("done");
  await say("查看数算的任务");
  await command("tick");
  const current = await command("state");
  const alert = current.state.messages.filter(m => m.kind === "event" && m.gesture === "remind").at(-1);
  expect(alert.items.map(t => t.id)).toEqual(["math"]);
  expect(current.state.messages.find(m => m.id === later.id).undo).toBeFalsy();
  expect(current.state.rules).toEqual(original.state.rules);
});

test("Weixin replies resolve a web clarification, update the list, and deliver a scheduled reminder", async ({ page, student }, info) => {
  const { command, ui, entry, last, say, input } = student;
  await entry.click();
  await ui.getByRole("button", { name: "管家设置" }).click();
  await ui.locator('[data-nm="wechat"]').click();
  await ui.locator('[data-nm="pair"]').click();
  await expect(ui.locator(".nm-wechat h3")).toHaveText("已连接");
  expect(await command("deliver")).toEqual([]);
  await ui.getByRole("button", { name: "发一条微信测试消息" }).click();
  await expect(ui.locator(".nm-probe")).toContainText("等待微信接受");
  await expect(ui.locator("[data-nm=probe]")).toBeDisabled();
  const tests = await command("deliver");
  expect(tests).toHaveLength(1);
  expect(tests[0]).toContain("微信直聊测试");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(ui.locator(".nm-probe")).toContainText("微信已接受测试消息，请核对手机和电脑");
  await ui.locator(".nm-back").click();
  await ui.locator("[data-nm=memory]").click();
  await ui.locator('[name="address"]').fill("小余");
  await ui.getByRole("button", { name: "保存设置" }).click();
  await expect(last).toContainText("小余");
  await say("把第六次作业勾掉");
  await input.fill("把它删掉");
  const direct = await command({ chat: "线代的" });
  expect(direct).toContain("小余");
  expect(direct).toContain("撤回");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(last).toContainText("已将");
  await expect(last).toContainText("微信");
  await expect(page.locator('#app [data-task-id="math"]')).toHaveCount(0);
  const prior = (await command("state")).state.cursor;
  await ui.locator(".nm-send").click();
  await expect(ui.getByRole("status")).toContainText("有新消息");
  await expect(input).toHaveValue("把它删掉");
  const held = await command("state");
  expect(held.state.cursor).toBe(prior);
  expect(held.tasks.some(t => t.recycleBin)).toBeFalsy();
  await input.clear();
  await last.locator("[data-nm-undo]").click();
  await expect(last).toContainText("已撤回");
  expect((await command("state")).tasks.every(t => t.status === "not_started")).toBeTruthy();
  const alarm = await say("一小时后提醒我复习听力");
  await ui.locator('[data-nm="close"]').click();
  const sent = await command("tick");
  expect(sent.some(text => text.includes("复习听力"))).toBeTruthy();
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(ui.locator(".nm-peek")).toContainText("复习听力");
  const fired = (await command("state")).state.messages.find(m => m.channel === "system" && m.text.includes("复习听力"));
  expect(fired.reminderTime).toBe(alarm.reminderTime);
  expect(await page.evaluate(id => window.receipts[id], fired.id)).toEqual({ clock: alarm.reminderTime });
  await ui.locator(".nm-peek [data-nm=chat]").click();
  await expect(last).toContainText("复习听力");
  await expect(last.locator(".nm-receipt")).toContainText("微信已接受");
  await expect(last).not.toContainText("已送达");
  await page.screenshot({ path: info.outputPath("proactive.png"), animations: "disabled" });
  await last.locator(".nm-receipt").click();
  await expect(ui.locator(".nm-delivery")).toContainText("微信接受发送");
  await expect(ui.locator(".nm-delivery")).not.toContainText("暂无");
  const alerts = ui.getByRole("region", { name: "最近主动提醒" });
  await expect(alerts).toContainText("复习听力");
  await expect(alerts).toContainText("距上次微信发言 1 小时");
  await expect(alerts).not.toContainText("微信直聊测试");
  await page.screenshot({ path: info.outputPath("connected.png"), animations: "disabled" });
  page.once("dialog", dialog => dialog.accept());
  await ui.locator('[data-nm="unlink"]').click();
  await expect(ui.locator(".nm-wechat h3")).toHaveText("未连接");
  await expect(alerts).toHaveCount(0);
});

test("web and Weixin select different proactive messages without muting direct replies", async ({ page, student }) => {
  const { command, ui, entry, last, say } = student;
  await entry.click();
  const settings = ui.getByRole("button", { name: "管家设置" });
  await settings.click();
  await ui.locator('[data-nm="wechat"]').click();
  await ui.locator('[data-nm="pair"]').click();
  await expect(ui.locator(".nm-wechat h3")).toHaveText("已连接");
  await ui.locator(".nm-back").click();
  const choices = ui.locator(".nm-forwarding");
  await choices.locator("summary").click();
  await expect(choices.getByRole("checkbox")).toHaveCount(6);
  await choices.getByRole("checkbox", { name: "自定义提醒" }).uncheck();
  await expect(ui.locator('[name="custom"]')).toBeChecked();
  expect(await choices.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
  await ui.getByRole("button", { name: "保存设置" }).click();
  await expect(last).toContainText("微信 · 自定义提醒");
  const before = (await command("state")).state.preferences;
  expect(before).toMatchObject({ custom: true, wechat: true, wechatCustom: false, wechatDeadline: true });
  const ask = await say("把我微信里的作业提醒关了，网页里照常提醒我");
  expect(ask.kind).toBe("ask");
  expect((await command("state")).state.preferences).toEqual(before);
  expect(await command({ chat: "确认" })).toContain("微信 · 临期提醒");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(last).toContainText("微信 · 临期提醒");
  await settings.click();
  await choices.locator("summary").click();
  await expect(choices.getByRole("checkbox", { name: "临期提醒" })).not.toBeChecked();
  await expect(ui.locator('[name="deadline"]')).toBeChecked();
  await ui.locator(".nm-back").click();
  await last.locator("[data-nm-undo]").click();
  await expect(last).toContainText("已恢复原来的设置");
  await expect(last).toContainText("微信 · 临期提醒");
  expect((await command("state")).state.preferences).toEqual(before);
  await say("一小时后提醒我带词典");
  const sent = await command("tick");
  expect(sent.some(text => text.includes("带词典"))).toBeFalsy();
  const events = (await command("state")).state.messages.filter(m => m.kind === "event" && m.text.includes("带词典"));
  expect(events).toHaveLength(1);
  expect(events[0].wechatDelivery).toBeUndefined();
});

test("a lost response can be retried once, and an account switch drops the entire conversation", async ({ page, student }) => {
  const { login, command, target, ui, entry, input, last } = student;
  await entry.click();
  const ids = [];
  await page.route("**/api/butler/turn", async route => {
    ids.push(route.request().postDataJSON().turnId);
    const response = await route.fetch({ url: target(route) });
    if (ids.length === 1) return route.abort("connectionreset");
    await route.fulfill({ response });
  });
  await input.fill("新建任务《网络重试验证》");
  await ui.locator(".nm-send").click();
  await expect(ui.locator(".nm-status")).toBeVisible();
  await expect(input).toHaveValue("新建任务《网络重试验证》");
  await ui.locator(".nm-send").click();
  await expect(last).toContainText("已记下");
  expect(ids).toHaveLength(2);
  expect(ids[0]).toEqual(ids[1]);
  expect((await command("state")).tasks.filter(t => t.title === "网络重试验证")).toHaveLength(1);
  await login("bob");
  await page.reload();
  await entry.click();
  await expect(input).toBeEnabled();
  await expect(ui.locator(".nm-welcome")).toBeVisible();
  await expect(ui).not.toContainText("网络重试验证");
  await expect(ui.locator("[data-nm-undo]")).toHaveCount(0);
});

test("an upload retry keeps the next draft separate and never repeats the file", async ({ page, student }) => {
  const { ui, entry, input, last, command, target } = student;
  const file = { name: "fixture.png", mimeType: "image/png", buffer: await page.screenshot({ clip: { x: 0, y: 0, width: 96, height: 96 } }) };
  await entry.click();
  await expect(input).toBeEnabled();
  let uploads = 0;
  page.on("request", r => { if (r.url().endsWith("/api/materials/assets")) uploads++; });
  const turns = [];
  let proceed;
  const pending = new Promise(resolve => { proceed = resolve; });
  await page.route("**/api/butler/turn", async route => {
    turns.push(route.request().postDataJSON());
    const response = await route.fetch({ url: target(route) });
    if (turns.length !== 1) return route.fulfill({ response });
    await pending;
    await route.abort("connectionreset");
  });
  await ui.locator(".nm-picker").setInputFiles(file);
  await input.fill("用这张图换头像");
  await ui.locator(".nm-send").click();
  await expect.poll(() => turns.length).toBe(1);
  await input.fill("查看明天的作业");
  proceed();
  const failed = ui.locator(".nm-failure");
  await expect(failed).toContainText("用这张图换头像");
  await expect(failed).toContainText("fixture.png");
  await expect(ui.locator(".nm-files button")).toHaveCount(0);
  await expect(input).toHaveValue("查看明天的作业");
  await failed.getByRole("button", { name: "重试上条" }).click();
  await expect(last).toContainText("设为牛马管理器头像吗");
  await expect(input).toHaveValue("查看明天的作业");
  expect(turns[1]).toEqual(turns[0]);
  expect(uploads).toBe(1);
  await ui.locator(".nm-send").click();
  await expect(ui.locator(".nm-status")).toContainText("有新消息");
  expect(turns).toHaveLength(2);
  // The outgoing draft already contains “明天”. Wait for the distinct
  // assistant response before asserting against the transcript or closing the API.
  const reply = page.waitForResponse(r => r.url().endsWith("/api/butler/turn"));
  await ui.locator(".nm-send").click();
  const result = await reply;
  expect(result.status()).toBe(200);
  const message = (await result.json()).messages.at(-1);
  expect(message.role).toBe("assistant");
  await expect(last).toHaveAttribute("id", "nm-msg-" + message.id);
  await expect(last).toContainText("明天");
  expect(uploads).toBe(1);
  expect(turns).toHaveLength(3);
  expect(turns[2].text).toBe("查看明天的作业");
  expect(turns[2]).not.toHaveProperty("files");
  expect((await command("state")).state.messages.filter(m => m.text.includes("附件"))).toHaveLength(1);
});

test("a portal XLS is previewed, corrected and saved without entering file recognition", async ({ page, student }) => {
  const { ui, entry, command, input, last, say } = student;
  await entry.click();
  await expect(input).toBeEnabled();
  const file = { name: "合成课表.xls", mimeType: "application/vnd.ms-excel", buffer: Buffer.from(await command("xls"), "base64") };
  const picker = ui.locator(".nm-picker");
  await picker.setInputFiles([file, { ...file, name: "另一份.xls" }]);
  await expect(ui.locator(".nm-status")).toContainText("单独发送");
  await expect(ui.locator(".nm-send")).toBeDisabled();
  await picker.setInputFiles(file);
  await ui.locator(".nm-send").click();
  await expect(last).toContainText("示例原理");
  expect(await command("tables")).toHaveLength(0);
  await say("第一条改成08:15到09:40");
  await expect(last).toContainText("08:15–09:40");
  await last.getByRole("button", { name: "确认" }).click();
  await expect(last).toContainText("加入日历");
  expect((await command("tables"))[0].meetings[0].startTime).toBe("08:15");
  await last.locator("[data-nm-undo]").click();
  await expect(last).toContainText("课表改动已撤回");
  expect(await command("tables")).toHaveLength(0);
  expect(await page.evaluate(() => document.querySelector(".nm-panel").scrollWidth <= document.querySelector(".nm-panel").clientWidth)).toBe(true);
});

test("quiet hours keep the reminder in the thread without a popup or an unread badge", async ({ student, page }) => {
  const { command, ui, entry, last, say, input } = student;
  await entry.click();
  await expect(input).toBeEnabled();
  await say("关闭每日开场");
  await say("关闭每日收尾");
  await say("一小时后提醒我去借书");
  await ui.getByRole("button", { name: "管家设置" }).click();
  const quiet = ui.locator('[name="quiet"]');
  await quiet.check();
  await ui.locator('[name="quietStart"]').fill("23:00");
  await ui.locator('[name="quietEnd"]').fill("23:00");
  await ui.getByRole("button", { name: "保存设置" }).click();
  await expect(ui.locator(".nm-status")).toContainText("不能相同");
  await ui.locator('[name="quietEnd"]').fill("07:30");
  await ui.getByRole("button", { name: "保存设置" }).click();
  await expect(last).toContainText("07:30");
  await say("接下来两小时别打扰我");
  await ui.locator("[data-nm=close]").click();
  expect(await command("tick")).toEqual([]);
  await page.reload();
  await expect(entry).toBeVisible();
  await expect(ui.locator(".nm-peek")).toBeHidden();
  await expect(entry.locator("i")).toBeHidden();
  await entry.click();
  await expect(last).toContainText("借书");
  await expect(last).toContainText("免打扰");
  await ui.getByRole("button", { name: "管家设置" }).click();
  await expect(quiet).toBeChecked();
  await ui.locator('[name="snoozeUntil"]').uncheck();
  await ui.getByRole("button", { name: "保存设置" }).click();
  await expect(last).toContainText("临时免打扰");
  const { state } = await command("state");
  expect(state.preferences.snoozeUntil).toBe(0);
  expect(state.preferences.quiet).toBe(true);
  expect(state.preferences.quietEnd).toBe("07:30");
});

test("quick entry and the assistant wait for the account before offering actions", async ({ page, context, student }) => {
  const add = page.locator(".sidebar .sidebar-add:visible, .tab-bar .tab-add:visible");
  const login = page.locator("[data-account-form=login]");
  for (const guest of [false, true]) {
    if (guest) await context.clearCookies();
    let release;
    const pending = new Promise(resolve => { release = resolve; });
    const boot = /\/api\/(auth\/me|workspace)$/;
    await page.route(boot, async route => {
      await pending;
      await route.continue({ url: student.target(route) });
    });
    try {
      await page.reload();
      await expect(add).toBeVisible();
      await expect(add).toBeDisabled();
      await expect(student.entry).toBeHidden();
      await expect(login).toBeHidden();
    } finally {
      release();
    }
    await expect(add).toBeEnabled();
    await page.unroute(boot);
    if (!guest) await expect(student.entry).toBeVisible();
    await add.click();
    if (guest) {
      await expect(login).toBeVisible();
      await expect(student.entry).toBeHidden();
    } else {
      await expect(page.locator("#quick-text")).toBeVisible();
      await expect(login).toBeHidden();
    }
  }
});

test("the public version can finish after a guest has signed in without losing the launcher", async ({ page, context, student }) => {
  const { command, entry, ui, say } = student;
  const password = await command("prepareLogin");
  // Each test owns a disposable context. A guest 401 and a login each reset the account.
  await context.clearCookies();
  let release;
  const slowVersion = new Promise(resolve => { release = resolve; });
  await page.route("**/api/version", async route => {
    await slowVersion;
    await route.fallback();
  });
  await page.reload();
  await expect(entry).toBeHidden();
  try {
    await page.locator('[data-account-action="open"]:visible').first().click();
    const form = page.locator("[data-account-form=login]");
    await form.locator('[name="email"]').fill("alice@test.local");
    await form.locator('[name="password"]').fill(password);
    await form.locator('[type="submit"]').click();
    await expect(form).toBeHidden();
    await expect(page.locator('#app [data-task-id="math"]').first()).toBeAttached();
  } finally {
    release();
  }
  await expect(entry).toBeVisible({ timeout: 4000 });
  await entry.click();
  await expect(ui.locator("textarea")).toBeEnabled();
  const reply = await say("查线代的任务");
  expect(reply.items.map(task => task.id)).toEqual(["math"]);
});

test("a reminder waits behind open dialogs and appears only once when the last one closes", async ({ student, page }) => {
  const { command, ui, entry, say, input } = student;
  await entry.click();
  await expect(input).toBeEnabled();
  await say("关闭每日开场");
  await say("关闭每日收尾");
  await say("一小时后提醒我检查实验数据");
  await ui.locator("[data-nm=close]").click();
  await page.evaluate(() => {
    for (const id of ["task-dialog", "details-dialog"]) {
      const popup = document.createElement("dialog");
      popup.id = "fixture-" + id;
      document.body.append(popup);
      popup.showModal();
    }
  });
  await command("tick");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  const peek = ui.locator(".nm-peek");
  await expect(entry.locator("i")).toBeVisible();
  await expect(peek).toBeHidden();
  const closePopup = id => page.evaluate(id => new Promise(resolve => {
    const popup = document.getElementById("fixture-" + id);
    popup.addEventListener("close", () => resolve(), { once: true });
    popup.close();
  }), id);
  await closePopup("details-dialog");
  await expect(peek).toBeHidden();
  await closePopup("task-dialog");
  await expect(peek).toBeVisible({ timeout: 2500 });
  await expect(peek).toContainText("检查实验数据");
  await peek.getByRole("button", { name: "收起提醒" }).click();
  await page.evaluate(() => document.getElementById("fixture-task-dialog").showModal());
  await closePopup("task-dialog");
  await expect(peek).toBeHidden();
  await expect(entry.locator("i")).toBeVisible();
  await entry.click();
  await expect(entry.locator("i")).toHaveJSProperty("hidden", true);
  await ui.locator("[data-nm=close]").click();
  await expect(entry).toBeVisible();
  await expect(peek).toBeHidden();
});

test("a batch preview can be accepted on Weixin and reversed together on the web", async ({ student, page }) => {
  const { command, ui, entry, last, say } = student;
  await entry.click();
  await ui.getByRole("button", { name: "管家设置" }).click();
  await ui.locator('[data-nm="wechat"]').click();
  await ui.locator('[data-nm="pair"]').click();
  await expect(ui.locator(".nm-wechat h3")).toHaveText("已连接");
  await ui.locator(".nm-back").click();
  await ui.locator(".nm-back").click();
  const before = (await command("state")).tasks;
  const reply = await say("添加两项任务《牛顿环测量》和《核对周期》后天晚上七点截止，提前一小时提醒我");
  expect(reply.kind).toBe("ask");
  await expect(last.locator(".nm-details p")).toHaveCount(2);
  await expect(last).toContainText("牛顿环测量");
  await expect(last).toContainText("核对周期");
  await expect(last).toContainText("19:00");
  expect((await command("state")).tasks).toEqual(before);
  const direct = await command({ chat: "确认" });
  expect(direct).toContain("已记下 2 项任务");
  expect(direct).toContain("核对周期");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(last.locator("[data-nm-item]")).toHaveCount(2);
  const after = await command("state");
  expect(after.tasks.length).toBe(before.length + 2);
  expect(after.state.rules.length).toBe(2);
  await last.locator("[data-nm-undo]").click();
  await expect(last).toContainText("关联提醒已取消");
  const undone = await command("state");
  expect(undone.tasks.filter(t => !t.recycleBin)).toEqual(before);
  expect(undone.state.rules).toHaveLength(0);
});

test("a chosen gap becomes a visible study block, never a new deadline", async ({ student, page }) => {
  const { command, ui, entry, last, say } = student;
  await entry.click();
  await ui.getByRole("button", { name: "管家设置" }).click();
  await ui.locator('[data-nm="wechat"]').click();
  await ui.locator('[data-nm="pair"]').click();
  await expect(ui.locator(".nm-wechat h3")).toHaveText("已连接");
  await ui.locator(".nm-back").click();
  await ui.locator(".nm-back").click();
  const before = (await command("state")).tasks;
  const answer = await say("明天下午有几个空档？");
  expect(answer.details[0]).toContain("12:00–18:00");
  const direct = await command({ chat: "第一段用一个小时写线代第六次作业" });
  expect(direct).toContain("12:00–13:00");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(last).toContainText("截止时间都会保留");
  expect((await command("state")).tasks).toEqual(before);
  const confirmed = await say("确认");
  expect(confirmed.gesture).toBe("calendar");
  const plannedDay = Number(confirmed.links.find(l => l.target === "calendar").date.slice(-2));
  expect(await page.evaluate(id => window.receipts[id], confirmed.id)).toEqual({ day: plannedDay });
  const after = (await command("state")).tasks;
  const planned = after.find(t => t.id === "math");
  expect(planned.due).toEqual(before.find(t => t.id === "math").due);
  expect(planned.plans).toHaveLength(1);
  expect(planned.plans[0].startAt).toContain("T12:00:00+08:00");
  expect(after.find(t => t.id === "cs")).toEqual(before.find(t => t.id === "cs"));
  await last.getByRole("button", { name: "查看日历" }).click();
  await expect(page).toHaveURL(/view=calendar/);
  const block = page.locator('#app .calendar-study[data-task-open="math"]');
  await expect(block.first()).toHaveAttribute("aria-label", /12:00–13:00/);
  const cell = page.locator('.calendar-day[data-calendar-drop-date="' + planned.plans[0].startAt.slice(0, 10) + '"]');
  await expect(cell).toHaveAttribute("data-activity-kind", "pending");
  await expect(page.locator(".day-panel-activity")).toContainText("待完成 1 项");
  await expect(cell).toHaveAttribute("data-activity-count", "1");
  await entry.click();
  const second = await say("明天下午三点到四点写线代第六次作业");
  expect(second.kind).toBe("done");
  await last.getByRole("button", { name: "查看日历" }).click();
  await expect(block).toHaveCount(1);
  await expect(block).toHaveAttribute("aria-label", /12:00–13:00、15:00–16:00/);
  await expect(cell).toHaveAttribute("data-activity-count", "1");
  await expect(page.locator('.day-panel .study-row[data-task-open="math"]')).toHaveCount(2);
  await entry.click();
  const work = await say("明天的待办有几项");
  expect(work.text).toContain("1 项待办");
  expect(work.items.map(t => t.id)).toEqual(["math"]);
  await expect(last.locator("[data-nm-item]")).toContainText("截止 " + planned.due.date);
  await expect(last.locator("[data-nm-item]")).toContainText("学习 12:00–13:00、15:00–16:00");
  const dayReply = await command({ chat: "明天要做什么" });
  expect(dayReply).toContain("1 项待办");
  expect(dayReply).toContain("截止 " + planned.due.date);
  expect(dayReply).toContain("学习 12:00–13:00、15:00–16:00");
  // Both answers start the same. Wait for the Weixin message itself, so
  // the next draft starts against the correct conversation revision.
  const receivedId = (await command("state")).state.messages.at(-1).id;
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(last).toHaveAttribute("id", "nm-msg-" + receivedId);
  await expect(last.locator(".nm-origin")).toHaveText("微信");
  await expect(last).toContainText("没有截止事项");
  const deadlines = await say("明天要交什么");
  expect(deadlines.items || []).toEqual([]);
  const summary = await say("明天线代有多少学习时段");
  expect(summary.text).toContain("1 项任务、2 段学习时间，合计 120 分钟");
  expect(summary.items.map(t => t.id)).toEqual(["math"]);
  await expect(last).toContainText("12:00–13:00");
  await expect(last).toContainText("15:00–16:00");
  expect(await command({ chat: "后天呢" })).toContain("没有查到相关学习时段");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(last).toContainText("没有查到相关学习时段");
  await ui.locator("#nm-msg-" + second.id + " [data-nm-undo]").click();
  await expect(last).toContainText("已撤回");
  await expect(block).toHaveAttribute("aria-label", /12:00–13:00$/);
  await ui.locator("#nm-msg-" + confirmed.id + " [data-nm-undo]").click();
  await expect(block).toHaveCount(0);
  await expect(cell).not.toHaveAttribute("data-activity-kind");
  expect((await command("state")).tasks).toEqual(before);
});

test("workload answers and cross-channel reordering keep the actual query scope", async ({ student, page }) => {
  const { command, ui, entry, last, say } = student;
  await entry.click();
  await ui.getByRole("button", { name: "管家设置" }).click();
  await ui.locator('[data-nm="wechat"]').click();
  await ui.locator('[data-nm="pair"]').click();
  await expect(ui.locator(".nm-wechat h3")).toHaveText("已连接");
  await ui.locator(".nm-back").click();
  await ui.locator(".nm-back").click();
  expect((await say("线代第六次作业预计需要20分钟")).kind).toBe("done");
  expect((await say("数算第六次作业估计1小时")).kind).toBe("done");
  expect((await say("新建任务《准备下次课》，明晚九点交")).kind).toBe("done");
  const before = (await command("state")).tasks;
  expect((await say("现在一共有多少事没做")).items).toHaveLength(3);
  const work = await say("后天的作业预计一共要多久？");
  expect(work.items).toHaveLength(2);
  await expect(last).toContainText("预计共 80 分钟");
  const text = await command({ chat: "按预计用时从短到长" });
  expect(text).toContain("预计 20 分钟");
  expect(text.indexOf("线代")).toBeLessThan(text.indexOf("数算"));
  expect(text).not.toContain("准备下次课");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(last.locator(".nm-origin")).toHaveText("微信");
  await expect(last.locator("[data-nm-item]").first()).toContainText("预计 20 分钟");
  await expect(last.locator("[data-nm-item]").last()).toContainText("预计 60 分钟");
  expect((await say("第二份什么时间交")).items.map(i => i.id)).toEqual(["cs"]);
  const short = await say("我只有半小时，先做什么");
  expect(short.items.map(i => i.id)).toEqual(["math"]);
  await expect(last).toContainText("1 项没填预计用时");
  expect((await command("state")).tasks).toEqual(before);
  await expect(last.locator("[data-nm-undo]")).toHaveCount(0);
});

test("a real clock pauses on Weixin and the cross-channel recap matches the weekly page", async ({ student, page }) => {
  const { command, ui, entry, last, say } = student;
  await entry.click();
  await ui.getByRole("button", { name: "管家设置" }).click();
  await ui.locator('[data-nm="wechat"]').click();
  await ui.locator('[data-nm="pair"]').click();
  await expect(ui.locator(".nm-wechat h3")).toHaveText("已连接");
  await ui.locator(".nm-back").click();
  await ui.locator(".nm-back").click();

  // Read through the same API the student sees in 周回顾. Only the transport
  // to Tencent is simulated. The browser and the server use their real clocks.
  const elapsed = () => page.evaluate(async () => {
    const response = await fetch("/api/review/weekly");
    const report = await response.json();
    return report.courses.find(c => c.course === "线代")?.focusSeconds || 0;
  });
  const chat = async words => {
    const result = await command({ chat: words });
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await expect(last.locator(".nm-origin")).toHaveText("微信");
    return result;
  };
  const started = await say("开个三分钟的专注，帮我记在线代第六次作业上，结束时提醒我交卷");
  expect(started.changed).toEqual(["focus", "rules"]);
  await expect(last.getByRole("button", { name: "撤回提醒" })).toBeVisible();
  expect(started.items.map(task => task.id)).toEqual(["math"]);
  expect(started.text).toContain("3 分钟");
  expect(await page.evaluate(id => window.receipts[id], started.id)).toEqual({ minutes: 3, reminderAdded: true });
  await expect.poll(elapsed, { timeout: 7500 }).toBeGreaterThanOrEqual(2);
  expect(await chat("暂停专注")).toContain("暂停");
  const paused = await elapsed();
  const recap = await say("这周我在线代上花了多久");
  expect(recap.text).toContain(paused + " 秒");
  expect(recap.text).toContain("1 轮");
  expect(await chat("那数算呢")).toContain("没有专注记录");
  expect(await elapsed()).toBe(paused);
  await say("继续专注");
  await expect.poll(elapsed, { timeout: 7500 }).toBeGreaterThan(paused);
  expect(await chat("结束专注")).toContain("结束");
  const reminders = texts => texts.filter(text => text.includes("这轮专注结束了，记得交卷"));
  expect(reminders(await command("now"))).toHaveLength(1);
  expect(reminders(await command("now"))).toHaveLength(1);
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(ui.locator(".nm-message[data-kind=event]").filter({ hasText: "记得交卷" })).toHaveCount(1);
  await expect(ui.locator("#nm-msg-" + started.id + " [data-nm-undo]")).toHaveCount(0);
  expect((await command("state")).state.rules).toHaveLength(0);
  const seconds = await elapsed();
  expect(seconds).toBeLessThan(180);
  const weekly = await say("本周学习回顾");
  expect(weekly.text).toContain(seconds + " 秒");
  expect(weekly.text).toContain("1 轮");
  await last.locator('[data-nm-link="review"]').click();
  await expect(page.locator(".review-page")).toContainText("线代");
});

test("one receipt covers the combined edit, reminder and actual minutes across channels", async ({ student, page }) => {
  const { command, ui, entry, last, say } = student;
  await entry.click();
  await ui.getByRole("button", { name: "管家设置" }).click();
  await ui.locator('[data-nm="wechat"]').click();
  await ui.locator('[data-nm="pair"]').click();
  await expect(ui.locator(".nm-wechat h3")).toHaveText("已连接");
  await ui.locator(".nm-back").click();
  await ui.locator(".nm-back").click();
  const initial = await command("state");
  const web = await say("把第六次作业改到明天下午五点，设为高优先级，预估40分钟，提前半小时提醒我");
  expect(web.kind).toBe("ask");
  await expect(last.locator("[data-nm-item]")).toHaveCount(2);
  await expect(last).toContainText("预计 40 分钟");
  expect((await command("state")).tasks).toEqual(initial.tasks);
  const saved = await command({ chat: "线代的" });
  expect(saved).toContain("16:30");
  expect(saved).toContain("17:00");
  expect(saved).toContain("40");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(last).toContainText("16:30");
  await expect(last.locator(".nm-origin")).toHaveText("微信");
  const changed = await command("state");
  expect(changed.state.rules).toHaveLength(1);
  const receipt = changed.state.messages.at(-1);
  expect(await page.evaluate(id => window.receipts[id], receipt.id)).toEqual({
    day: Number(receipt.items[0].date.slice(-2)), reminderAdded: true, clock: "16:30",
  });
  expect(changed.tasks.find(t => t.id === "math")).toMatchObject({
    priority: "high", estimatedMinutes: 40, due: { time: "17:00" },
  });
  expect(changed.tasks.find(t => t.id === "cs")).toEqual(initial.tasks.find(t => t.id === "cs"));
  await last.locator("[data-nm-undo]").click();
  await expect(last).toContainText("关联提醒已取消");
  expect((await command("state")).tasks).toEqual(initial.tasks);
  expect((await command("state")).state.rules).toEqual(initial.state.rules);

  const done = await say("数算第六次作业做完了，一共用了45分钟");
  expect(done.changed).toEqual(["tasks", "feedback"]);
  expect(await page.evaluate(id => window.receipts[id], done.id)).toEqual({ minutesRecorded: true });
  expect((await command("state")).feedback).toMatchObject([{ taskId: "cs", actualMinutes: 45 }]);
  expect(await command({ chat: "撤销" })).toContain("用时记录已还原");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(last).toContainText("用时记录已还原");
  const final = await command("state");
  expect(final.feedback).toEqual(initial.feedback);
  expect(final.tasks).toEqual(initial.tasks);
  expect(await page.evaluate(() => document.querySelector(".nm-panel").scrollWidth <= document.querySelector(".nm-panel").clientWidth)).toBeTruthy();
});
