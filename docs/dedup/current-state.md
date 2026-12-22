# 入库和判重现状

调研基线为本地 `618d5663`，下表描述接入前的行为。代码路径相对 `server/`。每个账号的任务和通知共用 `workspace(user_id,'tasks')` 的 JSON 数组与版本号。识别输入、批次和候选另存，候选的数据库 ID 通过 `recognitionHistory[].storageId` 连回任务。一次输入可以有多个行动。

| 入口、位置 | 判重层和键 | 跨来源能力与缺口 |
| --- | --- | --- |
| 教学网原生作业、公告和附件，`teaching.register/run`、`teaching_identity`、`teaching_assets` | 采集轮内按 input_id；跨轮按用户、教学账号散列、input_id，比较去掉采集时间和快照号的规范内容、作业状态及引用文件 SHA-256 和类型。未变复用 request_id，补齐文件可换快照。相同来源最近一次成功的决策多重集相等时跳过候选，忽略排序、上下文和临时候选号。 | 不同公告、同一份文件被另一渠道转发都可新建。同源有旧决定且内容变化时 create 改为 uncertain，以通知入库。文件缓存和课程资料版本不代表行动相同。 |
| 教学网旧文本，`source_sync.incremental_requests` | 轮内 input_id + 去 collected_at 的记录摘要，跨轮 source_versions 按用户、账号、input_id 复用最近相同内容的请求，跳过 success/no_tasks。 | 正文略变或换来源即重跑。手动、定时、失败重试由 `source_jobs` 和 `source_schedule` 控制运行、操作重放和并发，不比较别的任务。 |
| 一句话、粘贴、文本批次，`text_jobs`、`recognition.process_batch` | 账号 + request_id，核对排序 JSON 的 SHA-256，冲突 409。重试只重做失败记录，写事务再核对批次。非演示结果直接 publish_results。 | 换 request_id、催交邮件换消息号、标题变化均可能新增。手选日期和课程覆盖候选值。演示仅存候选。 |
| 手动图片、文件和微信，`manual_materials`、`wechat_media` | 账号内文件 SHA-256 复用，作业按账号 + request_id 和 v0.3.1 完整请求指纹。另按去 request_id、采集时间与 file_ref 的内容、配置、读取器及政策缓存，命中时复用原作业，不再发布。原作业以 job_id:candidate_id 防重入。 | 缓存仅覆盖同内容同配置。文件名、上下文、渠道改变均可能漏掉。整份附件共用哈希，不能据此合并附件内多项作业。 |
| 重识别，`reprocessing.prior_candidates/same_result` | 按用户、kind、账号、input_id 和服务端请求谱系筛旧候选。只替换未操作候选和特定系统撤下项；已有决定时比较完整结果（文本去 candidate_id，教学网用决策证明），差异转 uncertain。 | 保护旧结果，缺少跨记录的行动对应。标题稍变就可能再发通知。 |
| 候选落库、重新打开、旧数据启动补发，`recognition.publish_results/resolve_candidate/publish_legacy_pending` | pending + 候选版本 + resolution 防重复确认，旧历史按 storageId 补 applied；create 通常分配新任务 ID。update/postpone/cancel 自动发布为 notice，历史记 noticeType，手工核对才按 target_id 修改。 | 无统一事件键。改期通知原先须从全部任务人工找目标。教学网提交态另由 `submission_runtime` 按来源、已确认的行动与暂停状态控制，不能用相似度传递自动完成权限。 |
| 公开活动，`public_sources.route` | 采集按用户 + operation_id，显式导入核对工作区版本，按用户 + event_id 永久登记，删除任务后仍跳过。直接写 notice，start_time 留在 publicEvent，due 为空。 | 不识别另一个站点或手动添加的同场活动；同 event_id 的后续变化不触发更新。 |
| 手动创建、编辑、全量保存、批量核对，`app.py`、`task_operations`、`task_bulk` | 任务数组要求 ID 唯一，比较 workspace.version、清空代次、操作 ID 和意图摘要。核对另校验候选版本、目标快照，批量创建使用显式新 ID。 | 保障写入重试和用户选择，不比标题与行动。显式新建须保留客户端指定 ID，静默吞并会破坏离线队列和撤销。拆解、排程、改期、回收与恢复修改已有任务；seed 仅生成演示数据。 |
| 系统提醒，`push_schedule.windows`、`push_reminders` | 仅活跃 task 参与，按设备、任务 ID、时间窗口 due_key 唯一。发送及展示前复核最新任务。 | 两个任务 ID 会产生两组提醒；通知、已完成、取消和回收项不提醒。 |

## 邮件分支的基线与适配

本地 `foolyuyu/feature/159-mail-auto-import`（`017858ee`）的 `mail_tasks.PublishPlan` 用 Message-ID、References 的散列找线程，再按同日和标题二元组 Dice（默认 0.6）或线程选目标，变更放宽日期。排除回收、取消、同请求与已消耗目标；变更可给 relatedTaskId，重复可跳过。它能看到其他来源的任务，但同一线程内多次作业、无日期相等、相似标题与不同序号仍有风险。当前工作树没有此邮箱收件链路，注册验证邮件及其预算与收件无关。

在单独的 `collab/dedup-mail` 提交链，变更走 `mail_tasks.change_target` 调用共享规则。候选按同账号和邮箱绑定核对线程，支持显式原截止日、目标引用和课程，删除、取消、上次变更通知或同一个输入中的其他项不作目标。只有最高证据级别唯一时才关联，平局不按 ID 排序。普通邮件使用同一打分，R29 的无日期重放仅限普通截止类行动。两侧均无日期的报名或出席不能借同名或同线程认定为同一场。新待办带来同名活动的唯一截止日时保留新项。此处的邮箱适配未并入 `collab/dedup`。

## 结论

必须把采集复用、请求幂等、行动判定和提醒回执分开。统一判定要在账号写事务中看到其他渠道已保存的结果，保留证据、人工决定和反例；同一材料可以同时描述报名与出席。接入方案见 [设计](design.md)。
