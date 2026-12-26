# 同一事件判定 same-event/0.1

邮件试跑、确认和定时导入与教学网、一句话添加共用同一套重复项决定及撤销接口。仅服务端使用按邮箱隔离的线程依据，详情和摘要均不返回线程键。短回复的变更关联同样可以标记不同和撤销。详见[邮件变更和重放边界](../../docs/mail-import/change-targets.md)。

## 离线评测输入

在仓库根目录使用 Python 3.11+ 与 server/requirements.txt 中的 jsonschema 和格式校验依赖。无需启动 API、数据库或模型。开发集见 [JSON 样例](../examples/same-event-v01.json)，字段见 [Schema](../schemas/same-event-v0.1.schema.json)。

```sh
python -m server.eval_same_event /path/to/cases.json --validate-only
python -m server.eval_same_event /path/to/cases.json --details
python -m server.eval_same_event /path/to/cases.json --details --check-forms
python -m server.eval_same_event
python -m server.eval_same_event --isolated
python -m server.eval_same_event --workspace
python -m server.eval_same_event --id-prefix s2-
python -m server.eval_same_event --id-prefix s3- --details
python -m server.eval_same_event --id-prefix s3- --model stub
python -m server.eval_same_event --id-prefix s4- --check-forms
python -m server.eval_same_event --model stub --details
python -m server.eval_same_event /path/to/cases.json --model /path/to/recorded.json --details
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
| auto_matched | auto_matched_rate | same 判 same / 全部 same |
| not_auto_matched | not_auto_matched_rate | same 判 different 或 review / 全部 same |

默认评测只衡量单对判定。`--isolated` 另跑隔离单对集，`--workspace [FILE|-]` 按场景回放已有任务和新来源。两个新模式只给分组汇总，见[工作区协议与计分](same-event-workspace-v0.1.md)。用户手改、决定、提醒和并发由服务端集成测试覆盖。评测输入的 due 是提取后的事实。实际识别入口使用识别卡的 deadline 字段，时刻偏移须与 timezone 一致，例如 Z 配 UTC。

### 分组与录制回放

`--id-prefix s2-` 选择第二阶段 102 对，`--id-prefix s3-` 选择第三阶段 100 对，`--id-prefix s4-` 选择第四阶段 80 对。先校验整份输入，再按前缀统计。外部集可使用自己的前缀。没有匹配项时退出 2。

`--check-forms` 额外输出 `forms.variants` 和 `forms.mismatched_ids`。每条样本保留左右侧各自的实际精度、来源和 ID，遍历以下等价表示的组合，比较归一化特征、规则结论和原因码。变体不重复计入评测分母，也不为变体调用模型。发现差异时仍输出完整报告，退出 1。不能同时使用 `--validate-only`。

| 原始信息 | 等价表示 |
| --- | --- |
| 已知日期 | 日期字符串、precision 为 date 的工作区对象 |
| 已知时刻 | Z、+08:00、北京时间的 datetime 对象，包括 UTC 换日 |
| 缺课程 | null、空串 |

日期和具体时刻有不同的信息量。兼容同日不意味着可以推断未提供的分钟。测试另外验证同课同编号的普通行动在不同精度搭配下保持结论一致。两端都有明确时间且不一致时继续保护冲突。

`--details` 的 `rule_sha256` 是运行时导入的 `same_event.py` 文件摘要。可与当前工作树 `shasum -a 256 server/same_event.py` 核对。每条 `details[].signals` 输出判定时的证据状态，方便在本地汇总未命中原因。course、day、minute、numbers 分别表示课程、北京时间日期、分钟和带单位编号的关系，取 equal、unequal、one_missing、both_missing。course 还可直接给出 section、term、level、course、unknown_course_alias 等冲突或歧义。exact_title、same_role、reminder、same_source、same_record、same_thread 均为布尔值。signals 不含标题、具体日期、课程名、编号或来源 ID。报告仍含用例 ID 和可能来自录制的理由，请按本地数据管理。

启用 `--details` 时，遇到进入标题打分的样本会额外输出 `details[].overlap`。结果只含计数和布尔值。`score` 是 0–100 的规则分，`lexical_points` 是其中的标题分，`common_chars` 为最长共同片段的字数。`same_course`、`abbreviation`、`same_minute`、`numbered` 表示同课、可推导简称、同一分钟、同类型同编号。`framing` 表示提醒语气，`covered` 表示未匹配部分均可解释，`supported` 表示满足必要条件。只有 `supported=true` 且 `score>=76` 才由此规则判为 `same / action_overlap`。直接命中、冲突和不适用此规则时可没有 overlap。完整权重见[设计](../../docs/dedup/design.md)。HTTP 不返回这些分数。

默认只跑规则。`--model stub` 使用恒答 same 的桩，专门检查保护规则。`--model FILE` 从 UTF-8 JSON 对象读取录制结果，键为原样本 ID，值为只含 decision 和 reason 的对象。示例可配合默认开发集使用。

```json
{
  "paraphrase": {"decision":"same","reason":"同一门课的系统设计文档，提交日相同"},
  "lost-course": {"decision":"review","reason":"缺少课程信息"},
  "generic": {"decision":"different","reason":"仅知通用标题，缺乏关联依据"}
}
```

decision 限 same、different、review。reason 为 1–160 个可打印字符，不能全为空白。未知 ID、重复键、非法预测或额外字段会报错，可用 `--validate-only` 同时校验输入和录制。没有录制的样本沿用规则。恒定桩和回放都不启动服务、不读取模型配置、不联网。只给允许辅助的 review 配对应用预测，规则 same、different 及时间冲突等受保护的 review 不可翻转。即使预测 same 仍要通过课程、时间、编号和主题核验，依据不足降回 review。在线和离线使用同一保护函数。

组合模式把保护后的建议作为模拟最终判定计算 confusion。assisted 统计进入建议处理且有有效返回的数量，包含被降回 review 的结果。`--details` 另保留 rule_decision、rule_reason 和 assisted，使用建议时 reason 为建议解释。离线对每个样本独立回放，不受在线查询次数限制。恒定桩的得分只反映程序行为，不能当作真实模型的效果。

## 登录用户接口

`items[].due` 和 `sources[].due` 保留工作区或来源中的时间表示，支持日期对象、日期或时间字符串以及 null。列表中的任务完成状态沿用工作区的 `completed`。

沿用会话 Cookie、同源写入保护和工作区任务格式。[请求和响应 Schema](../schemas/same-event-api-v0.1.schema.json) 的 list、summary、request、receipt、error 对应下表。路径中的 id 用 encodeURIComponent 处理。没有新的模型接口。

| 方法与路径 | 请求 | 成功响应（均 HTTP 200） |
| --- | --- | --- |
| GET /api/tasks/duplicates/summary | 无 body | summary，含 owner、generation、tasks_version、contract_version 和 items，只有存在候选的任务 |
| GET /api/tasks/{id}/duplicates | 无 body | list，含 owner、generation、tasks_version、task_id、items、sources、decisions、contract_version |
| POST /api/tasks/{id}/duplicates/merge | 公共写字段 + other_id | receipt，保留路径所指任务，另一项移出任务数组，来源历史并入保留项 |
| POST /api/tasks/{id}/duplicates/different | 公共写字段 + other_id | receipt，两项均保留，不再互相提示 |
| POST /api/tasks/{id}/duplicates/undo | 公共写字段 + decision_id | receipt，撤销一个现行决定，包括自动合并 |

清单按工作区版本拉一次摘要，不需要逐条展开详情。同一对在两侧各计一次。只在 owner、generation 和 tasks_version 都与本地已保存的工作区一致时显示角标。未出现在摘要里的任务计为零。服务端按库、账号、代次、任务版本缓存 32 份摘要，写入和撤销后按新版本拉取。摘要和写接口不触发推理。

前端按 task_id 建索引，possible_duplicate 大于零时显示“可能重复”，change 大于零时另显示“关联变更”。两种计数均为可查看的另一任务数。已收起来源、已排除配对和历史决定均不计入角标。清单展示不需要改写任务或逐项发通知。请求失败时隐藏过期角标并允许重试，不能把请求失败解释成已无重复。

```json
{
  "contract_version":"same-event/0.1","owner":"alice","generation":0,"tasks_version":7,
  "items":[{"task_id":"a","possible_duplicate":1,"change":0},{"task_id":"b","possible_duplicate":1,"change":0}]
}
```

列表样例（合成任务）。每个 item 都是一个仍然存在的独立条目。relation 为 possible_duplicate 时标记“可能重复”，即使 decision 为 same 也需用户确认（例如有多个同分目标，或用户明确新建）。relation 为 change 时只提供查看原任务、编辑和排除错误关联，不提供合并按钮。唯一确定的变更目标在新通知上另有 relatedTaskId，实时列表优先。reason 为稳定的机器码，可按 [设计里的规则](../../docs/dedup/design.md) 翻译，未知值显示“请核对来源”。

`numbered_topic` 表示同课同日、同类型同编号，一侧补充了主题。`action_scope` 表示还有需核对的要求。`section` 可用于提示核对班次。`dated_reminder` 表示两侧课程都空，标题截止说明与已知日期相符，核心短语相同。此项保留两条供核对，不触发模型建议。客户端不可仅凭 same 自动提交。

`forwarded_action` 表示同课同日的转发说明，`numbered_reminder` 表示一侧缺课程且编号和时刻吻合的跨来源提醒，`named_event` 表示同名活动只有一侧有日期。最后一种情况下，新待办带来唯一截止日时服务端会保留两项。合并面板应标出哪一项带提醒日期，推荐保留有日期的一项，并说明保留无日期项将不再按该日期提醒。

```json
{
  "contract_version":"same-event/0.1","owner":"alice","generation":0,"tasks_version":7,"task_id":"a",
  "items":[{"task_id":"b","relation":"possible_duplicate","decision":"review","reason":"insufficient_context",
            "title":"实习报告","course":"职业规划","due":null,"status":"not_started","content_type":"task"}],
  "sources":[{"source":"manual","title":"提交实习报告","course":"职业规划","due":null}],
  "decisions":[]
}
```

`items[].due` 保留工作区原值，允许对象、旧版日期字符串（如 `"2026-12-18"`）或 null。只有日期时按当地日期显示，不补午夜。部分 review 项可选返回 `"suggestion":{"decision":"same","reason":"同课且编号一致"}`。只按普通文本展示短理由，保持原 item.decision 与 reason，保留两项和用户操作。关闭、超额、超时或回读版本变化时可没有此字段。

| items[].suggestion.decision | 建议展示 |
| --- | --- |
| same | AI 也认为是同一件事 |
| different | AI 倾向于分开保留 |
| review | AI 也无法确定 |
| 无 suggestion | 只显示规则依据 |

普通文本可标注教学网来源，只有 0.4 采集批次并能核对账号和原始条目时才采用教学网原生标识。只有「按通知要求办理相关事项」这类通用表述时，课程与日期相同也只提示核对，具体的行动编号和已验证来源仍可作为独立证据。

同一教学网作业的可信平台信息更新后，跨来源匹配使用最新的教师原题、课程和截止日期。用户手改的标题和时间不参与替换匹配依据。

sources 为各原始任务的入库事实，storage_id 可选，对应 recognitionHistory 中的 storageId。识别的原文、引用和链接仍由 `POST /api/recognition/task-evidence` 传 `{"task_id":"a"}` 读取。公开活动用 sources 内的 url 和原始 start_time（due 中的字符串），不把开始时间写成作业截止。

decisions 中的 `{decision_id,action,other_id}` 供撤销使用，action 为 auto、merge 或 different。响应保证包含 `other_title`，历史数据缺失时为 null。`other_source` 可选且可空，是任务的来源显示名。合并时取被收起项的快照，标记不同时取另一项当前值。处理记录可直接显示“已合并「街区夜间照度分布图」（微信）”，无需在任务数组中查找 other_id。多层合并先在当前保留项撤销外层，再到恢复出的任务处理内层。

```json
{"decision_id":"0123456789abcdef0123456789abcdef","action":"auto","other_id":"b","other_title":"街区夜间照度分布图","other_source":"微信"}
```

提交前等任务保存队列清空，检查账号与列表版本。owner、generation、tasks_version 原样取列表，operation_id 使用新的随机 UUID（1–128 个字母、数字、冒号、下划线或短横线）。同一账号同一操作重试须保留路径和完整 body，原操作只执行一次，重放返回**最新**工作区。不同操作不得复用编号。

```json
{"owner":"alice","generation":0,"tasks_version":7,"operation_id":"op-1","other_id":"b"}
```

```json
{"contract_version":"same-event/0.1","owner":"alice","generation":0,"task_id":"a","operation_id":"op-1","decision_id":"0123456789abcdef0123456789abcdef","replayed":false,"tasks":{"version":8,"value":[{"id":"a","title":"提交实习报告","course":"职业规划","due":null,"status":"not_started","plans":[],"subtasks":[]}]}}
```

```json
{"owner":"alice","generation":0,"tasks_version":8,"operation_id":"op-2","decision_id":"0123456789abcdef0123456789abcdef"}
```

合并前展示两项内容并明确选择保留哪项。保留项原样保留标题、日期、完成状态、备注、计划和子任务。另一项的内容随撤销快照保留，不拼接备注、不叠加计划。写成功检查当前账号及代次，再采用 tasks 全量快照或重新同步工作区，并刷新重复项。标记不同也会推进任务版本。撤销合并恢复另一项并取回相应证据，期间对保留项的标题等修改继续保留。

错误沿用 `{"error":"说明"}`。400 为请求字段、类型或自身配对错误，401 未登录，403 来源被拒绝，404 任务或决定不属于当前账号、已不存在或路由不匹配，409 账号、代次、版本、重用操作号、候选资格、回收/取消、专注/依赖或证据冲突，413 请求过大。409 时重新拉取并让用户核对；仅网络失败时用同一请求重试。
