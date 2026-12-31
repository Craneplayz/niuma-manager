# 后台来源同步 v0.1

唯一契约为 `contracts/source_sync.py`，`root_schema(kind)` 提供无外部注册依赖的 JSON Schema；`check` 同时校验身份唯一和计数。模型输入仍使用教学网 v0.4，本契约仅管理业务运行。

| 接口 | 请求 / 响应 | 用途 |
| --- | --- | --- |
| POST `/api/sources/sync-runs` | start / run | consent=true、选定支持来源、operation_id；立即返回 202，后台执行 |
| GET `/api/sources/sync-runs` | runs | 当前账号最近 20 轮有有效结果的运行及活动运行，另带 last_check |
| GET `/api/sources/sync-runs/{id}` | run | 持久化阶段、逐条结果、计数与错误 |
| POST `/api/sources/sync-runs/{id}/stop` | stop / run | 停止派发，已发起调用可能消耗额度，迟到结果不再落库 |
| POST `/api/sources/sync-runs/{id}/retry` | retry / run | 仅重新识别可恢复失败和未完成记录，不重新抓取来源 |
| POST `/api/sources/sync-runs/{id}/recover` | recover / run | 仅重新获取及处理本轮选中的异常来源 |
| GET / PUT `/api/sources/sync-schedule` | schedule_update / schedule | 当前账号定时配置，修改携带 revision 防止覆盖另一页面 |

start 示例：`{"contract_version":"source-sync/0.1","operation_id":"manual:example","sources":["teaching_web"],"consent":true}`；stop 只传 contract_version。

retry 传 contract_version、全新 operation_id 和 consent=true；可选 request_ids 为本轮 1～1000 个不重复的请求编号，省略时重试本轮剩余可恢复记录。服务端核对最新尝试、已保存结果及有效来源，排除已恢复、已提交或换源记录；全部不可恢复返回 409，不调用模型。单条重试后，其余失败仍可批量继续。相同 operation_id 必须对应同一父运行和相同选择；网络响应丢失后可安全取回已完成的原运行。

`recover` 请求字段与 retry 相同，但操作身份与 retry 区分。服务端核对当前账号、原运行凭据、最新尝试和异常资格，并将 request_id 解析为稳定 input_id；只把选中的异常来源注册、存储附件并派发识别，新内容和已成功条目不进入本次处理。采集器仍可能返回完整来源列表，业务层在入库和读取附件之前按异常身份过滤。补齐后产生新 request_id 时保存与旧异常的精确替换关系，成功后旧异常标为 recovered；仍不完整则保留异常，不重放相同模型请求。采集暂时失败时，已有完整快照的识别失败项仍可重试。整轮采集失败且没有可定位条目时，恢复入口重新启动一次来源获取。

运行中的批次或同账号另有运行时不能开始重试。来源已变化或网页未取得时可重新获取来源；模型配置不可用先联系管理员修复，不能靠反复调用模型补齐。成功记录与用户已修改、确认或忽略的结果不重放。没有自动循环模型重试，每次由用户明确发起。

启动、采集和识别期间，停止按钮显示运行指示，按钮下方直接显示当前阶段。识别时同时显示已处理数量和总数，跳过的条目另计。前端进入通知导入或来源设置时恢复账号运行进度；活动运行每 2 秒查询，切换账号会清空旧页面状态并拒收迟到响应。退出页面或关闭浏览器不停止服务端运行。停止和异常处理按钮都针对服务端运行，不依赖浏览器保存的循环。

恢复面板展示活动进度及需处理记录；历史按错误 / 历史记录 / 新增 / 修改数量切换紧凑名称列表，不另设处理详情入口；历史和终态结果只保留新增任务或通知、旧版候选、已有任务更新和错误，跳过 / 过滤 / 无任务成功记录不展示。历史列表按账号及凭据范围内的稳定来源身份和错误类型，只展示最新一次相同异常；不同来源或不同错误类型不合并，缺少稳定身份的旧回执仅按 request_id 判断，不用标题或错误文案猜测。已恢复异常保留最新一条，以灰色“已恢复”标明状态，不提供重复处理入口；原批次的新增、旧版候选和实际更新继续保留。先合并再选最近 20 条有效记录，重复错误不挤掉有结果的历史。该规则仅投影 GET 列表及其 counts，不修改原始运行、恢复链或操作幂等回执，单运行查询仍返回原始执行结果。识别批次 API 兼容增加 `sourceSyncManaged`：由当前账号的完整同步回执及导入元数据计算，不以可见列表判断归属；前端据此阻止隐藏旧错误再次进入独立历史或旧重试入口。当前来源只保留一个历史容器，独立识别结果按真实导入批次与同步结果一起展示，错误归入对应批次。成功重试会持久标记旧错误 recovered，即使该重试无产出且回执已清理也不重新提供旧重试入口。活动批次的查询将逐条进度和运行快照一起读取。页面显示已处理数（total 减去 queued 和 running），另列无需识别的 skipped。终态 counts 按压缩后的 records 重算，不能用它表示全部采集或识别数量。run.skipped、counts.skipped 和可选的 last_check.skipped 保留无需识别的数量，不含因课程资料更新而重新排队的同一条。进度查询断网提示“后台可能仍在运行”，不当作模型失败，也不自动重复发起。运行编号可用于反馈；不导出原文或凭据日志。

同一账号、operation_id 在有效回执保留期内返回同一运行；同账号同时只允许一轮同步，重复开始返回活动运行。全服务至多 4 轮活动同步，每轮最多 4 条识别，仍受共享模型队列限制。优先派发顺序沿用采集器的课程作业、课程通知、教学内容；执行完成顺序不保证相同。

复用活动运行时也持久绑定本次 operation_id；原运行结束或服务重启后重发仍取回同一运行，不能重新用于另一父运行或记录选择。运行中的凭据变更会终结未派发记录并标明 source_changed，用户需重新获取来源。页面只有在任务和候选都刷新成功后才记录已消费的进度，短暂断网后相同进度可重试刷新。

queued → crawling → recognizing → succeeded / partial_success / failed；任何活动阶段可变为 stopped，进程重启后变为 interrupted，不自动重放不确定是否收费的请求。中断、停止只阻止后续结果写入，不删除已保存任务。每条识别结果、明确任务入库与进度在同一事务中保存，失败不回滚其他记录。

运行包含来源及实际结果名称、课程、服务端 request_id、任务 / 候选身份、变化字段、耗时和安全错误，不包含原文、凭据或文件路径。每次读取/停止按登录用户校验；保存前再次核验来源快照、凭据版本和运行状态，不能用运行编号替代权限。

任务是否可自动入库沿用现有识别和用户决定校验；后台同步不改变任务/候选分类、不替代跨来源任务合并。前后端需一起部署新入口，原同步接口暂保留兼容。

定时设置的共享样例见 `contracts/examples/source-sync-v01.json`。间隔为 15～10080 分钟的整数；只支持显式选定 teaching_web，不能用未知来源冒充已接入。启用时必须 consent=true 且存在教学网凭据；关闭无需重新同意，并停止当前定时批次，手动批次继续。

环境 `scheduled_sync` 默认 false（底层 `NIUMA_ENABLE_SCHEDULED_SYNC=0`）；开启环境能力后仍需账号自行启用。配置持久化，首次运行安排在设定间隔后；调度每 30 秒检查，重启不补跑全部错过周期。撞上手动 / 重试 / 定时活动运行时顺延一个间隔；全服务队列满时 60 秒后再检查。采集或识别失败保留本轮错误，不无限即时重试，下个周期正常增量获取。凭据变化会暂停配置，重新核对后才能启用。

同一数据库仅运行一个业务 API 进程；SQLite 事务保证重复调度不创建重复运行，但多 API 进程的任务恢复及模型并发需要独立协调器。关闭浏览器不影响定时执行，停止 API 会暂停调度。next_run_at 为 Unix 秒，前端按用户本地时区显示。


历史结果沿用 0.1 的兼容扩展：`record.input_id` 可选，为服务端来源稳定身份，旧记录可由已保存的来源、识别批次或持久的教学网请求来源映射解析；不接受客户端直接提交来源身份。每条可带 `added_items`（candidate_id / task_id / label / course）与 `review_items`（candidate_id / label / course），分别与 added / review 数量一致，候选存储身份不能重复。task_id 可为空，表示历史任务已无法关联；这些回执在实际处理事务中保存，后续任务编辑或候选核对不改写名称快照。旧历史仅在精确身份及数量可核实时补齐，缺失名称不以来源标题代替。`updated_tasks.changed_fields` 可选，为本次采集事务实际变化的字段名称，不含正文或虚构差异；旧更新回执没有该字段时只显示名称。`record.review` 保留该条旧回执的候选数，`record.recovered` 表示历史错误已恢复；兼容新增 `record.recovered_by`（run_id / request_id）指向实际解决该来源的成功结果，只能出现在 recovered=true 的记录中。同账号、同凭据下按稳定来源或精确替换链建立关联，不按标题猜测；后续新回执持久保存该关联，列表可只读补全已有记录中能可靠确定的关联。点击灰色“已恢复”时沿恢复链接展开全部关联批次的新增、旧版候选和修改分类，将第一处关联批次的完整标题滚动到可视区域顶部并留出间距，同时高亮全部关联条目；不追加箭头或文字标记，高亮在滚动和重绘后保留，切换分类、查看其他恢复结果、收起历史或离开导入页时清除。成功但没有新增或旧版候选产出的来源可从目标 records 中压缩；此时以已保存的逐条 recovered_by 确认恢复，不能因目标批次仍有其他错误而否定。定位并高亮该批次标题，说明该来源已处理完成、没有新增任务或旧版候选内容，同批其他来源的错误状态保留。整轮恢复包含完整采集批次的全部产出及后续分批重试结果；缺少具体名称或没有产出时定位并高亮批次标题；不在最近 20 条时按单批次接口读取，对应记录无法查看时明确提示已保存任务不受影响，不触发重新识别；`run.updated_tasks` 为采集事务实际修改的已有任务回执（task_id / label / course）。`counts.review` 等于各记录 review 之和，`counts.updated` 等于更新回执数，旧记录缺少这些字段时仍接受；服务端初始化旧历史时补齐并压缩。

`runs.last_check` 可为空，或包含 run_id、终态 state、updated_at、trigger 和 changed；每账号只保留最后一次完成检查，changed 只计算新增、旧版候选或已有任务更新，错误由 state 区分。定时无变化只更新此状态，手动无变化另由客户端给出一次临时提示，不追加历史。

无变化运行只保留不含逐条正文或标签的精简运行回执 24 小时，支持相同 operation_id 重放及 GET /{id}；到期后运行及操作别名随初始化、历史查询、启动或调度清理，GET /{id} 可返回 404。有效结果历史不受此保留期影响，来源指纹、识别批次、任务、候选及用户决定不会因回执清理而删除，继续防止重复识别和重复建任务。

### 历史错误汇总与整轮采集恢复

当前同步成功后直接写入工作区，新回执的 `review` 为 0。旧回执在界面显示为绿色的「历史记录」，数量沿用当时的回执。错误分类按恢复情况显示红、黄或绿，未解决的错误排在首位，全部恢复的错误排在末尾。新增和修改使用绿色。单条已恢复错误以灰色显示，可定位对应批次。

兼容新增运行级 `recovered_by: {run_id}`，仅用于没有逐条 records 的 `collection_failed` 历史错误，关联实际解决采集问题的后续完整采集批次。确认依据为同一应用用户及同 sources 范围的完整采集已提交，无变化检查也可恢复；重新保存或修正教学网密码、切换教学网账号后成功获取来源，同样表示整轮连接问题已恢复。仅模型 retry、局部 recover 或其他应用用户的成功不作为依据。逐条来源错误及运行中的凭据校验继续要求原凭据范围，不因整轮连接恢复而跨账号关联内容。采集已完成而后续模型识别失败时，旧连接错误仍可恢复，新的逐条识别错误继续独立展示。关联持久保存，在无变化目标回执过期后仍保持已恢复，不重新提供旧处理入口。旧数据按完整采集的可靠证据在初始化时补全，再清理过期无变化回执。原始 GET /{id} 保留失败 state 和 error；列表可投影为 succeeded，保留 error 供历史名称及恢复状态展示，客户端须根据运行级 recovered_by 隐藏过时指引和重试入口。点击整轮恢复链接定位后续批次标题，目标已归档时只提示。

单运行 GET /{id} 同样可只读补全旧逐条错误的 `recovered` / `recovered_by`，依据为同一应用用户及原凭据下后续成功记录的精确请求编号、稳定来源身份或已保存的替换链。此查询包含被历史去重隐藏、无变化或超出最近 20 条的回执，保留原始 state、error、完整 records 及 counts，不改写存储回执，也不改变重试和运行校验使用的原始数据。


### 识别诊断

所有环境保留受限诊断及 `error.diagnostic_id`；`error.diagnostics` 为兼容可选字符串（最长 65536 字符），仅开发/测试返回，用户页面不渲染诊断原文。包括模型尝试、校验原因、纠正重试、附件进度及工作进程退出；不记录课程正文、凭据、令牌和模型原始响应。问题反馈只附带诊断编号，不自动上传详情；字段和验证方法见 [统一识别错误](recognition-errors.md)。

开发/测试登录后 `POST /api/recognition/diagnostics`，通过 `request_id` 查询最近 20 次尝试或通过 `diagnostic_id` 精确定位一次；整轮采集使用 `collect:<run_id>`。仅当前用户可查，生产接口返回 404。每用户最多保留 200 次、每次最多 200 个事件及约 60 KB；截断以 omitted_events 标记。历史错误绑定原尝试，重试成功不覆盖，达到保留上限后仍有错误分类及编号，但详情不可查。旧错误不追溯补造诊断。

## 可选采集失败原因

运行或记录的 `error.code` 继续使用 `collection_failed`；可选 `error.collection_failure` 遵循 `contracts/collection_failure.py` 的独立 Schema，包含固定的 `contract_version=collection-failure/0.1`、`stage` 和 `code`，不含正文、URL、账号、路径或异常文本；共享样例见 `examples/collection-failures-v01.json`。

`stage` 区分 `credentials`、`browser`、`login`、`navigation`、`export`、`collection`；`code` 为 `operation_failed`、`timeout`、`http_error`、`session_expired`、`verification_required`、`site_unreachable`。消费者按以下稳定取值显示处理建议，按已有 run_id 关联；登录失败不等于密码错误，`operation_failed` 不推断网络根因。超时及页面/整轮采集可稍后重试，凭据/浏览器/登录/导出配置问题先处理对应条件，再由用户重新发起采集，不新增自动重试。

旧爬虫或无法校验的 stderr 不附加此字段，保持原错误；不能由缺失字段断言“模型失败”。字段独立于测试环境的详细诊断，可在生产回执中安全保留。后续成功及失败历史仍是不同运行，不覆盖原失败原因。

### 导入失败与用户提示

同步错误的可选 `user_code` 由服务端从采集回执生成，直接采集接口也返回同名字段。旧记录按 `collection_failure.code` 优先、`stage` 其次作相同映射。用户提示不展示代码路径、行号、字段或原始诊断，只保留反馈用的诊断编号。

| 取值 | 触发条件与处理 |
| --- | --- |
| `teaching_login_failed` | login 或 session_expired，先在学校网站确认能登录，再管理连接 |
| `teaching_verification_required` | verification_required，网站有可见验证码或二次验证输入框，请在学校网站完成 |
| `teaching_unreachable` | site_unreachable，连接学校网站失败，检查网站后再试 |
| `teaching_timeout` | timeout，稍后重新获取 |
| `teaching_page_failed` | navigation 或 http_error，稍后重试或粘贴正文 |
| `teaching_credentials` | credentials，保存连接信息 |
| `crawler_dependency` | browser，反馈环境问题或粘贴正文 |
| `teaching_export_failed` | export，反馈无法读取的问题 |
| `collection_failed` | 其他采集失败，检查连接后重试 |

识别阶段沿用 `error.failure.reason` 的 [识别码表](../recognition-errors.json)，含 `model_unavailable`、`model_timeout`、`model_busy`。`state=partial_success` 表示部分完成，结合 `counts.failed`、`counts.incomplete` 和各条错误显示具体原因。粘贴识别使用相同原因码，邮箱连接和试跑使用 [邮箱契约](mail-import-v0.2.md) 的 `error.code`。
