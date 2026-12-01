# 作业系统提醒

从账号面板为每个浏览器明确开启。站内「通知」仍展示教学内容。设备收到的加密 Web Push 只含随机回执 ID，所有接口同源，状态响应使用 `Cache-Control: no-store`。

| 接口 | 请求与结果 |
| --- | --- |
| GET /api/push/settings?owner=当前账号ID | 请求账号须与会话匹配，返回服务状态、VAPID 公钥、本账号设备及本机最后一次测试。结构见 [Schema](../schemas/system-push.schema.json) 和 [样例](../examples/system-push.json)。 |
| POST /api/push/bind | `{owner,label,publicKey,subscription}`，subscription 使用浏览器的 `PushSubscription.toJSON()`。返回设备 id，并设置本浏览器专属的 HttpOnly Cookie。 |
| POST /api/push/unbind | `{owner,deviceId}`，解绑本人任一设备，立即撤销未展示的提醒。 |
| POST /api/push/test | `{owner,deviceId}`，仅本机可请求，202 返回 `{id,state:"queued"}`，正在处理的测试重复点击返回同一回执。 |
| POST /api/push/receive | Worker 携带本机 Cookie 与 `{id,stage:"show"}`，有效时返回 `{title,body}`，已处理或失效返回 204。系统展示 API 成功后以 `stage:"displayed"` 回执。 |
| POST /api/push/open | 当前登录账号、本机 Cookie 和 `{id}` 都匹配时返回 `{taskId}`，测试提醒的 taskId 为空。 |
| POST /api/push/renew | Worker 携带本机 Cookie 与 `{oldEndpoint,publicKey,subscription}` 更新原订阅，已解绑时返回 404。 |

账户操作带当前账号 ID，账号已切换返回 409。解绑、换号、找回密码、测试账号清空和供应商返回 404/410 都会撤销对应绑定。端点与加密材料只在登记和轮替时从浏览器交给服务端，设备列表只向本机提供端点 SHA-256 以核对浏览器订阅。失效后保留七天的设备状态以便提示重新开启。

按北京时间，具体时刻的待办在截止前 1 小时至截止前提醒，仅日期的待办在当天 09:00 至当天结束前提醒；只剩更短时间时也可提醒。每台设备对同一任务的同一截止只提醒一次。工作进程重启后在有效窗口内补查，发送及展示前均复核账号、任务和截止。测试的 `accepted` 表示供应商已接收，`displayed` 表示浏览器的系统通知接口已成功返回；用户阅读状态由操作系统管理。

推送服务已接受但后台尚未回执时，调度器在有效期内退避重发同一 ID，每条含首次最多四次。推送商可保留信封至本次提醒的剩余有效期，离线设备恢复联网后仍先复核作业。Worker 使用相同系统通知 tag，并在同源缓存中短期仅保存已展示的随机 ID，以便回执中断后确认已有通知。到期仍未确认的测试显示「未收到本机回执」。
