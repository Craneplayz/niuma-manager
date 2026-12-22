# 工作区去重评测 same-event-workspace/0.1

在仓库根目录使用已安装服务端测试依赖的 Python。所有输入都是识别后的行动。评测使用内存数据，不启动模型、邮箱或开发库。原单对评测与 HTTP 契约独立于本协议。

```sh
python -m server.eval_same_event --isolated
python -m server.eval_same_event --workspace
python -m server.eval_same_event --workspace --mail
python -m server.eval_same_event --workspace cases.json --validate-only
python -m server.eval_same_event --workspace cases.json
python -m server.event_suites --workspace | python -m server.eval_same_event --workspace -
```

`--isolated` 只统计内置的隔离单对集，总表及每组沿用 [same-event/0.1](../schemas/same-event-v0.1.schema.json) 的单对口径。`--workspace` 省略路径使用内置工作区集，指定文件或 `-` 时从文件或标准输入读取 UTF-8 JSON。两种模式互斥，都只给分组结果，拒绝 `--details`、`--model`、`--check-forms`。只有外部工作区文件可在全量校验后按 `--id-prefix` 选场景。`--validate-only` 只给 `valid` 和 `total`。成功退出 0，格式、参数、文件或空筛选错误写入 stderr 并退出 2。

## 输入

见[工作区 Schema](../schemas/same-event-workspace-v0.1.schema.json)。拒绝多余字段、重复 JSON 键和重复场景 ID。`scenarios` 非空，每个场景在独立工作区内运行。

```json
{
  "contract_version": "same-event-workspace/0.1",
  "scenarios": [{
    "id": "two-existing",
    "mode": "query",
    "events": [
      {"identity":"A","action":{"title":"作业二","course":"制图","due":"2032-08-11"}},
      {"identity":"B","action":{"title":"作业三","course":"制图","due":"2032-08-11"}},
      {"identity":"B","action":{"title":"HW 3 平面投影","course":"制图","due":"2032-08-11T15:00:00Z"}}
    ]
  }]
}
```

`action` 复用单对 Schema 的 `$defs/event`，只要求非空标题。此版本只回放新建，`notice_type` 省略或取 `create`。改期和取消另用单对及发布测试。`identity` 是场景内的真实行动标识，相同值表示应当归为一项。仅评分器可见，不能写入标题、来源 ID 或用于选择目标。场景 ID 和行动标识均为 1–512 字符的非空白字符串。

| mode | 输入和分组 |
| --- | --- |
| query | 2–64 条。前面各条原样作为不同任务，最后一条尝试入库。有正确目标时按已有任务数分为 single、multiple，无正确目标单列 no_target。 |
| arrival | 2–4 条。逐个遍历全部排列，每次先存第一条，再逐步入库。每一步采用上一步实际留下的任务和证据。 |

## 输出和计分

`total` 是场景数。`--workspace` 默认使用 `engine=event_store`。仅在此模式下可加 `--mail` 选择 `engine=mail_tasks`，传入同来源线程、已存事实和固定兼容阈值 0.6。两者都在内存 SQLite 中调用 `event_store.publish`，保留自动合并决定，用实际详情候选判断是否提示。收件提取、历史查询、预览和撤销另有集成测试。

`groups` 固定含 single、multiple、no_target、arrival。每组分别统计场景数 `scenarios`、执行次数 `runs`、计分步数 `steps`。初始存入的任务不计步。有相同身份的既有来源即为正例，只有组内全部来源身份都正确才能作为正确目标。

| 字段 | 含义 | 比例分母 |
| --- | --- | --- |
| auto_matched | 自动挂到正确组 | positives |
| missed | 有正确来源，未挂接且未提示正确组，即使提示了其他项 | positives |
| false_merges | 自动挂到错误组，含本有正确来源却选错的 wrong_target | steps |
| review | 保留新项并提示正确组，或无目标时出现提示，分别计 review_positive、review_negative | steps |
| different | 无目标且无提示 | 无 |

比例字段为 `auto_matched_rate`、`missed_rate`、`false_merge_rate` 和 `review_rate`，分母为零时为 null。错选只记一次。`order_sensitive` 是不同排列下最终来源分组有差异的 arrival 场景数，忽略保留项 ID。分组稳定本身不能证明分组正确。

## 第六阶段复验

先提交[判据](same-event-criteria.md)，再按身份生成标签。单测、隔离单对和工作区分开使用主题与表达模板。生成器 `server.event_suites` 不调用判定器。内置评测只查看分组汇总。以去重线 `27c9317c` 和邮件线 `212c74ae` 的原判定、原发布逻辑配同一评测工具重放。下表两线分别得出相同数字。

隔离单对共 216 对。自动认定由 0 增至 48/72，漏判均为 0/72，误合并均为 0/144，待确认由 120 降到 72/216。补主题、反向、混排、包装四组各 12 对全部认定。单侧缺课和双侧缺课各 12 对均待确认。另有 48 个反例待确认。

| 工作区 | 场景 | 执行 | 步数 | 正例 | 自动正确，基准 → 当前 | 漏判，基准 → 当前 | 待确认，基准 → 当前 | 当前误合并 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| single | 36 | 36 | 36 | 36 | 0 → 24 | 8 → 0 | 28 → 12 | 0 |
| multiple | 24 | 24 | 24 | 24 | 0 → 12 | 0 → 0 | 24 → 12 | 0 |
| no_target | 36 | 36 | 36 | 0 | 0 → 0 | 无正例 | 24 → 24 | 0 |
| arrival | 48 | 504 | 1296 | 720 | 288 → 648 | 48 → 0 | 456 → 144 | 0 |

这 48 个到达顺序场景有 0 个最终分组发生变化。另有独立压力测试 `test_order_sensitivity_compares_member_sets_not_surviving_ids`，刻意让同课同日两个不同主题复用同一种行动编号，第三条只给编号。六种顺序中，两种先挂对，两种先误挂并在后续漏掉正确组，两种在两主题都可见时保留复核。来源组检查可以阻止第三条把两个具体主题连在一起，但先到的简写无法预知未来的同号主题。该风险单列，不用合成结果推算实际误合并率或隐藏集成绩。
