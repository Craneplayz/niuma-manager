# 教学网课程上下文与结构化事实

本能力用于已有教学网识别/后台同步入口，不需要新增环境变量或前端操作。来源必须属于当前用户、教学网账号、原生 course_id 和明确的 course_term.term_id；同名课程、讨论班或其他学期不自动互通。无可信学期时继续原有单条识别。

## 资料与证据

服务器先登记一轮采集的全部原始来源，再检索最多6条相关来源。相关附件按需通过现有读取器读取，所以作业先于大纲识别也能引用大纲。缓存按用户/账号、文件哈希和读取版本隔离。不读取浏览器提交的任意路径或URL，也不接受采集方自行声明的 course_context。

执行快照可增加 `record.course_context`，版本为 `course-context/0.1`，包含 revision、documents、omitted_documents。references 对应项 kind=course_context。每段证据记录原始 input_id、snapshot_id、course_id、term_id、part_id、source_url、source_label、published_at、offset、length。位置按 Unicode 码点计，不能直接按 JavaScript UTF-16 下标解释非BMP字符。摘要绑定片段和出处，结果仍须与请求快照完全一致。

最多12段、合计24000字符，每份正文/附件最多4000字符，并遵守原有100000字符、50个引用总预算。检索同时使用通知正文、文件名和已读附件缓存正文；普通文件名的未读附件可作为候补。长文选最多两段不重叠原文，允许规则和例外位于不同页；不是整门课全量检索保证。截取段标记 partial，未取得附件/超出预算的部分计入 omitted_documents。上下文附件读取共用45秒预算，复用PDF可见性检查和断点；慢/无效文件不使主来源失败。缺口确实影响截止要求时说明具体缺失，不能声称全部资料已读。

新增、过滤和“没有任务”都必须有当前来源证据，上下文只能补充规则、时间和范围，不能在每个作业中重复导入大纲的考试，或借其他作业的提交状态过滤当前作业。资料自身明确的远期考试、lab安排由其自身识别，不按未来30天/90天截断。更正需明确适用关系；仅“发布时间更晚”不足以覆盖冲突规则。

真实识别先隔离其他来源，只用本条正文、自身附件和元数据决定行动及适用状态，首轮与纠错都遵守隔离。确认有行动后，旁证阶段仅能更新固定槽位的日期、课程周规则和核对理由，不能重写行动、标题、类型或历史状态；槽位只在本次调用内定位，不能用于跨版本去重。两阶段共享原有模型时间预算，各阶段格式纠错最多一次。旁证阶段超时或持续无效时，保留主来源已验证的行动并在识别记录中保存具体疑点，清单按可确定的字段保存，不把整条记为识别失败，也不伪造日期；主来源识别失败仍报告错误。

主来源仅因规则/适用范围缺失而标为 uncertain 时，旁证可凭证据将其细化为 current/ongoing；不能将已确认的当前行动改成 historical。已经补齐的日期疑点清除旧核对理由，仍有行动不明、规则冲突或变更待关联时继续核对。

行动发现阶段显式说明“旁证已准备、稍后补充”：本条已明确要求执行的行动不能因当前阶段缺少日期材料而返回空的 incomplete，缺少日期/规则时先保留候选；只有行动内容本身不可取得时才视为来源不完整。

低编号、无需提交、没有截止日期或其他作业已经发布，都不构成历史/已完成依据。安装、运行、阅读等明确准备要求按当前来源处理。旁证中的取消或冲突提示核对，不静默过滤当前行动。仍出现仅有旁证的行动或空结果时，报告 `primary_source_evidence`，不绕过当前来源证据校验。

## 增量与用户决定

依赖指纹使用原始内容及自身、相关资料附件的完成读取回执，不使用彼此变化的识别批次ID，避免循环重算。对执行期间新完成的缓存，只确认本次实际读到的正文；其他读取稍后完成的附件仍会在下一轮同步触发重识别，包括先前没有任务或来源待补全的通知。执行前已存在的完整缓存即使受输入预算限制被跳过，也视为本轮已处理，避免无法容纳的附件反复触发重算。所选来源集合、内容和已完成回执不变时，重复采集不重算；仅相关性排序变化不会拒绝保存或触发重算。原始目录新增、移除、修改适用资料时，仍拒绝迟到结果。

旧试用版本的依赖指纹在升级后会触发一次重新核对；后续相同输入保持幂等，已有人工决定继续受保护，不批量清除历史记录。

保存校验比较同账号、课程与学期的原始资料目录指纹，不重新执行检索排名。一次识别固定使用开始时选定的资料，即使缓存补读使第七份材料进入前六名也允许保存；下一轮依赖检查再读取变化后的集合。原始目录新增、删除或内容变化（包括未入选的资料）仍阻止迟到结果。普通识别与重识别采用同一规则。

每轮复用同一份课程目录、分词和缓存回执，避免为每条任务重复解析全课程及读取全部附件索引；完整附件缓存不受新增读取的45秒预算影响。

同一原始快照因上下文变化重算时，成功结果可替换未经操作的初始待核对候选。已保存、修改、忽略、完成、删除或人工关联的内容继续受保护，新增的变更说明保存为通知，由用户选择是否修改已有任务。失败保留旧候选。原生已提交作业过滤保留。

普通同步重算后，若与同账号、同来源最近成功结果的完整已验证决策相等，则复用原处理记录，不新增或替换候选。比较忽略上下文载荷、单次候选编号及结果顺序，保留本条原文/附件、行动、标题说明、日期及证据等差异；仅上下文变更本身不构成重复审核的理由。措辞变化、真实日期更正或新增行动仍保守核对，不按标题、数组下标或“快照相同”强行合并。

本功能不增加跨课程自动关联，不改变自动合并模式，不按标题合并任务或传播提交状态。

## 标题与日期

结果可带 `title_facts={kind,channel,sequence,subject,evidence}`。自由文本必须来自引用原文。程序固定格式渲染；有明确批次的 assignment/lab 使用“渠道类别 · 批次”，主题和题号留在说明中；明确的“第四章/第4章/Chapter 4”等批次仅在显示时统一，原文事实和证据保留，不能用作任务合并依据。无可靠结构化事实的历史/新草稿仍兼容原标题。书面、POJ、MOOC等独立渠道分别保留。

可选标题事实格式、引用编号、逐字证据或原文字段不可靠时丢弃整个 `title_facts`，保留已通过校验的原标题，记录不含正文的 `presentation/fallback` 诊断；不能为修饰标题拒绝整条通知。行动、截止日期、课程日历和来源证据校验保持严格，不通过时仍拒绝结果。

结果可带 time_role 和 calendar_rule。后者包含 week_one_monday、week、weekday（周一=1）、offset_days、evidence。程序检查原文完整基准日期、星期及学期，计算日期，输出 derivation=course_rule、anchor=course_term、date精度，并要求核对规则适用性。学期 starts_on 不作为开学第一周；没有时刻不添加23:59。复杂双周循环、假期调整等不能确定时保持未知。明确远期日期走正常识别，不必进入周次核对。

上下文支持的日期在卡片中标为 inferred，保留出处；无疑义且模型允许收录的原生教学网候选仍可自动入库。周次规则及有疑点的候选不会自动入库。

## 任务和批次证据

登录后 `POST /api/recognition/task-evidence` 只传 `{"task_id":"任务 ID"}`，成功返回 `{evidence:[...]}`。沿用 action、quotes、basis、sources、original、sourceUrl、sourceLabel、platform。教学网条目补充本条 `input_id`，有旁证、遗漏课程资料或附件时补充 `sourceEvidence={course_context,references}`，见 [Schema](../schemas/teaching-evidence-v0.1.schema.json) 和 [合成样例](../examples/teaching-evidence-v01.json)。

- 按任务识别历史排序，导入已归档仍可查。无历史返回空数组，缺少补充材料时不产生空分组。参数错误 400，未登录 401，任务不存在或属于他人 404，错误体含 `error`。
- `original` 是当前来源的正文。`quotes[].input_id` 区分本条和其他来源，按 `sources[].input_id` 找链接，`field` 对应原材料的 part_id。只有 quotes 是这项行动或时间实际引用的摘录，不能把所有相关材料都标为截止依据。
- `course_context` 沿用 v0.4 保存的对象或 null。按 `documents[].ref_id` 关联 `kind=course_context` 的 references，带 text、read_state；`omitted_documents` 表示未覆盖的资料数。链接仅展示安全的 HTTP(S) 地址。
- 自身附件和正文图片仅提供 ref_id、kind、label、read_state 及可选 excluded，历史排除项可能缺少 read_state。任务视图已合入排除项，无需重复追加。识别结果入口直接用批次的 `upstream_hints` 加 [omittedAttachments](teaching-workspace-v0.1.md#附件读取状态)，无需按任务或批次再请求。查询不读原件、不调模型、不改变任务。保留展开状态可沿用账号、任务 ID 和 recognitionHistory 作为复用条件。

### 单个教学网批次

登录后 `POST /api/recognition/course-context`，请求：

```json
{"request_id":"teaching:服务器返回的批次ID"}
```

响应 `{contract_version:"course-context/0.1",request_id,records:[{input_id,context,passages}]}`；passages 为 documents 加 text、read_state。context=null 表示该批没有课程上下文。只查询当前用户的已保存批次；他人/不存在批次返回404，非教学网批次或非法参数返回400。没有模型调用或数据修改。卡片 evidence/sources 同时指向原始材料。

## 验证

在仓库根运行，PYTHONPATH 包含仓库根和 server：

```sh
python -m contracts.build_teaching_v04 --check
python -m contracts.build_recognition_errors --check
python -m unittest server.test_course_context server.test_course_context_http -v
python -m unittest ddl_text.tests.test_course_refinement ddl_text.tests.test_course_context_boundaries server.test_teaching_identity -v
python -m ddl_text.tests.run_course_context_smoke --live --env-file /path/to/test.env --output /new/path/model-cases.json
python -m server.run_course_context_smoke --live --env-file /path/to/test.env --output /new/path/http-docx.json
```

单元/HTTP回归检查隔离、预算、来源变化、幂等、证据及人工决定；合成模型边界不证明识别质量。两个 --live 工具才调用真实模型：前者检查跨文件规则、冲突、远期日期、三种交付、发布日期、教学周及连续批次标题；后者让两份真实合成DOCX经读取、上下文、真实模型、HTTP、入库与重复同步走完整链路，退出关闭临时API。均不访问私人课程、真实教学网或生产数据。单次通过不保证任意课程和模型输出总是正确，新增失败样例需保留独立预期并回归。
