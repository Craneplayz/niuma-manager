# 邮箱自动导入 mail-import/0.1

需求见 [邮箱自动提取待办：需求规格 v1](../../docs/mail-import/requirements.md)，规则编号（R1…）指向该文件。本契约由前端使用方制定，**字段名、取值和状态机都不能擅自修改**；确实需要改动时，在 PR 中单独列出来并说明原因。

## 通用约定

- 全部接口要求登录（Cookie 会话），只能操作当前应用账号自己的数据。访问其他账号的资源一律返回 **404**（不泄露资源是否存在）。
- 写操作沿用现有的 Origin 校验。请求和响应都是 JSON；所有时间都是带时区的 ISO 8601 字符串（UTC）。
- 列表类响应顶层带 `"contract_version": "mail-import/0.1"`。
- 错误使用现有的结构化格式：

  ```json
  {"error": {"code": "auth_failed", "message": "邮箱登录失败，请确认使用的是客户端授权密码", "retryable": false}}
  ```

  `message` 是可以直接展示给用户的中文。前端只根据 `code` 做判断，不解析 `message`。

应用会话、Origin 和管理员权限沿用共享鉴权的 401/403 与响应格式。`auth_failed` 仅表示 IMAP 登录被拒绝。

### 错误码

| code | HTTP | 场景 |
| --- | --- | --- |
| `unsupported_domain` | 400 | 域名不在已启用的服务商中 |
| `consent_required` | 400 | 缺少 `consent_version`，或版本不是当前版本 |
| `invalid_request` | 400 | 字段缺失或格式错误 |
| `auth_failed` | 401 | IMAP 登录被拒绝 |
| `not_found` | 404 | 资源不存在，或不属于当前账号 |
| `already_bound` | 409 | 当前账号已绑定这个地址 |
| `limit_reached` | 409 | 当前账号已绑定 5 个邮箱 |
| `decision_conflict` | 409 | 试跑决定已提交，且本次内容不同 |
| `trial_not_ready` | 409 | 试跑未完成就提交决定 |
| `imap_unreachable` | 502 | 连接或 TLS 失败、超时（`retryable: true`） |
| `busy` | 503 | IMAP 全局连接数已满（`retryable: true`，带 `Retry-After`） |

## 对象

### Provider

```json
{"id": "pku", "label": "北大邮箱", "domains": ["pku.edu.cn"], "password_label": "客户端授权密码",
 "help_url": "https://…"}
```

只返回已启用的服务商。

### Category

```json
{"id": "course_admin", "label": "课程与教务", "description": "作业、考试、选课、成绩等", "default": "recognize", "configurable": true}
```

`id` 取值见需求第 4 节；`other` 的 `configurable` 为 `false`。

### MailAccount

```json
{
  "account_id": "ma_8f3c…",
  "address": "someone@pku.edu.cn",
  "provider": "pku",
  "state": "active",
  "bound_at": "2026-12-09T08:00:00Z",
  "last_checked_at": "2026-12-09T09:00:12Z",
  "next_check_at": "2026-12-09T10:00:12Z",
  "last_error": null,
  "categories": {"course_admin": "recognize", "activity": "recognize", "school_admin": "recognize",
                 "code_platform": "ignore", "security": "ignore", "promotion": "ignore"},
  "counts": {"processed": 42, "filtered": 30, "recognized": 12, "added_tasks": 5, "added_notices": 3,
             "failed": 0, "held": 0},
  "trial": {"state": "ready", "decided": false}
}
```

| 字段 | 说明 |
| --- | --- |
| `state` | `active`：正常检查；`paused_auth`：授权码失效，需要重新提交（R16）；`paused_volume`：超出每日上限，等待用户恢复（R24） |
| `last_error` | `null` 或 `{"code","message","at","persistent"}`。只记录临时错误（R17），`persistent` 为 true 表示已经连续失败 24 小时 |
| `counts` | 从绑定开始累计。`filtered`：在 L1/L2 结束的邮件数；`recognized`：进入 L3 的邮件数；`held`：当前因每日上限暂停、等待处理的邮件数 |
| `trial.state` | `running` / `ready` / `failed` |
| `trial.decided` | 试跑决定是否已提交 |

不返回授权码、UID、Message-ID。

### TrialResult

```json
{
  "contract_version": "mail-import/0.1",
  "account_id": "ma_8f3c…",
  "state": "running",
  "progress": {"total": 30, "done": 12},
  "summary": {"scanned": 30, "filtered": 18, "sensitive": 2, "recognized": 10, "items": 7, "expired_items": 3},
  "items": [
    {
      "item_id": "ti_01…",
      "content_type": "task",
      "title": "提交数据结构第 5 次作业",
      "description": "…",
      "due": {"date": "2026-12-12", "precision": "datetime", "time": "23:59"},
      "course": "数据结构与算法",
      "expired": false,
      "needs_review": false,
      "evidence": ["请于 12 月 12 日 23:59 前提交…"],
      "mail": {"mail_id": "m_77…", "subject": "【作业】第五次作业发布", "sender_name": "张老师",
               "sender_address": "teacher@pku.edu.cn", "received_at": "2026-12-08T03:12:00Z"}
    }
  ],
  "unextracted": [
    {"mail_id": "m_78…", "subject": "本周讲座预告", "sender_name": "学院团委", "sender_address": "…",
     "received_at": "…", "reason": "no_items"}
  ],
  "decision": null
}
```

- `state=running` 时，`items` 和 `unextracted` 返回已经处理完的部分。前端每 2 秒查询一次，直到状态变为 `ready` 或 `failed`。
- `unextracted[].reason` 的取值：`auto_reply` / `ignored_sender` / `category_ignored` / `no_items` / `expired`。`sensitive` 类邮件**不出现**在列表里，只计入 `summary.sensitive`。
- `items` 中，过期项（`expired: true`）排在最后；其余按截止时间升序排列，没有截止时间的排在过期项之前。
- `decision` 在提交决定后变为 `{"added_item_ids": [...], "missed_mail_ids": [...], "skipped": false, "selection_changed": true, "decided_at": "..."}`。`selection_changed` 由服务端计算：最终选择是否不同于默认勾选（全部未过期项）。早期决定可能缺少这两个字段，按 `false` 读取。
- `due` 的格式和工作区任务中的 `due` 一致；没有截止时间时为 `null`。

### 任务上的邮件字段（写入工作区 `tasks`）

```json
{
  "source": "邮箱",
  "content_type": "task",
  "reviewPending": true,
  "relatedTaskId": "…",
  "mailOrigin": {"accountId": "ma_8f3c…", "mailId": "m_77…", "address": "someone@pku.edu.cn",
                 "senderName": "张老师", "senderAddress": "teacher@pku.edu.cn",
                 "subject": "【作业】第五次作业发布", "receivedAt": "2026-12-08T03:12:00Z"},
  "recognitionHistory": [{"storageId": "…", "requestId": "…", "candidateId": "…", "action": "create"}]
}
```

- `reviewPending` 只在为 true 时出现。前端通过普通的任务写入把它删掉或设为 false，就表示“保留”；服务端据此记录反馈（R38）。
- `relatedTaskId` 只出现在更新、延期、取消类通知中（R30）。按[行动与线程证据](../../docs/mail-import/change-targets.md)找到唯一可靠目标时才返回该字段。缺失时保留通知，不推断关联，不修改原任务。
- 其余任务字段与现有任务一致。

## 接口

| 方法 | 路径 | 请求 | 成功响应 |
| --- | --- | --- | --- |
| GET | `/api/mail/providers` | — | `{"contract_version", "providers": Provider[], "consent_version": "mail-2026-12"}` |
| GET | `/api/mail/categories` | — | `{"contract_version", "categories": Category[]}` |
| GET | `/api/mail/accounts` | — | `{"contract_version", "accounts": MailAccount[], "limit": 5}` |
| POST | `/api/mail/accounts` | `{"address", "password", "consent_version", "categories"?}` | **201** MailAccount（`trial.state` 为 `running`） |
| POST | `/api/mail/accounts/{account_id}/credentials` | `{"password"}` | 200 MailAccount。先真实登录，成功后才替换授权码；如果原来是 `paused_auth`，恢复为 `active`，并在 1 分钟内开始检查 |
| PUT | `/api/mail/accounts/{account_id}/categories` | `{"categories": {...}}`，只需传要修改的项 | 200 MailAccount。只对之后的新邮件生效 |
| POST | `/api/mail/accounts/{account_id}/resume` | `{}` | 200 MailAccount。`paused_volume` → `active`，暂停的邮件在当天的上限之外继续处理；其他状态下调用无效果，直接返回 |
| POST | `/api/mail/accounts/{account_id}/remove` | `{}` | 200 `{"removed": true}`（R42） |
| GET | `/api/mail/accounts/{account_id}/trial` | — | TrialResult |
| POST | `/api/mail/accounts/{account_id}/trial/decision` | `{"add_item_ids": [], "missed_mail_ids": [], "skipped"?: false}` | 200 `{"decision", "added_task_ids": [], "tasks_version": 17}`。`missed_mail_ids` 对应邮件的识别在后台进行，结果之后出现在任务列表中（R36） |
| GET | `/api/mail/ignored-senders` | — | `{"contract_version", "senders": [{"account_id", "sender_address", "source": "manual"\|"learned", "created_at"}]}` |
| POST | `/api/mail/ignored-senders` | `{"account_id", "sender_address"}` | 200 该条目。重复添加幂等 |
| POST | `/api/mail/ignored-senders/remove` | `{"account_id", "sender_address"}` | 200 `{"removed": true}` |
| GET | `/api/admin/mail-stats?days=14` | 管理员会话 | 见下文 |
| GET | `/api/mail/accounts/{account_id}/debug/recent` | 只在 development/test 环境 | `{"messages": [{"subject", "sender_address", "received_at", "reason", "attempts"}]}`，最多 200 条；production 环境返回 404 |

补充说明：
- `POST /api/mail/accounts` 和 `/credentials` 会真实登录 IMAP，最长 25 秒。前端需要显示加载状态，**不能自动重试** `auth_failed`。
- `trial/decision` 中的 `add_item_ids` 必须是该试跑 `items` 里的 id，`missed_mail_ids` 必须是 `unextracted` 里的 id，否则返回 `invalid_request`。两个数组都可以为空（选了零项，仍然算已提交决定）。用户点“跳过”时传 `skipped: true`，此时两个数组必须为空，否则返回 `invalid_request`；跳过不入库，也不作为标注数据（评测时排除），只计入统计。重复提交时 `skipped` 也参与是否相同的判断。
- 来自邮件的任务被删除时，前端如果要提供“忽略此发件人”，就调用 `POST /api/mail/ignored-senders`，`sender_address` 取自任务的 `mailOrigin.senderAddress`。

### 管理员统计

```json
{
  "contract_version": "mail-import/0.1",
  "range": {"from": "…", "to": "…"},
  "accounts": {"bound": 12, "active": 10, "paused_auth": 1, "paused_volume": 1},
  "mails": {"processed": 3400, "by_reason": {"auto_reply": 20, "ignored_sender": 80, "category_ignored": 900,
            "sensitive": 150, "no_items": 1500, "has_items": 700, "expired": 30, "failed": 20}},
  "items": {"added": 820, "flagged": 210, "kept": 160, "deleted_flagged": 40, "deleted_unflagged": 25,
            "duplicates_skipped": 90},
  "trials": {"decided": 9, "skipped": 2, "default_accepted": 4},
  "learned_ignores": 6,
  "model_calls": 2250
}
```

`trials.default_accepted`：未跳过、未改动默认勾选且未标记漏项的决定数。只包含计数，**不包含**地址、主题或任何内容。

## 示例：绑定

```http
POST /api/mail/accounts
{"address": "someone@pku.edu.cn", "password": "******", "consent_version": "mail-2026-12",
 "categories": {"activity": "ignore"}}
```

```http
201 Created
{"account_id": "ma_8f3c…", "address": "someone@pku.edu.cn", "provider": "pku", "state": "active",
 "bound_at": "2026-12-09T08:00:00Z", "last_checked_at": null, "next_check_at": "2026-12-09T09:04:00Z",
 "last_error": null, "categories": {…}, "counts": {…全部为 0}, "trial": {"state": "running", "decided": false}}
```
