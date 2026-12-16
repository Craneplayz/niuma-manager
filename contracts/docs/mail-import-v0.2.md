# 邮箱自动导入 mail-import/0.2

在 [mail-import/0.1](mail-import-v0.1.md) 基础上的增量，需求见 [第二轮改进需求 v2](../../docs/mail-import/requirements-v2.md)。本文件没有提到的对象、接口和约定与 0.1 相同。列表类响应的 `contract_version` 改为 `"mail-import/0.2"`。字段名和取值由前端使用方制定，不能擅自修改。

## 新增错误码

| code | HTTP | 场景 |
| --- | --- | --- |
| `rerun_limited` | 429 | 当天重跑次数已用完（`retryable: false`） |
| `trial_changed` | 409 | 确认或跳过的试跑轮次已过期。重新读取试跑结果，请用户重新选择，不自动重提（`retryable: false`） |
| `imap_disabled` | 401 | 能连上服务器，但邮箱未开启 IMAP 或客户端登录（第三轮 R91）。服务器无法与授权码错误区分时，统一返回 `auth_failed` |

### 重跑错误（R99）

| HTTP | code | 场景 |
| --- | --- | --- |
| 400 | `invalid_request` | 请求体含有 `{}` 以外的参数 |
| 404 | `not_found` | 邮箱不存在或不属于当前用户 |
| 409 | `trial_not_ready` | 试跑正在运行 |
| 409 | `decision_conflict` | 已经提交试跑决定 |
| 429 | `rerun_limited` | 本邮箱在北京时间当天的 3 次重跑已用完 |

这些响应均返回 `error.retryable: false`。只有受理的请求扣一次重跑次数。

## 对象

### MailType（替换 0.1 的 Category）

```json
{"id": "course_work", "label": "课程作业、考试、选课", "description": "作业、测验、考试、选课、退课",
 "default": true, "kind": "task", "configurable": true}
```

`id` 与取值见需求 v2 第 2 节。`blocked` 和 `other` 的 `configurable` 为 `false`；`blocked` 的 `kind` 为 `null`。

### MailProfile

```json
{
  "contract_version": "mail-import/0.2",
  "identity": {"stage": "undergraduate", "entry_year": 2025, "department": "信息科学技术学院"},
  "types": {"course_work": true, "course_change": true, "admin": true, "personal": true, "result": true,
            "talk": true, "activity": true, "survey": false, "recruit": false, "digest": false,
            "receipt": false, "code_platform": false},
  "notes": "",
  "consent_version": "mail-2026-12b",
  "updated_at": "2026-12-09T08:00:00Z"
}
```

- `identity` 的三个字段都可以为 `null`（需求 R51）。
- `types` 只包含可设置的类型，总是完整返回（未设置过的按默认值）。
- `consent_version` 是该用户最近一次同意的声明版本；早于当前版本时，前端在保存偏好前展示新声明。
- 没有绑定过邮箱、也没有设置过偏好的用户，返回全部默认值，`updated_at` 为 `null`。

### MailAccount 的变化

- 删除 `categories` 字段。

### TrialResult 的变化

```json
{
  "items": [
    {
      "item_id": "ti_…",
      "type": "course_work",
      "content_type": "task",
      "title": "…",
      "due": {"date": "2026-12-12", "precision": "datetime", "time": "23:59"},
      "valid_until": "2026-12-12T15:59:00Z",
      "expired": false,
      "needs_review": false,
      "…": "其余字段同 0.1"
    }
  ],
  "reruns_left": 2,
  "run": 1
}
```

- `items[].type`：需求 v2 第 2 节的类型 id（不会是 `blocked`）。`content_type` 由类型表的 `kind` 决定。
- `items[].valid_until`：需求 R64，UTC 时间或 `null`。`expired` 按 R64 计算。
- `reruns_left`：当天还能重跑的次数（0–3）；已提交决定时为 `0`。
- `run`：这是第几次识别结果，首次为 1，每次重跑加 1。
- `unextracted[].reason` 中 `category_ignored` 的含义改为“该邮件的全部识别项都属于已关闭的类型”，名称不变。
- `unextracted[].type`（第三轮 R98）：`reason` 为 `category_ignored` 时，给出导致不提取的类型 id。程序过滤的邮件给出过滤所判定的类型（例如 `blocked`）；一封邮件涉及多个已关闭类型时，取事项最多的那个。其他 `reason` 省略此字段。前端用它显示“讲座，你在识别偏好里关闭了”。
- R99 增加 `unextracted[].reason = "failed"`。已完成隐私筛查的失败邮件照常返回主题、发件人和收件时间。如果原文读取中断、尚未完成隐私筛查，仅返回邮件 id、原因、空的主题和发件人字段，以及 `received_at: null`。已判定敏感的邮件仍只计数。
- R99 按本批邮件封数判断 `state`。分母为 `progress.total`，含本地过滤和敏感邮件，剔除读取时已消失的邮件。失败比例达到 80%（含）时为 `failed`，低于 80% 时为 `ready`，可提交成功事项。成功读取空收件箱为 `ready`。尚未取得本批邮件清单就中断为 `failed`。

### 邮件任务的变化（第三轮 R92）

`mailOrigin` 增加 `type`，取值为该识别项的类型 id，例如 `"type": "talk"`。之前入库的任务没有这个字段，前端按缺失处理。

### 邮件事项的截止和活动时间（R102）

- 试跑的 `items[].due` 表示提交、报名等行动的截止时间。`valid_until` 按截止时间、活动结束时间、活动开始时间的顺序取第一个已知值，以 UTC 返回。只有日期时，有效期到北京时间当日 23:59。中英文写明某日 24:00、24时或24点截止时，取该日 23:59。钟点附有 UTC 或数字偏移时，先按原时区取日末，再换算为北京时间。原文写明的当天 00:00 表示当天开始。
- 试跑确认、定时检查和补识别新建的工作区条目使用同一规则。有截止时写入 `task.due`。仅有活动时间时，`task.due` 为 `null`，将 `valid_until` 转为北京时间写入 `task.eventAt`。例如活动在 15:45 至 16:30 举行，列表和详情的关键时间取 16:30。两种时间均缺失时，`due` 为 `null`，省略 `eventAt`。待确认的旧试跑只要保存了有效期，也适用此规则。
- `GET /api/workspace` 的 `tasks.value[]` 通过 `due` 或 `eventAt` 提供显示时间。比如 `valid_until = "2027-01-31T16:15:00Z"` 的活动返回 `"due": null, "eventAt": {"date":"2027-02-01","time":"00:15","precision":"datetime"}`。只有日期的活动按有效期的 23:59 显示。
- 截止推送按用户已有提醒设置，只看待办的 `due`。定时检查的 48 小时紧急摘要也只看待办截止。活动关键时间和通知类条目均不触发这两类提醒。R64 的过期宽限仍仅用于截止时间。

### 管理员统计的变化

`trials` 增加 `reruns`（统计期内的重跑次数）。

### 工单与课程资料（R104、R105）

- 校外商业服务仅解释规则、提供可选的补充或回复渠道时返回 `no_items`。明确要求用户补交材料等操作通常归 `other`，原文明示对本人的审核决定归 `result`，学校及受委托单位办理校务的要求归 `admin`。
- 回放、录播和课件的上线或限时开放本身返回 `no_items`。明确布置的观看作业、限期完成或考前必看归 `course_work`。同一封邮件另有独立作业时提取该作业。

## 接口变化

### 解绑时移入回收站（R103）

`POST /api/mail/accounts/{account_id}/remove` 接受 `{}`、`{"delete_tasks":false}` 或 `{"delete_tasks":true}`。成功均返回 HTTP 200，例如 `{"removed":true,"trashed":2}`。字段缺省或为 `false` 时仅解绑，`trashed` 为 0。非布尔值或未知字段返回 400 `invalid_request`。邮箱不存在或属于其他用户返回 404 `not_found`。

勾选清除时，在当前应用账号内按绑定和已知的规范化邮箱地址核对来源。仅来自该邮箱的待办与通知移入普通回收站，包括已完成、已读的条目。恢复时保留原任务 ID、状态、时间和来源证据。`trashed` 只计本次新移入的条目，已在回收站的条目保留原删除时间。若任务同时关联教学网、手动文本或其他邮箱，只移除本邮箱与任务的关联。其余来源、用户编辑和任务状态保留。移除关联的邮件识别项可以在导入记录中再次加入。解绑与工作区更新在同一事务完成。

### 从导入记录加入已忽略的邮件事项（R106）

对 `GET /api/recognition/batches` 返回的 `items[]` 中 `state="ignored"` 的事项，调用 `POST /api/recognition/candidates/{id}/resolve`。`id` 使用该项的存储 ID（`items[].id`），请求体为 `{"action":"reopen","version":2}`，其中版本取自同一项的 `version`。成功返回 HTTP 200 和 `{"batches":[...]}`。该项直接变为 `applied`，列表用 `GET /api/workspace` 刷新。沿用已有任务写入协议的客户端也可带 `operation`，获得相同操作 ID 的幂等回执和工作区快照。

试跑未勾选、整次跳过或定时检查因过期而忽略的已识别事项都可加入。服务端复用保存的标题、类型、引文、截止或活动关键时间，沿用邮件去重规则。显式加入允许时间已过，也可在解绑后使用，不访问邮箱、不调用模型、不消耗重跑额度。旧版定时识别结果从已有记录恢复来源信息，当年未保存的地址字段返回空字符串。没有生成识别项的邮件没有可用于此操作的 ID。

按来源分组的导入记录默认隐藏跳过的试跑和无新增、更新或错误的检查。这些记录里的已忽略项可通过 `GET /api/mail/ignored-items` 取得，再用同一 `resolve` 操作加入。见[导入记录来源契约](import-history-v0.1.md)。

其他用户的识别项或不存在的 ID 返回 404。版本过期、该项已经处理或来源记录已清空返回 409。简单请求重复发送时，只有第一个请求生效。

### 提交试跑决定

`POST /api/mail/accounts/{account_id}/trial/decision` 在 0.1 的请求体中增加所见结果的正整数 `run`。确认、标记漏识别和跳过均携带它，例如 `{"run":2,"add_item_ids":[],"missed_mail_ids":[],"skipped":true}`。旧客户端省略 `run` 时按第 1 轮处理，格式不合法返回 400 `invalid_request`。

服务端在写事务里校验邮箱及当前轮次。试跑未就绪返回 409 `trial_not_ready`，已就绪但轮次不同返回 409 `trial_changed`，均不写决定、回执或任务。同轮同一选择重试返回原回执，同轮改变已提交的选择仍返回 409 `decision_conflict`。

### 绑定、偏好与重跑

| 方法 | 路径 | 请求 | 成功响应 |
| --- | --- | --- | --- |
| GET | `/api/mail/types` | — | `{"contract_version", "types": MailType[]}`，替换 0.1 的 `/api/mail/categories`（旧接口删除） |
| GET | `/api/mail/profile` | — | MailProfile |
| PUT | `/api/mail/profile` | `{"identity"?, "types"?, "notes"?, "consent_version"}`，只需传要修改的部分；`types` 中只需传要修改的类型 | 200 MailProfile。`consent_version` 必须是当前版本，否则 `consent_required`。不认识的类型 id、不可设置的类型、超长的 `notes` 或 `department`、超出范围的 `entry_year` 返回 `invalid_request` |
| POST | `/api/mail/accounts/{account_id}/trial/rerun` | `{}` | **202** TrialResult（`state: "running"`）。接受尚未提交决定的 `ready` 和 `failed` 试跑，`run` 加一，当天的 `reruns_left` 减一（R71、R99） |
| POST | `/api/mail/accounts` | `{"address", "password", "consent_version"}` | 同 0.1，去掉 `categories`；`consent_version` 为 `mail-2026-12b` |
| PUT | `/api/mail/accounts/{account_id}/categories` | — | **删除** |

- `GET /api/mail/providers` 返回的 `consent_version` 改为 `mail-2026-12b`。
- R100 的 `providers[].help_url` 为字符串。QQ 邮箱和北大学生邮箱返回空字符串，页面显示对应的授权码步骤。Gmail 保留 Google 官方的应用专用密码帮助页。
- R99 重跑按当前偏好重新识别已保存的原文。仅在首次读取中断时，才按绑定时的 UIDVALIDITY 和 UID 范围补读缺失原文，沿用同一批邮件。后台识别的自动重试不扣手动重跑次数。
- 偏好是按应用账号的，不需要先绑定邮箱就可以读取和保存。

## 示例：保存偏好

```http
PUT /api/mail/profile
{"identity": {"stage": "master", "entry_year": 2024, "department": null},
 "types": {"talk": false},
 "notes": "和实验室项目有关的邮件都要提取",
 "consent_version": "mail-2026-12b"}
```

```http
200 OK
{"contract_version": "mail-import/0.2",
 "identity": {"stage": "master", "entry_year": 2024, "department": null},
 "types": {…, "talk": false, …}, "notes": "和实验室项目有关的邮件都要提取",
 "consent_version": "mail-2026-12b", "updated_at": "2026-12-09T08:10:00Z"}
```

### 本次导入结果

账号可选字段 `last_import` 为 `null` 或最近一次完成的检查、已确认试跑的回执。仅在同一账号和邮箱绑定下有效。新绑定、旧版未记录编号或本次已归档时不提供定位，不按时间猜测。示例为一次定时检查。

```json
{"import_id":"mc_123","run":"check","imported_at":"2026-12-10T06:00:00Z","listed":true,
 "added":3,"updated":0,"failed":1,"failure_reason":"model_timeout","error_code":null}
```

`run` 取 `check` 或 `trial`。`import_id` 对应历史的 `importId`。本次新增、修改和识别失败数分别为 `added`、`updated`、`failed`，不含其他批次。`failure_reason` 是一项识别失败的分类，`error_code` 是邮箱连接错误码，均可为空。`listed=false` 表示没有常驻历史行，点击时仅展开本次检查的回执（无新增或连接失败），不为每小时空检查新增历史。试跑预览和跳过试跑不生成回执。
