# 实际用时与个人周回顾

## 完成后补记

见 [Schema](minutes-schema.json) 和[样例](minutes-examples.json)。以下接口都使用当前普通账号会话，失败返回 `{error}`。400 表示参数错误，401 表示未登录，404 表示任务不存在或在回收站，409 表示账号、版本、代次或可填写状态发生冲突。发生冲突请保留输入，重新读取并让用户确认。

- `GET /api/workspace?panel=preferences` 只取 `preferences` 样例中的账号与设置。空账号返回关闭、版本 0，不创建工作区记录。
- `PUT /api/data/preferences` 按 `savePreferences` 写入，返回 `{version}`。必传打开时的 owner，旧版省略账号的请求现在会返回 400。默认关闭。启用后，手动完成单项作业时在成功提示中提供「记录用时」，点击才显示表单。忽略后提示自动消失，仍可在周回顾补记。通知与批量操作不提示，读取失败不影响任务保存。
- `GET /api/completion-minutes?taskId=…` 只返回该作业的 `minutes`。未填为 null。只允许已完成、未移入回收站的任务，通知不适用。
- `PUT /api/completion-minutes` 把上述结果的 actualMinutes 改为大于 0 且不超过 100000 的分钟数再提交，允许小数。version 是任务集版本，generation 是清空代次，feedbackVersion 是用时集合版本。返回更新后的同形结果。保存只递增 feedbackVersion，任务版本不变。不要把此结果当成完整任务或反馈缓存。
- 专注面板原有的 `PUT /api/data/feedback` 仍写完整集合。两条路径共享版本和每任务一份当前用时的语义。重开保留既有反馈，单项编辑只替换该任务的记录，永久删除沿用现有清理规则。

合并重复任务后只按保留项统计完成和填写的实际用时。撤销后恢复另一项的原记录，专注秒数始终按真实运行段计一次。永久删除整个合并组时，删除组内填写的用时，历史专注保留为未关联时间。

## 专注轮次

沿用 [focus v0.1](../schemas/focus-timer-v0.1.schema.json) 和 `PUT /api/data/focus {owner,version,value}`。每次开始、暂停、继续和提前结束都等保存回执 `{version}`。已有计时器无需额外发请求。账号或版本不符返回 409。重复保存同一状态、刷新和查询不增加轮次。

- 每次成功开始记一轮。暂停截短当前段，继续新增同一轮的运行段。自然结束以计划结束时间封顶，即使浏览器关闭也能计时。提前结束只认本段增加的整秒数。未结束时只统计到读取时刻。
- 以客户端的 endsAt 减去本段 remaining 推算起点，允许最多 60 秒传输延迟，超出或超前时按服务端接收时间起算。已失效的旧计时、孤立的结束状态和 settledSecondsByTask 都不能补造历史。相邻区间按累计整秒之差切分，暂停时间不计。
- 课程取轮次开始时的课程名。未关联和永久删除任务的用时保留为未关联秒数，删除时解除历史任务和课程关联。测试账号清空会删除该账号的运行段。计时写入失败时，计时和历史一同回滚。

## 个人周回顾 v0.1

`GET /api/review/weekly?week=2026-12-11` 只读当前账号，见 [Schema](weekly-schema.json) 和[样例](weekly-example.json)。week 可省略，默认今天。只接受一个有效的 YYYY-MM-DD，不接受其他筛选参数。400 日期或参数错误，401 未登录。所有数据来自同一读取快照。切换账号、代次或选择周后丢弃迟到响应。

- 北京时间周一零时至下周一零时，包含 weekStart，不含 weekEnd。asOf 是本次统计时刻。按周切换可直接用 weekEnd 查下一周。
- completionBasis 固定为 current_tasks。按当前保留的已完成作业的 completedAt 归周。单项勾选、专注完成和批量操作均记录操作时的北京时间日期，保留已有记录的精度。重开后不再计为完成，再完成按最近一次计一次。删除、回收站、取消和通知不计。undatedCompleted 是账号中缺可用完成日期的作业数，无法归周。改过的标题、课程、截止日以当前值为准。
- completed 给出作业清单。late=true 属于 lateCompleted 子集。精确时间换算至北京时区，严格晚于截止才计为迟交。日期级截止允许当日全天。没有有效截止，或只有完成日期且当天有精确截止时刻，late 为 null 表示无法判断。stillOverdue 列出本周到期、截至 asOf 仍未完成且已过期的作业，不复原当时的待办列表。活动开始时间 eventAt 不作截止。
- actualMinutes 是这些已完成作业当前确认的用户填写分钟数，补记也归完成周。每项只算一次，缺失为 null，合计时跳过，actualCount 是已填写数。重开保留原反馈。focusSeconds 是本周实际计时秒数，含 unlinkedFocusSeconds。两者不可相加。courses 按课程名分组，null 表示有关联任务但无课程。未关联专注单列，不放入课程。没有排序打分或课程排名。
- focusHistoryStart 是该账号开始记录的第一段专注起点，未记录为 null。focusCoverage 表示从周初到本周结束或 asOf 之间的历史覆盖，none 表示无覆盖，partial 表示从周中开始，full 表示已从周初覆盖。无覆盖时请显示“暂无计时记录”，部分覆盖显示起点，不推断更早时间为零。
