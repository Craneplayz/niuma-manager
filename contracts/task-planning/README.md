# 学习规划与日历

```text
task-planning/
├── README.md         # 登录后的预览、重排、采纳、查询和锁定
├── api-schema.json   # 浏览器接口的 JSON Schema 2020-12
└── api-examples.json # 合成请求、提案和日历样例
```

浏览器接口见 [Schema](api-schema.json) 的 $defs 与[样例](api-examples.json)。估时服务仍用 [2.0 协议](../../docs/backend-harness-alignment.md)。所有接口须登录。先等现有保存队列完成，固定工作区的 `owner = taskWriteOwner`、`version = tasks.version` 和 `generation = taskWriteGeneration`。预览和确认兼容同时省略三项的旧客户端。新版请全部提交，切换账号后丢弃旧响应。

## 生成预览

`POST /api/planning/proposals` 接受下列可选字段，默认请求为 `{}`。

| 字段 | 含义 |
| --- | --- |
| taskIds | 非空、无重复的当前账号任务 ID 数组。显式选择时只排有 DDL 的任务 |
| replan | 默认 false。设为 true 时纳入已有安排的任务，只能替换选中任务可移动的未来时段 |
| availability | 仅本次使用的完整学习时间，含 HH:MM 格式的 startTime、endTime 和不重复的 weekdays。周日为 0，周六为 6 |
| unavailable | 仅本次避开的时段数组，每项有带时区的 startAt 和 endAt，最多 366 段 |
| owner、version、generation | 同一份工作区快照的账号、任务版本、清空代次 |

未提供临时学习时间时使用账号设置，尚未设置则使用周一至周五 19:00–22:00。时间均按北京时间处理，区间左闭右开。默认排除通知、已完成、已取消、回收站、步骤全完成、已有安排和标记无需规划的任务。显式指定 taskIds 且 replan 为 true 时可纳入标记无需规划的任务。默认范围中无 DDL 的任务只估时并提示。

无步骤的任务可手填 `estimatedMinutes`。在 `PUT /api/tasks/delta` 的 changes 或 `PUT /api/data/tasks` 的 value 中提交完整任务，清空时删除该键。工作区保存层透传该字段，规划器只认 1–100000 的 JSON 整数分钟，字符串、布尔值、小数或越界值均视为未知。存在步骤时只看未完成步骤，每项须有有效分钟数且合计不超过 100000，缺一项也不使用父任务估时。仅所选范围内有未知工时才需要估时服务。

排程同时避开已有安排、课程、考试和临时不可用时段。旧版日期字符串按当天截止，带时区的截止时间换算到北京时间。旧版任务中未带偏移的本地截止时间按北京时间读取。新提交的时段仍须带时区。缺少结束时间的历史安排按一小时占用，锁定时按同一区间抵扣。预览不改写旧记录。没有确切时间的考试占用全天。只计算尚未过去且在 DDL 前的锁定时间，重叠部分只计一次，关联已完成或已移除步骤的时间不抵扣新工作。

当估时未配置、超时、额度不足、队列繁忙或服务不可达时，范围内只要有已知工时，仍返回 200 并只为这些任务排程。未知工时任务保留全部旧安排，重排时这些时段仍占用日历。若全部工时未知，估时不可用则返回 503，不创建提案。估时服务成功响应但结果不合法时仍拒绝提案。

200 响应包含以下信息，部分排程见样例 `partialResponse`。

- requestId、owner、version、generation、timetableVersion 和 availabilityVersion 对应生成快照。预览不修改任务、学习时间或日历。
- estimates 是按任务 ID 记录的剩余总分钟，priorityOrder 按风险排列，含 rank、level、availableMinutes、estimatedMinutes、slackMinutes 和 reason，其中 estimatedMinutes 是抵扣锁定安排和本次保留的未来安排后尚需排入的分钟。
- blocks 含 taskId、stepId、title、startAt、endAt。对能确定时长和依赖的步骤按顺序切分。没有子步骤、步骤工时不全或已有锁定时段导致无法可靠归属时，stepId 可为 null。未完成步骤存在循环依赖时，该任务的新时段不关联具体步骤，stepId 为 null，其他任务照常分段。
- warnings 可直接展示，估时不可用时汇总跳过的任务数。shortfalls 逐项给出 taskId、missingMinutes 和 reason，按下表展示。空方案不提供采纳入口。
- replannedTaskIds 仅列出采纳后会移除旧安排的任务。未排出新时段的任务保留全部旧安排。排程器沿用本次估时，避开保留的时段，按锁定时段的规则抵扣其中尚未开始的安排，不改变原有锁定状态。替换清单只在服务端保存。

| reason | missingMinutes | 展示含义 |
| --- | --- | --- |
| no_estimate | null | 还不知道要多久，先拆解或填写预计用时。该任务不会出现在 estimates、priorityOrder、blocks 或 replannedTaskIds |
| no_deadline | 正整数或 null | 没有截止日期，未排程。仅有活动时间且工时未知时为 null |
| insufficient_time | 正整数 | 截止前还缺多少分钟 |

显式选中只有 `eventAt`、没有 `due` 的任务时，返回 `no_deadline`，仅使用已知工时，不调用模型估算该任务。单选也返回 200，混选时其他任务照常排程。活动时间不充当截止日期，已有安排仍占用日历。其他范围中工时与截止日期同时缺失且估时不可用时返回 `no_estimate`。按 taskId 从工作区取任务名，先判断 reason 再格式化分钟。修改预计用时后须等保存成功再重新生成。

本地排程至少预留一分钟确认时间，向上取到五分钟刻度。排队或估时过程中原安排已开始，或新安排距开始不足一分钟时，复用估时重新排程。已开始和锁定的安排不会被替换。自动排程最多查看未来 366 天。

## 采纳与锁定

`POST /api/planning/apply` 传 `{requestId,owner,version,generation}`。服务端检查方案归属、任务、课表及长期学习时间版本、时段是否过期和替换范围，成功后在同一事务消费方案并写入任务 plans。新时段的 proposalId 即 requestId，origin 为 ai，isLocked 默认为 false。未确认不会写入。到回包时已过期请重新预览，不可修改版本后重放。兼容旧客户端采纳空方案时仅消费方案并递增任务版本。

`POST /api/planning/blocks/lock` 传 `{taskId,blockId,isLocked,owner,version,generation}`。布尔值 true 锁定，false 解锁。同版本重复设置相同状态不增加版本。锁定不修改时段位置。

两个写接口均回 `{value: 当前账号完整任务数组, version: 任务集合版本}`。同步任务缓存、通知其他窗口并重新读取当前日历区间。DDL 和父任务完成状态保持不变。

## 读取已采纳安排

`GET /api/planning/blocks?from=2026-12-01&to=2027-01-01` 按北京时间日期查询与区间相交的完整时段。起始日计入，结束日不计入。跨日时段保留原始边界。返回 `{owner,version,generation,blocks,warnings}`，按开始时间排序。

每个时段含 id、taskId、taskStatus、stepId、proposalId、title、startAt、endAt、origin、isLocked。历史数据缺失步骤或来源时为 null，缺失锁定标记时为 false，缺失结束时间时沿用一小时的旧约定。无法解析的历史记录保留原数据并返回提示。取消和回收站任务不展示，已完成任务保留历史。日历按 id 和 taskId 标识学习时段，作业截止日期从任务 due 单独读取。

## 错误

统一返回 `{error: 提示文本}`。400 表示参数、日期或选择范围无效，401 表示未登录，404 表示当前账号没有该方案或时段，409 表示账号、版本、锁定、过期、已有数据异常或重复确认，502 表示结果校验或规划处理失败，503 表示全部任务工时未知且估时不可用。发生 409 时回读工作区并重新生成预览。失败、取消预览或冲突均保留原安排。
