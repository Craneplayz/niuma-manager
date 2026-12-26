import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { chromium, expect } from "@playwright/test";
import { openAccount, openNav, openTrash } from "./browser/shell.js";

async function main() {
  const account = JSON.parse(await fs.readFile(process.env.NIUMA_PHONE_TEST_ACCOUNT, "utf8"));
  const origin = process.env.NIUMA_PHONE_TEST_ORIGIN || account.mobile;
  const screenshotDir = process.env.NIUMA_PHONE_SCREENSHOTS;
  const source = new URL(origin);
  const loopback = /^(?:localhost|127\.0\.0\.1|\[::1\]|.*\.localhost)$/.test(source.hostname);
  const run = await fs.mkdtemp(path.join(os.tmpdir(), "niuma-calendar-"));
  const example=JSON.parse(await fs.readFile(new URL("../../contracts/examples/phone-calendar-v01.json",import.meta.url)));
  const title = example.tasks[0].title + " " + randomUUID().slice(0,8);
  const browser = await chromium.launch({executablePath:process.env.NIUMA_TEST_BROWSER_PATH || undefined,
    args:process.env.NIUMA_PHONE_HOST_MAP ? [`--host-resolver-rules=${process.env.NIUMA_PHONE_HOST_MAP}`] : []});
  const desktop = await browser.newContext({viewport:{width:1440,height:900},ignoreHTTPSErrors:process.env.NIUMA_PHONE_TEST_TLS==="1"});
  const mobile = await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true,
    userAgent:"Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1",
    ignoreHTTPSErrors:process.env.NIUMA_PHONE_TEST_TLS==="1"});
  const androidContext = await browser.newContext({viewport:{width:412,height:915},isMobile:true,hasTouch:true,
    userAgent:"Mozilla/5.0 (Linux; Android 15; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36",
    ignoreHTTPSErrors:process.env.NIUMA_PHONE_TEST_TLS==="1"});
  const page = await desktop.newPage(), phone = await mobile.newPage(), android = await androidContext.newPage();
  const by = (p, name) => p.getByRole("button",{name,exact:true});
  async function login(p, handoff=false) {
    await p.goto(origin+(handoff ? "/?phoneCalendar=1" : "/"));
    const env = await p.evaluate(() => fetch("/api/version").then(r=>r.json()));
    assert.equal(env.environment, "test");
    assert.match(account.email,/\.test$/);
    if (!handoff) await openAccount(p);
    const form=p.locator('[data-account-form="login"]');
    await form.locator('[name="email"]').fill(account.email);
    await form.locator('[name="password"]').fill(account.password);
    await form.locator('[type="submit"]').click();
    await expect(form).toBeHidden();
  }
  async function panel() {
    await openNav(page,"settings");
    await by(page,"设置日历").click();
    await by(page,"安卓").click();
    await expect(by(page,"生成日历专用密码")).toBeEnabled();
  }
  function taskWrite(response) {
    const path = new URL(response.url()).pathname;
    return response.request().method() === "PUT" && (path === "/api/tasks/delta" || path === "/api/data/tasks");
  }
  async function save(p, day) {
    const form=p.locator("#task-edit-form");
    await form.locator('[name="due"]').fill(day);
    const saved=p.waitForResponse(taskWrite);
    await form.locator('[type="submit"]').click();
    assert.equal((await saved).status(),200);
    if (await p.locator("#task-drawer").evaluate(n=>n.open)) await p.locator('[data-action="drawer-close"]').click();
  }
  async function shot(p, name) {
    if (!screenshotDir) return;
    await fs.mkdir(screenshotDir,{recursive:true});
    await expect(p.locator("#toast.visible")).toHaveCount(0,{timeout:8000});
    await p.screenshot({path:path.join(screenshotDir,name+".png"),animations:"disabled"});
  }
  const config = path.join(run,"config");
  function vdir(command) {
    const result=spawnSync(process.env.NIUMA_VDIRSYNCER || "vdirsyncer",["--config",config,command,"phone"],{
      encoding:"utf8",timeout:45000,input:"",env:{...process.env,NO_PROXY:[process.env.NO_PROXY,"127.0.0.1","localhost",new URL(origin).hostname].filter(Boolean).join(",")}
    });
    // Exceptions and client diagnostics can contain private calendar URLs.
    assert.equal(result.status,0,`vdirsyncer ${command} failed (${result.status})`);
  }
  try {
    await login(page);
    await openNav(page,"settings");
    await by(page,"设置时间").click();
    await expect(page.locator("[data-study-availability]")).toBeVisible();
    await page.keyboard.press("Escape");
    await openNav(page,"all");
    // Seed the isolated workspace without coupling CalDAV acceptance to model recognition.
    const workspace = await (await page.request.get(origin+"/api/workspace")).json();
    const seeded = await page.request.put(origin+"/api/data/tasks", {data:{
      version:workspace.tasks?.version ?? 0,
      value:[{...example.tasks[1],id:randomUUID(),title,due:{date:"2027-01-19",precision:"date"}},
        {...example.tasks[1],id:randomUUID(),title:"保留的验收作业",due:{date:"2027-01-20",precision:"date"}}],
    }});
    assert.equal(seeded.status(),200);
    await page.reload();
    await login(android,true);
    await shot(android,"phone-calendar-mobile");
    await by(android,"关闭").click();
    await openNav(android,"settings");
    await by(android,"设置日历").click();
    await expect(by(android,"生成日历专用密码")).toBeVisible();
    await by(android,"关闭").click();
    await panel();
    await expect(by(page,"安卓")).toBeFocused();
    const deletion = page.getByRole("group",{name:"从设备日历删除事项时"});
    await expect(deletion.getByRole("radio",{name:/保留站内事项/})).toBeChecked();
    await expect(by(page,"手机扫码设置")).toHaveCount(0);
    await expect(page.locator("[data-phone-qr]")).toHaveCount(0);
    await expect(page.locator(".phone-intro")).toContainText("有日期的任务");
    await expect(page.getByText(/当前是本机预览/)).toHaveCount(loopback ? 1 : 0);
    await shot(page,"phone-calendar-desktop");
    const coverage = page.locator('[data-phone-fold="coverage"]');
    await coverage.locator("summary").click();
    await expect(coverage.getByText(/没有日期的任务只保留在网页清单/)).toBeVisible();
    await coverage.locator("summary").click();
    await by(page,"生成日历专用密码").click();
    const input=field=>page.locator(`[data-phone-value="${field}"]`).inputValue();
    const server=await input("server"), username=await input("username"), password=await input("password");
    assert.equal(new URL(server).origin, source.origin);
    await expect(page.getByText(/首次连接可能需要等一会/)).toBeVisible();
    await expect(page.getByText("等待日历首次读取",{exact:true})).toBeVisible();
    const syncedRow=page.locator(".phone-key").filter({hasText:username.slice(-4)});
    await expect(syncedRow).toContainText("尚无读取记录");
    const capabilities=await page.request.fetch(server,{method:"OPTIONS"});
    assert.equal(capabilities.status(),200);
    assert.match(capabilities.headers()["dav"] || "",/\bcalendar-access\b/);
    assert.match(capabilities.headers()["allow"] || "",/\bREPORT\b/);
    const dir=path.join(run,"calendars","assignments");
    await fs.mkdir(dir,{recursive:true});
    const verify = process.env.NIUMA_CALDAV_CA ? `verify = ${JSON.stringify(process.env.NIUMA_CALDAV_CA)}\n` : "";
    await fs.writeFile(config,`[general]\nstatus_path = "${run}/status"\n[pair phone]\na = "remote"\nb = "local"\ncollections = [["assignments", "assignments", "assignments"]]\n[storage remote]\ntype = "caldav"\nurl = "${server}"\nusername = "${username}"\npassword = "${password}"\n${verify}[storage local]\ntype = "filesystem"\npath = "${run}/calendars"\nfileext = ".ics"\n`,{mode:0o600});
    vdir("discover"); vdir("sync");
    async function localEvent() {
      const matching=[];
      for (const filename of await fs.readdir(dir)) {
        const file=path.join(dir,filename);
        if ((await fs.readFile(file,"utf8")).includes(title)) matching.push(file);
      }
      assert.ok(matching.length <= 1,"the synced calendar contains one copy per task");
      return matching[0];
    }
    let item=await localEvent();
    assert.ok(item);
    assert.match(await fs.readFile(item,"utf8"),/DTSTART;VALUE=DATE:20270119/);
    assert.match(await fs.readFile(item,"utf8"),/DTEND;VALUE=DATE:20270120/);
    await by(page,"查看连接状态").click();
    await expect(syncedRow).toContainText("上次读取");
    await expect(page.getByText(/日历已读取 ·/)).toBeVisible();
    await by(page,"Mac").click();
    await page.getByText("Mac 怎样刷新、写回已有日程？",{exact:true}).click();
    await expect(page.locator('[data-phone-fold="mac-refresh"]')).toContainText("显示 → 刷新日历");
    await expect(page.locator('[data-phone-fold="mac-refresh"]')).toContainText("⌘V");
    await by(page,"安卓").click();
    const authHeaders = {Authorization:"Basic " + Buffer.from(username+":"+password).toString("base64")};
    const props = await page.request.fetch(server,{method:"PROPFIND",headers:{...authHeaders,Depth:"0","Content-Type":"application/xml"},
      data:'<D:propfind xmlns:D="DAV:"><D:prop><D:current-user-principal/></D:prop></D:propfind>'});
    assert.equal(props.status(),207);
    const home = await page.evaluate(xml => new DOMParser().parseFromString(xml,"text/xml")
      .getElementsByTagNameNS("DAV:","current-user-principal")[0].textContent.trim(),await props.text());
    const uid = (await fs.readFile(item,"utf8")).match(/^UID:([^\r\n]+)/m)[1];
    const remoteItem = new URL(home+"assignments/"+uid.split("@")[0]+".ics",origin).href;
    const refuse = await page.request.fetch(remoteItem,{method:"DELETE",headers:authHeaders});
    assert.equal(refuse.status(),405);
    await by(page,"查看连接状态").click();
    await expect(page.locator(".phone-setup")).toContainText("上次写回未完成");
    await expect(page.locator(".phone-setup")).toContainText("移到站内回收站");
    await by(page,"关闭").click();
    await openNav(page,"all");
    await page.locator('[data-task-open]').filter({hasText:title}).first().click();
    await page.locator('[data-action="drawer-edit"]').click();
    await save(page,"");
    vdir("sync");
    assert.equal(await localEvent(),undefined);
    await page.reload();
    const retained=page.locator('[data-task-open]').filter({hasText:title});
    await expect(retained).toHaveCount(1);
    await retained.click();
    await page.locator('[data-action="drawer-edit"]').click();
    await save(page,"2027-01-21");
    vdir("sync");
    item=await localEvent();
    assert.ok(item);
    let body=await fs.readFile(item,"utf8");
    assert.equal(body.match(/^UID:([^\r\n]+)/m)[1],uid);
    assert.match(body,/DTSTART;VALUE=DATE:20270121/);
    await fs.writeFile(item,body.replace("DTSTART;VALUE=DATE:20270121","DTSTART:20270123T151500Z")
      .replace("DTEND;VALUE=DATE:20270122","DTEND:20270123T151501Z"));
    vdir("sync"); vdir("sync");
    // Returning to the task list should load the remote edit even with the settings open on return.
    await panel();
    await page.evaluate(()=>window.dispatchEvent(new Event("focus")));
    await by(page,"关闭").click();
    const fetched = page.waitForResponse(r=>r.url().includes("/api/workspace/task-updates") && r.ok());
    await openNav(page,"all");
    await fetched;
    await expect(page.locator(".task-row").filter({hasText:title}).locator(".task-deadline")).toContainText("23");
    await page.locator('[data-task-open]').filter({hasText:title}).first().click();
    await page.locator('[data-action="drawer-edit"]').click();
    await expect(page.locator('#task-edit-form [name="due"]')).toHaveValue("2027-01-23");
    await expect(page.locator('#task-edit-form [name="dueTime"]')).toHaveValue("23:15");
    await page.locator('[data-action="drawer-close"]').click();

    await panel();
    await expect(syncedRow).toContainText("日历删除时保留站内事项");
    await by(syncedRow,"更改删除行为").click();
    await syncedRow.getByRole("radio",{name:/移到站内回收站/}).check();
    await by(syncedRow,"保存删除设置").click();
    await expect(syncedRow).toContainText("日历删除会移到站内回收站");
    await by(page,"关闭").click();
    await fs.unlink(item);
    vdir("sync");
    await page.reload();
    await openTrash(page);
    const trashed=page.locator(".trash-row").filter({hasText:title});
    await expect(trashed).toBeVisible();
    const restored=page.waitForResponse(taskWrite);
    await by(trashed,"恢复").click();
    assert.equal((await restored).status(),200);
    await openNav(page,"all");
    vdir("sync");
    const restoredFile=await localEvent();
    assert.ok(restoredFile, "restored assignment is visible again in the synced device calendar");
    assert.match(await fs.readFile(restoredFile,"utf8"),/DTSTART:20270123T151500Z/);
    assert.match(await fs.readFile(restoredFile,"utf8"),/DTEND:20270123T151501Z/);

    // A new event created by an independent calendar client appears once in the website.
    const newId=randomUUID(), newTitle="日历新作业 "+newId.slice(0,8);
    const newFile=path.join(dir,newId+".ics");
    const ics=["BEGIN:VCALENDAR","VERSION:2.0","PRODID:-//Calendar test//EN","BEGIN:VEVENT",
      "UID:"+newId,"DTSTAMP:20270101T000000Z","DTSTART:20270124T010000Z","DTEND:20270124T023000Z",
      "SUMMARY:"+newTitle,"END:VEVENT","END:VCALENDAR",""].join("\r\n");
    await fs.writeFile(newFile,ics);
    vdir("sync"); vdir("sync");
    await page.reload();
    await expect(page.locator("[data-task-open]").filter({hasText:newTitle})).toHaveCount(1);
    const renamed="改名后的作业 "+newId.slice(0,8);
    await fs.writeFile(newFile,(await fs.readFile(newFile,"utf8")).replace(newTitle,renamed));
    vdir("sync");
    await page.reload();
    await expect(page.locator("[data-task-open]").filter({hasText:renamed})).toHaveCount(1);

    await android.goto(origin+"/?phoneCalendar=1");
    await expect(android.getByRole("heading",{name:"手机日历",exact:true})).toBeVisible();
    await expect(by(android,"手机扫码设置")).toHaveCount(0);
    await expect(android.getByRole("link",{name:"任务",exact:true})).toHaveAttribute("href",/scope=all/);
    await expect(android.getByRole("link",{name:"通知",exact:true})).toHaveAttribute("href",/scope=notices/);
    await by(android,"生成日历专用密码").click();
    for (const name of ["复制服务器", "复制用户名", "复制专用密码"]) {
      await expect(by(android,name)).toBeVisible();
    }
    await expect(android.locator('a[href^="caldav:"], a[href^="caldavs:"]')).toHaveCount(0);
    const androidUser=await android.locator('[data-phone-value="username"]').inputValue();
    // Trying a read-only connection retains this dialog's one-time DAV password.
    const firstPassword=await android.locator('[data-phone-value="password"]').inputValue();
    await by(android,"只读订阅或一次导入").click();
    await by(android,"创建只读订阅").click();
    const extraFeed=android.locator(".phone-key").filter({hasText:"只读订阅"}).first();
    await by(extraFeed,"撤销").click();
    await by(extraFeed,"确认撤销").click();
    await by(android,"双向连接").click();
    assert.equal(await android.locator('[data-phone-value="password"]').inputValue(),firstPassword);
    const androidRow=android.locator(".phone-key").filter({hasText:androidUser.slice(-4)});
    await by(androidRow,"撤销").click();
    await expect(androidRow.getByText(/移除这次添加的 CalDAV 账号/)).toBeVisible();
    await by(androidRow,"确认撤销").click();
    await expect(androidRow).toHaveCount(0);
    const cleanup = android.getByText("移除设备上的事项",{exact:true});
    await expect(cleanup).toBeFocused();
    await expect(android.getByText(/用服务器、用户名和专用密码连接/)).toBeVisible();

    await login(phone,true);
    await expect(by(phone,"iPhone / iPad")).toHaveAttribute("aria-pressed","true");
    await shot(phone,"phone-calendar-apple");
    if (new URL(origin).protocol === "https:") {
      await phone.getByRole("radio",{name:/移到站内回收站/}).check();
      await by(phone,"生成日历专用密码").click();
      const appleUser=await phone.locator('[data-phone-value="username"]').inputValue();
      const profileDownload = phone.waitForEvent("download");
      await phone.getByRole("link",{name:"下载日历描述文件"}).click();
      const profile = await fs.readFile(await (await profileDownload).path(),"utf8");
      assert.ok(profile.includes("com.apple.caldav.account") && !profile.includes("CalDAVPassword"));
      const appleRow=phone.locator(".phone-key").filter({hasText:appleUser.slice(-4)});
      await expect(appleRow).toContainText("日历删除会移到站内回收站");
      await by(appleRow,"撤销").click();
      await by(appleRow,"确认撤销").click();
      await expect(appleRow).toHaveCount(0);
    } else {
      for (const platform of ["iPhone / iPad", "Mac"]) {
        await by(phone,platform).click();
        await expect(phone.getByText(/Apple 日历需要 HTTPS/)).toBeVisible();
        await expect(by(phone,"生成日历专用密码")).toHaveCount(0);
        await expect(phone.getByRole("link",{name:"下载日历描述文件"})).toHaveCount(0);
      }
    }
    await phone.getByText("只读订阅或一次导入",{exact:true}).click();
    await by(phone,"创建只读订阅").click();
    const url=await phone.locator('[data-phone-value="url"]').inputValue();
    assert.equal(new URL(url).origin, source.origin);
    const feed=await phone.request.get(url);
    assert.equal(feed.status(),200);
    assert.match(feed.headers()["content-type"],/^text\/calendar/);
    assert.ok((await feed.text()).includes(title));
    await expect(phone.getByText(/导入到一个单独的日历/)).toBeVisible();
    if (source.protocol === "https:") {
      const profileLink = phone.getByRole("link",{name:"下载只读订阅描述文件"});
      const profile = await phone.request.get(await profileLink.getAttribute("href"));
      assert.ok((await profile.text()).includes("com.apple.subscribedcalendar.account"));
    }
    const snapshot=phone.waitForEvent("download");
    await phone.getByRole("link",{name:"下载 .ics 文件"}).click();
    assert.ok((await fs.readFile(await (await snapshot).path(),"utf8")).includes(title));
    const feedRow=phone.locator(".phone-key").filter({hasText:"只读订阅"}).first();
    await by(feedRow,"撤销").click();
    await expect(feedRow.getByText(/取消「牛马作业」订阅/)).toBeVisible();
    await by(feedRow,"确认撤销").click();
    await expect.poll(async()=>(await phone.request.get(url)).status()).toBe(404);
    await expect(phone.getByText(/用网址订阅/)).toBeVisible();
    await by(phone,"关闭").click();
    await expect(phone.locator("[data-phone-value]")).toHaveCount(0);
    await panel();
    const row=page.locator(".phone-key").filter({hasText:username.slice(-4)});
    await by(row,"撤销").click();
    await by(row,"确认撤销").click();
    await expect(row).toHaveCount(0);
    const stale=await page.request.fetch(server,{method:"PROPFIND",headers:{Authorization:"Basic "+Buffer.from(username+":"+password).toString("base64")}});
    assert.equal(stale.status(),401);
    if (source.protocol === "https:" && !loopback) {
      await page.getByText("只读订阅或一次导入",{exact:true}).click();
      const pairReply=page.waitForResponse(r=>new URL(r.url()).pathname==="/api/phone-calendar/pair");
      await by(page,"扫码订阅").click();
      const pair=await (await pairReply).json();
      const canvas=page.locator("[data-phone-subscribe-code]");
      await expect(canvas).toBeVisible();
      await expect.poll(()=>canvas.evaluate(node=>node.getContext("2d").getImageData(88,88,1,1).data[3])).toBe(255);
      const guest=await browser.newContext({viewport:{width:360,height:740},isMobile:true,hasTouch:true,userAgent:"Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 Chrome/130.0.0.0 Mobile Safari/537.36",ignoreHTTPSErrors:process.env.NIUMA_PHONE_TEST_TLS==="1"});
      const pickup=await guest.newPage();
      await pickup.goto(pair.url);
      await expect(pickup.getByRole("heading",{name:"订阅牛马作业",exact:true})).toBeVisible();
      await expect(pickup.getByText(/无日期任务留在网页清单/)).toBeVisible();
      assert.equal(new URL(pickup.url()).hash,"");
      await shot(pickup,"calendar-subscribe-mobile");
      await by(pickup,"领取订阅地址").click();
      await expect(pickup.getByRole("link",{name:"尝试打开系统日历",exact:true})).toHaveAttribute("href",/^webcals:/);
      const fileDownload = pickup.waitForEvent("download");
      await pickup.getByRole("link",{name:"下载 .ics 文件"}).click();
      const file=await fileDownload;
      assert.equal(file.suggestedFilename(),"assignments.ics");
      assert.ok((await fs.readFile(await file.path(),"utf8")).includes(title));
      const feedUrl=await pickup.locator("[data-subscribe-url]").inputValue();
      const read=await pickup.request.get(feedUrl);
      assert.equal(read.status(),200);
      assert.ok((await read.text()).includes(title));
      const code=new URL(pair.url).hash.slice(1);
      const replay=await pickup.request.post(source.origin+"/api/phone-calendar/pair/claim",{data:{code}});
      assert.equal(replay.status(),404);
      await by(page,"查看订阅状态").click();
      const pairedRow=page.locator(".phone-key").filter({hasText:pair.id.slice(-4)});
      await expect(pairedRow).toContainText("上次读取");
      await by(pairedRow,"撤销").click();
      await by(pairedRow,"确认撤销").click();
      await expect(pairedRow).toHaveCount(0);
      await expect.poll(async()=>(await pickup.request.get(feedUrl)).status()).toBe(404);
      await guest.close();
      await page.clock.install();
      await by(page,"扫码订阅").click();
      await expect(canvas).toBeVisible();
      await page.clock.fastForward(601_000);
      await expect(canvas).toHaveCount(0);
      await expect(page.getByText("订阅码已过期，请更新后再扫码。")).toBeVisible();
      const tablet = await browser.newContext({viewport:{width:834,height:1194},hasTouch:true,isMobile:true,
        userAgent:"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15) AppleWebKit/605.1.15 Version/18.0 Safari/605.1.15",
        ignoreHTTPSErrors:process.env.NIUMA_PHONE_TEST_TLS==="1"});
      await tablet.addInitScript(() => Object.defineProperty(navigator, "maxTouchPoints", {get:() => 5}));
      const ipad = await tablet.newPage();
      await login(ipad,true);
      await expect(by(ipad,"iPhone / iPad")).toHaveAttribute("aria-pressed","true");
      await by(ipad,"只读订阅或一次导入").click();
      await expect(by(ipad,"扫码订阅")).toHaveCount(0);
      await tablet.close();
    }
    console.log("PASS real login; vdirsyncer create, rename, reschedule, delete and restore; device setup, read-only subscription, download and revocation");
  } finally {
    await browser.close();
    await fs.rm(run,{recursive:true,force:true});
  }
}

await main();
