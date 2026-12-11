# 邮件变更关联与离线验收

适用于以 `017858ee` 为基准的邮件适配。仅在同一应用账号内判定。本线与去重分支共用 `server/same_event.py`、评测程序、[输入 Schema](../../contracts/schemas/same-event-v0.1.schema.json) 和 [182 对合成样本](../../contracts/examples/same-event-v01.json)。本线不提供跨来源重复项 HTTP 接口，邮件入库不调用辅助模型。

## 发布决策

`mail_tasks.PublishPlan` 在正常收件、试跑确认和旧候选恢复时接收标题、课程、时间角色、通知类型和目标引用。跳过已取消、回收站、同次输入、已消耗的目标和旧的变更通知。变更保留独立通知，只在有唯一目标时写 relatedTaskId。发布不修改原任务的标题、日期、完成状态或历史记录。

1. 用当前用户已有的邮件索引核对 Message-ID、References 和 In-Reply-To。新线程键在消息摘要外加入邮箱绑定 ID，解绑时同步移除。旧索引只在任务能核对同一来源邮箱时作为线程证据。不同绑定之间仍可按行动本身匹配。
2. 对 postpone、update、cancel 优先比较 target_reference，否则使用去掉变更措辞的标题。按共同规则归一课程、编号、班号、日期、时区和双语用词。冲突的学期、课程、班级、编号、阶段、交付物与报名角色优先排除，线程不推翻冲突。
3. 新截止时间不能帮助挑选原任务。目标引用明确包含一个带年份的原日期时，要求候选原日期一致。例如“原定于 2027 年 4 月 2 日的每周进度报告”（实际解析形式为 `原定于2027年4月2日的每周进度报告`），也支持 `原截止日期2027-04-02`。无效或多组明确原日期放弃选择。周期任务需要线程或原日期依据。
4. 优先共同规则判 same 的候选，再按同线程、明确同课两项证据分级。仅当缺少显式目标引用与编号、规则返回 shared_source、可信线程可唯一定位时，允许短回复沿线程关联。弱线程和另一强目标相互矛盾时放弃选择。并列、没有合格目标、只有低分标题相似都不强选。任务 ID 只用于回指，不参与评分。
5. 普通新建保留 R29 同日或双方无日期、同线程或标题 Dice 达到阈值的兼容路径，阈值由 `NIUMA_MAIL_DICE_THRESHOLD` 配置，默认 0.6。额外接受规则判 same 的同日双语标题。规则冲突优先，并列则保留新条目。R29 的兼容行为仍可能把无日期的同名行动判重，后续与统一发布事务整合时需单独验收。

## 复跑

在项目根目录、安装了 server 测试依赖的环境下执行。只使用合成样本、测试数据库和替身，不会连接收件服务或调用模型。

```sh
PYTHONPATH=.:server python -m pytest -q server/test_mail_changes.py server/test_mail_import.py server/test_mail_trial.py server/test_mail_reuse.py
python -m server.eval_same_event --id-prefix s2- --details
python -m server.eval_same_event path/to/pairs.json --validate-only
python -m server.eval_same_event path/to/pairs.json --model stub
```

单对评测使用 `{"contract_version":"same-event/0.1","cases":[{"id":"唯一编号","left":{"title":"原行动"},"right":{"title":"原行动延期","notice_type":"postpone"},"expected":"same"}]}`。输入的 expected 限 same、different。按真实标签分别计算漏合并、误合并，待确认比例分母为总对数。允许 `--model FILE` 按用例 ID 回放 `{"decision":"review","reason":"缺少原截止日"}` 等录制结果。该命令衡量单对行动，未模拟多目标排序。原有的 `mail_eval.py` 用于邮件识别质量，不用于此离线回归。

多目标回归在 `server/test_mail_changes.py` 的 SCENARIOS 中按逻辑下标标注 26 种场景，包括 9 个应关联与 17 个应拒绝。每种交换候选次序和 ID，共运行 104 次。单候选换序不增加独立样本。旧版使用相同输入回放，结果如下。

| 实现 | 正确关联 | 错误关联 | 漏关联 | 正确拒绝 | 交换 ID 后语义变化的场景 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 017858ee | 16 | 56 | 12 | 20 | 6/26 |
| 当前规则 | 36 | 0 | 0 | 68 | 0/26 |

错误关联包含选错原任务和应拒绝时强选。漏关联指应选却未选。测试另经临时 HTTP 服务核验目标引用、跨课选择、未覆盖原任务与邮箱绑定隔离。单对规则在新增集上自动认定 45/51、漏合并 0/51、误合并 0/51、待确认 6/102。结果不能代表真实邮件抽取质量。旧数据缺少绑定、引用只有相对时间或跨语言标题无可核对信息时，允许保留未关联通知。
