# 作业系统提醒

从账号面板为每个浏览器明确开启。站内「通知」仍展示教学内容。设备收到的加密 Web Push 只含随机回执 ID，所有接口同源，状态响应使用 `Cache-Control: no-store`。

| 接口 | 请求与结果 |
| --- | --- |
| GET /api/push/settings?owner=当前账号ID | 请求账号须与会话匹配，返回服务状态、VAPID 公钥、本账号默认提醒时间、已连接设备及本机最后一次测试。结构见 [Schema](../schemas/system-push.schema.json) 和 [样例](../examples/system-push.json)。 |
| POST /api/push/schedule | 提交当前 `{owner,version,timedMinutes,dateDays,dateTime}`，返回已保存的 `reminderSchedule` 对象。重复保存相同设置成功，版本过时且内容不同返回 412。账号可以先保存时间，设备授权后开始接收。 |
| POST /api/push/bind | `{owner,label,publicKey,subscription}`，subscription 使用浏览器的 `PushSubscription.toJSON()`。返回设备 id，并设置本浏览器专属的 HttpOnly Cookie。 |
| POST /api/push/unbind | `{owner,deviceId}`，解绑本人任一设备，立即撤销未展示的提醒。 |
| POST /api/push/test | `{owner,deviceId}`，仅本机可请求，202 返回 `{id,state:"queued"}`，正在处理的测试重复点击返回同一回执。 |
| POST /api/push/receive | Worker 携带本机 Cookie 与 `{id,stage:"show"}`，有效时返回 `{title,body}`，已处理或失效返回 204。系统展示 API 成功后以 `stage:"displayed"` 回执。 |
| POST /api/push/open | 当前登录账号、本机 Cookie 和 `{id}` 都匹配时返回 `{taskId}`，测试提醒的 taskId 为空。 |
| POST /api/push/renew | Worker 携带本机 Cookie 与 `{oldEndpoint,publicKey,subscription}` 更新原订阅，已解绑时返回 404。 |

账户操作带当前账号 ID，账号已切换返回 409。解绑、换号、找回密码、测试账号清空和供应商返回 404/410 都会撤销对应绑定。端点与加密材料只在登记和轮替时从浏览器交给服务端，设备列表只向本机提供端点 SHA-256 以核对浏览器订阅。失效后保留七天的设备状态以便提示重新开启。

有截止时刻的待办按 `timedMinutes` 中的分钟数倒推。比如周五 18:00 截止，`[4320,300]` 对应周二 18:00 和周五 13:00。只有日期的待办按 `dateDays` 提前若干个日历日，在这些日期的 `dateTime`（北京时间）提醒，0 表示截止当天。两类分别最多 5 次，最早可提前 30 天，空数组关闭该类提醒。初始值为提前 60 分钟、仅日期在当天 09:00 提醒。

每次提醒从选定时刻生效，到下一个提醒时刻、实际截止或截止日期结束时失效。设备晚连接、任务晚录入或服务重启时只补最近一个有效提醒。修改设置会重算所有未完成待办。每个设备按作业、截止与提醒时间点去重，旧版本已经展示的一小时和当天 09:00 回执继续生效。发送及取内容时均复核当前账户、规则和任务。测试的 `accepted` 表示供应商已接收，`displayed` 表示浏览器的系统通知接口已成功返回；用户阅读状态由操作系统管理。

推送服务已接受但后台尚未回执时，调度器在有效期内退避重发同一 ID，每条含首次最多四次。发送时的信封有效期为本次提醒的剩余时间，最长 28 天，离线设备恢复联网后仍先复核作业。Worker 使用同一系统通知 tag，并缓存已展示的随机 ID；收到推送时清理超过 31 个日历日的记录，以覆盖最长作业提醒窗口内的回执中断。到期仍未确认的测试显示「未收到本机回执」。
