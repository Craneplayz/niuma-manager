# 牛马管理器前端

当前网页围绕两件事组织：导入通知，以及查询和处理任务。全部任务标题右侧的双段开关切换清单与日历，不再单设标签栏；导入与任务共用最大宽度 1450px 的页面容器，统一移除顶部浅色辅助标注及独立占位行。桌面标题与日期位于同一行，“添加任务”在日期左侧，二者整体靠右；手机将导航、操作与日期置于首行，正式标题与视图切换置于次行。清单、日历和导入正文共用页面左右边界。临近截止与已完成固定使用清单；账号入口固定在侧栏底部。当前界面规格见 [设计说明](docs/design.md)，模块边界见 [维护指南](docs/maintenance.md)。

界面采用纯白背景、珊瑚桃色主操作、深棕按钮文字、细描边与 12px 圆润控件，普通应用和独立后台共用 `src/theme.css`；侧栏品牌区、后台顶栏与后台登录使用同一扫描牛图标，底部小幅探头保留为牛马点缀，并在折叠栏、手机和矮窗口中隐藏。

课程使用固定色与小课程签，清单、当日面板、详情和已选课程筛选保持一致，月周日历复用同色圆点与课程简称。
月历和周历优先用红色标出逾期任务，其次用蓝色标出待完成的截止任务。只有学习安排时显示紫色，截止日也有学习安排时在日期旁加紫点。颜色深浅取决于对应类别的任务数。

## 功能与数据

启用[牛马管家](../server/docs/butler.md)后，登录账号点左下角对话按钮或「设置 → 牛马管家」。对话、偏好和自定义规则保存在服务端。桌面可对照清单操作，移动端全屏显示。单击任务卡查看详情，按回执撤回。网页收到微信改动会重新读取相关业务数据。见[桌面改期](docs/archive/2026-12-12-butler-desktop.png)和[手机批量确认](docs/archive/2026-12-12-butler-mobile.png)。

全部任务切换“日历”后点“导入课表”，上传教务导出的 XLS，本学期起止预填2026-09-07至12-25、考试周为12-28至2027-01-10，确认作息后保存；连续节次合并，单双周按学期计算，课程起止时间和教室在日历与当日面板展示，备注中的明确考试日期与上午/下午另作考试事件，手机点击日期查看，重复导入不会重复添加，导入弹窗中可删除旧课表。

课程与考试独立于任务和截止日期，随账号保存在服务端且规划避开上课时间；明确考试日期不补造钟点或考场，未知具体钟点时考试当天不自动排任务，作息和学期日期可修改，不自动推断节假日或调课，接口见 [课表契约](../contracts/timetable/README.md)。

课表界面示例使用合成数据：[手机预览](docs/screenshots/2026-10-27-timetable-preview-mobile.png)、[日历](docs/screenshots/2026-10-27-timetable-calendar-desktop.png)、[考试](docs/screenshots/2026-10-27-timetable-exam-desktop.png)；服务器隔离浏览器回归安装 `server/requirements-test.txt` 后在 `frontend/` 执行 `npx playwright test tests/browser/timetable.spec.js --workers=1`。

清单、日历和侧栏数量使用同一份工作区数据。任务页「＋」接收文字和附件。后台更新保留输入、展开内容及阅读位置。

HTTPS 和 localhost 的普通任务操作先在浏览器按账号加密暂存，暂存事务完成后可立即更新列表，服务端回执确认后才显示保存成功；刷新或重开后核对服务器回执、任务版本与编辑前值，再恢复未完成操作。已确认记录立即清理；退出账号先完成保存再清除密钥，异常退出的记录保留到原账号恢复。持久恢复须使用 HTTPS 或 localhost 并允许浏览器存储；私密窗口结束或清理站点数据不能恢复。普通 HTTP 下，勾选完成、重新打开、切换已读状态和任务批量操作会先在本页预览。保存失败会撤回预览并提示重试。编辑和旧候选决定仍等待回执。未确认的操作只保留在当前页面，刷新或关页无法恢复。详见 [保存与恢复边界](../contracts/docs/task-writes-v0.1.md)。

独立 `/admin.html` 保留使用数据并提供“运行监控”切换，仅使用管理员会话读取 `/api/admin/operations`；首次不传日期（最近 24 小时），提交日期沿用使用数据筛选，监控失败单独提示，会话失效可重新验证。时间统一转为北京时间，阶段、操作与结果码显示中文；资源采样超过 180 秒标明“采样已过期”，过期或不可用的数值显示“—”。监控合成浏览器验收运行 `node tests/admin-operations-browser.mjs`，需要已安装 Playwright 浏览器；可用 `NIUMA_TEST_BROWSER_PATH` 指定既有 headless 可执行文件，设置 `NIUMA_TEST_SCREENSHOTS=1` 才更新截图，脚本结束自动关闭临时静态服务。

- **导入**可连接教学网，设置同步频率，查看进度及历史，停止同步或重试失败来源。识别出的任务和通知直接进入清单，点击历史名称可打开详情。
- **提交状态**：在教学网的“作业与提交状态”中查看来源原文、确认提交状态及关联任务，保留原有自动完成与暂停控制。
- **重新识别**：登录后从导入页打开「重新识别已保存来源」，按来源选择最多 100 条记录，查看、停止或恢复查看持久化运行。
- **任务**：添加、编辑、完成、重新打开、删除和恢复；现有任务的编辑等操作按上文区分安全入口与普通 HTTP，使用服务端声明支持的增量请求发送受影响任务，保存成功后才显示成功回执，失败保留操作供重试，版本冲突须重新读取。删除的任务可在「回收站」中恢复。
- **批量操作**：清单可多选或全选当前筛选结果，一起完成、重新打开、改日期或删除；日期保留各项原时刻，清除日期同时清除时刻，回收站支持批量恢复。整批保存失败可重试，成功后可整批撤销，撤销会检查后续修改。
- **通知**：依据现有 `content_type=notice` 在全部任务下方提供独立清单，默认按关键日期与时刻从早到晚排列，同日仅有日期的内容随后，无日期的内容最后；已阅读状态不改变位置。沿用查询、详情、编辑和回收站；浅灰“通知”标签区分类型，列表左侧和详情底部都可勾选、取消已阅读。阅读状态复用已有任务状态并同步保存，通知入口保留全部通知，已阅读项同时进入已完成。

在「设置 → 数据来源 → 导入记录」中，已结束的文本和独立识别批次可选择「归档本次导入」。确认后移出导入历史，未处理候选标记为已忽略，已保存任务与来源证据保留。

导入历史的名称旁显示当前实际状态：未完成、已完成、回收站、已取消或已移除；通知在名称前复用小号浅灰标签，后方统一显示完成状态。旧版的导入回执可在历史记录中查看；点击“已恢复”将第一条关联结果滚动到可视区域顶部并高亮同来源条目，滚动时保留高亮，切换分类或离开时清除；成功来源无任务产出时，点击“已恢复”定位批次标题并说明该来源没有新增任务或通知，同批其他来源仍保留错误；恢复记录无法查看时明确说明已保存任务不受影响。
- **课程识别**：使用 8 个柔和色系，清单与详情以圆点、浅底和课程名呈现；无课程显示中性灰“未分类”，来源仍为辅助灰字。已有课程配色保留，新课程优先使用空余色；超过 8 门可复用色系，始终保留名称与完整提示，不仅靠颜色辨认。课程颜色是按账号隔离的浏览器视觉偏好，只保存课程名哈希和色号，不保存原文、任务或更改服务端契约。
- **查询**：全部任务、通知、临近截止、已完成的清单共用关键词、课程、来源和日期筛选。全部任务清单只包含未完成任务；临近截止包含逾期及今天起未来 7 天的未完成任务和未阅读通知；已完成混合展示已完成任务和已阅读通知。
- **日历**：仅在全部任务中提供，月、周视图不显示搜索和筛选行，也不受清单条件限制，展示全部未完成任务的截止日期及通知的关键时间；切回清单恢复原查询条件。月历按窗口剩余高度分配 4–6 行日期，优先一屏看完整月；空间较小时缩为单条摘要或数量，点击日期可查看全部内容。宽屏当天详情在右侧独立滚动，窄屏放在完整月历下方。切到临近截止、已完成或通知再返回，保留原月份、选中日期、月周模式与视图偏好。日期只有天时保留日期精度，具体时刻可留空。月、周视图可用鼠标将“无日期”任务拖入日期格设置截止日期，也可从日期格或当日面板拖动已有日期的未完成任务改期，保留原截止时刻；拖回原日期不重复保存，单击仍查看详情，不新增日期按钮；支持目标高亮、失败留在原位和撤销，鼠标覆盖被抓取的文字，通知沿用原操作。
- **专注计时**从右下角「专注」悬浮按钮打开（手机为底栏上方的圆形按钮）。点数字自定义分秒，也可选 25 或 50 分钟。关联任务支持汉字、全拼及拼音首字母搜索。计时时用面板右下角的圆形按钮提前结束、暂停或继续。结束后查看累计时间，可开始下一轮专注或完成关联任务。用时记录按整数分钟预填，可修改后保存。关闭或刷新后从服务端恢复。 [桌面示例](docs/screenshots/focus-timer-desktop.png) · [手机示例](docs/screenshots/focus-timer-mobile.png)
- **学习时间**：在设置页选择每周可学习的日期及北京时间，保存为学习规划的默认设置。
- **账号**：账号摘要与侧栏共用头像；点击圆形头像选取不超过 5 MB 的 JPG/PNG/WebP，预览、缩放及调整位置后保存，支持取消和恢复默认；桌面只在悬停或键盘焦点时覆盖灰色“更改头像”，手机直接点击。头像随账号保存到服务端。侧栏底部可登录、注册、退出、修改昵称和密码；新注册须填写邮件验证码，已有账号可在账号面板补验证邮箱，未验证不影响原有功能。登录页的“忘记密码”通过已验证邮箱重设密码，成功后返回登录；尚不提供换绑邮箱。设置页的「数据来源」进入教学网、邮箱、公开活动和导入记录页面，每页顶部可返回设置。真实账号数据由服务端保存，浏览器保留会话 Cookie、视图偏好和按账号加密的未保存操作，不缓存整个工作区。发信须由部署者配置 [阿里云邮件服务](../server/deploy/EMAIL.md)。
- **错误反馈**：系统错误使用统一的用户提示和“反馈此问题”；点击后才发送错误分类、操作、时间和版本，成功或失败明确显示，同一错误可重试且不会重复入库。错误报告在管理员后台查看，不附带通知正文或账号密码。
- **导航**：侧栏提供任务视图和周回顾：顶部主按钮「添加任务」，其下是全部任务、临近截止、已完成和回收站，每项都切换到独立页面；「全部任务」标题旁用「列表 / 日历」切换显示方式。通知与作业在同一清单中，通知带「通知」标签，没有日期的未读通知收成顶部一行「N 条未读通知」，已读通知归入「已完成」；「筛选」可只看作业或只看通知。底部账号入口打开「设置」页：账号、数据来源（教学网、邮箱、公开活动、导入记录）、提醒与学习（周回顾、作业提醒、学习时间、完成后记录用时、课表）、帮助（开始使用引导、反馈建议）、退出登录。右下角「专注」悬浮按钮打开专注计时。教学网同步失败时任务页顶部显示醒目提示，可查看详情或忽略，正常同步不打扰。新账号显示「开始使用」引导（连接教学网、绑定邮箱、添加第一个任务、开启作业提醒）。各步沿用已有请求，状态读到后才显示完成情况，有任务后收成清单上方一行，可展开或关闭，全部完成后提示以后在设置中修改；设置页可重新查看。收放按钮切换 232px 侧栏与 72px 图标栏，折叠后图标悬停约 500ms 或获得键盘焦点时显示名称。手机底栏为任务、＋、我的，任务页顶部用标签切换全部、临近截止、已完成和回收站。页面、任务分类、清单 / 日历、月周模式、日历范围、选中日期、当日 / 无日期面板及导入页面同步到网址，刷新和浏览器前进、后退可恢复。旧的 `?view=calendar`、`?scope=notices` 与 `?demo=1` 入口继续可用，无效导航参数回退到默认值；搜索、筛选、账号凭据和未提交的表单不写入网址，账号切换仍清理私有上下文。

**学习安排和回顾**  在「设置 → 学习时间」选择可用时段，再从日历「安排学习」或任务详情「安排时间」预览。采纳后写入站内日历，点「查看安排」定位到第一段学习时间。模型只估算用时，服务端结合课表、已有安排和截止时间排程。锁定时段会保留。

同一天的同一任务在日历格里只出现一次。连续时段显示起止时间，有间隔时显示开始时间和段数。点任务打开详情，点日期按时间顺序查看步骤、锁定或解锁各段。查看合成示例的[月历](docs/archive/2026-12-12-calendar-study-month.png)、[周历](docs/archive/2026-12-12-calendar-study-week.png)和[手机时间线](docs/archive/2026-12-12-calendar-study-compact.png)。

「完成后记录用时」默认关闭。开启后，完成单项作业时可以点「记录用时」，忽略提示无需操作。周回顾按北京时间归周，支持补填、修改实际用时，并按课程分开展示填写的时间与专注计时。切换周或换一项填写前，会先提醒保存或取消已改动的用时。只有确认的用时参与类似任务估时。详见[回顾接口](../contracts/personal-review/README.md)。

合成示例涵盖[窄屏排程](docs/archive/2026-12-12-study-preview-compact.png)、[窄屏周回顾](docs/archive/2026-12-12-weekly-review-compact.png)、[学习安排](docs/archive/2026-12-12-study-plan.png)和[周回顾](docs/archive/2026-12-12-weekly-review.png)。

任务详情 → AI 拆解 → 确认保存。确认后直接用返回的任务清单更新页面，重新拆解保留已完成的步骤。勾选步骤时立即更新进度，按顺序保存并核对版本，保存失败恢复并提示。历史数据迁移由服务端处理；课表独立保存，任务编辑只写任务，来源证据继续通过服务端接口读取。服务端要求 `plans`、`subtasks` 为数组，新任务提交空数组，已有字段直接透传。

[查看 AI 拆解合成示例](docs/archive/2026-12-12-task-steps.png)

延期、取消和更新以普通通知展示。可在详情中选择需要修改的已有任务，保存编辑后生效。

`src/quick-notice.js` 识别带明确字段的活动通知、改期说明和公共服务窗口，并保留原文。

登录后，任务页「＋」将手打和粘贴的文字一起送入文本识别队列（最多 4000 字）。受理后可继续录入，任务页分别显示排队、识别中和失败；只有服务端完成保存后才显示新增任务。无需回到导入页扫描结果。可手动指定日期和分类，也可在日期面板填写转发通知的原发布时间。文件支持选择、粘贴或拖入弹窗。离线演示使用本地解析。


## 目录结构

`src/` 包含页面、组件与样式；测试覆盖当前前端功能与接口适配。

```text
frontend/
├── public/push-worker.js          在后台复核作业、显示系统通知并回执。
├── public/manifest.webmanifest、push-icon-{192,512}.png  主屏幕应用元数据和品牌图标。
├── tests/browser/push-schedule.spec.js  首页入口、多档提醒、保存失败与跨设备冲突回归。
├── tests/system-push.test.js      浏览器权限、示例日期及后台回执去重回归。
├── src/system-push.js             作业提醒窗口里的本机授权、设备管理与测试进度。
├── src/push-schedule.js           账号默认提醒时间的编辑、校验与保存。
├── README.md
├── CONTRIBUTIONS.md          历史贡献与当前设计来源
├── index.html                应用、通用弹窗和任务抽屉
├── admin.html                独立管理员入口
├── favicon.svg              嵌入确认品牌图的主站与后台标签页图标
├── package.json / package-lock.json
├── playwright.config.js      隔离浏览器显示与反馈交互检查
├── vite.config.ts            开发端口与同源 API 代理
├── src/
│   ├── timetable.js          课表上传预览、确认保存、单双周课程及删除管理
│   ├── task-journal.js       IndexedDB 加密操作暂存、事务边界与按账号清理
│   ├── assets/
│   │   ├── brand-logo.webp   主站与后台共用的扫描牛品牌图标
│   │   └── mascot-peek.png   侧栏底部透明牛马探头点缀
│   ├── study-availability.js 账号学习时间设置、版本冲突及恢复
│   ├── app.js                页面组织、筛选、日历导航和任务交互
│   ├── butler.js             账号切换、对话轮询、文件、重试、微信配对与页面跳转
│   ├── butler-view.js        管家回执、偏好、配对状态与动作提示
│   ├── butler.css            管家入口、对话和设置的桌面及移动端布局
│   ├── completion-minutes.js  完成提示中的可选用时表单
│   ├── review-page.js         周回顾统计、切换周与补记用时
│   ├── review-page.css        回顾页面与用时表单布局
│   ├── study-plan.js          学习安排预览、采纳与日历展示
│   ├── study-plan.css         安排弹窗和日历学习时段样式
│   ├── focus-timer.js        账号专注计时与确认实际用时
│   ├── focus-timer.css       专注计时面板布局
│   ├── focus-task-picker.js  专注任务筛选与键盘操作
│   ├── focus-task-picker.css 专注任务下拉样式
│   ├── navigation.js         网址导航状态、日期与参数校验
│   ├── settings-page.js      设置入口、数据来源与引导选项
│   ├── guide.js              新账号清单和按账号保存的关闭状态
│   ├── motion.js             可中断的页面动效和减少动态效果偏好
│   ├── sync-health.js        最近一次教学网同步的失败提示
│   ├── guide-tours.js        各项功能的入口和分步说明
│   ├── coach.js              高亮真实入口并管理焦点、定位和退出
│   ├── page-layout.js        共用标题、导航、控件、操作与日期区域渲染器
│   ├── account-avatar.js     头像选图校验、圆形预览裁切与共用显示
│   ├── account-ui.js         可选环境账号工具及登录、验证码注册、邮箱补验证、密码找回、昵称、密码及教学网连接管理入口
│   ├── user-errors.js        共用用户报错、反馈入口和提交状态
│   ├── error-reports-view.js 管理员错误报告列表
│   ├── usage-feedback.js     账号中的主动反馈与非阻塞评分
│   ├── admin-usage.js        独立后台统计、日期筛选和反馈列表
│   ├── admin-evaluations.js  管理员评测指标、模型对照、筛选与导出
│   ├── traffic-view.js       后台游客、注册、回访卡片及每日明细
│   ├── admin-operations.js   独立管理员运行监控、只读追踪和资源缺失适配
│   ├── admin-usage.css       独立后台的桌面与手机样式
│   ├── import-ui.js          文本、教学网采集与候选核对
│   ├── import-history-view.js 按来源整理记录并渲染已展开的批次
│   ├── ignored-mail.js       选择邮箱、查阅依据并补加已忽略的事项
│   ├── reprocessing-ui.js  已保存来源分页、定向重新识别及运行追踪
│   ├── submissions-ui.js  教学网提交状态、来源原文与关联控制
│   ├── public-sources-ui.js 公开活动来源、进度、预览与勾选导入
│   ├── mail-ui.js          邮箱绑定、试跑勾选与重跑、识别偏好、忽略发件人与暂停处理（mail-import/0.2）
│   ├── import-evidence.js    摘录、完整通知、来源链接和失败身份
│   ├── quick-import-data.js  快捷录入的文本请求、文件上传及回执复用
│   ├── source-schedule-ui.js 主按钮状态、执行频率与定时授权
│   ├── source-sync-ui.js    后台教学网同步、进度恢复与失败重试
│   ├── course-identity.js    课程身份、固定配色偏好及共用课程标记
│   ├── course-identity.css   课程签、紧凑简称与色点的 8 色样式
│   ├── task-model.js         日期、筛选、排序与截止分组
│   ├── task-bulk-ui.js       清单多选、批量操作栏与日期表单
│   ├── task-duplicates.js     重复任务核对、合并与撤销
│   ├── task-duplicates.css    重复任务对比样式
│   ├── task-views.js         任务行、分组清单和当日面板
│   ├── calendar.js           按任务汇总截止事项和学习安排的月历与周历
│   ├── calendar-activity.js  汇总截止与完成记录，计算日历底色和深浅
│   ├── calendar-drag.js      任务拖放分配日期与改期、日期高亮和手势区分
│   ├── calendar.css          日历、任务清单和当日面板样式
│   ├── task-steps.js          AI 步骤预览、确认和进度更新
│   ├── task-steps.css         步骤列表与预览样式
│   ├── task-drawer.js        任务详情及新增、编辑表单
│   ├── task-evidence.js      原文、证据摘录和安全来源链接
│   ├── dom-update.js         更新变化节点，保留输入、组合输入和展开内容
│   ├── team-store.js         任务、候选及回收站投影、账号请求和共用保存队列
│   ├── demo.js               仅在内存中的合成任务
│   ├── environment-badge.js  服务环境和版本描述，不生成额外页面浮层
│   ├── icons.js              共用 SVG 图标
│   ├── id.js                 浏览器兼容的随机任务 ID
│   ├── theme.css             普通应用与独立后台共用的颜色、圆角和页面尺寸
│   └── styles.css            应用布局、导航、抽屉和表单
├── tests/
│   ├── butler.test.js        管家共享样例、回执与安全文本渲染
│   ├── browser/butler.spec.js 管家跨端、改期、撤回、上传与账户切换的真实页面验证
│   ├── browser/brand-theme.spec.js 白底主题、主站与后台共用标识及三视口截图
│   ├── task-duplicates.test.js 重复核对、回执与撤销
│   ├── browser/duplicate-review.spec.js 合并后关闭详情、撤销、分开和刷新回读
│   ├── timetable.test.js     共享样例、学期边界、单双周和日历显示
│   ├── browser/completion-minutes.spec.js 完成提示、撤销、可选记录和保存
│   ├── browser/task-steps.spec.js 真实抽屉里的草稿保留、步骤勾选和保存
│   ├── harness/               离线页面、账号、接口与工作区测试夹具
│   │   ├── app.js            离线应用启动与交互
│   │   ├── dom.js            页面节点与浏览器事件模拟
│   │   ├── fetch.js          请求和回执模拟
│   │   └── workspace.js      工作区和契约样例
│   ├── harness-*.test.js      页面、日历、步骤、排程与周回顾交互
│   ├── review-page.test.js    周统计和编辑状态
│   ├── study-plan.test.js     学习安排与时段显示
│   ├── task-steps.test.js     拆解交互和步骤摘要
│   ├── due-parts.test.js      截止日期与活动时间转换
│   ├── browser/focus-timer.spec.js 真实 HTTP/SQLite 的计时恢复、用时保存和账号隔离
│   ├── browser/study-availability.spec.js 学习时间保存、冲突及账号隔离
│   ├── browser/timetable.spec.js 真实XLS/HTTP/SQLite的三视口导入、刷新、去重及账号隔离
│   ├── browser/submission-controls.spec.js 教学网分页、版本冲突及自动完成控制
│   ├── online-store.test.js  普通 HTTP 在线队列、回执重试、账号及存储边界
│   ├── browser/insecure-task-writes.spec.js 非 localhost HTTP 实际安全能力及任务/候选写入回归
│   ├── task-journal.test.js  加密事务、共享契约、账号隔离及存储不可用回归
│   ├── browser/task-journal.spec.js  真实 HTTP/SQLite 与浏览器刷新、进程强制退出、回执丢失回归
│   ├── app-date.test.js      跨日更新、草稿保留和拖放日期保存
│   ├── browser/render-latency.spec.js 日历独立读取、后台输入保持与原文复用
│   ├── admin-evaluations-browser.mjs 独立后台报告的多视口浏览器检查
│   ├── admin-evaluations.test.js 评测指标汇总与 CSV 导出检查
│   ├── browser/import-latency.spec.js 旧导入链接回退与教学网独立加载
│   ├── calendar-activity.test.js 日期归属、明确时刻到期、单色优先级与独立数量档位
│   ├── browser/calendar-activity.spec.js 月周日历热力图、学习安排、详情点击与到时更新
│   ├── navigation.test.js    导航恢复、旧链接兼容、参数校验与隐私边界
│   ├── browser/guide.spec.js 清单关闭、重开和实际入口操作
│   ├── browser/shell.js      桌面与窄屏共用的导航测试操作
│   ├── browser/focus-dock.spec.js 专注浮钮的布局与操作
│   ├── guide.test.js         引导状态和清单展示
│   ├── quick-add-resume.test.js 区分刷新中断与识别失败
│   ├── mail-ui.test.js       邮箱状态、偏好与试跑轮次
│   ├── browser/mail-trial.spec.js 试跑选择、重跑和失败重试
│   ├── import-history-view.test.js 来源分组、分页和空状态
│   ├── browser/ignored-mail.spec.js 跳过试跑、解绑和过期邮件的补加与回读
│   ├── browser/reprocessing.spec.js 已保存来源分页、停跑、恢复与账号隔离
│   ├── browser/public-sources.spec.js 公开活动恢复、冲突、去重与账号隔离
│   ├── calendar-drag.test.js 点击、拖放、取消与触屏边界
│   ├── user-errors.test.js   用户提示、点击提交、重试、去重及账号重置
│   ├── browser/error-feedback.spec.js 桌面与手机的可见提示、按钮及提交状态
│   ├── browser/email-verification.spec.js 验证码注册、补验证、重发和迟到响应交互
│   ├── browser/password-recovery.spec.js 找回密码、用途隔离、倒计时及关闭/切换竞态
│   ├── account-tools.test.js 测试专用清空工具的确认、失败状态与切换账号保护
│   ├── account-ui.test.js    密码找回、草稿保留、迟到响应和已登录状态保护
│   ├── browser/account-avatar.spec.js 头像悬停、选图裁切、保存恢复与关闭期间响应
│   ├── browser/account-calendar.spec.js 账号连接管理、月周拖动改期与撤销
│   ├── course-identity.test.js 配色稳定、账号隔离、存储降级和名称安全
│   ├── course-calendar.test.js 月周课程标记、日期聚合色点与安全名称
│   ├── browser/course-identity.spec.js 课程跨视图、刷新、筛选与窄屏显示
│   ├── task-model.test.js    筛选、截止分组、月周日历和安全渲染
│   ├── browser/text-import-jobs.spec.js 快捷文本识别的真实前后端刷新与重试验收
│   ├── browser/import-target.spec.js 导入状态与失败提示跳转到对应记录
│   ├── import-target-fixtures.js     模拟导入记录与邮箱回执
│   ├── import-flow.test.js   通知时间、候选确认、教学网和账号隔离
│   ├── import-auto.test.js   后台导入、幂等恢复、停止与账号隔离
│   ├── import-evidence.test.js 原文、来源身份与安全渲染
│   ├── import-background.test.js 后台同步与独立导入并行保护
│   ├── materials.test.js     文件回执和不支持格式的检查
│   ├── interface-smoke.mjs   临时数据库与合成服务的浏览器验收
│   ├── source-schedule.test.js 自动同步授权、频率、冲突和账号隔离
│   ├── source-sync.test.js   后台同步、运行恢复、停止和重试
│   ├── sync-fixtures.js     后台同步契约的合成运行样例
│   ├── browser/task-save-queue.spec.js 连续操作、保存队列、失败重试、冲突与草稿保护
│   ├── review-store.test.js  待核对与普通操作混合队列、回执与刷新恢复
│   ├── browser/review-queue.spec.js  真实 HTTP/SQLite 的候选连续操作、刷新与回执丢失
│   ├── task-bulk-ui.test.js  批量选择范围、动作语义与安全渲染
│   ├── team-store-bulk.test.js 批量队列、刷新恢复与回执丢失保护
│   ├── browser/task-bulk-actions.spec.js 真实 HTTP/SQLite 的混合批量、撤销及安全/普通 HTTP 桌面手机验证
│   ├── team-store.test.js    任务保存、账号隔离、冲突与删除恢复
│   ├── usage-feedback.test.js 访问去重、主动反馈及后台隔离
│   ├── traffic-view.test.js  流量卡片、兼容旧接口及安全展示
│   ├── admin-operations.test.js 监控日期参数、指标缺失、安全转义与入口隔离
│   ├── admin-operations-browser.mjs 合成监控的桌面手机交互、异常隔离和截图
│   ├── task-evidence.test.js 来源链接和证据展示
│   └── environment-badge.test.js 环境识别与版本差异
└── docs/
    ├── design.md             当前产品规格
    ├── maintenance.md        模块职责与验证要求
    ├── screenshots/
    │   ├── study-availability-mobile.png 手机学习时间设置
    │   ├── data-quality-trend.png 教学网阶段失败率、漂移门槛及样本不足示例
    │   ├── task-filters-desktop.png 桌面来源与日期范围筛选
    │   ├── task-bulk-desktop.png 桌面混合批量选择的合成截图
    │   ├── task-bulk-mobile.png 390px 底部批量操作栏
    │   ├── task-bulk-compact.png 320px 底部批量操作栏
    │   ├── task-bulk-result-desktop.png 桌面候选批量完成与撤销结果
    │   ├── task-bulk-result-mobile.png 390px 候选确认后的普通任务
    │   ├── task-bulk-result-compact.png 320px 候选确认后的普通任务
    │   ├── course-list-desktop.png 课程固定配色的合成界面截图
    │   ├── course-list-mobile.png 课程固定配色的合成界面截图
    │   ├── course-calendar-desktop.png 课程固定配色的合成界面截图
    │   ├── course-calendar-mobile.png 课程固定配色的合成界面截图
    │   ├── course-calendar-week.png 课程固定配色的合成界面截图
    │   ├── task-http-online-saving-mobile.png 390px 普通 HTTP 等待在线保存的合成截图
    │   ├── task-review-queue-mobile.png 旧版 390px 任务与待核对清单（历史）
    │   ├── task-review-queue-compact.png 旧版 320px 任务与待核对清单（历史）
    │   ├── task-review-list-loading.png 旧版等待待核对数据的加载提示（历史）
    │   ├── task-review-list-ready.png 旧版任务与待核对一同计数（历史）
    │   ├── task-journal-conflict-mobile.png 390px 下本地操作保留及冲突重读提示
    │   ├── task-journal-conflict-compact.png 320px 下本地操作保留及冲突重读提示
    │   ├── task-save-queue-desktop.png 保存期间编辑其他任务的桌面示例
    │   ├── task-save-queue-mobile.png 390px 下保存期间保留编辑草稿
    │   ├── task-save-queue-compact.png 320px 下保存期间保留编辑草稿
    │   ├── calendar-status-desktop.png 单色月历与当天全部任务
    │   ├── calendar-status-mobile.png 手机单色日历与当日任务
    │   ├── calendar-status-week.png 周视图沿用单色与日期点击
    │   ├── cartoon-a-task-list.png 纯白卡通 A 主题的桌面任务清单
    │   ├── cartoon-a-calendar.png A 主题的完整月历与当日面板
    │   ├── cartoon-a-import.png  A 主题的文本导入与核对区
    │   ├── cartoon-a-mobile.png  A 主题的手机任务清单
    │   ├── focus-timer-desktop.png 桌面计时结束和实际用时
    │   ├── focus-timer-mobile.png 手机计时结束和实际用时
    │   ├── test-account-reset.png 测试账号面板的清空入口
    │   ├── reprocessing-mobile.png 已保存来源与历史运行的手机界面
    │   ├── submission-controls-mobile.png 任务提交关联的手机界面
    │   ├── public-sources-mobile.png 公开活动预览和通知导入的手机界面
    │   ├── test-account-reset-mobile.png 手机清空确认弹窗
    │   ├── 2026-10-20-admin-operations-desktop.png 合成运行监控桌面验收
    │   ├── 2026-10-20-admin-operations-mobile.png 合成运行监控手机验收
    │   ├── compact-header-desktop.jpg 统一页头与日期左侧添加入口
    │   ├── compact-header-mobile.jpg 手机导航、操作与标题分行
    │   ├── calendar-full-month.jpg 完整月历与当天详情
    │   ├── calendar-date-drop.jpg 无日期任务拖入日期后可撤销
    │   ├── login-drag-retained.jpg 框内拖出后保留登录输入
    │   ├── email-login-recovery.png 登录弹窗左下角的忘记密码入口
    │   ├── email-password-recovery.png 已验证邮箱的密码找回空表单
    │   ├── task-list-desktop.jpg
    │   ├── calendar-desktop.jpg
    │   ├── calendar-without-legend.png 移除类型图例与通知总数后的月历
    │   ├── calendar-mobile.jpg
    │   ├── sidebar-collapsed.jpg
    │   ├── import-desktop.jpg
    │   ├── import-evidence-desktop.jpg
    │   ├── import-history-result-statuses.png 历史当前状态与通知类型标记
    │   ├── import-recovery-highlight.png 恢复结果顶部定位与关联条目高亮
    │   ├── import-recovery-empty-source.png 无任务来源在部分成功批次内的恢复定位
    │   ├── background-sync-desktop.jpg
    │   ├── teaching-history-results.jpg 有效导入历史与无变化检查
    │   ├── teaching-sync-progress-desktop.png 主按钮停止与紧凑导入进度
    │   ├── teaching-sync-stop-mobile.png 手机定时同步停止入口
    │   ├── notice-proposal-desktop.jpg
    │   ├── notice-proposal-calendar.jpg
    │   ├── notice-proposal-mobile.jpg
    │   ├── notice-read-desktop.png  列表与详情同步勾选已阅读
    │   ├── notice-read-mobile.png   手机通知阅读详情
    │   ├── notice-near-desktop.png  近期任务与通知混合展示
    │   ├── notice-done-desktop.png  已完成任务与已阅读通知混合展示
    │   ├── 2026-10-14-admin-usage-desktop.png 后台桌面布局
    │   ├── 2026-10-14-admin-usage-mobile.png 后台手机布局
    │   ├── 2026-10-19-traffic-desktop.png 游客、注册与回访桌面布局（合成数据）
    │   ├── 2026-10-19-traffic-mobile.png 游客、注册与回访手机布局（合成数据）
    │   ├── 2026-10-18-test-diagnostics-desktop.png 测试诊断组件合成桌面截图
    │   └── 2026-10-18-test-diagnostics-mobile.png 测试诊断组件合成手机截图
    └── archive/              按日期保存的文档与界面示例
        ├── 2026-12-12-butler-desktop.png  桌面任务列表和改期回执
        ├── 2026-12-12-butler-mobile.png   手机端批量日期核对与确认
        ├── 2026-12-12-calendar-study-month.png 学习日与截止日的月历热力图
        ├── 2026-12-12-calendar-study-week.png 每项任务一次摘要的周历
        └── 2026-12-12-calendar-study-compact.png 手机端当日学习时间线
```

导入失败时按错误码给出处理建议。所有环境都隐藏原始诊断和代码位置，反馈只附带诊断编号，开发和测试环境可按编号查询。

## 导入入口

- **查看当次结果**　点教学网同步、邮箱或粘贴识别的结果提示，页面会展开并高亮匹配的记录。记录已归档或失效时会说明原因。[查看合成示例](docs/archive/2026-12-12-import-target.png)

- **补加邮件事项**　进入「导入记录 → 邮箱 → 查看可补加事项」，展开原文依据核对后点「加入」。整次跳过、只含过期事项和已解绑邮箱的旧结果都能在这里查找。已归档的批次不再提供补加。查看合成示例的[手机界面](docs/archive/2026-12-12-mail-recovery-mobile.png)和[桌面界面](docs/archive/2026-12-12-mail-recovery-desktop.png)。

- 设置「数据来源」：「教学网」「邮箱」「公开活动」「导入记录」各为一个页面。邮箱试跑按账号和轮次记录本页勾选，同轮刷新保留选择，重跑后仅预选新结果中未过期的事项。教学网提供连接、频率、启动或停止、同步进度和「作业与提交状态」；导入记录按教学网、邮箱、文本与文件、公开活动分组，并提供「重新识别已保存来源」。清单与日历不等待导入历史，进入对应页面才读取。
- 个人文字、截图与文档：从侧栏顶部「添加任务」（手机底部「＋」）粘贴、选取或拖入。收到服务器回执后可关闭录入，识别工作会继续；可在任务页查看进度、重试失败或查看已保存结果，不把排队当作任务已加入。
- 编辑任务或通知时可选择内容类型，保存沿用原有任务版本与账号隔离；未阅读通知可在月历、周历及日期面板拖动关键日期，保留时刻并支持撤销。
- 通知先未阅读、后已阅读，同组按关键日期与时刻排序；未阅读的过去日期与任务共用红色。
- 整轮连接失败在后续完整采集成功后标为已恢复；点击后展开、高亮全部关联批次与分类，并保留完整批次标题。

浏览器合成验收脚本为 `node tests/interface-smoke.mjs`，需要前端依赖、Playwright 浏览器和 `server/requirements-test.txt`；可通过 `NIUMA_TEST_PYTHON` 指定 Python。采集与模型均为合成替身，使用新建临时数据库，不访问私人账号或真实模型服务。

## 本地启动

前端开发与测试需要 Node.js 20.19+。从 `frontend/` 目录执行：

```bash
npm ci
npm run dev
```

网页需要可用的业务 API。本地启动当前后端时，按 [服务端说明](../server/README.md) 准备 Python 环境和依赖，再另开终端，在同一目录执行：

```bash
npm run dev:api
```

打开 [本地网页](http://localhost:1331/)。Vite 默认端口为 1331，同源 `/api` 代理到本机 1332。端口占用时先确认已有进程，不另起一个容易混淆的网页。不要在仓库根目录运行 npm。

文本识别与教学网识别由业务后端调用模型；普通本地启动读取仓库根目录 `.env`，教学网要求有效的七牛配置。显式设置 `NIUMA_ENVIRONMENT` 时，需要为该环境配置模型文件，或用 `NIUMA_MODEL_ENV` 指向已有配置文件；配置变更后重启 API。密钥不进入前端或 `VITE_*`。

教学网采集依赖单独安装在 `crawler/`，安装与浏览器要求见 [采集器说明](../crawler/README.md)。在「设置 → 数据来源 → 教学网」管理连接；缺依赖、缺模型配置与连接失败会显示各自原因，单纯刷新不能代替安装或配置。

教学网同步使用 `/api/sources/sync-runs` 创建后台运行，前端只提交来源选择、操作身份和明确同意；后端负责采集、识别及任务保存，关闭网页不停止运行。旧保存通知的直接重试仅使用服务端 `request_id`，不会回传来源正文。

数据库、凭据、密钥和本地配置不提交到仓库。

## 使用反馈与后台

- 登录后在底部账号入口主动填写使用反馈；连续次日使用时出现一次可关闭的评分窗，1～5 分同排、从红经黄过渡到绿，可反复改分并保存最后一次选择；原窗口可选填建议或跳过，跳过或提交后统一显示“谢谢您的反馈，我们会继续努力！”，在 1.5 秒内带动画收起。
- 成功恢复会话、登录完成、前台恢复和键盘交互按账号和北京时间日期补记访问，失败不影响任务读取；合成预览不记录访问。
- 管理员通过 `/admin.html` 独立登录查看使用统计；普通页面不加载后台图表脚本，服务端逐请求校验权限。
- 后台只展示启用统计后的记录及聚合数据，空数据不生成模拟趋势；通知阅读不计入任务完成指标。
- 后台提供游客数、新增注册、回访次数及每日明细；游客按匿名 Cookie 标识去重，回访按跨北京时间自然日再访问统计且同一标识每天最多一次，注册只计成功事件，另显示现有账号总数。

## 合成预览

打开 [合成预览](http://localhost:1331/?demo=1)，或 [合成日历](http://localhost:1331/?demo=1&view=calendar)。`demo=1` 使用相对当天生成的合成任务；任务操作只改变页面内存，刷新后恢复初始数据，不写入真实账号或持久化任务。

合成文本与任务不会发送到识别或教学网采集服务；导入操作提示退出预览并登录。页面可能请求公开的 `/api/version` 环境信息。视图、月周模式和侧栏折叠偏好可以保留在浏览器中，合成任务本身不会保留。

## 环境隔离

上述 1331 / 1332 命令是兼容的本地启动方式。共享测试和部署使用 [统一环境入口](../server/deploy/ENVIRONMENTS.md) 与 [团队使用指南](../server/deploy/TEAM_GUIDE.md)：development 默认 1431 / 1432，test 默认 1531 / 1532，production 使用独立配置与数据卷。

各环境的数据库、会话、凭据、附件和模型配置独立；不要拿生产数据初始化开发或测试。Vite 通过 `NIUMA_WEB_PORT`、`NIUMA_PORT` 接收相应端口；同一网页构建通过 `/api/version` 识别当前服务环境，账号入口的环境信息用于核对前后端版本。部署与发布要求以 [部署指南](../server/deploy/README.md) 为准。

邮件配置未就绪时，development/test 可按 [空白测试账号操作](../server/deploy/ENVIRONMENTS.md#空白测试账号) 创建普通账号，再从现有登录窗登录。账号不预置任务或其他数据；本工具没有前端专用入口，也不能替代真实邮件流程验收。

## 验证

运行前端模块测试与构建：

```bash
npm test
npm run build
```

`npm test` 仅运行前端测试，不安装后端依赖或运行后端测试。服务端与采集器的验证由各自模块负责。界面变更还应检查桌面与 320–390px 手机宽度，验证任务操作、筛选、日历跳转、导入核对和账号切换；演示截图只使用合成材料。当前截图与视觉规格见 [设计说明](docs/design.md)。

`playwright.config.js` 配置隔离浏览器回归。安装浏览器组件后运行 `npm run test:browser`，覆盖 1440px、390px 和 320px。部分用例使用合成 API，文本后台作业、计时等用本地业务 API 与隔离数据库，不访问真实模型或私人账号。GitHub Actions 当前只手动触发；触发后 Linux 前端作业执行这些检查并上传浏览器产物。

历史贡献与来源见 [CONTRIBUTIONS.md](CONTRIBUTIONS.md)。

可在任务页连续使用「＋」提交多条文本，逐条显示后台识别进度，失败可重试。接口见 [文本后台作业](../contracts/docs/text-import-jobs-v0.1.md)。

旧版文本导入页的合成验证截图：[桌面识别中](docs/archive/2026-10-22-text-import-running-desktop.png)、[手机识别中](docs/archive/2026-10-22-text-import-running-mobile.png)、[识别完成与候选](docs/archive/2026-10-22-text-import-completed-desktop.png)；截图使用合成账号和模型结果，不代表真实模型准确率或服务器验收。

本地/测试的「清空测试数据」入口由 API 提供独立脚本，网页构建不打包清空文案与逻辑，正式 API 不提供脚本地址；使用方式见 [环境说明](../server/deploy/ENVIRONMENTS.md#清空测试数据)。`tests/account-tools.test.js` 验证确认、未保存处理、重复点击和切换账号保护。

清空入口与手机确认界面的合成账号截图：`docs/screenshots/test-account-reset.png`、`docs/screenshots/test-account-reset-mobile.png`。

浏览器回归可用 `NIUMA_BROWSER_TEST_PORT` 指定本任务独立端口；`tests/browser/task-save-queue.spec.js` 用延迟与失败的合成 API 检查不同任务连续处理、排队保存、冲突重读、撤销恢复及未提交草稿保护。

登录后从设置页或「开始使用」引导打开「作业提醒」，勾选或添加提前量，核对示例后保存；在同一窗口启用或测试本机通知，展开「已连接设备」可解绑。账号面板也提供「设置提醒」入口。通知设置与侧栏教学通知列表独立。见 [接口与提醒时间](../contracts/docs/system-push.md)。

### 重复任务

合成示例展示[重复项对比](docs/archive/2026-12-12-duplicates.png)和[窄屏下保留唯一截止日期的提示](docs/archive/2026-12-12-duplicates-compact.png)。

清单按工作区版本异步读取一次可能重复的数量。打开详情对比两个任务，选择保留哪条、分开或撤销。仅一项有截止日期时优先推荐保留带日期的任务。合并、分开和撤销直接用服务端回执更新清单，校验不通过时重读工作区。变更通知单独关联。来源见 [行动匹配](../contracts/docs/same-event-v0.1.md)。
