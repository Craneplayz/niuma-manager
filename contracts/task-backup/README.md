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
