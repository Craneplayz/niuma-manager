# 导入记录来源 import-history/0.1

需求见 [导入记录按来源整理](../../docs/import-history/requirements.md)。本文件只描述新增的字段和接口。字段名和取值由前端使用方（维护方）制定，实现方不能擅自修改；确需调整时，先在 PR 里提出。

## 识别批次的新增字段

`GET /api/recognition/batches` 返回的每个批次增加以下字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `importKind` | `"teaching"` \| `"mail"` \| `"text"` \| `"public"` | 来源类别（H1），总是存在 |
| `importMail` | 对象或省略 | 只在 `importKind` 为 `"mail"` 时出现，见下 |

`importId` 和 `importedAt` 沿用现有字段，含义如下：

- `importId`：同一条导入记录内所有批次的这个值相同。一次邮件试跑、一次定时检查，各自对应一个 `importId`（H2）。
- `importedAt`：这条记录的时间。定时检查取检查开始的时间，试跑取用户确认加入的时间。

`importMail`：

```json
{"accountId": "ma_8f3c…", "address": "someone@qq.com", "run": "check", "unbound": false}
```

- `run`：`"trial"`（试跑）、`"check"`（定时检查）或 `"legacy"`（H5 中无法判断属于哪次检查的旧批次）。
- `unbound`：该邮箱已解绑时为 `true`（H6）。

定时检查加入或更新任务、通知，或出现识别错误时，才会出现在导入记录里（H3）。

单独查找可补加的邮件事项时，使用 `GET /api/mail/ignored-items`。响应为 `{"items":[...]}`，每项沿用识别批次的 `id`、`version`、`state="ignored"` 和 `candidate`。结果包括本人已决定的试跑和定时检查，整次跳过、检查只识别出过期项或邮箱已解绑时也可查询。未确认的试跑、被重跑替换的轮次和已归档记录均排除。查询不创建导入记录。能确定原邮箱时，该项的可选字段 `importMail` 仅含 `accountId` 和 `address`，旧记录缺少地址时返回空字符串。前端按原绑定区分同名事项，不推断未知来源。查询后若已在其他页面归档，加入时返回 409。加入操作沿用 [R106](mail-import-v0.2.md#从导入记录加入已忽略的邮件事项r106)。

## 公开活动导入记录（H4）

| 方法 | 路径 | 成功响应 |
| --- | --- | --- |
| GET | `/api/sources/public/imports` | `{"contract_version": "import-history/0.1", "imports": PublicImport[]}`，按时间倒序，最多 50 条 |

```json
{"import_id": "pi_…", "imported_at": "2026-12-10T06:00:00Z", "source_label": "北大讲座",
 "added": [{"task_id": "t_…", "title": "…"}]}
```

`added` 中已被用户删除的任务仍然列出，前端负责显示其状态。

## 不变的部分

- 教学网同步记录仍来自 `/api/sources/sync-runs`，文本导入记录仍来自 `/api/recognition/text-jobs`。前端分别归入"教学网"和"文本与文件"。
- 归档（`/api/recognition/imports/archive`）和重试的行为不变。归档邮件记录时，按 `importId` 整条归档。

## 从结果定位单次导入

教学网状态使用 `run_id`，若列表中没有这轮检查则按编号读取单次回执。邮箱使用当前绑定的 `last_import.import_id` 和 `account_id`，详见 [邮箱回执](mail-import-v0.2.md)。粘贴识别和文件结果使用 `request_id` 匹配所属批次。跳转时展开来源和邮箱，优先展示本次未完成的条目，目标超出前十条时单独显示。回执已失效或归档时提示无法查看，不跳到其它批次。
