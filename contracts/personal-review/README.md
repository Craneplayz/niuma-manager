# 实际用时与个人周回顾

## 完成后补记

见 [Schema](minutes-schema.json) 和[样例](minutes-examples.json)。以下接口都使用当前普通账号会话，失败返回 `{error}`。400 表示参数错误，401 表示未登录，404 表示任务不存在或在回收站，409 表示账号、版本、代次或可填写状态发生冲突。发生冲突请保留输入，重新读取并让用户确认。

- `GET /api/workspace?panel=preferences` 只取 `preferences` 样例中的账号与设置。空账号返回关闭、版本 0，不创建工作区记录。
- `PUT /api/data/preferences` 按 `savePreferences` 写入，返回 `{version}`。必传打开时的 owner，旧版省略账号的请求现在会返回 400。仅手动完成单项作业后按设置提示，读取失败不影响任务保存。
- `GET /api/completion-minutes?taskId=…` 只返回该作业的 `minutes`。未填为 null。只允许已完成、未移入回收站的任务，通知不适用。
- `PUT /api/completion-minutes` 把上述结果的 actualMinutes 改为大于 0 且不超过 100000 的分钟数再提交，允许小数。version 是任务集版本，generation 是清空代次，feedbackVersion 是用时集合版本。返回更新后的同形结果。不要把此结果当成完整任务或反馈缓存。
- 专注面板原有的 `PUT /api/data/feedback` 仍写完整集合。两条路径共享版本和每任务一份当前用时的语义。重开保留既有反馈，单项编辑只替换该任务的记录，永久删除沿用现有清理规则。
