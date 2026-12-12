```text
server/
├── push_schedule.py          账号提醒规则、版本校验与北京时间的投递窗口。
├── push_reminders.py         作业调度、账号设备绑定与展示回执。
├── test_push_reminders.py    合成账号 HTTP、作业调度、真实加密与权限回归。
├── web_push.py               验证订阅与 VAPID 配置，通过浏览器推送商发送加密通知。
├── deploy/PUSH.md、.env.push.example  HTTPS、环境独立密钥与测试账号配置。
├── task_bulk.py              任务与通知的原子批量保存、持久撤销及回执。
├── test_task_bulk.py         真实 HTTP/SQLite 的混合批量、回滚、重放、撤销与账号回归。
├── model_evaluation/         分层合成与真实用例、预算受控运行及离线评分，详见其 README。
├── model_evaluations.py      管理员会话下读取、筛选和导出已发布评测报告。
├── model_experiment.py       在线账号分组、模型结果评价、双次提示和管理员归因汇总。
├── test_model_experiment.py  在线模型实验的真实 HTTP、权限、无模型调用与提示回归。
├── test_benchmark_report.py  评分边界、同口径合并与隐私回归。
├── test_model_benchmark.py   样本生成、模型接入与共享预算回归。
├── test_model_evaluations_http.py 管理员报告鉴权、详情与导出回归。
├── test_model_metrics.py     分项指标、分母、缺测和统计区间回归。
├── test_real_cohort.py       教学网原版与显式改写样本构造回归。
├── test_model_evaluation.py  选择、恢复、计费保护、失败分母与评分边界回归。
├── course_context.py          同账号课程资料索引、受限检索、按需附件读取及依赖更新。
├── test_course_context.py     课程/学期隔离、取段、预算、标题、周次与增量回归。
├── test_course_context_http.py HTTP证据、自动入库、人工决定和迟到结果回归。
├── run_course_context_smoke.py 真实合成DOCX、真实模型、HTTP入库及重复同步验收。
├── phone_calendar.py        日历凭证、日程映射及新增、改名和改期持久化。
├── phone_caldav.py          日程及待办集合发现、增量同步、版本核对与写回。
├── test_phone_calendar.py   真实 HTTP 与开源 CalDAV 客户端互操作回归。
├── timetable.py             教务XLS课表解析、账号保存、单双周展开与排程占用。
├── test_timetable.py        合成二进制XLS、真实HTTP/SQLite及课程排程冲突回归。
├── event_api.py              当前账号可能重复项、合并、标记不同与撤销。
├── event_store.py            入库时归集来源、保留人工决定和撤销依据。
├── test_event_publication.py 合成来源、并发入库和人工操作的 HTTP 与 SQLite 回归。
├── same_event.py             跨来源行动归一、冲突保护和三档判定。
├── event_advice.py           可选的本机模型建议、推理预算与回放保护。
├── test_event_advice.py      模型桩、回放、超时、冲突保护与限额回归。
├── eval_same_event.py        本地校验与评分外部同一事件 JSON 样本。
├── eval_workspaces.py       工作区场景校验、到达顺序回放和分组统计。
├── event_suites.py          按规则独立生成单对与工作区合成评测集。
├── eval_publisher.py        在隔离数据中调用本分支的实际发布判定。
├── test_event_workspaces.py 工作区评测、分母与冲突回归。
├── test_same_event.py        判定、反例和评测分母回归。
├── backup_format.py         个人任务和课表备份的可迁移字段及版本校验。
├── task_backup.py           当前账号的备份与恢复接口。
├── test_task_backup.py      合成备份、来源隔离和真实 HTTP/SQLite 回归。
├── task_operations.py        拆解、规划、识别、公开活动、重复项、实际用时及恢复共享的任务写入事务、提案消费、幂等回执和清空代次。
├── test_review_operations.py  候选稳定任务身份、混合队列、回执及目标冲突的真实 HTTP/SQLite 回归。
├── test_task_operations.py   真实 HTTP/SQLite 的回执丢失、原子性、账号及契约回归。
├── README.md                 本目录的文件说明与启动命令。
├── .gitignore               排除本地凭据加密密钥。
├── app.py                    账号、工作区与业务路由注册。
├── weekly_review.py         个人周回顾的北京周界、完成和逾期判定、用时与课程聚合。
├── test_weekly_review.py    周回顾契约、日期精度、账号和跨周统计回归。
├── focus_history.py         与计时保存同事务的轮次分段、按周切分及删除解绑。
├── test_focus_history.py    跨周、重复保存、提前结束、重启和账号隔离回归。
├── completion_minutes.py    完成提示偏好与单任务实际用时的读取、并发校验和写入。
├── account_avatar.py         当前账号头像的 PNG 校验、去除元数据与 SQLite 保存。
├── test_account_avatar.py    真实 HTTP 头像保存、恢复、账号隔离与非法图片回归。
├── dev_inbox.py              本机 development 的 .test 验证码内存投递与私有查询入口。
├── test_dev_inbox.py         收件箱、环境限制与真实账号接口的离线回归。
├── email_verification.py     邮箱验证码、密码版本绑定、一次性消费、持久限流及验证状态。
├── mail_providers.py         邮箱导入的服务商配置、授权码帮助与地址规范化。
├── mail_imap.py              只读访问收件箱，按 UID 读取邮件头和正文段。
├── mail_connection.py        共享四个 IMAP 连接名额并限制凭据校验耗时。
├── mail_mime.py              从 MIME 结构选择正文段并统计附件。
├── mail_filters.py           邮件头规则、本地敏感检查和模型输入清洗。
├── mail_profile.py           应用账号画像、偏好生效时间和旧设置迁移。
├── test_mail_profile.py      偏好接口、迁移及延迟收信回归。
├── test_mail_rules.py        邮件判断原则、时间、证据和按项分类回归。
├── mail_store.py             邮箱归属、处理水位、统计和接口对象。
├── mail_history.py           邮箱试跑与定时检查的导入回执、整组归档和旧批次归并。
├── mail_sync.py              按小时检查新邮件，恢复未完成的识别。
├── test_mail_changes.py      邮件变更多目标、顺序无关性和线程隔离回归。
├── mail_tasks.py             邮件识别项的去重、过期判断及关联通知。
├── mail_reuse.py             查找和补加已忽略的邮件识别项，解绑时按任务来源移入回收站。
├── mail_api.py               已登录用户的邮箱绑定、设置、恢复和解绑。
├── mail_trial.py             首次试跑、基于原文的重跑、决定和确认入库。
├── mail_feedback.py          工作区反馈与精确发件地址的忽略名单。
├── mail_admin.py             管理员汇总及当前账号的测试环境排查列表。
├── mail_eval.py              按 mail-label 数据集运行识别并统计配对指标。
├── mail_eval_data/dev-v1.json 自编合成开发集，覆盖类型、主要事项和时间边界。
├── test_mail_feedback.py     反馈、忽略、推送、运维接口及账号隔离回归。
├── test_mail_eval.py         评测分母、逐项配对、隐私及数据集重放回归。
├── test_mail_trial.py        试跑边界、敏感数据清除和决定幂等回归。
├── test_mail_reuse.py        验证多来源解绑、回收站恢复与历史邮件项加入。
├── test_mail_import.py       邮箱契约、隔离、增量检查、识别与事务入库测试。
├── mail_probe.py             在测试服务器终端验证真实邮箱的 IMAP 连通性。
├── mail_acceptance.py        在独立终端进程中，用真实邮箱验证绑定和首次试跑。
├── test_mail_probe.py        服务商、只读协议、探针脱敏及禁止命令扫描测试。
├── mail_delivery.py          阿里云邮件推送 TLS SMTP 适配，不记录凭据或验证码。
├── mail_budget.py            多进程共享发信预算，预占后不退款，累计额度不自动恢复。
├── test_mail_budget.py       跨环境并发、重启、耗尽与 SMTP 失败停发回归。
├── test_email_verification.py 注册、补验证、重放、并发、限流和旧数据保留回归。
├── test_password_recovery.py 密码找回、会话撤销、凭据竞态、用途隔离及数据保留回归。
├── test_mail_delivery.py     SMTP TLS、凭据隔离、地址校验与错误脱敏测试。
├── test_mail_environment.py  三环境邮件配置隔离、缺省兼容及 Compose 字面量测试。
├── auth_test_support.py      仅用于测试和合成验收的验证码投递替身与旧账号夹具。
├── environment_tools/       仅 development/test 从源码加载，正式镜像排除整个目录。
│   ├── __init__.py           当前账号清空、环境保护、会话轮换和附件清理。
│   ├── stub_model.py         仅显式开启时提供本地文字、拆解和估时合成草稿。
│   └── account-tools.js      账号面板中的测试入口、确认弹窗与完成刷新。
├── test_stub_model.py        从快捷录入到规划采纳的本地桩回归、环境及构建边界。
├── test_account_reset.py     真实 HTTP 清空、账号隔离、并发和正式环境拒绝回归。
├── dev_accounts.py           仅为 development/test 创建空白、已验证的普通测试账号。
├── test_dev_accounts.py      测试账号登录、空数据、重复保护与生产环境拒绝回归。
├── test_dev_account_environment.py 环境入口、容器选择、密码传递和生产拒绝回归。
├── usage.py                  无正文行为记录、用户反馈与管理员聚合接口。
├── operations.py             独立运行事件库、请求追踪、阶段计时与管理员聚合。
├── data_quality.py           按北京时间窗口聚合教学网阶段质量；可只读运行。
├── docs/data-quality.md       数据资产、模式约束、漂移观察及恢复说明。
├── operations_probe.py       主机短时资源采样、故障告警及共享预算邮件通知。
├── test_operations.py        真实HTTP鉴权、无正文追踪、锁等待、保留与隔离回归。
├── test_operations_probe.py  探针资源、告警触发/恢复/去重及通知失败回归。
├── error_reports.py          用户主动错误报告、受限字段、去重、限流与保留。
├── test_error_reports.py     真实 HTTP 提交、匿名反馈、权限与私人字段拒绝回归。
├── test_usage.py             后台权限、反馈评分、去重、数据最小化与保留期测试。
├── runtime_environment.py    环境身份、数据目录归属、会话名称及版本信息。
├── manage_environment.py     初始化、检查并启动开发 / 测试 / 生产环境。
├── release_images.py         记录测试实际运行镜像，并在生产启动前核对、固定镜像 ID。
├── test_release_images.py    验证缺失验收记录、镜像替换及不安全标签不能用于发布。
├── test_environment_isolation.py 验证真实三 API 的账号、数据、附件、配置与会话隔离。
├── test_container_environment.py 用临时 Docker 卷验证三环境、HTTPS 与重建持久化。
├── recognition_diagnostics.py 测试环境限量失败诊断、阶段耗时与账号隔离查询。
├── test_recognition_diagnostics.py 测试环境开关、敏感字段拒绝与历史保留回归。
├── teaching_identity.py      稳定来源指纹、完整已验证结果复用及已处理来源变更的防重复保护。
├── test_teaching_identity.py  附件身份、相同结果复用、真正更正及账号隔离回归。
├── text_jobs.py              文本后台识别作业、停止保护与中断恢复。
├── test_text_jobs.py         文本作业真实 HTTP、幂等、账号隔离和迟到结果回归。
├── recognition.py            文本识别批次与候选确认接口。
├── recognition_evidence.py   按账号和批次保留未纳入识别的附件状态，提供教学网证据视图。
├── reprocessing.py           已保存教学网通知的定向运行、停止与持久进度。
├── test_reprocessing.py      来源分页、幂等、账号隔离、停止与旧结果保留测试。
├── test_teaching_reprocessing.py  原生快照重识别、自动入库、停止及既有决定保护测试。
├── planning_api.py           规划快照、提案与版本校验、采纳、日历查询和锁定。
├── planning.py               规划直调/HTTP 切换、配置读取及并发保护。
├── model_queue.py            所有模型入口共用的 20 并发与有界 FIFO 排队。
├── test_model_queue.py       验证并发上限、先来先服务、超时与断连取消。
├── wechat_media.py           微信附件上传、账号凭证、异步导入与结果查询。
├── manual_materials.py       登录用户主动上传材料的隔离入口，不接受采集器凭证。
├── test_manual_materials.py  主动上传、加密拒绝、会话鉴权与旧作业隔离测试。
├── task_steps.py             已完成步骤匹配、依赖校验、状态与剩余工时。
├── test_task_decomposition_api.py  拆解契约、账号、版本与并发回归。
├── task_decomposition.py     AI 任务拆解、追问预览与确认写入接口。
├── source_sync.py            调用教学网采集并保存 v0.4 来源快照。
├── source_jobs.py            教学网后台同步、逐条持久进度、受控并发与自动入库。
├── source_schedule.py        账号定时配置、服务端调度、凭据变化暂停及环境开关。
├── test_source_schedule.py   定时恢复、互斥派发、关闭及迟到结果保护测试。
├── test_source_jobs.py       HTTP 同步幂等、多账号有界排队、停止、账号变化与重启回归。
├── teaching.py               核验当前账号快照、调用 v0.4 并适配任务/通知卡片。
├── teaching_assets.py        暂存收据校验、账号隔离原件、读取缓存与证据补全。
├── test_teaching_assets.py   文件同步到自动入库、重试、缓存、变更与隔离回归。
├── benchmark_teaching_store.py 内存数据库的合成附件清理基准，不接触账号数据。
├── benchmark_source_capacity.py 临时数据库的1/3/5账号同步、附件与资源容量基准。
├── run_teaching_attachment_smoke.py  合成 PDF/扫描 PDF/图片/DOCX 的真实 API 验收。
├── submission_runtime.py    提交状态永久行动关联、完成/重开、持久幂等与原子更新。
├── test_submission_runtime.py 提交生命周期、独立行动、手动重开及陈旧操作回归。
├── test_submission_transitions.py 候选撤回、更新任务、合并历史和暂停恢复的 HTTP 回归。
├── public_sources.py        公开活动后台采集、账号预览和显式通知导入。
├── test_public_sources.py   公开活动幂等、版本冲突、限定来源与失败可见测试。
├── run_interface_fixture.py 浏览器验收专用临时 HTTP 服务，外部服务全为合成替身。
├── teaching_submission.py   可信原生状态、未知行动关联保护及持续来源核对。
├── test_teaching_submission.py  共享提交策略一致性和旧自动撤出记录恢复测试。
├── test_teaching.py          教学网同步、自动入库、重试和来源变化的 HTTP 回归。
├── run_teaching_smoke.py     合成网页经真实 API 到任务入库的手动验收脚本。
├── start-local-test.ps1      Windows 统一环境启动入口，Ctrl+C 停止本次服务。
├── requirements.txt          定义账号凭据加密、头像处理、邮箱 IDNA 校验等服务端 Python 依赖。
├── requirements-test.txt     安装完整业务测试及共享附件读取依赖。
├── text_contract.py          文本识别结果的服务端契约校验。
├── test_api.py               账号与业务 API 测试。
├── test_phone_calendar_ingress.py 宿主 Nginx、Caddy 与真实 API 的隔离 TLS 和日志验收。
├── test_deployment.py        公网来源、HTTPS Cookie、健康检查与本机兼容测试。
├── deploy/                   Docker 全栈、HTTPS 代理与持久数据部署配置。
│   ├── ENVIRONMENTS.md        三环境启动、旧生产接管、验收与回滚步骤。
│   ├── OPERATIONS.md          双入口登录、HTTPS跳转及多人同步排队排查。
│   ├── OPERATIONS_PROBE.md    主机探针、私有通知配置和定时执行步骤。
│   ├── TEAM_GUIDE.md          团队本机开发、SSH 测试和协作发布的简明指南。
│   ├── EMAIL.md               阿里云发信准备、配置、验收与旧账号升级说明。
│   ├── compose.tls-ingress.yaml  为宿主 TLS 代理发布独立回环端口。
│   ├── nginx/                宿主 Nginx 的回源与访问、错误日志配置。
│   ├── compose.testing-tools.yaml 仅 development/test 挂载只读测试工具源码。
│   ├── compose.mail-budget.yaml  显式挂载共享发信计数卷，不共享用户数据。
│   └── environments/         本机私有环境配置，不提交也不进入镜像。
├── test_source_sync.py       教学网同步权限与请求转换测试。
├── test_incremental_recognition.py  增量筛选、逐条识别与失败重试回归。
├── test_recognition_runtime.py  直调识别、Windows 子进程、HTTP 回退与并发限制测试。
├── test_planning_runtime.py   规划直调/HTTP、配置、并发、异常与确认入库测试。
├── test_wechat_media.py       微信附件鉴权、导入幂等、失败及候选入库测试。
├── test_text_contract.py     文本识别契约测试。
├── docs/archive/2026-10-01-issue69-direct-planning.json  Windows 无独立识别/规划服务的合成实测。
└── data/                     本地 SQLite 数据目录，不提交数据库文件。
```

个人任务备份只读取本人的任务和课表，接口与保留范围见[备份契约](../contracts/task-backup/README.md)。合成回归运行 `PYTHONPATH=.:server python -m unittest server.test_task_backup`。

手机日历使用 Xandikos 和 icalendar，按账号映射任务和通知的主日期，按连接选择只读学习安排、额外活动与未排期通知。设备端任务变更使用共享写入事务和资源版本校验。旧连接下次同步时会移除无日期任务，网页任务数据保留。安装本模块测试依赖后执行 `PYTHONPATH=.:server python -m unittest server.test_phone_calendar` 验证真实 DAV 客户端、订阅和账号边界。见[协议与写回边界](../contracts/docs/phone-calendar.md)。

课表导入使用 [课表契约](../contracts/timetable/README.md)，原文件仅处理时读取，确认的课程保存在本人 SQLite 工作区；安装 `requirements.txt`，课表回归另安装 `requirements-test.txt` 后执行 `PYTHONPATH=.:server python -m unittest server.test_timetable`。

## 工作区性能基准

在仓库根目录运行 `python scripts/benchmark_workspace.py --frontend > /tmp/workspace.json`。脚本只启动本机回环 HTTP、临时 SQLite 和内置估时桩，默认测 100、1000、5000 项任务及相同数量的学习安排，每档 5 轮。用 `--sizes 1000 --repeats 3` 指定范围，省略 `--frontend` 可跳过 Node 纯函数测量。

- 每轮读取工作区、轮询、修改单行、再次轮询、读取周回顾、为 10 项任务生成提案，并将备份恢复到独立空账号后回读核对。计时从发送请求至读完未压缩响应体，记录毫秒、请求及响应字节、中位数和最近秩 P95。样本少时 P95 可能等于最大值。
- 有清单去重摘要接口时，先独立检查热读命中、账号隔离和清空代次，再于每轮写入新版本后连续查两次，分别记录冷、热读。缺少接口时明确标为 unavailable，加 `--require-summary` 可要求缺失即失败。
- Node 仅测筛选排序、时段转换、活动统计、当日列表和月周历 HTML 生成。每个样本在计时前准备新任务数组。`studyBlocksOnce` 测一次构建，`studyBlocksTwice` 模拟日历和详情共用同一份新数组，`studyBlocksRebuiltTwice` 测两个不同数组各构建一次，`studyBlocksCached` 单独测预热后的读取。回归运行 `python -m unittest scripts.test_benchmark_workspace`。

## 后台同步容量

教学网后台同步最多执行4轮、额外排队20轮，每账号最多一轮；复用有界FIFO等待器，排队最长180秒，停止或凭据失效会退出等待，超时可重试且不调用采集器；每轮记录仍最多4并发，模型总池仍为20并发。

有其他账号等待时，当前轮在已派发的一组记录完成后回到队尾，后续继续剩余记录而不重新采集；没有等待者时保留原有持续派发，避免大批量任务长期占满运行槽。

让出时在同一队列锁内将已接受的执行槽转为队尾票据，不占用新增请求名额；满队列不会拒绝续跑，停止或超时会移除预留票据。

安装测试依赖后执行 `python server/benchmark_source_capacity.py`，记录1/3/5账号的接受/完成数、吞吐、提交与工作区P95、合成采集及模型校验耗时；仅使用临时数据库与500ms采集/250ms模型替身，无附件或真实模型调用，不代表真实教学网和供应商容量。

加 `--attachments` 从回环 HTTP 来源实际下载同一合成 DOCX，经原件绑定、真实本地读取、校验和保存，输出附件字节摘要与阶段耗时；资源每约500ms采样，输出主机CPU/内存/磁盘峰值，macOS无/proc时CPU和内存为null；磁盘结果为用量不是吞吐，云端对比须使用相同实体磁盘目录而非tmpfs。

## 账号头像

登录用户通过 `POST /api/auth/avatar` 保存裁切后的 PNG，`avatar: null` 恢复默认；头像按账号保存在当前环境 SQLite 的 `user_avatars` 表，随会话、登录和昵称更新返回，刷新及重启后保留，详见 [头像接口约定](../contracts/docs/account-avatar.md)。

服务端真实解码并重写为 256×256 静态 PNG，去除原图片元数据；拒绝超过 512 KiB 的 data URL、边长超过 512px、动画、损坏或伪造图片，失败保留旧头像。验证运行 `python -m unittest discover -s server -p test_account_avatar.py -v`，使用临时数据库和合成图片。
测试环境导入错误附带可展开的诊断详情，记录失败阶段、版本、耗时、附件摘要、缓存/页码进度及安全的输出校验位置；生产和开发环境不记录或返回此详情。每用户最多保留 200 次尝试，接口见 [后台同步约定](../contracts/docs/source-sync-v0.1.md)。

同来源指纹使用附件原件字节，忽略引用排序和读取状态漂移；真正变更且已有任务或处理决定的来源将差异保存为独立通知，已有任务与用户决定保留。新附件引用先绑定，再清理淘汰文件并核算配额，保留未变附件的读取缓存；超出配额的新附件直接略过，其他来源内容照常保存。测试环境同步回执沿调用链绑定本次尝试 ID，读取时按账号和保留上限附加对应详情；无精确 ID、已被清理或本次结果被并发结果取代时不附加诊断，不回退到“最新一次”。采集回滚后独立保存失败诊断。

## 邮箱导入连通验证

邮件变更关联的离线评测与模型识别分开。用 `python -m server.eval_same_event` 评估结构化行动对，追加 `--id-prefix s4- --check-forms --details` 查看编号、转发、课程和缺日期活动在等价输入下的结果与依据。用 `PYTHONPATH=.:server python -m pytest -q server/test_mail_changes.py` 复跑[普通新建和多目标变更验收](../docs/mail-import/change-targets.md)。

`python -m server.eval_same_event --workspace --mail` 在内存中使用邮件目标选择逻辑与统一发布事务回放已有任务和新来源，按任务详情可见的候选统计待确认项。详见[工作区评测](../contracts/docs/same-event-workspace-v0.1.md)。

在仓库根目录使用七牛配置运行 `python server/mail_eval.py --dataset server/mail_eval_data/dev-v1.json`。评测使用数据集的画像和参考时间，只输出汇总，零分母为 `null`。合成集可加 `--details` 查看配对；真实集使用 `source: "real"`，脚本拒绝输出详情。`by_reason.failed` 大于零时退出码为 1。

加 `--failure-summary` 可按公开错误类别和校验字段统计整封失败数，适用于真实或合成评测。邮箱识别保留有正文证据的事项及有效时间，所有候选均无有效依据时走原有的纠错与失败流程。

增量检查、试跑、缓存重跑和漏提补识别都在模型调用前检查账号安全通知。主题或正文出现中英文凭据签发与到期、应用获准访问、新设备或位置登录、密码或多因素验证变更时，按敏感邮件处理。

试跑中，邮件头命中已关闭类型或全部事项均因类型关闭而被排除时，`unextracted[].reason` 为 `category_ignored`，`type` 给出过滤类型。多种类型按事项数取最多的一种，同数按类型表顺序选取。旧试跑已有的邮件头类型可直接回读，旧模型结果在重跑后生成该字段。

试跑遇到可重试的模型服务故障或超时，最多退避重试两次。定时检查首次遇到同类故障时当轮重试一次，保留最后一次给后续检查。单封最终失败列入 `unextracted`，失败占全批至少 80% 时整次为 `failed`，仍可按当天额度重跑。[试跑状态与接口](../contracts/docs/mail-import-v0.2.md)

在测试服务器仓库根目录运行 `python server/mail_probe.py <邮箱地址>`，按隐藏提示输入客户端授权密码。探针只需 Python 3.10+ 和项目已有的 `idna` 依赖，只输出登录、ID、EXAMINE 和读取最近五封邮件头的状态与耗时。服务端未声明 ID 时跳过该步，空收件箱会跳过读取并以非零状态退出。在 `server/` 下运行 `python -m unittest -v test_mail_probe` 可执行合成回归。

最终验收时，在本机开发环境的邮箱绑定页分别绑定 QQ、网易 163、网易 126 和 Gmail，使用有邮件的收件箱，确认各自首次试跑读到邮件并达到 `ready`。QQ 和网易邮箱使用开启 IMAP 后生成的授权码。Gmail 使用开启两步验证后生成的 16 位应用专用密码，输入时去掉分组空格。

开发环境默认列出上述四种邮箱及两个北大邮箱域名。测试和生产默认仅开放北大邮箱。验收成功后，在对应环境的 `.env.mail` 中设置 `NIUMA_MAIL_IMPORT_PROVIDERS`，逗号分隔要开放的服务商 ID（`qq`、`163`、`126`、`gmail`），例如 `NIUMA_MAIL_IMPORT_PROVIDERS=qq,163`，再重新创建 API 容器使配置生效。显式空值仅保留北大邮箱。配置只接受服务商表中的 ID，撤下服务商后已绑定账号仍可查看和解绑。

绑定收到明确的 IMAP 停用答复时返回 `imap_disabled`（401），普通登录拒绝返回 `auth_failed`（401）。部分服务商将授权码错误和客户端访问未开通合并返回，页面需提示用户检查这两项。网络、TLS 连接失败或服务暂不可用时返回 `imap_unreachable`（502）。

需要单独排查时，可在已配置七牛的 API 环境从仓库根目录运行备用命令。

```sh
python server/mail_acceptance.py qq
python server/mail_acceptance.py 163
python server/mail_acceptance.py 126
python server/mail_acceptance.py gmail
```

备用命令仅在自身进程内放行指定服务商。授权码隐藏输入，绑定密文与试跑数据写入临时私有目录，退出时清理。它只读检查最近最多 30 封邮件，使用环境配置的模型识别。绑定完成、读到邮件且首次试跑达到 `ready` 时退出码为 0。

## 邮箱注册与验证

新账号创建前必须通过邮箱验证码；旧账号保持原有登录和数据权限，在账号入口补验证当前邮箱。已验证邮箱可用独立用途验证码找回密码，成功后撤销该账号全部会话并作废其他待用验证码，保留任务和账号权限，用户重新登录；尚不提供邮箱换绑。接口见 [email-auth/0.1](../contracts/docs/email-auth-v0.1.md)，阿里云发信及环境配置见 [邮箱服务部署](deploy/EMAIL.md)。常规模式未配置邮件时发码返回 503，不提供跳过验证的注册模式。

邮箱域名采用 UTS46 非过渡处理与 STD3 校验，Unicode 与合法 A-label 共享规范地址，`faß` 与 `fass` 等不同域名保持独立；历史账号仍优先按原有精确地址登录，不因新校验改写或合并账号，域名不符合现行规则时发码返回 `email_invalid`。

首次升级仅对保存为 Unicode、且旧新算法算出不同收件地址的账号撤回邮箱验证及待用验证码；其中原已验证账号的会话一并撤销，账号、密码和工作区保留。升级事务与版本标记保证重启不会撤回后续正确验证；全角、等价点号、中文等收件地址未变的账号以及来源不可反推的 ASCII 账号不迁移，详见 [升级边界](deploy/EMAIL.md#升级与验收)。

运行 `python -m unittest discover -s server -p 'test_email_verification.py' -v` 与 `python -m unittest discover -s server -p 'test_mail*.py' -v` 使用临时数据库和合成邮件，不会真实发信。

密码找回回归运行 `python -m unittest discover -s server -p 'test_password_recovery.py' -v`；验证码绑定发码时密码版本，正常改密码也使旧恢复码失效。登录与已登录改密在写入前重新核对凭据/会话，避免重置期间的旧请求恢复访问。

## 清空测试数据

通过统一入口启动 development/test 后，登录并打开「账号 → 测试工具 → 清空测试数据」，确认后清空当前账号的工作区、导入/识别/来源快照与去重记录、附件、规划、使用反馈和错误报告；关闭定时同步，保留账号、密码、邮箱验证、头像、教学网连接及管理权限。

普通请求可并行读取、查询进度和停止作业；仅清空请求独占当前账号，等待已开始的请求结束并阻止新的旧会话写回。清空后保留当前登录并刷新页面，其他会话失效；旧页面的工作区版本和定时配置版本不能恢复旧数据；附件删除失败保留清理队列并提示刷新继续。过程运行记录和邮件验证码限流不重置。正式镜像与网页构建不包含工具模块；容器测试仅额外挂载该目录，详见 [环境入口](deploy/ENVIRONMENTS.md#清空测试数据)。

回归：`python -m unittest discover -s server -p test_account_reset.py -v`；前端确认、切换账号与错误处理：`npm --prefix frontend test`。

## 空白测试账号

邮件服务尚未配置时，可在仓库根用统一入口为当前工作树创建 development/test 账号，再从网页正常登录：

```bash
python server/manage_environment.py init development
python server/manage_environment.py test-account development
```

默认生成随机的 `tester-<随机值>@niuma.test` 邮箱，并在终端隐藏输入、再次确认密码；也可用 `--email tester@niuma.test --name 测试账号` 指定账号，邮箱只接受保留的 `.test` 域名。`--generate-password` 显式生成随机密码并输出一次，`--password-stdin` 供自动化从标准输入提供密码，两者互斥；不通过命令参数或环境变量传递明文密码，勿将生成密码的终端输出放入日志或 Issue。

账号仅有普通用户权限和空白工作区，不预置任务、反馈、个人偏好、角色或会话，也不发送邮件。相同邮箱已存在时拒绝创建，原密码和数据保留；复用时正常登录，或改用另一个测试邮箱，本入口不提供覆盖、重置或删除。

本机命令只操作当前工作树的 `server/data/<环境>/`，不继承终端遗留的生产数据库与配置。服务器容器方式、环境校验与限制见 [空白测试账号操作](deploy/ENVIRONMENTS.md#空白测试账号)。production、未受管或环境标记不匹配的数据目录均拒绝创建；没有网页开发者登录入口。

该工具直接标记测试账号的邮箱状态，便于业务联调，不证明邮箱归属，也不能替代真实验证码注册、补验证和找回密码邮件的验收。本机 development 可用 `python server/manage_environment.py local development --dev-inbox` 开启[私有收件箱](deploy/ENVIRONMENTS.md#本地验证码收件箱)，沿用登录页验证三个流程。回归命令：`python -m unittest discover -s server -p 'test_dev_account*.py' -v`。

## 本地桩模型

已初始化的 development 或 test 可从仓库根启动。使用空白测试账号，提交的合成任务、用时和日历安排会正常保存。

```bash
python server/manage_environment.py local development --stub-model
# 已有前端时只启动 API
python server/manage_environment.py api development --stub-model
# 本机 development 同时启用私有 .test 收件箱和桩模型
python server/manage_environment.py api development --dev-inbox --stub-model
```

`GET /api/version` 只有启用时才包含 `stubModel: true`。重启时去掉参数即可关闭。直接启动 `server/app.py` 时需同时显式设置 `NIUMA_ENVIRONMENT=development` 或 `test` 和 `NIUMA_STUB_MODEL=1`。统一入口隔离终端变量，只认命令行参数。production、环境未指定、开关非法或缺少工具源码时拒绝带桩启动。桩实现在正式构建排除的 `server/environment_tools/`，无新增公开模型接口。

1. 在「添加任务」输入「追问 明天提交项目。单步 后天交表。多步 后天完成练习 35分钟。」。中文句号或换行可分条，每条取当前记录的证据片段，最多五段。快捷录入支持 YYYY-MM-DD 和今天、明天、后天、大后天的日期级截止。首段含「无任务」返回空结果。
2. 拆解含「追问」的任务，回答「已有初稿」得到两个步骤，回答「尚未开始」得到三个步骤。「单步」「无需拆分」「不需拆分」「不拆分」返回一个行动。其他任务默认生成三个有依赖的步骤。
3. 规划时复用已确认的剩余分钟。未知工时优先取标题中的 1–999 分钟，其次单步 10 分钟、论文或报告或项目 90 分钟，其余 45 分钟。当前时间、截止、锁定、课表、可用时间、提案编号和采纳由原业务处理。

桩只提供固定草稿，不评估识别质量，不接入在线模型实验。启用后跳过文字与规划远程服务，图片、文件和教学网模型路径不回退到真实模型。只用合成材料测试。回归命令为 `python -m unittest discover -s server -p 'test_stub_model.py' -v`。

## 实际用时与个人周回顾

见[接口契约、统计口径和样例](../contracts/personal-review/README.md)。启动自动新增 focus_segments 表和时间索引，不回填旧累计值。偏好写入须带 owner。计时保存和历史同事务提交，周回顾只读。旧版应用不写运行段，回退期间的计时无法还原，升级前按部署流程备份数据库。

## 错误报告

`POST /api/error-reports` 接收用户点击提交的受限报告，沿用 [error-report/0.1](../contracts/docs/error-reports-v0.1.md)；允许未登录反馈登录故障，限制请求大小和频率、按问题编号去重，不收集原始异常或私人正文。现有管理员后台按收到日期展示最近 100 条报告，保留 90 天，普通用户无列表读取权限。

## 使用数据后台

- `/admin.html` 的“运行监控”读取独立 `/api/admin/operations`，普通导航不显示，沿用独立管理员会话及角色校验。
- 运行数据位于业务库旁的 `<数据库文件>.operations.sqlite3`，详细事件保留14天且最多50000条；业务事务和观测写入分库，观测失败不回滚用户操作，后台展示本进程丢弃数。
- 请求ID由服务端签发并放入 `X-Request-ID`，后台同步和子进程模型调用使用同一请求/运行标识；日志只输出固定操作、结果码、版本及耗时，不输出原始URL、参数、异常文本、账号、会话或正文。
- 后台提供接口量、成功/失败、P50/P95、同步与模型队列、阶段耗时、缓存/重试/无任务/过滤、最新主机采样、告警状态与只读追踪；阶段可能嵌套，不相加作总耗时。
- `database_lock` 表示显式 `BEGIN IMMEDIATE` 的写锁获取耗时，`commit` 表示事务提交；识别模型调用不含排队，规划/拆解的 `*.harness` 调用包含该模块内部校验，不伪称纯网络耗时。
- 采集总计时包含下载，另按 [producer-observation/0.1](../contracts/docs/producer-observation-v0.1.md) 校验并记录 stderr 中独立下载事件；模型客户端回调只收集有界事件，调用结束后在实际执行进程写入共享 sidecar，spawn 子进程不会丢到父进程普通列表。供应商用量分别保留已知合计、已知与未知调用数，不补算缺失值或费用；旧生产方和硬终止无事件时不可观测。
- 资源由 [主机探针](deploy/OPERATIONS_PROBE.md) 每分钟写入，超过180秒标为过期；API无Docker socket，通知、凭据和共享邮件预算仅放服务器私有配置。

- 后台位于 `/admin.html`，普通应用导航不显示入口，统计 API 仅允许服务器授予权限的已登录用户。
- `POST /api/usage/guest-visit` 仅接收空对象，以 HttpOnly 随机 Cookie 记录未登录浏览器的每日访问；数据库仅保存标识摘要、日期及回访标志，已登录访问不重复计游客。
- 游客明细在启动、登录访问、行为写入及后台查询时清理90天之前的数据；停机或完全无请求期间不运行定时清理，恢复上述任一入口即清理且旧日期不再展示。
- 游客按查询范围内标识去重；新增注册来自成功事件；回访为首次访问后的跨日访问（游客按浏览器、登录者按账号分别去重）；清除 Cookie、换浏览器或域名会产生独立游客标识，不做指纹关联，历史游客数据不补造。
- 后台登录使用独立 `/api/admin` Cookie，登录或退出后台不切换普通页面账号，避免跨标签页混入数据。
- 部署人执行 `docker exec niuma-production-api-1 python server/usage.py --grant <用户ID> --db /data/niuma.sqlite3` 授权，将 `--grant` 改为 `--revoke` 撤销，角色随环境数据卷持久化，不通过注册、昵称或客户端字段授权。
- 本机直启可用 `NIUMA_ADMIN_USER_IDS` 空格分隔用户 ID，管理员操作默认从统计中排除；不要将管理员配置放入模型 `.env`。
- `NIUMA_ANALYTICS_EXCLUDED_USER_IDS` 是空格分隔的测试账号 ID，设置后统计与反馈列表排除这些账号。
- 记录注册/登录、来源同步、识别、拆解、规划生成/采纳和任务新增/编辑/完成，保存匿名标识、次数、结果和请求总耗时，不保存任务正文、邮件账号、凭据、附件或 IP。
- 请求总耗时含排队，不作为纯模型耗时；识别返回 HTTP 200 但业务失败计为失败，分页读取不计功能调用。
- 后台同步在实际终结时记录一轮结果，逐条识别和自动入库随提交事务记录；重复查询/重试原操作不重复计数，部分失败、停止与中断不计整轮成功，后台耗时从创建至终结（含等待）。
- 中位耗时使用常规样本中位数，偶数样本取中间两项均值；P95 使用最近秩 `ceil(0.95×n)`，不足20项时可能等于最大值。
- 任务按时完成按本次服务端完成变更与 DDL 比较，仅统计启用后的有 DDL 完成事件，不补造旧数据或实际线下完成时刻。
- 行为明细和反馈在记录新事件时清理90天之前的数据，后台日期范围最多90天，使用数据与各环境数据库一同隔离、备份。
- 主动反馈允许用户输入最多2000字，后台只展示反馈内容和评分，不展示用户账号；用户自行填写的反馈不作为匿名文本保证。
- 评分允许修改，同一账号更新同一条评分及其时间，以最后一次保存为准；修改不增加统计样本数。
- 连续两个北京时间自然日使用时原子领取一次评分提示，关闭不再提醒，刷新、多窗口及后续日期不重复领取。
- 第一版展示活跃趋势、功能使用/成功率/请求耗时、任务变更计数、按时完成计数及反馈评分；不以独立事件数量冒充同批任务转化漏斗、模型准确率、工时偏差或逐用户追踪。

后台教学网同步接口见 [source-sync/0.1](../contracts/docs/source-sync-v0.1.md)：每轮最多 4 条识别，全服务最多 4 轮活动同步，共用原模型队列；采集和模型期间不持有数据库写锁。刷新不影响执行，停止拒绝迟到写入，服务重启保留结果并标记中断。重试可选 request_ids，服务端按最新尝试、已保存结果及来源有效性筛选，已恢复或提交的旧记录不重跑；相同操作编号不能更换选择。运行 `python -m unittest discover -s server -p test_source_jobs.py -v` 使用临时数据库和合成采集/模型验证。

同步终态压缩为有效结果：保留新增、任务更新与错误，移除无任务 / 过滤成功明细；没有有效结果的运行从历史列表省略，只保留 24 小时的精简操作回执用于网络重试，随后随启动、查询或调度清理。最近检查每账号只存一份，来源指纹、识别缓存、候选决定和任务不随回执清理；旧历史在初始化时按同一规则压缩。历史列表在当前账号及凭据范围内，按稳定来源身份与错误类型只展示最新相同异常；已恢复异常隐藏，混合运行保留实际新增及更新。先合并再截取最近 20 条，原始运行与恢复 / 幂等回执保留，查询列表不改工作区或来源数据。异常统一处理通过 `/api/sources/sync-runs/{id}/recover` 按原运行的异常身份限定来源注册、附件存储和识别范围；纯识别重试沿用 retry。成功项和无关新内容不重放；补齐后换快照成功会精确恢复旧异常，未补齐仍保留错误。`GET /api/recognition/batches` 补充 `sourceSyncManaged` 布尔标记，从账号内完整同步回执及导入归属计算；隐藏、已恢复及不在最近 20 条可见历史中的旧批次仍归同步管理，不能在旧失败入口再次显示或重试。该查询不改识别批次、候选或工作区。每条结果保存真实任务 / 候选名称及稳定身份回执，前端可按新增 / 更新 / 错误数量切换紧凑名称列表并打开对应详情；旧历史仅在身份与数量可核实时补齐名称。采集导致的任务更新在同一事务中比较用户可见字段并记录实际变化的字段名，避免把采集等待期间的手动修改误记为同步更新。

定时同步默认关闭；在对应环境 `config.json` 加 `"scheduled_sync": true` 并重启，账号在来源设置保存所选来源和 15～10080 分钟间隔后生效；只支持教学网，须使用单业务 API 进程。验收运行 `python -m unittest discover -s server -p test_source_schedule.py -v`，包括持久配置、手动撞期、失败重试及关闭时拒绝迟到写入，不发送私人数据。

开发和测试优先使用 [统一环境入口](deploy/ENVIRONMENTS.md)：仓库根运行 `python server/manage_environment.py init all`，再运行 `python server/manage_environment.py local development` 或 `local test`；识别和规划由业务 API 直接调用，不必启动 1333/1334。
原 `frontend/` 的 `npm run dev:api` 和 `npm run dev` 保留旧本地配置兼容，不代表环境已隔离；已上线安装须按迁移步骤保留原数据后接管。
Docker 公网部署使用 [部署说明](deploy/README.md)，`NIUMA_HOST` 设置容器监听地址，`NIUMA_ALLOWED_ORIGINS` 指定允许的完整来源，`NIUMA_COOKIE_SECURE=1` 仅经 HTTPS 发送会话；未设置时保留 localhost:1331 的本机行为。
Windows 整合测试在仓库根运行 `powershell -ExecutionPolicy Bypass -File server/start-local-test.ps1`；默认 test 环境为网页 1531、API 1532，数据库在 `server/data/test/`，旧测试数据库不迁移、不删除。
同步的逐条状态记录在 `source_sync_record_progress`，HTTP 视图按同一 SQLite 快照合并。轮次换槽、停止或终结时持久化完整回执，重启保留已提交结果并中断未完成项。需要回退到旧后端时，先等待或停止当前轮次以生成完整回执。

教学网同步使用原生 v0.4：按课程作业、课程通知、教学内容顺序识别，来源账号和快照由后端核验；明确任务自动加入，引用所需材料缺失时保留审核，详见 [运行视图](../contracts/docs/teaching-workspace-v0.1.md)。任务证据和批次旁证只读已保存的识别结果，见 [证据接口](../contracts/docs/course-context-v0.1.md#任务和批次证据)。
正文不完整且已读部分无任务时标记“来源待补全”，相同快照不重复调用模型；补全正文后重新同步，最终任务模型失败仍可重试；不可用附件直接略过，不单独触发来源待补全。
真实 API 合成验收在仓库根运行 `.venv/Scripts/python.exe server/run_teaching_smoke.py --output local-data/teaching-smoke.json`；只发送合成内容，独立临时数据库，不访问校园网账号。
追加 `--env-file <测试模型配置文件> --reprocess` 验证旧批次显式重识别及自动入库；输出路径必须不存在，包含两次真实模型输出和最终任务结果，不启动生产服务。
原生作业识别输出逐行动 `submission_relation`，后端只在当前账号、精确原生来源及有证据的新增行动上建立永久关联：已提交作业的提交行动自动撤出候选或完成任务，独立阅读等行动保留；未知关系保留现有完成状态，不跨来源猜测。已提交后状态反转、用户决定及手动重开保护沿用 [采集状态约定](../contracts/docs/teaching-capture-v0.1.md)。旧待核对结果可通过重识别接口更新，已有人工决定不被覆盖。
系统首次自动撤下的候选可在重识别时替换并重新过滤；用户撤回忽略会持久暂停该行动的自动处理，重新采集、重启及转成任务后仍保留。
候选可通过现有操作接口恢复暂停或改关联为 other/unknown；显式恢复后不因版本较高而重新暂停，之后再次撤回忽略则重新暂停。重识别按账号内持久操作审计保护人工关联/控制，包括 unknown 和未变关联，不能只凭系统撤下标记替换候选。
撤回忽略在写入事务中直接保存暂停，不依赖中间读取；候选更新已有任务时一并转移保护，新增独立、未知或其他来源行动则将原任务关联降为 unknown，避免整项被误完成。

同一来源累计行动及历史删除标记超过 100 项时，保留识别结果并将关联范围降为 unknown，暂停自动绑定；正常识别与重识别均不会因此回滚。
教学网 DeepSeek 调用显式关闭 thinking；真实调用用原文片段编号填回证据，错误区分输出截断、JSON、字段与证据错误，不记录私人模型响应。
原生教学网可在来源管理中定向重识别已保存通知。同步时下载同源教师附件，识别时自动读取 PNG/JPEG、DOCX（含内嵌图片）和 PDF；PDF 原件交给后端按可见性选择本地文字提取或视觉读取，UTF-8 TXT 仍在采集器提取。文件内容与正文、课程名共同参与模型分类，截止日期只在附件中也能进入任务清单。
附件与读取缓存按本系统用户和教学网账号隔离，保存在当前环境 SQLite 的 `teaching_asset_files` / `teaching_asset_refs` 中；模型只接收清理后的图片或文本，不接收 Cookie、凭据、私有文件路径。切换或移除教学网账号会清除对应文件缓存，旧版本原件随快照替换清理；已保存的任务证据保留。
成功读取的附件复用缓存；文件内容改变会产生新快照，旧记录未保存原件时先重新同步一次。单文件 5 MiB、单次暂存 100 MiB、账号文件合计 200 MiB。无效文件清单条目、丢失/超大/损坏/不支持的文件、空白内容及未完整读完的附件均从执行副本中移除；继续识别正文及其他完整可读附件，不生成附件错误或强制核对，原始采集快照保留。PDF 原件统一检查可见性，纯文字页本地读取且不计位图预算，可选图层等复杂页面保留视觉读取，缓存按读取器及模型版本隔离。视觉 PDF 每批最多 6 页（像素/编码大小上限不变），单批渲染最多 15 秒、转录及格式纠正合计最多 60 秒，每批校验后持久保存断点，同一后台任务自动续读；超时或输出截断最多两次缩到 3 页、1 页，格式错误仅在该批预算内纠正一次，最终仍失败就略过附件。附件批次各有 75 秒预算，最终任务识别另有 90 秒；停止/凭据变化在批次间及模型调用前检查。单份最多 128 页且转录最多 50000 字；内部断点保留供后续显式重处理，成功或无任务的来源不会仅因跳过附件反复自动识别。长扫描件仍可能耗时数分钟，推荐使用后台同步入口；同步 HTTP 调用受客户端连接时限影响。
配额恢复等情况下，原先未保存的附件首次成功保存后，即使采集指纹未变，也会更新快照并补识别一次；识别同时记录实际尝试过的原件摘要，已尝试但不可读的附件不会每轮重试。旧版本结果没有摘要记录时，以执行请求中实际包含的引用兼容判断。补识别保留原有任务和用户决定，已处理来源的新候选仍需核对；同一附件没有新增可用原件时继续复用结果。普通识别和显式重识别都保存这份记录，账号移除和旧快照清理同时回收。
缓存写入在短事务中比较当前版本和页数：同版本进度不倒退、完整结果不被断点覆盖，旧配置的迟到写入不覆盖已替换缓存。
本机需安装 `python -m pip install -r ddl_text/media_requirements.txt`（仓库根执行）；容器已包含这些依赖。沿用七牛云模型配置和密钥，当前服务支持 `image_url` 输入。附件读取与正文识别共用原有队列，附件分批限时，正文识别单独使用 90 秒预算；配置错误、正文识别失败及取消仍按原路径处理，不被附件跳过逻辑吞掉。

PDF 证据只采用通过可见性校验的本地文字或视觉转录；超过输入预算的附件整体略过，不把未校验文字层作为回退。附件模型调用在可回收进程中执行，预算到期会终止并回收，即使 HTTP 持续缓慢返回也不会无限占用调用线程。同一暂存原件供多条通知引用时只读取和累计一次文件大小，逐条绑定与完整性检查仍保留。
合成文件端到端验收：安装 `ddl_text/media_test_requirements.txt`，然后运行 `python server/run_teaching_attachment_smoke.py --env-file <测试模型配置文件> --output <新的本地结果路径>`。覆盖真实 PDF/扫描 PDF/PNG/DOCX、采集导出、同步 API、真实模型及任务入库；不访问私人课程或校园网，结果包含输入、输出、用时和最终任务。追加 `--only scan.pdf image.png` 可仅复验指定格式；脚本等待附件读取及任务识别的完整预算，退出时先等待请求释放临时数据库。离线回归运行 `python -m unittest discover -s server -p 'test_teaching_assets.py' -v`。
文本识别默认由业务 API 直接调用 `ddl_text.pipeline.process_request`，读取当前环境的 `.env.model` 或容器环境变量，无需启动 1333；未设置环境身份的旧本地入口仍兼容根目录 `.env`。
在启动业务 API 的终端设置 `TEXT_HARNESS_URL`（及可选 `TEXT_HARNESS_TOKEN`）时，识别改走原 HTTP 服务；连接失败不会自动切换模型或重复调用。
同一后端进程的文本、教学网、附件识别、重识别、规划及 AI 拆解合计最多 20 个模型请求执行，共享模型队列另有 100 个等待位。普通请求最多等待 180 秒，队满或等待超时返回 503。已持久化的文本通知在后台等候空位，可随时停止。
同步请求排队时客户端断连会撤销等待；已经开始的模型调用不因浏览器取消而保证中止，生成预览仍不写入任务或日程；该限制为单进程共享，多进程部署须另行提供跨进程控制。
规划优先使用未完成步骤的合计工时，无步骤时读取任务级 `estimatedMinutes`（1–100000 整数分钟）。全部已知时跳过模型队列和配置。未知工时默认交给 `task_planning.planning_harness.generate` 估算。未配置、超时、限流、队列满或服务不可用时，有已知工时就返回 200 和部分预览，未知任务标记 `no_estimate` 并保留原时段。全部工时未知时返回 503。估时结果校验失败仍返回 502。
显式导出 `HARNESS_URL` 时走 HTTP 通道，仍支持 `HARNESS_TOKEN`。先升级独立桥，再升级业务 API。新请求使用 [estimatesOnly 模式](../docs/backend-harness-alignment.md#规划-20-的估时输入)，只发送待估任务的必要字段和精简历史，业务 API 根据本地完整日历排程。HTTP 失败不会自动调用本地模型。恢复直调需清除此环境变量并重启，`.env` 中的路由变量不生效。
规划使用同一模型队列，异常后释放名额；排队不占模型执行预算，模型网络超时保持 20 秒、HTTP 等待保持 25 秒，无自动重试。
任务拆解同样读取当前环境的模型配置并进入共享队列。普通和实验模型共用材料编号和步骤校验，在 20 秒预算内最多纠正一次无效草稿，网络与配置失败不重试。`POST /api/decomposition/proposals` 只生成追问或预览，复杂任务的方案须通过 `POST /api/decomposition/apply` 确认后才替换任务步骤；任务版本变化时旧方案拒绝写入；回应携带任务 ID，确认时必须提交同一任务 ID，公开格式见 [拆解契约](../contracts/task-decomposition/README.md)。
拆解 v0.2 预览列出待替换步骤，确认只替换未完成步骤。通过 `POST /api/decomposition/steps/status` 完成或重开步骤，和确认共用账号、清空代次及任务版本校验，不改父任务状态或日历。
两种规划通道仍使用规划 2.0 和同一结果校验，预览只保存提案，用户确认后按账号与任务版本写日历；DDL、任务状态和已有计划不因生成预览而改变。
`POST /api/planning/proposals` 可带 `taskIds` 限定本账号有 DDL、未完成且未安排的新增任务；无匹配任务返回 400，提案仍须通过 `/api/planning/apply` 确认。
同一接口可带 `replan: true` 纳入已有安排的任务，格式见 [规划接口约定](../contracts/task-planning/README.md)；使用 `taskIds` 时只重新规划选中任务。支持仅本次使用的 availability 和 unavailable。避开课表及已有占用，保留确认时间，仅替换选中且有新时段的任务未锁定的未来安排。任务、课表或学习时间变更返回 409。
`GET /api/planning/blocks?from=2026-12-01&to=2027-01-01` 按北京时间左闭右开区间回读已采纳时段和来源，`POST /api/planning/blocks/lock` 在同一任务写入事务内锁定或解锁。
在 `frontend/` 运行 `npm test` 执行前端测试；业务 API 在仓库根运行 `python -m unittest discover -s server -p 'test_*.py' -q`；规划模块另运行 `python -m unittest discover -s task_planning/tests -t . -q`。拆解和规划分别从任务详情和日历进入。
完整业务测试需 Python 3.10+，先安装 `python -m pip install -r server/requirements-test.txt`。前端的 `npm test` 不安装这些依赖。当前 GitHub Actions 仅手动触发，仓库工作流执行 Linux 检查。
已完成任务的未来安排不占用新规划的可用时间，原计划保留在任务历史中；任务完成更新版本后拒绝应用此前生成的旧提案。
直调识别保留 90 秒整批预算，HTTP 传输保持 95 秒；前端识别、规划和拆解最多等待 280 秒，包含最长 180 秒排队，代理 330 秒等待保持不变；独立 Harness 和模型供应商的并发/额度限制仍由对应服务决定。
直调识别按记录保存 `text_policy_manifest` 的规则、实际模型配置及运行环境版本；失败记录重试只更新该记录的版本，不重标此前成功结果。
历史记录与外部 HTTP Harness 未提供的版本保持未知，不用当前规则回填；版本仅存业务数据库，不新增 v0.2 字段或自动重放旧内容。
定向重识别使用已合入的 [业务契约](../contracts/docs/reprocessing-v0.1.md)，来源目录默认恢复已有记录，显式选择最多 100 条，运行及停止状态保存在 SQLite，重启中断不自动再次调用模型。
旧记录没有跨版本的明确行动关联时，保留全部用户决定；新差异保存为独立通知，不按标题、数组位置或模型候选编号自动覆盖。
每个进程最多接纳四个活动重识别运行，其模型调用进入共享队列；等待或失败保留旧结果并允许用户显式启动新运行。
后端启动后规则文件发生变化时拒绝继续识别并提示重启，防止将旧进程代码标为新规则版本；版本清单不保存密钥或私人正文。
教学网同步最多等待 300 秒，真实账号采集实测约 2 分钟。
教学网同步需安装 `server/requirements.txt` 与 `crawler/` 依赖；用户在来源管理页保存一次教学网凭据，密码按账号加密入库，密钥位于数据库同目录的 `credential.key` 且不会提交；采集时使用权限为 0600 的临时文件并在结束后删除。
备份数据库时需同时安全备份 `credential.key`，密钥丢失后须重新保存教学网凭据。
Windows 不支持 POSIX 0600 权限；请将 `credential.key` 所在目录设为仅本人可访问。

## 识别结果与批量操作

任务清单的批量完成、重新打开、改期、回收和恢复使用原子接口 `POST /api/tasks/bulk`。用户可撤销整批操作，遇到冲突时保留原操作。详见[批量操作契约](../contracts/docs/task-bulk-v0.1.md)。

识别事务直接把新事项写入工作区。旧版确认接口用于重放已有写入；升级时，同账号的未处理事项转成任务或通知。详见[识别结果与旧操作](../contracts/docs/review-task-actions.md)。

## 教学网导入排障

“暂时无法从教学网获取通知，需要维护人员处理。你可以先粘贴通知内容。”对应前端 `crawler_dependency` 分类，通常是采集依赖缺失，并非模型识别失败。后端在启动采集前检查 `crawler/node_modules/tsx` 或 `.bin/tsx` 是否存在，缺失即返回“教学网采集依赖未安装”；前端也会将匹配的模块加载错误归入此类。仅凭页面提示不能确定具体机器或安装步骤，应先核对实际后端版本和本轮错误。

### 先确认失败阶段

1. 记录出错时间、使用的开发 / 测试 / 生产环境以及 `/api/version` 的 `revision`；点击“反馈此问题”提交错误分类与版本，维护者在 `/admin.html` 查看报告。反馈不含原始异常、课程正文或密码。
2. 已登录用户可在浏览器开发者工具的 Network 中查看本轮 `GET /api/sources/sync-runs/{id}` 响应的 `state`、`error.code`、`error.message` 和可选 `error.collection_failure`；后者区分凭据、浏览器、登录、页面导航与导出阶段及固定原因码，生产也保留，不含正文或原始异常。旧生产方没有该字段时不得猜测根因，不能只看 HTTP 200；旧同步入口查看 `POST /api/sources/sync` 的错误响应。
3. 向维护者提供上述有限字段即可；不要公开整份网络记录、Cookie、凭据或课程内容。“已连接”只表示凭据已保存，保存时没有验证教学网登录。

| 后端错误 / 页面现象 | 排查与处理 |
| --- | --- |
| `教学网采集依赖未安装` / 上述“需要维护人员处理”提示 | 在**实际运行后端的检出目录**安装 [crawler 依赖及 Chromium](../crawler/README.md#安装与检查)；重点检查新工作树未安装依赖、只安装 `frontend/`、`--prod` 漏掉 `tsx`、后端仍运行旧目录。 |
| `教学网采集无法启动或超时` | 检查后端进程的 Node PATH、浏览器运行条件、服务器到教学网的网络；采集子进程等待上限为 300 秒，不能仅凭此提示认定是缺依赖。 |
| `教学网采集失败` | 爬虫已启动但非正常退出；浏览器文件 / 系统库缺失、账号登录、校园网连接和页面变化都可能导致此错误。先检查浏览器安装，再检查账号与网络；当前 API 不返回爬虫 stderr，不能从这句话确定是密码错误。 |
| `collection_failure.stage=login` | 登录未完成，可能是网站连接、登录页变化或需人工验证；先确认学校网站能登录，再重新保存连接，不直接判断密码错误。 |
| `collection_failure.stage=navigation` | `timeout` 为页面访问超时，`http_error` 为非成功响应，`session_expired` 为离开已登录页面；稍后重新获取来源，不重试模型。 |
| `collection_failure.stage=export` | 来源输出未通过格式校验，交维护人员处理；不靠多次调用模型恢复。 |
| `教学网识别配置不可用` / “暂时无法整理教学网通知，需要维护人员处理” | 来源已经进入识别，但教学网识别的配置或规则检查未通过，尚未调用本条模型；按下方步骤检查当前环境。 |
| 单条模型输出失败 | 已尝试识别；根据该记录的错误分类排查连接、超时、输出或证据问题，不与启动配置错误混为一类。 |
| `定时同步暂不可用，可进行单次识别` | 环境未开放定时同步；独立于采集依赖故障，单次识别仍可用。见下方说明。 |

### 已取得来源但全部报“识别配置不可用”

这个错误由 `server/teaching.py` 在读取模型配置、构造 Settings 和核验识别规则时产生。安装 Python / 爬虫依赖不会填入模型密钥；`manage_environment.py check` 通过也不表示模型已就绪。

1. 先确认**实际启动 API 的工作目录和命令**。统一入口 `local development` 读取该检出的 `server/deploy/environments/development/.env.model`；`local test` 使用 `test/.env.model`。新工作树不会自动带上这些被 Git 忽略的文件，`init` 生成的模板密钥为空。不要只修改仓库根 `.env`；仅未设置环境身份和 `NIUMA_MODEL_ENV` 的旧入口才回退读取根 `.env`。
2. 当前教学网入口要求 `DDL_PROVIDER=qiniu`、有效的 `QINIU_API_KEY`、受支持的 `DDL_MODEL`，以及以 `/v1` 结尾的 HTTPS `DDL_ENDPOINT`（项目模板为 `https://api.qnaigc.com/v1`）。`DEEPSEEK_API_KEY` 或 `OPENAI_API_KEY` 不能代替 `QINIU_API_KEY`。模型文件只保留模板支持的字段，避免重复键、`export` 前缀、未知字段或引号不配对；不要把完整终端环境导出粘入此文件。
3. 使用与启动 API 相同的 Python，在仓库根执行下方**统一本机入口**自检（测试环境将路径中的 `development` 改成 `test`）。它在短时子进程里排除继承的模型变量，模拟统一入口读取指定文件；只输出检查布尔值，不显示密钥，也不请求模型。任何异常或 `False` 都须先处理。配置文件可读且语法有效不代表 key 有额度、模型可用或网络连通。

```bash
python -c "import os,sys; from pathlib import Path; from ddl_text.codex_client import ENV_KEYS,live_options; p=Path(sys.argv[1]); print('model_file_exists:',p.is_file()); [os.environ.pop(k,None) for k in ENV_KEYS]; o=live_options(p); print('provider_is_qiniu:',o['provider']=='qiniu'); print('key_present:',bool(o['key'].strip())); print('endpoint_syntax_valid: True')" server/deploy/environments/development/.env.model
```

4. 配置修正后停止原 API，再按同一环境重新启动；AI 或开发者修改了识别 skill / 契约 / 规则文件却保留旧 Python 进程，也会因规则版本不一致触发这个提示，需要重启后端。对于旧入口，终端中继承的模型变量（包括空值）优先于文件；改用统一入口，或核对其实际继承配置。
5. 修正配置并重启后，重新“开始识别”。配置错误在当前版本属于不可直接重试的失败，不要依赖“重试本条”按钮；普通同步会重新处理失败来源，并按增量规则复用已成功的未变更来源，无需清空账号。仍失败时仅向维护者提供 `/api/version`、启动命令、上述布尔结果，以及一个失败记录的 `records[].error.code/message`，不要发送整份配置、HAR 或网络响应。

容器使用 Compose 注入的模型变量，不能用上面清除变量的命令检查容器；由部署者核对该环境的 `.env.model` 和当前 API 镜像，配置变更后按统一入口重建对应容器，单纯重启旧容器不会重新读取 Compose 的 env_file。若自检配置正确且后端已重启，仍需核对部署文件和规则版本，不能据此断定是 API key 故障。

### 本机与容器分别处理

本机按 [crawler 安装与检查](../crawler/README.md#安装与检查)执行安装和无网络自检，Python 依赖另见[团队启动指南](deploy/TEAM_GUIDE.md)。`manage_environment.py check` 只检查环境配置，不验证爬虫依赖、浏览器或登录；运行成功不等于教学网可用。安装后沿用当前环境重启必要服务，再用“重新获取来源”或“开始识别”进行一次同步；仅刷新页面或重试已保存内容不会补装依赖。

服务器由维护者在部署工作目录运行 `python3 server/manage_environment.py status test`（生产用 `production`）确认当前容器，再用 `docker exec -it <API容器ID> sh` 进入 **API 容器**，切到 `/app/crawler` 执行上述无网络自检，结束后 `exit`。只使用线上网页的用户无需在自己的电脑安装 Node、pnpm 或浏览器。

仓库 [Dockerfile](deploy/Dockerfile) 已在 API 镜像中安装 Node、完整爬虫依赖、Chromium 和 Linux 系统库；容器仍缺依赖时核对是否运行旧 / 自建镜像，以及额外目录挂载是否遮住 `/app/crawler` 或 `node_modules`。在宿主机安装依赖或只更新网页镜像不会修复 API 容器；按[环境部署流程](deploy/ENVIRONMENTS.md)构建并验收测试镜像后再发布，保留原数据卷，不用删库或 `down -v` 排障。

定时同步由当前环境 `server/deploy/environments/<环境>/config.json` 中的 `"scheduled_sync": true` 开放，统一入口注入 `NIUMA_ENABLE_SCHEDULED_SYNC=1`；修改后重启本机服务或通过环境入口重建对应容器，再核对 `/api/version` 的 `scheduled_sync_available`。账号还须自行启用并选择周期；打开此开关不会安装依赖或修复采集错误，详见[后台同步约定](../contracts/docs/source-sync-v0.1.md)。

## 微信材料处理边界

Docker 部署禁用 `/api/sources/wechat/`；`NIUMA_ENABLE_MANUAL_MATERIALS=1` 仅开放 `/api/materials/` 登录会话入口，允许用户主动提交未加密 JSON 和附件，不获取微信内容、不解密、不恢复旧采集任务。
主动上传回执使用业务版本 `manual-materials/0.1`，识别请求和结果沿用共享 v0.3.1；原件类型、大小和哈希由服务器核验，未支持格式明确标为无法读取。
材料列表额外返回每项 `retry_remaining`（最多 3 次重试）；用尽后保留结果，界面提示检查原因并仅重新上传失败文件。

本业务 API 接收材料并进行账号鉴权、存储、识别调用和候选管理，不启动或登录微信客户端，不读取微信聊天数据库、不提取客户端密钥；独立来源采集模块为 `wechat/`，模型识别模块为 `ddl_text/`。
业务导入凭证仅授权本项目接口，不证明上传材料的来源合法、第三方已同意或腾讯已许可相应采集方式。
开发与演示默认使用合成材料，不使用维护者或用户的个人微信实测；未经确认的真实采集方式不得因“本地运行”“仅供学习”或免责声明而启用。
只处理有权提供且满足必要授权和平台规则的材料；识别内容会发送至配置的模型服务，不应上传无关的私人会话、联系人、账号凭据或敏感附件。
来源删除仅作用于本服务的托管存储，已确认任务仍保留，无法据此保证撤回第三方模型服务已接收的内容。
模块分工说明技术边界，不替代对实际行为的判断，也不构成合规认证、腾讯授权或任何参与者的免责保证；平台规则见[官方微信协议入口](https://weixin.qq.com/cgi-bin/readtemplate?t=weixin_agreement&s=default&lang=zh_CN)。

微信附件由外部提供方使用账号来源设置中签发的一次显示凭证调用 `/api/sources/wechat/assets` 上传原件，再调用 `/api/sources/wechat/imports` 提交 v0.3.1 JSON；请求、回执、结果和查询均使用新版结构及语义校验，真实来源接入另须核对授权与平台规则。
上传只接受一个 `file` 文件 part，拒绝额外文字字段和多文件；回执的类型、长度与哈希由原件计算。
附件接口接收请求体最多等待 30 秒，拒绝非法或重复长度、分块传输及不完整 multipart；JSON/字段/数量超限返回 413，格式错误返回 400，均使用正式错误对象。
来源凭据查询返回当前文件大小、账号配额、队列容量与未引用保留时间，前端在“附件限制与保留”中折叠展示。
附件结果保存到账号识别历史，能发布的新事项由服务端写入任务或通知；忽略、确认与刷新状态持久化，重试保留已有结果及用户决定。
相同 request_id 的采集时间或引用变化返回 409；每次 retry_id 及其选定记录持久化，历史重放返回 200，识别请求级失败保留此前的部分成功结果。
同账号的内容缓存包含消息身份、上下文、原始发布时间、附件哈希、读取器代码/规则和模型配置；采集时间、请求编号和重签句柄不触发重识别，新请求保留自己的回执/查询身份并复用原候选处理状态。
PDF/DOCX 读取器代码、限制及实际 PDFium、Pillow、defusedxml 版本进入缓存指纹；依赖未安装时不复用语义缓存。
原件保存在数据库同目录的 `wechat-assets/`，不公开文件 URL；每次读取重新核验账号、有效句柄、存储位置、长度和 SHA-256，并限制读取时间与字节数。
未引用原件默认保留 24 小时，可用 `WECHAT_UNREFERENCED_TTL_SECONDS` 调整（最短 300 秒）；启动、上传、导入或查询时清理过期原件，作业引用的原件保留用于查询和重试。
登录用户通过来源设置确认调用 `POST /api/sources/wechat/remove` 删除原件、导入记录和候选，已确认任务保留；凭证及句柄立即失效，处理中迟到结果不重新写入，账号删除后的遗留内容在启动时清理。
被占用原件保存到持久化删除队列，在启动或后续上传/导入/查询时重试清理；接口用 `cleanup_pending` 如实报告剩余原件数量，待删字节继续计入 200 MiB 账号配额。
`DELETE /api/sources/wechat/assets/{file_ref}` 返回无响应体的 204，仅原账号可幂等撤销自己的句柄；撤销后导入和新重试返回 404，重新上传签发新句柄，不复活旧引用。
图片识别调用 `ddl_text.media_pipeline.process_media_request`；使用 Python 3.10+ 安装 `ddl_text/media_requirements.txt`，模型配置沿用当前环境的模型配置，须选用支持图片的七牛模型。
附件处理最多 20 个后台作业执行，每个数据库最多接纳 120 个未完成作业；模型阶段与其他功能共用 20 并发队列，读取器的解码、记录和批次预算不变；支持范围及 PDF/DOCX 的覆盖限制以 `ddl_text/docs/image-input.md` 为准。
附件读取结束或异常均关闭 SQLite 连接，测试先等待本数据库后台作业退出再删除临时目录，不遗留 Windows 文件占用。
附件作业逐记录保存执行标记与校验后的结果，查询返回真实已处理数量；每次执行共享 180 秒批次预算，单记录最多 70 秒。
重启复用已保存结果并继续未开始记录；请求已发出但结果未保存的记录报告中断，用户定向重试，避免自动重复模型请求。
恢复批次不写入当前版本内容缓存，避免把旧部署的部分结果标成新规则结果；全部结果已保存时无需模型配置即可完成恢复。
部分结果已保存但模型配置不可用时保留已完成记录，其余记录返回可定向重试的失败，不重复调用已完成记录。
单条适配器异常或结果校验失败保存为该记录的失败，不遮住同批已完成候选；数据库检查点异常仍停止执行。
首次导入缺少模型配置时保存各记录的可重试失败；配置完成后沿用原作业定向重试，不必重新采集。
保存单条结果前按正式契约检查整批容量并预留剩余记录的失败说明，超限记录提示拆分导入，保留此前候选，不截断任务或证据。
结果入库前在同一事务重新检查原件句柄；运行中撤销的记录报告 `file_ref_unavailable`，不发布新候选，其他有效记录及此前已保存结果保留。
启动时回收写文件后尚未提交回执的托管原件；被占用的残留进入持久化删除队列并计入配额，不扫描链接目录或删除非托管文件名。
业务 API 先成功绑定端口再恢复队列，端口占用退出不改动运行中作业；模拟账号 seed 只初始化数据，不恢复或重复执行微信作业。
导入和重试先提交数据库并启动作业再发送回执，客户端断开不阻止处理；丢失回执时重放原编号查询同一作业，不重复调用。
来源映射保留主消息的附件文件名，不被后续消息引用覆盖；证据标签使用候选自身经校验的来源。

教学网采集后按应用账号、教学网账号及通知 ID 保存内容版本；只向模型发送新增、修改、未处理或识别失败的记录，忽略采集时间变化，首次启用增量索引仍处理历史通知。
每条通知生成独立 v0.2 请求并保留首次采集时间作为重试的时间基准；成功（含无任务）且没有待自动创建的任务时跳过。识别成功后若页面关闭或创建失败，再次同步复用已保存的候选补建任务，不重复调用模型；当前服务将识别结果与工作区写入一起提交。撤销旧版忽略会将该项保存到工作区。修改后生成新候选，不自动改动已确认任务。
`POST /api/sources/sync` 返回 `requests`（单条记录的 v0.2 请求列表）及 `summary`（total / skipped / pending），并附带 `updated_tasks` 表示采集事务实际修改的已有任务；爬虫输出契约不变。
`POST /api/recognition/retry` 接收原 v0.2 请求，仅重新识别失败记录；保留成功候选及确认状态，成功请求保持幂等，原 `/batches` 重放行为不变。
业务 API 使用校验过的 v0.2 时间字段；能发布的新事项直接写入工作区，无明确截止的任务保留空 DDL。改期、延期和取消呈现为通知，不替用户修改已有任务；旧候选的确认与重放见[兼容规则](../contracts/docs/review-task-actions.md)。
重试由用户点击或再次同步触发，不在同次同步内无限重试；采集本身的超时独立于每条识别的 90 秒预算。

教学网原生 v0.4 使用 model-v1 分类：task 自动新增，candidate 等待核实，filtered 留存依据，no_tasks 与 incomplete 由模型区分；不在展示或入库时重算正文完整性/补年/历史审核。账号快照、提交状态关联和既有任务操作保护仍生效；旧成功批次通过来源管理显式重新识别，普通 retry 仍返回旧结果，详见 [识别入口](../ddl_text/docs/teaching-draft.md)。

重识别目录同时支持旧 v0.2 与当前校园账号的 v0.4，使用独立来源 ID；新增 `reprocessing_teaching_sources`、`reprocessing_request_sources` 表由启动初始化，无需改写旧数据。v0.4 新候选和自动任务在同一事务保存，失败/中断保留旧结果，用户决定按账号及来源版本关联保留；部署前备份数据库，回滚不得删除已有任务或新表。
教学网重识别保留原始采集正文，并在同一事务迁移附件绑定；读取结果只写入识别批次，连续重识别、正常同步清理和重启仍可读取原件，换号或移除凭据才清理对应附件。
启动时将旧版因同账号同来源变更而受保护的 pending/create 候选升级为 uncertain，保留 ID、版本、已处理决定和原任务；普通新增及其他账号、来源不受影响。
有原件的 PDF 统一使用可见性检查后的文字或版本化缓存，爬虫的 complete 标记不绕过检查，未校验的文字层不作为失败回退或补充证据；普通纯文字页无需模型转录，无法完整读取的附件从任务识别输入中略过。
附件格式纠正与缩批均有界，最终无法读取时只记录内部进度并略过该附件；配置、采集正文及最终任务识别故障按原指引处理。此策略仅适用于教学网通知附件，主动文件导入沿用其原有契约。
启动时自动按账号与请求编号为候选及来源建索引，并按文件摘要为附件引用建索引。识别历史一次关联导入元数据，定向重识别按请求谱系读取候选。已有数据库自动补建索引。教学网确认来源仍有效后，已有成功结果直接复用，附件原件按需读取。
在仓库根目录运行 `python server/benchmark_teaching_store.py`，测量内存库中 1000 份合成附件的 70 次清理（3 轮取中位数）；加 `--without-indexes` 仅在该临时内存库移除新索引以比较基线。基准不读取用户数据库，不代表整轮同步耗时。

提交控制路由见 [submission-operations/0.1](../contracts/docs/submission-operations-v0.1.md)：原生状态只影响已精确关联的提交行动，独立行动、删除/忽略和手改内容保留。每次同步在增量缓存前处理状态；正文或附件摘要变化会解除整份来源确认，新行动不按标题猜测关联；控制变化时拒绝迟到模型结果。原文条件读取在同一事务中核对快照与控制版本，变化时返回 409；自动完成日期使用北京时间，审计保留 UTC。完整来源无法提供时不接受整份 `submission_only` 确认，逐项控制仍可用。

公开活动路由见 [public-import/0.1](../contracts/docs/public-import-v0.1.md)：仅开放三个现有网站，不接受任意 URL；最多 2 轮公开采集并行、每账号 1 轮，每轮最多 6 页/150 秒。采集中读取当前轮次的轻量状态，初始和终态仍从运行列表获取活动。预览不建任务，用户选中后按任务版本原子写入通知；重复导入不复制、不复活回收站记录。

邮箱批次按已确认的试跑或有结果的定时检查归组。公开活动确认导入时保存本次新增的任务 ID 和标题，最近 50 条可通过 `GET /api/sources/public/imports` 查询。字段见 [import-history/0.1](../contracts/docs/import-history-v0.1.md)。

接线回归：`python -m unittest server.test_submission_runtime server.test_public_sources server.test_source_jobs server.test_source_schedule server.test_teaching_reprocessing server.test_manual_materials -q`（`PYTHONPATH` 包含仓库根及 `server`）；浏览器完整入口验收按 [前端说明](../frontend/README.md) 执行，合成外部服务与真实模型联调须分别记录。

文本导入后台接口见 [text-import-jobs/0.1](../contracts/docs/text-import-jobs-v0.1.md)：允许同账号同时提交多条，接受后立即持久化，最多 20 个后台线程从已保存的文本中按提交顺序领取，满员时继续收件；停止拒绝迟到入库，允许后台恢复时重启续办排队文本，已开始的识别标为中断。验证：`python -m unittest discover -s server -p test_text_jobs.py -v`，使用临时数据库和合成模型，不读取私人数据。

文本、教学网和手动文件导入的错误分类、诊断编号及验证边界见 [统一错误约定](../contracts/docs/recognition-errors.md)。文本和文件沿用原有总预算，仅允许一次草稿纠错；DeepSeek 文本/文件识别与教学网一致关闭思考模式，无须改配置。开发和测试环境均可查看详情；生产保留安全诊断供维护人员排查，只向用户返回分类和编号。所有环境都不记录原文、模型回答、异常消息和凭据。

任务页和快捷添加可按账号、版本与清空代次读取任务更新，接口见[任务保存与恢复](../contracts/docs/task-writes-v0.1.md#任务页读取更新)。

`GET /api/workspace` 即使没有业务数据，也会返回 `taskWriteOwner`、`taskWriteGeneration` 和 `taskWriteDelta`。支持增量时，普通任务操作用 `PUT /api/tasks/delta` 发送受影响的行，沿用 SQLite 工作区及原版本规则；当前任务写入和旧客户端的候选操作共用浏览器持久队列的幂等回执和当前账号恢复核对，SQLite 首次启动自动增加回执及清空代次表，无需修改部署配置；后端需先于或与前端同版本部署，协议与保留规则见 [任务保存与恢复](../contracts/docs/task-writes-v0.1.md)。

## 在线模型实验

设置 `NIUMA_EXPERIMENT_ID`、至少 32 字符的私有 `NIUMA_EXPERIMENT_SALT`、自愿参加的账号 ID 白名单 `NIUMA_EXPERIMENT_ACCOUNTS`（空格分隔），以及 `NIUMA_EXPERIMENT_B_MODEL=google/gemini-3.1-flash-lite`、`NIUMA_EXPERIMENT_B_ENDPOINT=https://api.modelink.ai/v1`，并注入专用凭据 `NIUMA_EXPERIMENT_B_KEY`（容器通过现有模型 env_file 注入，配置变更后重建 API）。A 使用环境现有直连模型，B 仅使用其专用凭据；缺少 B 的凭据时本轮关闭并沿用原配置；分组由实验 ID 与账号的 HMAC 固定。同一轮实验保持盐、模型、提示词和配置不变；移除实验 ID 或白名单并重启即恢复基线。默认关闭。

本轮覆盖直接调用七牛的文本识别、教学网识别（含其课程旁证流程）、任务拆解和工时估计。外部桥接、附件导入、缓存、确定性流程和未观察到模型调用的结果不进入实验。打开「账号与数据 → 使用反馈 → 评价已有模型结果」可评价最近 30 天的参与结果；每第二条生成结果至多自动弹窗一次，跳过后可手动补评。管理员在使用数据中展开「在线模型实验」查看模型、组、尝试、生成结果、可用数、耗时、已知 Token 小计、观测调用覆盖和 1–5 分评分分布（每条以最后一次评分为准）；无评分与缺测分别保留。只存聚合所需元数据和数值评分，不复制任务原文或响应。

系统通知由 API 内置工作线程处理；配置与验证步骤见 [Web Push 部署](deploy/PUSH.md)。

## 跨来源同一事件判定

`python -m server.eval_same_event --isolated` 按组统计隔离单对集。`python -m server.eval_same_event --workspace` 回放单候选、多候选、无正确目标和不同到达顺序。可追加工作区 JSON 文件路径，见[输入格式、分母与结果](../contracts/docs/same-event-workspace-v0.1.md)。

从仓库根目录运行 `python -m server.eval_same_event`，追加外部 JSON 路径和 `--details` 查看逐对结果，`--validate-only` 只校验输入。按 [输入与 HTTP 契约](../contracts/docs/same-event-v0.1.md) 接入重复项列表、保留指定任务、标记不同和撤销。

清单按任务版本读取 `GET /api/tasks/duplicates/summary`。详情 `GET /api/tasks/{id}/duplicates` 返回 `decisions[].other_title` 和可选 `items[].suggestion`。模型建议默认关闭。仅当本机有受信任的兼容服务时设置 `NIUMA_DEDUP_MODEL` 为本地模型名，可配 `NIUMA_DEDUP_MODEL_PORT`（默认 11434）和 `NIUMA_DEDUP_MODEL_BUDGET`（每次详情默认 3 对，上限 5）。服务仅连接回环地址，失败时返回规则结果。

离线评测不读取模型配置。加 `--id-prefix s3-` 查看聊天、混排和易混对象，`--id-prefix s4-` 查看编号、转发、课程和单侧缺日期的 80 对。用 `python -m server.eval_same_event cases.json --check-forms --details` 核对等价时间和空课程表示，输出规则文件摘要、逐对证据状态与可选打分。发现不一致时退出 1，格式错误退出 2。加 `--model stub` 或 `--model /path/to/recorded.json` 查看受规则保护的组合判定。

回归可用 `PYTHONPATH=.:server python -m unittest server.test_same_event server.test_event_advice server.test_event_publication server.test_push_reminders -q`，使用临时数据库和合成识别、推送替身。入库前的各层键见[现状](../docs/dedup/current-state.md)，三张新增表、评测数字和保护条件见[设计](../docs/dedup/design.md)。
