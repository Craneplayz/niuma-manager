# 手机作业日历

站内账号管理 API 的 JSON 格式见 [schema](../schemas/phone-calendar-v0.1.schema.json) 和 [合成样例](../examples/phone-calendar-v01.json)。手机只读到当前账号有截止时间的未完成作业的标题和日期。通知、回收站、取消和无日期事项均不发布。

| 入口 | 行为 |
| --- | --- |
| `GET /api/phone-calendar` | 登录后查看本账号连接、创建时间、上次成功读取时间（Unix 秒，分钟级更新）和当前来源可否建立连接。 |
| `POST /api/phone-calendar` | 提交 `{"kind":"dav","syncDeletions":false}` 或 `{"kind":"feed"}` 创建独立连接。CalDAV 可选 `syncDeletions`，省略时保留站内作业。专用密码或订阅地址只在此次给出。 |
| `POST /api/phone-calendar/pair` | 登录后在 HTTPS 下创建一次性只读订阅码，返回连接 ID、URL 与 10 分钟有效期。重新生成会使当前账号未领取的订阅码失效。 |
| `POST /api/phone-calendar/pair/claim` | 手机明确确认后在 HTTPS 提交 `{ "code": "…" }`。无需登录，成功后返回独立只读订阅地址。一个码限领一次，过期或已领取的码返回 404。 |
| `POST /api/phone-calendar/deletion-policy` | 提交当前账号 CalDAV 连接的 `id`、新值 `syncDeletions` 和打开设置时的 `expectedPolicyVersion`，修改该连接的删除行为并返回最新状态。检测到过期修改时返回 409。 |
| `POST /api/phone-calendar/revoke` | 登录后提交连接的 `id`。下次协议请求即失效，客户端已下载的副本由用户在设备清理。 |
| `GET /api/phone-calendar/export.ics` | 登录会话下载当前快照。稳定 UID 可供客户端去重，重复文件导入的结果取决于客户端。 |
| `GET /api/phone-calendar/profile/{id}.mobileconfig` | 仅凭证所有者可通过 HTTPS 下载 Apple CalDAV 描述文件。专用密码在系统设置中单独输入。 |
| `GET /api/phone-calendar/feed/{secret}.ics` | 仅凭私有地址可读取持续更新的日历，支持 ETag。 |
| `/.well-known/caldav`、`/api/caldav/` | RFC 6764 发现、专用 Basic 凭据、独立 principal 和作业集合。支持 PROPFIND、calendar-query、calendar-multiget 和 sync-collection。 |

作业映射为一个 VEVENT。只确定日期时发布全天事件（`VALUE=DATE`，结束日期为非包含上界）。只有时刻时，发布同一分钟内的开始和结束，协议中的结束晚一秒，避免客户端补成长日程。已有同精度的 `sourceTimeRange` 时，保留原时长，以当前任务时间为起点发布明确区间。带时区的修改转回北京时间，无时区的浮动时间按北京时间解释。客户端应按 UID 识别同一作业，按自身的账户刷新设置拉取变更。完成或删除后订阅快照移除事件，CalDAV 增量返回 404；恢复同一作业复用原 UID。

已有作业的 PUT 只接收开始日期或时刻（分钟精度），更新本站 `due` 和工作区版本。标题、UID、周期、会议或取消等不受支持的变更返回 409。客户端展示用的时长、备注与提醒不保存。新增返回 403。站内改动、完成或还原会在下一次客户端同步时可见。

启用同步删除的 CalDAV 连接可 DELETE 本账号中现有的单个作业事件，将作业完整移到站内回收站；集合和关闭此设置的连接返回 405。旧连接默认关闭。PUT 和 DELETE 都需要最近读取的强 `If-Match`，缺失返回 428，过期返回 412。站内恢复后事件复用原地址，并获得新版本。

订阅码放在链接片段中，通过手机页面显式确认领取。日历支持链接交接时可直接打开，也可复制 HTTPS 地址手动订阅。账号登录和日历凭证分开。日历连接要求通过配置允许的 HTTPS 站点或本机回环访问；HTTP 公网入口只支持已登录导出。首次连接失败可重试同一组信息，已关闭密码面板时先撤销该连接再新建。

所有站内管理、导出和描述文件请求在查询参数中携带当前页面的 `owner`（登录用户 ID）。服务端与会话账号不符返回 409；改密码、找回密码或在测试环境清空账号数据会撤销日历凭证。受信 HTTPS 或本机回环的校验由真实网关协议和来源决定，Tunnel 配置见[入口说明](../../server/deploy/OPERATIONS.md#手机日历的-https-入口)。RFC 6578 分页返回续传 token，在最后一页返回集合最新 token。
