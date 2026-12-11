# AI 任务拆解与步骤状态

```text
task-decomposition/
├── README.md             # 预览、确认和步骤操作
├── schema-v0.1.json      # 首次拆解兼容接口
├── examples-v0.1.json    # 旧版三种状态、确认和错误样例
├── schema-v0.2.json      # 带版本的重拆、确认和步骤操作
└── examples-v0.2.json    # 三种状态、重拆单行动、确认和勾选的合成样例
```

## 生成预览

登录后调用 `POST /api/decomposition/proposals`，新版请求如下。

```json
{"contract_version":"0.2","taskId":"atomic","owner":"synthetic-user","version":1,"generation":0,"conversation":[]}
```

- `owner` 取当前用户 ID，`version` 取工作区 tasks.version，`generation` 取 taskWriteGeneration。发起前等待现有保存队列，三项一起固定。切换任务或账号后丢弃旧响应。
- 可选 conversation 最多 20 条，每条为 role（user / assistant）和 content（1–4000 字，禁止全空白）。按原顺序附上追问及学生回答。后端从任务读取交付物、已完成进度、DDL 和原通知要求。无 DDL 用 null，仅有日期按北京时间当天末尾理解。
- 200 返回原样的版本、任务与账号标识，以及 status、assessment、questions、plan、replacedSteps、completedMatches 和可确认时的 requestId。预览不写任务和日历。

| status | complexity | questions | plan | requestId |
| --- | --- | --- | --- | --- |
| needs_clarification | uncertain | 1–3 个问题 | null | 无 |
| ready_to_plan | multi_step | 空数组 | 至少 2 步 | 有 |
| no_split | atomic | 空数组 | 单一行动 | 仅有旧的未完成步骤时提供 |

assessment 包括摘要、置信度、原文事实、假设和缺失信息。问题含 id、prompt、why 和 answer_options。步骤有唯一 ID、完成标准 outcome、正整数 duration_minutes、无环 depends_on 和来源 source_basis。来源只取任务 task、原材料 source:&lt;id&gt;、用户补充 conversation:&lt;从零计的对话下标&gt;。假设额外标记 assumption，不能代替真实材料。助手追问不作事实。scheduled_start 和 scheduled_end 均为 null。

## 确认与兼容性

确认前展示 `replacedSteps` 中将移除的全部未完成步骤。用户确认后按原顺序回传这些步骤的 ID，包括空数组。不要用更新后的版本重试旧预览。

```json
{"contract_version":"0.2","taskId":"atomic","owner":"synthetic-user","version":1,"generation":0,"requestId":"synthetic-replan","replaceStepIds":["old"]}
```

`POST /api/decomposition/apply` 保留已完成步骤的 ID、完成时间、交付物和历史，替换其余步骤并重新映射依赖。多步方案的 completedMatches 将预览步骤 ID 映射到可复用的已完成 ID。仅标题和明确交付物都匹配、前置工作也已完成时复用，每个已完成步骤最多匹配一次。单行动重拆始终保留一个待办。首次或仅余已完成步骤时的 no_split 只提供建议。

省略 contract_version 和版本三项时使用 [v0.1](schema-v0.1.json)。旧版 no_split 始终没有 requestId。旧版可首次确认多步方案，已有未完成步骤的多步重拆须升级至 v0.2，以免用户未看到待替换清单。

## 勾选和重开

`POST /api/decomposition/steps/status` 请求如下，status 也可用 pending 重开。

```json
{"taskId":"atomic","stepId":"new","owner":"synthetic-user","version":2,"generation":0,"status":"completed"}
```

完成需满足全部前置依赖，重开需先重开已完成的后续步骤。完成记录带时区的 completedAt，重开移除该时间。同版本同状态不写库。确认和勾选均返回 `{value: 当前账号完整任务数组, version: 当前任务集合版本}`。任务 estimatedMinutes 为未完成步骤的预计总分钟，全部完成为 0，旧步骤缺估时则省略。父任务始终由用户完成，DDL 和已有日历安排保持原值。

## 失败与回读

错误为 `{error: 提示文本}`。400 参数无效、通知或已完成/取消的任务，401 未登录，404 当前账号无此任务、步骤、方案或任务在回收站，409 账号、版本、清空代次、替换列表、重复确认或步骤依赖冲突，502 模型超时或输出不合格，503 配置不可用或队列繁忙。冲突后重读工作区，重新展示并确认，禁止自动覆盖。

两个版本的 Schema 均从 $defs 选择 proposalRequest、proposalResponse、applyRequest、applyResponse、errorResponse。v0.2 另有 stepStatusRequest 和 stepStatusResponse。测试用例只包含合成数据。
