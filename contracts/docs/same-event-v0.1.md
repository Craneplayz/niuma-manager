# 同一事件判定 same-event/0.1

## 离线评测输入

在仓库根目录使用 Python 3.11+ 与 server/requirements.txt 中的 jsonschema 和格式校验依赖。无需启动 API、数据库或模型。开发集见 [JSON 样例](../examples/same-event-v01.json)，字段见 [Schema](../schemas/same-event-v0.1.schema.json)。

```sh
python -m server.eval_same_event /path/to/cases.json --validate-only
python -m server.eval_same_event /path/to/cases.json --details
python -m server.eval_same_event
```

省略路径跑开发集，路径 `-` 从标准输入读 UTF-8 JSON。成功退出 0，输出单个 JSON 对象；非法文件或格式退出 2，错误写 stderr，拒绝未知字段、重复键和重复用例 ID。每对样本独立，不在评测时学习别的样本。

```json
{
  "contract_version": "same-event/0.1",
  "cases": [
    {
      "id": "dsa-3",
      "left": {"title":"第3次作业","course":"数据结构与算法","due":"2026-12-14","source":"teaching_web"},
      "right": {"title":"Re: HW3 催交","course":"DSA","due":"2026-12-14T15:59:00Z","source":"email"},
      "expected": "same"
    }
  ]
}
```

`cases` 非空，id 是非空白唯一字符串。left 是已有行动，right 是新提取的行动，均为**同一登录账号下的结构化结果**，每侧只要求非空 title。expected 只允许 same 或 different，标签不参与判定。一封邮件中两项行动要分开配对。

| 可选字段 | 值与含义 |
| --- | --- |
| course | 课程或项目名，允许空串、null。班号、学期有区分意义。 |
| due | null、YYYY-MM-DD、带时区的 RFC3339 整分钟时间（含 :00 秒，统一转北京时间），或工作区 `{"date":"2026-10-20","precision":"datetime","time":"09:30"}` / `{"date":"2026-10-20","precision":"date"}`。相对日期先由上游按消息发布时间解析，不用执行当天补日期。 |
| source | 来源字符串，推荐 teaching_web、email、manual、wechat、public。 |
| native_id、thread_id | 非空字符串，提供时必须有 source。原生记录 ID、邮件线程 ID 均须预先按来源账号隔离；同一来源内才可比。不能填每次生成的 request_id 或候选序号。 |
| attachment_sha256 | 该行动引用的一个已核验附件的字节散列，64 位小写十六进制。 |
| role | deadline、registration、event_start、unknown。报名与出席为不同动作。 |
| notice_type、target_reference | create（默认）、postpone、update、cancel、uncertain；目标原文可为 null。变更指向原行动时标 same，保留变更通知，不直接改任务。 |
| content_type | task（默认）或 notice。普通告知与待办不自动互相吞并。 |

## 评测口径

`--details` 另给每条的 id、expected、decision 和 reason。decision 取 same、different、review。same 表示有足够证据认定同一行动，变更场景对应自动关联。review 留给用户判断，不能据此删除或覆盖任务。输出包含 total、positives、negatives、按标签分行的 confusion 和以下计数与比例，分母为零时比例为 null。

| 计数 | 比例 | 分子 / 分母 |
| --- | --- | --- |
| missed | missed_rate | same 判 different / 全部 same |
| false_merges | false_merge_rate | different 判 same / 全部 different |
| review | review_rate | 判 review / 总数 |
| not_auto_matched | not_auto_matched_rate | same 判 different 或 review / 全部 same |

评测只衡量单对判定。多目标歧义、已编辑任务、决定回放、提醒和并发由服务端集成测试覆盖。
