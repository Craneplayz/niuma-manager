# 邮件识别标注数据集 mail-label/0.1

供 `server/mail_eval.py --dataset` 使用（需求 v2 R80–R84）。一个文件是一个数据集，UTF-8 JSON。

```json
{
  "format": "mail-label/0.1",
  "name": "dev-v1",
  "source": "synthetic",
  "reference_time": "2026-12-09T12:00:00+08:00",
  "profile": {
    "identity": {"stage": "undergraduate", "entry_year": 2025, "department": "某某学院"},
    "types": {"course_work": true, "…": "同 mail-import/0.2 的 MailProfile.types"},
    "notes": ""
  },
  "mails": [
    {
      "id": "d001",
      "subject": "…",
      "sender_name": "…",
      "sender_address": "someone@example.edu.cn",
      "received_at": "2026-12-08T10:00:00+08:00",
      "headers": {"list_unsubscribe": false, "precedence": null, "auto_submitted": null, "to_count": 1},
      "body": "纯文本正文",
      "expected": {
        "reason": "has_items",
        "items": [
          {"title": "…", "type": "course_work", "due": "2026-12-12T23:59:00+08:00",
           "valid_until": "2026-12-12T23:59:00+08:00", "expired": false}
        ]
      },
      "note": "标注者备注，可为空，不参与评测"
    }
  ]
}
```

## 字段

- `source`：`synthetic`（合成）或 `real`（真实邮件）。`real` 数据集只能由维护者在本机使用，`mail_eval.py` 对它拒绝 `--details`。
- `reference_time`：评测时视为“当前时间”，用于判断过期。
- `profile`：评测时使用的用户画像，结构同 mail-import/0.2 的 MailProfile 中的 `identity`、`types`、`notes`。缺少的类型按默认值。
- `mails[].headers`：转换为 L1 所需的邮件头。`list_unsubscribe` 为真时视为带 `List-Unsubscribe`；`precedence` 取 `bulk`、`list` 或 `null`；`auto_submitted` 取 `auto-replied`、`auto-generated` 或 `null`；`to_count` 是收件人数量（群发判断的参考）。
- `mails[].expected.reason`：期望的结束原因，取值同 mail-import/0.1（`auto_reply`、`ignored_sender`、`category_ignored`、`sensitive`、`no_items`、`has_items`）。只有 `has_items` 时 `items` 非空。
- `expected.items[]`：
  - `title`：标注者心中的标题，评测用规范化标题 Dice 配对（R81），不要求逐字一致；
  - `type`：类型 id；
  - `due`：截止时间，没有时为 `null`；
  - `valid_until`：按 R64 规则得到的有效期，没有时为 `null`；
  - `expired`：相对 `reference_time` 是否过期。
  - `event_time`：可选，活动结束时间（没有结束时间时为开始时间），供标注工具换算 `valid_until`，评测忽略。
  - `time_evidence` 是可选字符串数组，逐字摘录能确定本事项截止或活动时间的主题或正文片段。活动起止可分别摘录。背景日期和其他事项的日期不作本项标注。
- `mails[].labelled`：可选，标注工具使用。为 `false` 的邮件尚未标完，评测时跳过；缺少该字段视为已标完。

## 明确时间遗漏率（R102）

在 R81 配对后的事项中，`explicit_time.paired` 统计标注明确给出截止或有效期的项数。`both_empty` 统计这些预测里 `due` 和 `valid_until` 都为空的项数，`rate` 为两者之比。未配对项由漏检率统计。

其中，预测项的证据逐字包含本项任一 `time_evidence` 片段时计入 `cited`。`cited_both_empty / cited` 得到 `cited_rate`，即引用的证据已有明确时间、两个输出时间却都为空的比例。分母为零时对应比例为 `null`。旧标注可直接计算 `rate`，补充引文后可计算 `cited_rate`。汇总只返回计数和比例。

## 存放

- 合成开发集放在仓库 `server/mail_eval_data/`，可以提交。
- 隐藏测试集和任何 `source: "real"` 的数据集**不得提交**到仓库，存放在维护者本机。
