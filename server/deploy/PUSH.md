# 作业系统通知部署

1. 为此环境准备独立 HTTPS 域名和有效证书，确认浏览器可以从该域名读取根路径的 `/push-worker.js` 和 `/manifest.webmanifest`。本机开发可用 localhost；普通 HTTP IP 不能申请授权。保留 API Cookie，并允许 API 通过 HTTPS 访问浏览器推送商。
2. 用环境管理入口初始化对应配置。在已有环境中以权限 0600 新建 `server/deploy/environments/<环境>/.env.push`，参考 [.env.push.example](.env.push.example)。设置 `NIUMA_PUSH_ENABLED=1` 与管理员联系地址，例如 `NIUMA_VAPID_SUBJECT=mailto:ops@example.org`。在私有目录执行 `umask 077` 后用 `python server/web_push.py >> <环境目录>/.env.push` 写入一次私钥，先移除模板中的空私钥行。稳定保存同一环境的私钥，更新代码时复用；换钥后浏览器须重新绑定。
3. 开发和测试仅对 `NIUMA_PUSH_TEST_USERS` 中空格分隔的合成账号 ID 开放。通过标准测试账号入口新建账号，再从该账号登录后的 `/api/auth/me` 取得 ID。生产须显式启用并由每台设备主动授权。
4. 重启本机 API 或按环境入口重建该环境容器。单个 API 进程启动通知工作线程，约每 30 秒核对已订阅账号的当前待办，SQLite 保存去重、重试和测试回执。推送服务超时或限流时有限重试，已过期订阅会移除。密钥与配置不会送往前端，日志不写订阅地址和通知正文。
5. 在「账号 → 系统通知 → 管理提醒」修改账号默认提醒时间，连接本机并发送测试，按页面显示区分排队、发送、供应商接收及浏览器展示回执。若浏览器已有回执但未看到横幅，检查系统通知、专注模式与后台联网。iOS/iPadOS 16.4+ 请先添加至主屏幕，从主屏幕图标打开后授权。Android 在支持 Web Push 的浏览器里授权即可。

停用时将该环境开关改为 0 并按相同入口重启。部署前备份数据库与对应私钥。旧版忽略新增设备和回执表；回退后恢复时仍需核对原域名、私钥与该环境备份。

Safari / iOS 的 Web Push 要求可见推送。若作业已完成、设备已解绑或账号已换，后台复核会丢弃过时内容；若网络短暂不可用，服务端会在有效期内有限重发同一回执。WebKit 可能因未展示通知撤销权限。Chromium 也可能自行显示通用后台更新提示。这些情况下后台不会披露旧账号或旧任务的正文。权限被撤销时，从系统通知设置重新允许，回到账号面板重新连接并发送测试。[Apple Web Push 说明](https://developer.apple.com/documentation/usernotifications/sending-web-push-notifications-in-web-apps-and-browsers)
