# 手机日历

站内账号管理 API 的 JSON 格式见 [schema](../schemas/phone-calendar-v0.1.schema.json) 和 [合成样例](../examples/phone-calendar-v01.json)。新连接只发布当前账号任务和通知的截止日期（主日期 `due` 或旧字段 `eventAt`）、标题及相应的明确时段。完成普通任务、取消事项或移入回收站后，设备会在下次同步移除。有日期的已读通知继续显示。

| 入口 | 行为 |
| --- | --- |
| `GET /api/phone-calendar` | 登录后查看本账号连接、创建时间、设备上次联系 `lastContact`、实际读取 `lastRead` 和 CalDAV 成功写回 `lastWrite`（Unix 秒，分钟级更新）、最近一次写回失败的原因（若有）、是否已使用待办集合，以及当前来源可否建立连接。每条含 `includeStudyPlans`、`includeActivities` 和 `scopeVersion`。顶层 `skippedStudyPlans` 为无效学习安排数，未启用学习安排时为 0。 |
| `POST /api/phone-calendar` | 提交 `{"kind":"dav","syncDeletions":false}` 或 `{"kind":"feed"}` 创建独立连接。CalDAV 可选 `syncDeletions` 和 IANA `timeZone`，前者默认保留站内事项，网页填写绑定设备的时区。两类连接均可传下述范围开关。专用密码或订阅地址只在此次给出。 |
| `POST /api/phone-calendar/pair` | 登录后在 HTTPS 下提交 `{}` 或范围开关，创建一次性只读订阅码，返回连接 ID、URL 与 10 分钟有效期。重新生成会使当前账号未领取的订阅码失效。 |
| `POST /api/phone-calendar/pair/claim` | 手机明确确认后在 HTTPS 提交 `{ "code": "…" }`。无需登录，成功后返回独立只读订阅地址。一个码限领一次，过期或已领取的码返回 404。 |
| `POST /api/phone-calendar/scope` | 提交 `{id,includeStudyPlans,includeActivities,expectedScopeVersion}`，返回该连接最新公开状态。两开关都须提交，expectedScopeVersion 取列表中的 scopeVersion。未找到连接 404，旧版本 409。 |
| `POST /api/phone-calendar/deletion-policy` | 提交当前账号 CalDAV 连接的 `id`、新值 `syncDeletions` 和打开设置时的 `expectedPolicyVersion`，修改该连接的删除行为并返回最新状态。检测到过期修改时返回 409。 |
| `GET /api/phone-calendar/changes` | 兼容旧版，返回 `{owner,generation,version}`。version 仅为设备最近一次写回版本，未写过为 0。新版网页直接使用[任务增量读取](task-writes-v0.1.md)。 |
| `POST /api/phone-calendar/restore-activity` | 通知详情提交 `{taskId,expectedHidden,version,generation}`，expectedHidden 取任务的 calendarActivityHidden，另两项为当前任务集合版本和清空代次。返回 `{restored:true,owner,version,generation}`。缺字段 400，已移除 404，过期或重复提交 409。 |
| `POST /api/phone-calendar/revoke` | 登录后提交连接的 `id`。下次协议请求即失效，客户端已下载的副本由用户在设备清理。 |
| `GET /api/phone-calendar/export.ics` | 登录会话下载当前快照。可选查询参数 `includeStudyPlans=1` 和 `includeActivities=1`，均只接受单个 0 或 1。含学习安排时响应头 `X-Niuma-Skipped-Study-Plans` 给出无效安排数。稳定 UID 可供客户端去重，重复文件导入的结果取决于客户端。 |
| `GET /api/phone-calendar/profile/{id}.mobileconfig` | 仅凭证所有者可通过 HTTPS 下载 Apple CalDAV 描述文件。专用密码在系统设置中单独输入。 |
| `GET /api/phone-calendar/feed/{secret}.ics` | 私有地址持续返回最新日历。`HEAD` 只探测元数据，`If-None-Match` 支持弱标签，仅改备注等私有字段时，即使跨过多个站内版本，也不会重新下载整本订阅。CalDAV 写入仍使用独立的版本校验。`?download=1` 下载当前快照，HTTPS 下 `?profile=1` 生成 iPhone/iPad 只读订阅描述文件。 |
| `/.well-known/caldav`、`/api/caldav/` | RFC 6764 发现、专用 Basic 凭据、独立 principal，以及 `assignments/` 日程和 `todos/` 待办两个集合。支持 PROPFIND、calendar-query、calendar-multiget 和 sync-collection。 |

## 同步范围

- 新建 CalDAV、订阅、订阅码和单次导出默认只含主日期。创建时可传两个独立的布尔值 `includeStudyPlans` 和 `includeActivities`，都默认 false。旧连接升级保留活动和未排期通知，学习安排始终需要主动开启。
- `includeStudyPlans` 把进行中或未完成的普通任务已保存的 `plans` 显示为独立的「学习 · 标题」只读日程。按账号、任务 ID 和安排 ID 确定 UID。起止时刻须含时区，转为 UTC，可跨日。旧数据缺少结束时间时沿用规划日历的一小时默认值。缺少或重复 ID、无效时刻与倒置区间计入 skippedStudyPlans。不会发送提案草稿、步骤、备注、来源或锁定信息。无截止日期但已排期的任务只发布有效学习时段。
- `includeActivities` 额外发布独立活动和未排期通知。主日期与活动时刻相同时，开启前只显示主日期，开启后只显示活动时段。
- 范围按连接保存。扫码领取继承创建时的选择，私有订阅 URL 的额外查询参数不能扩大访问范围。切换范围独立推进日历同步令牌，原令牌可拉取新增和移除，其他连接及任务版本不变。关闭不会删除站内安排。已有 ICS 文件不随之更新。
- 学习日程 PUT、DELETE 返回 405 和 `writeProblem.reason=readOnlyStudy`，即使同步删除已开启也如此。其他原因有 `deleteDisabled`、`versionRequired`、`changed`、`dateRequired` 和 `unsupported`。成功的设备写入清除上次错误。
- 管理请求错误体为 `{error:字符串}`。400 参数有误，401 登录过期，403 来源或协议不允许，404 记录不存在，409 账号切换、连接达到 16 条或版本冲突，413 请求超限。凭证失效时 DAV 返回 401，私有订阅返回 404。日历正文上限 256 KiB，领取码请求上限 512 字节。

## 设备和站内事项的对应关系

| 站内内容 | 设备上的显示和操作 |
| --- | --- |
| 有日期的任务或通知 | 日期取 `due` 或旧数据的 `eventAt`。全天事件使用日期和非包含的结束日。一个时刻的 `DTEND` 晚于 `DTSTART` 一秒，两个时间显示在同一分钟。拖动这类事项时忽略客户端自动补的时长。 |
| 明确的时间段 | `sourceTimeRange` 或公开活动的 `start_time/end_time` 给出实际起止。可整体改期或改结束时间，设备改过的来源时段另存覆盖值，原始证据保留。工作区日期使用事项的本地时区，设备收到 UTC 或全天日期。新建日程有 TZID 时优先采用它，否则使用绑定时区。未提供时区的旧连接和旧事项默认为北京时间，有对应原始记录的一句话任务使用输入时区。 |
| 报名截止和活动各有时间（开启活动） | 分别发布截止和带「（活动）」的时段，各有稳定 UID。同一开始时间合并显示一次。允许同步删除时，删活动时段会单独收起它，可从通知详情恢复。删截止条目会把整条通知移入回收站。只有活动时间的通知可由该日程移入回收站。 |
| 无日期任务 | 保留在网页清单。CalDAV 日程、待办、只读订阅和 .ics 导出均省略它。清掉日期或从旧版本升级时，既有连接在下次同步移除旧条目。重新填日期后恢复同一 UID，设备创建的事项沿用原资源地址。已经导入的 .ics 快照由设备管理。 |
| 无日期通知（开启活动） | 只看日程或订阅时显示在创建日并标为「未排期」，旧记录缺少创建日期时使用首次投影日。启用「牛马待办」的连接显示为无日期待办。 |
| 从待办安排日期 | 在已有待办上设置日期后，原地址和 UID 保留。设备清空普通任务的最后一个日期后，站内保存为空，下次同步从设备移除。标记普通待办完成后也从设备移除，通知的完成状态对应站内已读。 |

## 写回与版本

设备提交先固定凭证账号、任务集合版本和清空代次，再在共用的 `task_operations.task_write` 写事务内复核三者、凭证、资源和删除策略。并发冲突返回 412。目标任务的步骤、已采纳安排、状态或关联时段变化也使原资源版本过期。任务原有步骤、锁定安排和来源记录保留。实际变更才递增一次任务版本，并在同一事务更新日历、写回状态和任务统计。网页从 `GET /api/workspace/task-updates?version=N&generation=G` 读取，版本和代次没变时省略 tasks。禁止仅凭日历回执覆盖任务缓存版本。

在「牛马作业」新增单次 VEVENT 或在「牛马待办」新增带日期的 VTODO，返回 201，保留客户端 UID 与资源地址。设备首次提交的待办若缺少 DUE 和 DTSTART，返回 422，连接状态提示补日期；补上后可使用原 UID 和地址重试。修改标题、日期、时刻或已有区间后，再读即可获得站内保存的值。系统其他日历中的普通日程，可由用户自行拷贝一条到「牛马作业」，之后两条独立更新。会议邀请和重复系列返回 409，私人备注、参加者及提醒不向站内导入。重复上传同一地址并带 `If-None-Match: *` 返回 412。已回收资源保留标识，站内恢复后继续使用原地址和 UID。

修改现有资源支持强 `If-Match` 或针对同一资源、含一个正实体标签的 WebDAV `If`。显式版本过期返回 412。服务端按独立连接、集合、事项及当前删除设置版本记录已完整下发的版本。无条件 PUT 还需回传当前的服务端版本标记 `X-NIUMA-VERSION`。编辑器可将 SEQUENCE 加一；仅回传 SEQUENCE 时，服务器无法判断它来自最新读取还是离线编辑，因此要求重新读取。仅探测、读取部分字段或用其他连接读取，均无法获得此回执。缺少版本证明返回 428，读过旧版本返回 412。每台设备分别创建连接。多台设备共用同一专用密码时，服务端只能识别连接，无法区分哪台设备在完整读取后发来了无条件删除。

绑定时默认保留站内事项，设备尝试删除会得到 405。选择「移到站内回收站」后，单条删除使用上述版本保护，网页可恢复原事项。显式版本匹配仍需满足当前连接允许删除。连接列表提供设备写回被拒绝的原因，供设置页提示用户。

Mac「日历」按 ⌘R 可立即请求刷新；账户的自动间隔在「日历 → 设置 → 账户」调整，只读订阅在「显示简介 → 自动刷新」调整。安卓的编辑、待办和同步按钮由厂商日历与该账户提供。网页返回任务清单时应复用增量刷新并保留正在编辑的草稿。

订阅码放在链接片段中，通过手机页面显式确认领取。安卓可尝试交给系统日历或复制 HTTPS 地址，iPhone/iPad 可在 Safari 下载只读描述文件，Mac 可粘贴 HTTPS 地址订阅。网址入口失败时可在领取页下载一次性 .ics。网页仅在打开设置、手动刷新或从系统设置返回时查询状态。设备发现和 HEAD 探测只记为联系。日程 GET 或包含日程内容的 REPORT 记为已读取，有实际站内变更的协议请求记为写回。历史的旧版读取时间保留为上次联系。账号登录和日历凭证分开。日历连接要求通过配置允许的 HTTPS 站点或本机回环访问；HTTP 公网入口只支持已登录导出。首次连接失败可重试同一组信息，已关闭密码面板时先撤销该连接再新建。

所有站内管理、导出和描述文件请求在查询参数中携带当前页面的 `owner`（登录用户 ID）。服务端与会话账号不符返回 409；改密码、找回密码或在测试环境清空账号数据会撤销日历凭证。受信 HTTPS 或本机回环的校验由真实网关协议和来源决定，Tunnel 配置见[入口说明](../../server/deploy/OPERATIONS.md#手机日历的-https-入口)。RFC 6578 分页返回续传 token，在最后一页返回集合最新 token。
