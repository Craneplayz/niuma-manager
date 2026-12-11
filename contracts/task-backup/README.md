# 个人任务备份 0.1

```text
task-backup/
├── README.md          下载、校验、预览及确认约定
├── schema-v0.1.json   文件根对象和接口 $defs，引用相邻的课表 Schema
└── example-v0.1.json  含日期、通知、任务依赖、步骤、锁定安排及单双周课程的合成文件
```

## 文件和下载

登录后 `POST /api/backup/export` 发送 `{owner}`，owner 取面板打开时的账号 ID。响应直接是[备份文件](example-v0.1.json)，使用 `JSON.stringify(data)` 导出 UTF-8 JSON，大小上限 2,000,000 字节。文件是明文，标题、描述、课表备注可能包含个人信息，请私下保管。数据异常或超限时整份报错。

文件根和接口各自的请求、响应定义见 [JSON Schema 2020-12](schema-v0.1.json)。验证器需启用日期与时刻格式检查，并在本地注册 [课表 Schema](../timetable/schema.json)。版本标识为 `task-backup/0.1`，未知版本不可导入。

- tasks 包含当前账号的任务和通知，含回收站、已完成及取消状态。course 是任务的课程名称。due、eventAt 保留各自语义，日期精度为 date 或 datetime，北京时间 HH:MM 仅用于后者。
- 子任务 dependsOn 只能引用本任务步骤，已完成步骤的前置步骤均须完成。任务间 dependsOn 为单一任务编号或空串。两个层级都必须无环且引用完整。
- 学习安排保留时区、起止、锁定状态、origin 与步骤关联。旧安排缺结束时间沿用一小时。重拆前已移除的步骤用 retiredStepId 标明，不能抵扣新步骤工时。
- timetables 只包含已确认的结构化课表和考试，使用[原课表契约](../timetable/README.md)及内容编号。文件不含 XLS。
- warnings 中的 source_evidence_excluded 表示不携带原始附件、识别记录、材料证据、来源链接、步骤依据或规划提案。恢复后来源显示为“备份恢复”，不会关联目标账号同名证据或生成有效提案编号。
- 不备份账号信息、凭据、会话、验证码、推送订阅、模型配置、偏好、学习时间设置、专注与用时记录，或独立课程资料库。任务和课程本身的自由文本照原样保存。

## 校验和预览

`POST /api/backup/preview` 发送 `{owner,file}`，file 为完整的 UTF-8 文件原文字符串。浏览器可先限制 file.size，再用 `new TextDecoder("utf-8", {fatal:true}).decode(await file.arrayBuffer())`，避免丢掉重复键或替换无效字符。无需客户端拼装任务或课表。

预览不写数据库或在服务端暂存文件。任何一条格式、日期、状态、依赖、时段、课表内容编号或权限字段校验失败都会拒绝整个文件。响应为 `{owner,version,generation,timetableVersion,counts,items,warnings,previewToken}`。

- counts 为 `{new,duplicate,conflict}`，按任务和课表总条数计数。items 按文件先任务、后课表顺序返回 `{kind,id,title,status,reason}`。kind 为 task（含通知）或 timetable，status 对应三个计数键。id 是文件内编号；已有相同任务还带 localId。title 等自由文本只能按纯文本显示。
- 相同可迁移编号和内容为重复，同编号内容不同为冲突。不同编号即使同名也分别处理。前置任务冲突时后续任务一并提示冲突，避免关联到不同内容。
- 课表使用现有八份上限，按文件顺序检查，与当前有效学习安排重叠则跳过整份课表。与已有学习安排、保留的课程或考试冲突的任务整条跳过。备份中新任务的安排相互重叠时双方均跳过。按左闭右开区间比较，忽略已结束、已完成、已取消、回收站的学习占用，考试日整天保留。
- warnings 是服务端生成的中文说明，请在确认前展示。previewToken 绑定本次会话、文件原文、账号、任务版本、重置代次、课表版本与预览决定，仅在内存中保留，换文件或账号时丢弃。
