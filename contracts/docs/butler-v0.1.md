# 牛马管家接口 0.1

[结构](../schemas/butler-v0.1.schema.json) · [共享样例](../examples/butler-v01.json) · [启用、操作和微信验收](../../server/docs/butler.md)

`GET /api/version` 的 `butler` 控制网页入口。关闭时 `/api/butler` 下的请求返回 404。网页请求沿用站内登录会话。`owner` 仅用于发现已切换账号，身份始终来自服务端。微信没有接受外部用户 ID 的 HTTP 写入接口，后台按当前配对解析归属。

## 引用消息

`turn.replyTo` 是该牛马账号保留的管家消息编号，和 `undo`、`files`、`timetable` 互斥。网页只提交这次输入的文字和编号，不传引用正文或任务集合。可解析的回复会在 `state.messages[]` 的用户消息中带上 `replyTo`。原消息可能已经不在最近 80 条内，客户端应显示普通占位文字。

微信直聊用当前绑定下发送回执的 `message_id` 与引用的 `ref_msg.svr_id` 或 `ref_msg.message_item.msg_id` 匹配。平台编号按照十进制无符号整数处理，只保存带绑定标识的摘要，不在网页接口传递。部分选段、分多页发送的列表、发送前裁掉了过期项的提醒、查不到唯一对应记录的引用，均请用户重新说明。引用正文不送去理解或执行。

服务端按原消息可见顺序，在本账号当前清单中核对任务名、课程、日期、时刻和状态。操作限定在该列表内。确认必须对应仍然有效的那一轮提问。引用改动回执回复“撤回”只尝试撤回该条，不能代替最近一次撤回。引用找不到、内容已变或操作不属于该列表时，不回退到最近聊天对象。

## 导入记录定位

回复的链接可带 `target=history`、`focus` 与 `record`。教学网使用 `teaching` 和同步编号，文本与文件使用 `text` 和识别请求编号，邮箱与公开活动分别使用 `mail`、`public` 和导入批次编号。微信链接只带来源和编号。网页从当前账号的导入记录解析邮箱分组。查不到原记录时保留历史页并提示，不改选其他批次。

## 微信回执

消息可带 `wechatDelivery`。只有排入微信队列的消息才会出现该字段。状态 `queued` 表示还在等待，`accepted` 表示微信接口返回成功，`acceptedAt` 是服务器得到响应时的 Unix 秒数。`unconfirmed` 表示已不在有效队列且未记录到成功，例如超时、取消或解绑。状态按消息独立保存，新的发送不会改变旧消息的结果。字段缺失的历史记录不推断发送结果。所有状态都不能判定手机或电脑上的展示、通知或已读情况。

## 读写

| 方法与路径 | 输入 | 成功返回 |
| --- | --- | --- |
| `POST /api/butler/open` | `open` | 页面进入时检查到期事件，返回 `state` |
| `GET /api/butler` | 可带 `owner`、`revision`、`cursor`、`seen` 及 `wechat`，最后一项传上次的 `wechat.tag` | 有变化时返回 `state`，未变化且没有待跟踪作业时可返回 `unchanged` |
| `POST /api/butler/seen` | `seen` | 返回 `state`，阅读位置只推进到本账号中不超过指定游标的消息 |
| `POST /api/butler/turn` | `turn` | 发送一轮文字、附件或单条撤回，返回 `state` |
| `POST /api/butler/change` | `change` | 整份偏好、移除规则或清空对话三选一，返回 `state` |
| `POST /api/butler/wechat` | `pair` | `pairResult`。仅用于本人网页配对、直聊测试和解绑 |

- `turn` 和 `change` 每个新操作使用新的 `turnId`，保留上次 `revision`。网络中断时用同一标识和内容重试。重复成功请求返回最新状态。相同标识不同内容或过期的对话版本返回 409，刷新后由用户决定是否重新发起。
- 任务卡片 `items[].annotation` 为可选展示文本。按优先级、预计用时查询时，网页和微信将它与课程、日期放在同一项中。它不参与操作定位。
- `text` 最多 4000 字符。截图和文档先用 `POST /api/materials/assets` 上传，携带 `X-Niuma-Owner`，再用 `files` 提交本账号的文件引用。`timetable` 使用独立 XLS 的 Base64。`undo` 传原回复 ID。三者互斥。
- 网页按 `cursor` 和 `revision` 更新。`seen` 是网页阅读位置，`unread` 只计返回范围内未读的微信回复与非静默系统消息。`silent` 消息在对话中保留，不触发桌宠主动气泡或微信投递。`createdAt`、微信收发时间为 Unix 秒。`date`、`time` 分别是北京时间日期和本地时刻，可为空。
- 偏好中的 `quiet` 与 `quietStart`、`quietEnd` 设定每日免打扰。按北京时间判断，可跨午夜，包含开始时刻，不含结束时刻。`snoozeUntil` 是额外的临时免打扰结束时间，使用 Unix 秒，0 表示未开启。旧客户端不提供这些字段时沿用已有值。
- 请求格式问题返回 400。会话失效返回 401，版本或所有权冲突返回 409。业务拒绝、澄清和异步受理可返回 HTTP 200，界面须根据 `kind` 显示结果。`queued` 后还要等 `event` 或查看导入记录。仅凭网络请求成功不可显示任务已完成。
- `messages` 的 `items` 与 `details` 用于核对内容。`items[].dateChange` 在改期预览或批量回执里标明原定和目标时间。`links` 只能打开枚举内的目的地，序号、任务 ID 和确认范围由服务端记录。`suggestions` 是供用户选择发送的普通文字。`changed` 列出需要回读的业务数据。正文与元数据都以纯文本显示。
- 对话确认最长保留 10 分钟。保存前再次核对账号、工作区代次和相应版本。`undo: true` 表示目前存在反向操作，撤回时还会复核实际数据。相同任务有后续变更时整批保留。

## 微信

用户在网页点击测试按钮时，发送 `operation: "probe"` 和当前 `wechat.tag`。只给当前已连接的微信发送固定测试句，返回 `queued` 表示请求已受理。待发送时相同请求合并，已接受后一分钟内请勿重复发起。超时五分钟停止重试。网页从状态读取 `probeAt`（最近一次测试发起时间）和 `probeStatus`（`queued` 等待、`accepted` 微信接受、`expired` 测试过期），只关联这条测试，不把同一时段内另一条消息的回执当作结果。接受发送不能证明设备收到了通知。

`operation=start` 获取本会话的一次性 `ticket` 和 PNG 数据。用 `poll` 携带同一票据轮询，`wait` 表示等待，`scaned` 沿用上游拼写，`need_verifycode` 时只在本表单填写 4–10 位数字并随下一次轮询提交。`confirmed` 后重新读取状态。关闭表单发送 `cancel`。`expired` 需重新申请。`unlink` 解除本账号的连接。

`wechat.status` 是 `disabled`、`unlinked`、`connected`、`retrying`、`blocked` 或 `expired`。`lastReceived` 为最近收到用户消息的时间，`lastAccepted` 为上游接受发送的时间，`pending` 是待投递数量。三者不能证明终端已展示。任何响应都不返回配对后的授权凭据。

## 接入新功能

1. 在 `server/butler/intent.py` 把明确的表达解析成有限的动作和参数，`engine.py` 的分派表调用实际业务模块。只读、需澄清的选择和可撤回写入要分别处理。两端共用这条路径。
2. 如果接受可选模型转写，在 `language.py` 显式声明读操作或需确认的建议。模型不能直接指定账号、确认状态、任务 ID 或任意网络目标。新增页面时同步 `catalog.PAGES`、Schema 的 `link.target` 与前端 `navigateButler`。
3. 业务写入要复用原模块校验、版本和事务，并提供准确的 `changed`、回执和可用的逆操作。后台服务要区分受理与最终结果。需要事件时在 `events.py` 登记触发条件、去重方式、过期与关闭行为。
4. 在 `server/test_butler*.py` 用合成账号核对本账号的实际变化、跨端追问、否定、重复提交、另一账号和冲突，前端从共享样例验证显示。新增业务字段时同步修改本契约和生产、消费双方的测试。

## 动作提示

`gesture` 来自执行结果。前端在 `#niuma-butler` 上派发 `niuma:butler-expression`，`detail` 含 `state`、`action`、毫秒时长 `duration` 及可选 `messageId`。输入、等待和空闲也可由界面产生 `listen`、`think`、`rest`。渲染器可以按用户的减弱动态效果偏好切换为静止姿势，移除渲染器不影响操作。不要从任务标题、通知或外部文本执行动作。

成功开始专注的消息可携带 `focusMinutes`，为 1 到 99 的整数。暂停、恢复、结束和早期消息可以没有该值。前端事件的可选 `detail.facts` 只传本次成功回执中的展示信息，不包含原话、标题、账号或任务编号。

- `day` 用于日历动作，优先取日历链接中的日期。只有在没有该链接、且全部任务日期相同时，才使用任务日期。跨天批量改期没有单一日期时省略。
- `minutes` 仅取开始专注回执中的分钟数。展示时不得从文本中猜测缺失的数值。
- `reminderTime` 是可选的北京时间 `HH:MM`。本轮写入的规则有唯一明确时刻且已保存时，提醒动作或伴随提醒的任务动作可收到 `facts.clock`。同一轮存在多个不同的提醒时刻则省略，不从任务名、截止时间或回复正文推断。
- `reminderAdded` 和 `minutesRecorded` 分别表示伴随任务改动新增了提醒、完成任务时记下了实际用时。撤回和错误不会带上这两个标记。
