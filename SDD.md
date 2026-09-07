# MediaCrawler Desktop — Local AI Agent-powered Multi-platform Data Acquisition and Analysis Platform SDD

> 状态：产品设计基线
>
> 实现进度：Phase AI-1 Model Adapter PASS；七平台采集链路保持不变，下一步为 Phase AI-2 Tool Registry
>
> 更新日期：2026-09-07
>
> 长期架构状态：Architecture Updated（2026-08-25）
>
> 长期定位：Local AI Agent-powered Multi-platform Data Acquisition and Analysis Platform。
>
> 产品边界：采集平台、采集引擎和 AI 模型都是可替换的 Adapter；Desktop 只通过本地 API 使用它们。

产品代码位于本仓库。相邻的 `../MediaCrawler-main/` 是上游本体加经批准的 `XHS_BROWSER_001`、`TIEBA_SEARCH_001`、`ZHIHU_LOG_001`、`KUAISHOU_GRAPHQL_001` 最小兼容补丁；补丁范围、理由、风险与哈希记录在 `docs/UPSTREAM_PATCHES.md`。桌面软件的新代码、测试和文档仍只放在本仓库，后续上游修改必须有新的明确理由。

## 1. 产品定位与当前范围

长期产品是一个本地优先、AI Agent 驱动的多平台数据采集与分析平台：用户提交自然语言需求，由 Agent 规划采集与报告任务，并通过受控工具复用现有 Task、采集和 Result Center 闭环。产品核心不绑定具体平台、爬虫引擎、模型或模型提供方。

当前已交付基线聚焦经过验证的本地数据采集闭环：将现有 MediaCrawler CLI 包装成本地可视化产品，使用户可以创建、停止和查看采集任务，而无需接触 Python、uv、Playwright 或 CLI 参数。

首个完整闭环覆盖 Windows + 小红书；Phase 9 以哔哩哔哩作为第二个真实平台验证多平台架构，Phase 13 在同一注册表/适配器边界内完成抖音、快手、微博、百度贴吧与知乎，使七个平台均通过真实 Search 闭环。当前同一时间只运行一个采集进程。

不在当前采集基线范围：多任务并发、远程/SaaS 产品部署、定时任务、自动更新、验证码或风控绕过。Phase 12.4 完成后继续既定 AI Agent 方向，不拆分 V1/V2；AI 能力按 AI-1 至 AI-4 在现有边界上递增实现。

## 2. 现状基线

上游本体 `../MediaCrawler-main/` 已经具备：

- `../MediaCrawler-main/main.py`：CLI 入口；
- `../MediaCrawler-main/cmd_arg/arg.py`：CLI 参数定义；
- `../MediaCrawler-main/api/main.py`：FastAPI 入口；
- `../MediaCrawler-main/api/schemas/crawler.py`：API 请求与状态模型；
- `../MediaCrawler-main/api/services/crawler_manager.py`：单进程启动、停止、日志读取；
- `../MediaCrawler-main/api/routers/crawler.py`：`/api/crawler/start|stop|status|logs`。

当前限制：状态仅在内存中；没有任务 ID、队列、历史记录、结果归属和桌面 GUI；日志包含原始命令，可能暴露 Cookie。

## 3. 架构与边界

```text
Desktop UI → localhost FastAPI → TaskService → CrawlerGateway
                                                ↓
                                      MediaCrawler CLI subprocess
                                                ↓
                                Result Center + SQLite 任务区间索引
```

Desktop 当前链路为 `Tauri Runtime → bundled backend.exe → localhost FastAPI → CrawlerGateway → backend.exe crawler → embedded audited MediaCrawler runtime`。Tauri 生成仅限会话的随机令牌，通过 `externalBin` 与 `resource_dir` 定位 onedir sidecar/engine resources，通过 `app_local_data_dir` 定位用户数据，等待服务身份/readiness，并在窗口关闭时请求 Uvicorn 正常退出；开发构建仍保留仓库 Python/uv/sibling engine 路径，页面和组件仍只依赖 Task API 接口，浏览器开发和单元测试继续使用 Mock 实现。

强制边界：

- UI 不导入或调用 `media_platform/*`；
- 除已批准并记录的最小兼容补丁外，不修改 `../MediaCrawler-main/`，平台采集 core 不感知 GUI；
- CLI 参数只由后端构建；
- TaskService 管业务状态，CrawlerGateway 只管命令和进程；
- TaskService、Scheduler、CrawlerGateway、PlatformAdapter 和 Result Center 是长期稳定的黑箱边界，AI Agent 不绕过它们直接调用平台、采集引擎或数据库；
- 新平台只通过 `PlatformAdapter` 注册，不在 Task、API、Desktop 或 Result Center 增加平台分支；
- 替换 MediaCrawler 或引入其他采集引擎时，必须在 `CrawlerGateway` 后通过 Crawler Engine Adapter 适配现有任务/进程契约，不将引擎特例泄漏到上层；
- stdout 是日志来源，不是任务状态数据库；
- Cookie、令牌和完整命令不得进入普通日志、任务 JSON 或 API 响应。

## 4. V1 核心契约

### 4.1 创建任务输入

```json
{
  "platform": "xhs",
  "crawlerType": "search",
  "input": "人工智能",
  "loginType": "qrcode",
  "maxItems": 3,
  "comments": false,
  "subComments": false,
  "saveOption": "jsonl",
  "headless": false
}
```

校验规则：`search` 必须有关键词，`detail` 必须有内容 ID/URL，`creator` 必须有作者 ID/URL；数量必须在 API 上限内；二级评论开启时必须同时开启一级评论。

### 4.2 CLI 映射

| API 字段 | CLI 参数 |
| --- | --- |
| `platform` | `--platform` |
| `crawlerType` | `--type` |
| `loginType` | `--lt` |
| search input | `--keywords` |
| detail input | `--specified_id` |
| creator input | `--creator_id` |
| `maxItems` | `--crawler_max_notes_count` |
| `comments` | `--get_comment` |
| `subComments` | `--get_sub_comment` |
| `saveOption` | `--save_data_option` |
| `headless` | `--headless` |
| internal `browserMode` | `--cdp_connect_existing` |

相同输入必须生成相同参数列表。启动进程时使用参数数组，不拼接 shell 字符串。Desktop 不暴露技术字段并显式使用 managed 模式；未传新参数的上游调用仍保持 existing 模式默认值。

### 4.3 任务模型

最小字段：`id`、`platform`、`crawler_type`、`input`、`status`、`created_at`、`started_at`、`finished_at`、`output_directory`、`pid`、`exit_code`、`error_message`。

状态：`pending → queued → starting → waiting_login|running → completed|failed`；`pending` 表示尚未请求启动，`queued` 表示已进入 FIFO。停止路径为 `running|waiting_login → stopping → cancelled`。程序异常退出后，残留的活动状态在下次启动时标记为 `failed / APP_INTERRUPTED`；正常关闭取消活动任务并保留队列。

### 4.4 API

```text
POST   /api/tasks
GET    /api/platforms
POST   /api/tasks/{id}/start
POST   /api/tasks/{id}/stop
GET    /api/tasks
GET    /api/tasks/{id}
GET    /api/tasks/{id}/logs
GET    /api/results
GET    /api/tasks/{id}/results
GET    /api/tasks/{id}/results/{dataset}/records
POST   /api/tasks/{id}/results/{dataset}/export
POST   /api/tasks/{id}/results/open-folder
WS     /api/tasks/{id}/events
```

本地控制面默认只监听 `127.0.0.1:8765`。`/api/health` 无需认证；其余 HTTP 接口使用 Bearer token，WebSocket 通过 `Sec-WebSocket-Protocol` 传递 token，避免把凭据写入 URL。API 只调用 `TaskService`，SQLite 仍是任务状态事实来源；WebSocket 事件是有界、可丢弃的实时通知，客户端重连后必须重新读取任务详情。

## 5. 持久化与文件布局

任务元数据使用 SQLite。生产构建以 Tauri `app_local_data_dir` 为唯一可写根（当前 Windows 实测为 `%LOCALAPPDATA%\com.mediacrawler.desktop\`），首次启动只执行幂等目录创建，不覆盖或删除已有文件：

```text
data/
├── app.db
├── tasks/
├── exports/
├── logs/
├── browser_profiles/
└── results/
```

产品为每个任务建立独立元数据/日志目录：

```text
data/tasks/<task-id>/
├── task.json
├── logs/crawler.log
├── raw/
├── exports/
└── media/
```

SQLite 是任务列表的事实来源；`task.json` 用于导出和故障恢复。删除任务不得默认删除结果文件，文件删除需单独明确操作。

开发模式下 MediaCrawler 的采集结果默认写入 sibling engine 的 `data/<platform>/<format>/`；生产模式默认通过上游既有 `--save_data_path` 写入 AppLocalData `data/results/<platform>/<format>/`。Settings 可分别切换后续任务/日志/导出根和采集结果根；存在未终结任务时拒绝切换结果根，历史文件继续通过 SQLite 索引预览、导出和打开目录，不自动迁移。Phase 8 通过启动前/终止后快照把新增记录区间归属到任务；JSONL/JSON/CSV 保存 `start_record + record_count`，Excel 保存文件元数据。SQLite 是结果索引事实来源，任务目录只保存元数据、日志和用户显式生成的脱敏导出，不搬运或改写上游文件。

当前标准库 SQLite schema v7：v2 新增 `task_results`、`result_files`，v3 新增账号状态，v4 新增应用设置，v5 持久化 `results_directory`，v6 记录数据/结果历史根目录，v7 为 `storage_roots` 增加显式 `trusted` 删除授权。迁移从历史 task/result path 推导的根默认 `trusted=0`，只能用于预览、导出和历史查找；只有重新通过当前 Settings 绝对路径、canonical、非 filesystem/drive/UNC/Home 根、存在且可写验证的目录才可递归删除。成功清理后只保留当前已验证根。升级继续使用 `PRAGMA user_version` 事务迁移。含 Cookie 的配置只在当前进程内存中保留明文；持久层仅保存脱敏值，因此这类排队任务重启后以 `MISSING_RUNTIME_SECRET` 失败。

## 6. 进程、日志与错误

- 只允许一个活动进程，其余任务保持 `pending`；
- 应用退出时先终止采集进程，再清理其浏览器子进程；
- 日志分为用户日志与原始日志；原始日志落到任务目录，API 默认返回脱敏日志；
- 无可靠总量时只显示计数，不伪造百分比；
- 后端错误统一映射为 `AUTH_REQUIRED`、`AUTH_EXPIRED`、`NETWORK_ERROR`、`PLATFORM_LIMIT`、`BROWSER_ERROR`、`PROXY_ERROR`、`INVALID_INPUT`、`UNSUPPORTED_CAPABILITY`、`PROCESS_CRASH`、`OUTPUT_ERROR`、`UNKNOWN`。

Phase 2 已实现 `asyncio.create_subprocess_exec` 运行时：stdout/stderr 并行独立消费，合并日志使用有界队列；停止时用 `psutil` 仅递归处理当前 crawler 的进程树，超时后强杀残留。开发环境由 `RuntimeResolver` 定位相邻引擎或 `MEDIACRAWLER_ENGINE_ROOT` 覆盖值，并使用 `uv` 启动。

Phase 12.3 在同一 Resolver 增加明确 packaged mode：Backend 与 crawler 共用已构建的 `backend.exe`，crawler mode 只替换 transport prefix，原有 CLI 参数契约保持不变；只读 engine resource 包含许可证、平台运行所需 JS 和 upstream manifest，写入、profile、SQLite 与结果全部落到 AppLocalData。Environment Doctor 以真实 frozen executable、engine manifest、runtime resources 为依据报告 `PACKAGED` / `SIDECAR_READY`，开发模式仍如实报告 `DEVELOPMENT` / `SIDECAR_PLACEHOLDER`。

Phase 4 的 HTTP 错误统一为 `{ "error": { "code": "...", "message": "..." } }`。任务响应是显式投影，不返回持久化配置、Cookie 或运行时凭据；日志从任务目录按尾部行数读取，并在 API 边界再次脱敏。

Phase 7 在产品层集中加入 XHS runtime event parser 和 error mapper。稳定 QR 等待/成功标记驱动 best-effort `WAITING_LOGIN`，稳定 store 标记提供最小输出证据；真实 Search、Detail、Creator、Comments、队列、停止和浏览器所有权验收见 `docs/XHS_VERTICAL_SLICE.md`。XHS URL 中的 token 与 Cookie 一样只在当前进程内存使用，进入内存日志、持久化或 API 前脱敏。

Phase 9 将平台差异集中到 `PlatformDefinition` / `PlatformAdapter` 注册表；Phase 13 沿用该边界注册并真实验证全部七个平台。任务能力与数量边界、command mapping、runtime 标记、错误映射、结果目录/别名/字段归一化由同一权威源提供；Task、Scheduler、API、Desktop 和 Result Center 不新增平台专用状态机。`GET /api/platforms` 是 Desktop 表单的能力来源。审计矩阵和扩展规则见 `docs/PLATFORMS.md`、`docs/MULTI_PLATFORM.md`。

上游兼容补丁保持最小：`XHS_BROWSER_001` 处理 browser ownership 与 XHS Search count；`TIEBA_SEARCH_001` 只修正真实 Search 请求的签名开关；`ZHIHU_LOG_001` 只把两个完整响应/内容列表日志改为计数；`KUAISHOU_GRAPHQL_001` 只修正 GraphQL 模块相对资源定位与实例查询状态。构建脚本逐文件校验批准补丁哈希、校验完整审计源码树哈希，并验证七个 GraphQL 文件真实进入 sidecar，范围见 `docs/UPSTREAM_PATCHES.md`。

## 7. 安全、合规与许可

- 仅采集用户有权访问的公开或授权数据；
- 不实现登录、验证码、风控、访问控制或付费内容绕过；
- 对 Cookie、代理凭据、浏览器 Profile 和日志进行最小暴露；
- 保留数量上限、停止能力、请求间隔和错误退避；
- 项目使用 `NON-COMMERCIAL LEARNING LICENSE 1.1`，商业化前必须另行完成授权审查。

## 8. 实施顺序与验收

1. 在外层新代码中固化并测试 `CrawlerRequest → CLI args`，本体仅作为 CLI 契约参考。
2. 补齐进程退出码、停止和子进程清理。
3. 加入 TaskService、SQLite 历史和单任务队列。
4. 提供 `/api/tasks` 控制面与实时事件。
5. 建立 Tauri/React Desktop Scaffold，以 Mock Task API 验证任务 UX。
6. 接通 Desktop 与 localhost Backend（已完成）。
7. 完成小红书最小 GUI 闭环（已完成：真实 Search、Detail、Creator、Comments、QR、队列、停止与浏览器清理通过；Sub-comments 未验证）。
8. 加入 Result Center 和任务结果归属；平台扩展在结果闭环稳定后进行。
9. 建立平台能力注册表与适配边界，并以 Bilibili 真实闭环验证 Task、Scheduler、API、Desktop 和 Result Center 的平台无关性（已完成）。
10. 建立本地 Account Center 与平台 session 管理（已完成）。
11. 提供本地 Settings 与脱敏 Environment Doctor（已完成）。
12. 完成 Backend sidecar、上游运行时和 Windows installer 的生产打包（12.1–12.4 已完成，Installer Verification PASS）。
13. 完成七平台 Platform Registry、Adapter、Task、Account、Result Center 与真实 Search 验证（已完成）。
14. 进入既定 AI Agent 路线；Phase AI-1 Model Adapter 已完成，下一步为 AI-2 Tool Registry；不另拆 V1/V2，不把传统 Release Gate 作为当前下一阶段。

Phase 8 已完成：任务增量归属、SQLite v2、格式适配、脱敏预览/导出、结果 API 与 Desktop Result Center 均通过自动化和真实 XHS Search + Comments 验收。

Phase 9 已完成：完整审计上游七个平台；产品注册 XHS 与 Bilibili；动态 New Task、平台能力校验、通用 runtime/error 映射和结果归一化通过自动化及真实 Tauri 验收。Bilibili Search 按其上游完整分页约束请求最小 20 条，两次结果区间不重叠；QR、FIFO、Stop、持久化、筛选、预览、导出和进程清理通过。第三个平台未加入，以避免在未完成同等真实验证时扩大产品支持面。

Phase 10 已完成：Account Center、真实 session 验证、QR 登录/重新登录、安全退出、SQLite v3 非敏感状态、账号/任务互斥和 managed profile 复用均已实现。真实 XHS 与 Bilibili session 验证为 `logged_in`；随后 XHS 最小任务未进入等待登录并完成 1 条结果归档；真实 Tauri 账号页与关闭清理通过。未新增依赖或上游补丁。

每阶段至少通过：确定性命令单测、进程启停测试、API 测试；真实平台 smoke test 使用平台可可靠支持的最低数量（XHS 为 1–3，Bilibili Search 为一页 20 条请求上限）。

## 9. Phase 10 — Account Center / Login Management

状态：**COMPLETE**（2026-08-23）。实现与限制见 `docs/ACCOUNT_CENTER.md`。

### Goal

建立本地平台登录状态管理，使用户能在 Desktop 查看 XHS、Bilibili 及未来已支持平台的登录状态和最后验证时间，并主动登录、重新登录、验证 session；退出登录或清理本地 session 只在可安全实现时提供。这是平台 session 管理，不是 MediaCrawler Desktop 用户账号系统。

### Scope

- 将 Accounts placeholder 替换为真实页面，展示每个平台的 `AccountStatus` 与最近验证时间；
- 引入最小 `AccountService` / `PlatformSession` 边界，复用平台注册表、隔离 browser profile、upstream session 和现有 QR 登录；
- API 为 `GET /api/accounts`、`GET /api/accounts/{platform}`、`POST /api/accounts/{platform}/login|relogin|logout|verify`；
- Task 执行复用 Account Center 管理的 session，不复制另一套登录实现；
- SQLite 只保存非敏感状态和时间。若产品层必须持久化 Cookie 或凭据，Phase 10 须先验证 Windows credential store 或等价安全本地存储，禁止明文落盘或返回 API。

### Architecture

`Accounts UI → localhost API → AccountService → PlatformAdapter / managed browser profile → upstream login/session`。AccountService 负责状态与操作编排，平台登录细节仍留在适配边界和上游；平台密码不由产品保存。普通日志、`task.json`、SQLite 公共配置和 API response 不得包含 Cookie、token 或 session credential。

### Non-goals

- MediaCrawler Desktop 用户注册/登录、云账号、会员和权限系统；
- 团队协作、远程同步、远程 auth service；
- 保存平台密码、验证码或风控绕过。

### Acceptance Criteria

- XHS 与 Bilibili 登录状态和最后验证时间可在 Desktop 查看；
- 可从 Account Center 主动发起 QR 登录、验证已有 session 和重新登录；
- Task 可复用已管理 session，退出/清理不会误删无关浏览器数据；
- 持久化、日志与 API 的凭据泄漏检查通过。

以上验收项已通过自动化、真实 API、真实平台和 Tauri UI 验证。应用重启后的状态有意恢复为 `UNKNOWN`，必须再次执行真实 session check；最后验证时间继续保留。

## 10. Phase 11 — Settings / Diagnostics

### Goal

把适合用户控制的开发态配置收敛为本地设置，并让用户无需终端即可判断 Desktop、Backend、浏览器、数据目录和 crawler runtime 是否可用。

### Scope

- General：简体中文、light / dark / system 主题，以及工作台/新建任务/任务列表启动行为；
- Browser：Chrome/Edge 自动检测、当前浏览器、managed / existing browser mode 和只读 managed profile 状态；
- Data：分别配置可写的任务/日志/导出目录与采集结果目录；结果目录变更只影响后续新任务，不自动迁移历史数据，存在未终结任务时拒绝切换；经二次确认可清理任务、日志、导出和采集结果，但保留设置、账号状态与 managed profiles；
- Proxy：none / system / manual；manual 只接受带显式端口且不含用户名、密码、path、query 或 fragment 的 HTTP(S) 地址。当前未引入安全凭据存储，因此不保存代理密码；
- Advanced：默认 max items、默认 comments、debug log level，以及只读 backend port；
- Environment Doctor 检测 Desktop version、Backend health、SQLite、数据目录及写权限、浏览器、MediaCrawler engine、开发版 Python/backend runtime、打包后 sidecar、端口、active crawler 和 known profiles；
- 生成可由用户保存的脱敏诊断报告。

### Architecture

`UI → TaskApiClient → localhost API → SettingsService → SQLite v7 application_settings/storage_roots` 是唯一设置链路。SettingsService 复用 RuntimeResolver、TaskService/ResultService roots、SQLite、浏览器检测和进程状态；手动代理映射到上游已有 static proxy CLI 参数。历史任务目录和结果文件继续以精确索引路径支持目录、预览和导出；递归清理只接受 `trusted=1` 且重新通过当前目录安全校验的根，不移动历史文件。诊断报告使用显式允许字段，不包含 Cookie、Bearer token、proxy URL/password、session credential、browser storage 或完整敏感 URL。

### Non-goals

- 云监控、Telemetry 平台或远程日志上传；
- 自动提交崩溃报告；
- 为尚不存在的部署模式增加配置。

### Acceptance Criteria

- 用户可在 Desktop 查看运行环境、浏览器、Backend、数据目录、端口冲突和 crawler runtime 状态；
- 设置重启后按定义恢复，非法目录、端口或代理输入有明确错误；
- 结果目录不能在未终结任务存在时切换；数据清理在任务/账号操作期间拒绝，并保留设置、账号状态和 managed profiles；
- Environment Doctor 可生成经过自动化敏感字段检查的安全诊断报告。

Phase 11 已完成并通过：SQLite schema v4 migration、认证 Settings/Diagnostics API、React Settings/Environment Doctor、非法目录/权限/代理校验、诊断 allowlist 测试，以及真实 Tauri 设置页、报告生成和正常关闭清理。Phase 12.2 已产出独立 Backend executable 原型；Tauri 仍未连接该产物，因此开发模式 `SIDECAR_PLACEHOLDER` 仍是预期 warning。

## 11. Phase 12 — Production Packaging

### Goal

将当前依赖仓库 `.venv` 和相邻 `MediaCrawler-main` 的开发版链路变成可安装的 Windows 本地桌面产品；最终用户不需要 Python、uv、Node、npm、Rust、Cargo 或 Visual Studio Build Tools。

### Scope

- 将 Python Backend 打成 self-contained sidecar；Phase 12.2 已验证 PyInstaller onedir 原型；
- 将已审计的 MediaCrawler Python code、runtime dependencies、platform configs 和批准的 upstream compatibility patches 纳入构建输入，用户无需另行下载上游仓库；
- Tauri 负责 Desktop executable、sidecar 生命周期、bundle resources、应用元数据和 Windows installer；
- 优先复用系统 Chrome / Edge，不默认捆绑体积巨大的 Playwright Chromium；
- 移除 `E:\crawl`、`.venv` 和 sibling repository 等开发绝对路径假设，统一使用 bundle resource resolution；
- 将 `app.db`、tasks、logs、exports 和 browser profiles 放到符合 Windows/Tauri 规范的用户数据目录，目标为 `%LOCALAPPDATA%\MediaCrawler Desktop\` 或等价路径，禁止写入 Program Files；
- 验证安装、启动、升级和卸载；卸载默认不误删用户采集数据，具体保留策略在本阶段确定；
- 构建前校验全部批准补丁文件哈希，阻止打包未经审计的 upstream。

### Architecture

`Tauri Desktop → bundled backend sidecar → bundled audited MediaCrawler runtime → system Chrome/Edge → local user-data SQLite/files`。Tauri 解析 sidecar 和资源位置、传递会话令牌并保持现有正常关闭/强制清理边界；构建流水线固定上游输入和哈希。所有组件继续只在本机运行。

### Non-goals

- 云部署、Docker server、Render、Cloudflare server、PostgreSQL 或远程 worker；
- 默认捆绑 Playwright Chromium；
- 在 Packaging 阶段引入新的产品大功能。

### Acceptance Criteria

- 在没有开发工具链的 Windows 环境完成安装和首次启动，Backend 自动 readiness，SQLite 与用户数据目录正常；
- XHS 与 Bilibili Task、Account Center 和 Result Center 可运行，关闭后 Desktop/backend/crawler/owned browser 无残留且端口释放；
- 安装、升级、卸载及用户数据保留策略通过验证；bundle 不含开发绝对路径或未审计 upstream。

Phase 12.1 只读审计和 Phase 12.2 sidecar prototype 已完成。Phase 12.3 已将 PyInstaller 6.22.2 onedir sidecar、embedded crawler runtime 与 engine resources 接入 Tauri `externalBin` / `resources`，将生产 SQLite/tasks/logs/exports/browser profiles/results 切到 `app_local_data_dir`，并保留 session token、readiness、graceful shutdown 和 PID ownership cleanup。无开发工具 PATH 的 portable release 已通过 Backend health、AppLocalData 初始化、窗口关闭、owned backend 清理和 8765 释放；独立 executable smoke 已通过 auth、WebSocket、任务落库、packaged diagnostics 和 shutdown。HTTP API、WebSocket、TaskService、PlatformAdapter、Result Center、Account Center 和 upstream 均未修改；Phase 12.3 当时没有生成 installer，installer 工作由以下 Phase 12.4 记录。

### Phase 12.4 — Installer Verification

状态：**PASS**（2026-08-25）。

- Installer：Tauri 官方 NSIS x64、`currentUser`、默认 `downloadBootstrapper`；没有 MSI。`0.1.0` setup 构建、两次静默安装、LocalAppData 安装位置、首次启动、桌面/开始菜单快捷方式、重新安装和两次卸载均通过；卸载默认保留 AppLocalData。
- Clean Windows：Windows Sandbox 提供 Windows 11 企业版 `10.0.26100` x64 全新实例；Python、uv、Node/npm、Rust/Cargo、Git、Visual Studio Build Tools 的命令与已安装产品匹配均为 0。同一 SHA256 `EB24D5363D1E0FA68653173CA8A5D8693807777C71C4FE3CE3191FC31916184D` installer 静默安装 exit 0，Desktop 首次启动、backend sidecar readiness、AppLocalData 初始化与 Environment Doctor `PACKAGED` / `SIDECAR_READY` / `ENGINE_OK` 通过。为排除旧完成标记复用，在删除 host-side `done.flag` 后又以第三个全新 Sandbox 独立复验并 PASS。
- Real Result Center：安装版 XHS 应用专用 session 真实重新登录并验证为 `logged_in`；安装版创建真实 Search 任务 `task_5b5de0e3ce084503ad6ed1216d8e811a`，状态 `completed`、exit 0，Result Center 为 `available`、1 条 content 结果。API preview 返回 1 条，安装版 WebView 结果中心显示目标任务、可用状态、1 行 preview 与“原始记录（已脱敏）”详情抽屉。
- Export：JSONL API export 与安装版 UI export 均成功，各为 1 条；文件位于 AppLocalData `data/tasks/<task-id>/exports/`。preview 与导出递归检查未发现未脱敏的 Cookie、Authorization、password、token、session 或 URL credential。
- Security：安装树 2764 文件和构建 payload denylist 扫描均为 0；未发现 Cookie/profile、数据库、任务、结果、日志、测试结果或凭据文件。安装目录运行前后零变化；AppLocalData 在卸载前后文件数、字节数与整树 SHA256 一致。installer 未签名，只允许本机验证，不视为可公开分发产物。
- Cleanup：安装版 UI 正常关闭 exit 0；Desktop/backend/crawler/owned browser 均为 0，8765 释放；独立 Edge 验证进程在应用关闭后仍存活，记录证据后仅关闭该验证器自行创建的 Edge 实例。
- Git：`27dcedb build: add Windows NSIS installer verification`。

Phase 12.4 两个 blocker 均已关闭，验收为 PASS。其后直接进入 Phase 13 Multi Platform Completion；传统 Release Gate 不作为独立产品阶段，不拆分 V1/V2。

## 12. Phase 13 — Multi Platform Completion

状态：**PASS**（2026-08-26）。

### Goal

在不推翻现有架构的前提下，将产品从 XHS + Bilibili 扩展为 XHS、Bilibili、Douyin、Kuaishou、Weibo、Tieba、Zhihu 七平台统一采集平台。本阶段只完成多平台采集基础，不实现任何 AI、Model Adapter、Agent 或报告功能。

### Architecture

```text
Desktop → API → TaskService → Scheduler → CrawlerGateway → PlatformAdapter
                                                               ↓
                                                        Platform Registry
                                                               ↓
                           XHS / Bilibili / Douyin / Kuaishou / Weibo / Tieba / Zhihu
                                                               ↓
                                          Account Center / Result Center
```

`backend/platforms.py` 是唯一平台能力权威。每个 `PlatformAdapter` 提供 `capabilities()`、`validate_request()`、`create_task()`、`build_command()`、`parse_result()` 与 `normalize_result()`；TaskService、CrawlerGateway、ResultService 和 Desktop 页面不增加平台分支。任务继续使用既有 `pending → queued → starting → waiting_login → running → completed|failed|cancelled` 状态机。

### Platform Matrix

| Platform | Search | Detail | Creator | Comments | SubComments | Media | Real Search |
| --- | --- | --- | --- | --- | --- | --- | --- |
| XHS (`xhs`) | supported | supported | supported | supported | supported | unsupported | PASS / 3 records |
| Bilibili (`bili`) | supported | supported | unsupported | supported | supported | unsupported | PASS / 18 records |
| Douyin (`dy`) | supported | supported | unsupported | supported | supported | unsupported | PASS / 13 records |
| Kuaishou (`ks`) | supported | supported | unsupported | supported | supported | unsupported | PASS / 20 records |
| Weibo (`wb`) | supported | supported | unsupported | supported | supported | unsupported | PASS / 15 records |
| Tieba (`tieba`) | supported | supported | supported | supported | supported | unsupported | PASS / 10 records |
| Zhihu (`zhihu`) | supported | supported | unsupported | supported | supported | unsupported | PASS / 18 records |

不支持的 crawler/login/comment 组合在 API 边界返回 `UNSUPPORTED_CAPABILITY`；不根据上游存在但未满足产品数量边界的入口伪造支持。Media 下载仍是上游 config-only 能力，不进入当前产品接口。

### Verification

- 七个平台均通过真实 Search：平台登录或已管理 session 复用、TaskService/Scheduler 执行、`completed`、Result Center `available`、preview 与 JSONL export；统一记录字段 `id/platform/dataset/author/content/timestamp/metrics/source_url/raw_sanitized` 均存在。
- XHS、Weibo、Tieba 完成第二次任务免重新扫码的 session 复用；其余平台在真实任务中直接复用 Account Center/managed profile。Account 状态只保存非敏感状态，不保存明文 Cookie。
- 七个平台的 preview、export 与任务日志重读均未发现未脱敏 Cookie、Authorization、password、token、session、sign/signature 或 URL credential。
- Desktop 关闭后 backend、crawler 与 owned browser 均为 0，8765/9222 释放；清理只按产品进程路径和 managed profile 定位，不影响其他浏览器。
- 必要 upstream 例外为 `TIEBA_SEARCH_001`（搜索请求不附加会令真实返回退化的签名参数）、`ZHIHU_LOG_001`（大型响应改为计数日志，避免 stdout 单行超过异步读取上限）与后续 `KUAISHOU_GRAPHQL_001`（模块相对资源定位）；文件、风险、哈希和回归检查见 `docs/UPSTREAM_PATCHES.md`。

### Limitations

- 本阶段真实验收范围是七平台 Search；Detail、Creator、Comments 与 SubComments 只按平台矩阵暴露已有且经过契约测试的能力，没有伪造额外真实 smoke。
- 上游平台页面/API/风控变化仍可能要求重新登录或导致采集失败；产品不绕过验证码、风控或访问控制。
- 当前仍只允许一个 crawler 进程；Excel 仍只做结果文件元数据，不提供 workbook record preview。

Phase 13 保持 `TaskService`、`Scheduler`、`CrawlerGateway`、`PlatformAdapter`、`Result Center` 与 `Account Center` 原有边界。Phase AI-1 Model Adapter 已在这些边界之外独立完成；下一步只进入 AI-2 Tool Registry，不提前实现 AI-3 或 AI-4。

### Security & Build Hardening Review Fix（2026-09-02）

- P1-1 FIXED：`is_sensitive_key`、`redact_url`、`redact_text` 与 `sanitize_recursive` 成为日志、Result preview、`raw_sanitized` 及 JSON/JSONL/CSV 导出的统一脱敏边界；`sessionid/session_id/cookies/access_token/refresh_token/stoken/ptoken/api_key` 等普通文本、URL、嵌套对象和列表明文命中均为 0。
- P1-2 FIXED：schema v7 分离 historical roots 与 trusted deletion roots；filesystem/drive/UNC/Home 根、`..`、畸形路径、历史推导根及 symlink/junction 逃逸均拒绝，clear target 必须 canonical 且位于当前可信根内。失败返回稳定错误并保留 SQLite 未完成状态。
- P1-3 CLASSIFIED：上游完整套件为 `31 failed / 85 passed / 8 skipped`，其中外部 Redis 6、Windows `grep` 2、上游测试/实现契约不一致 23；`PRODUCT_INTRODUCED_REGRESSION=0`、`APPROVED_PATCH_REGRESSION=0`，详见 `docs/UPSTREAM_TEST_BASELINE.md`。
- P2-1 FIXED：Platform Registry 的 `result_formats` 是保存能力唯一权威；未声明的 `db/sqlite/mongodb/postgres` 在任务/API 边界返回 `UNSUPPORTED_CAPABILITY`。
- P2-2 FIXED：Backend、engine resource 与 portable staging 在构建前只对 repo 内显式 allowlist 目录做 canonical 校验、清空和重建；旧哨兵和已移除资源不会合并进入新产物。
- P2-3 FIXED：release sidecar 每次从 `packaging/uv.lock` 创建干净 `build/packaging-venv`，不再拼接产品或上游开发 `.venv`；schema v2 runtime manifest 记录 Python/PyInstaller、两棵源码树、锁文件、实际包版本、批准补丁与资源 SHA256，锁或资源不匹配即失败。
- P3 FIXED：crawler type 和 platform 切换都按 Registry 的当前 min/max clamp `maxItems`；合法旧值保留，过小/过大值自动收敛。

验证基线：Final Pre-AI Review 的 Product Python `135 passed / 4 skipped`；Frontend `28 passed` 且 production build PASS（仅既有 bundle-size warning）；Rust fmt/check PASS、tests `3 passed`；approved upstream focused tests PASS；clean sidecar/portable staging、runtime manifest 确定性与 packaged resource tests PASS。上游完整套件仍保留并复核 `31 failed / 85 passed / 8 skipped` 分类，产品回归与批准补丁回归均为 0。本轮未运行真实平台、installer 安装或 clean Windows 复验，不改变 Phase 12.4/13 已有真实验收，也未实现任何 AI 能力。

### Final Pre-AI Review（2026-09-03）

进入 AI-1 前的最终审查已关闭可复现问题：统一脱敏覆盖数组式/camelCase 敏感键、tuple 与异常文本；Result Center 只发现和读取可信结果根内的 canonical 文件；设置拒绝 repo、上游、AppData 父目录和系统目录作为 owned root，删除前重新解析并拒绝 link escape；schema v5 历史脏路径不再阻断迁移；进程终止只使用启动时捕获的进程身份；直接 API 拒绝超长、NUL 与未知字段；XHS/Tieba Creator 结果声明与适配器一致；终态任务在结果归档短暂延迟时有限重试。未新增依赖、平台分支或 AI 实现。

## 13. Long Term AI Agent Architecture（AI-1 已实现，其余仅设计）

### Goal

AI Agent 是数据采集与分析任务的大脑，而不是单独的数据分析 API。最终用户只需提交自然语言需求，例如“分析最近三个月新能源汽车市场舆情”，Agent 负责理解需求、分解目标、选择平台、生成采集计划、调用受控采集工具、等待结果、分析数据并生成可追溯报告。

Phase 13 已 PASS；七个平台均已进入当前产品支持范围。Phase AI-1 已 PASS，下一步按本章既定边界进入 AI-2 Tool Registry，现有采集行为保持不变。

### Architecture

```text
User Request
     ↓
AI Agent Gateway (AgentService)
     ├───────────────┐
     ↓               ↓
Task Planner     Report Planner
     ↓               │
Multi Platform       │
Orchestrator          │
     ↓               │
TaskService → Scheduler
     ↓
CrawlerGateway
     ↓
PlatformAdapter / Platform Registry
     ├── XHS
     ├── Bilibili
     ├── Douyin
     ├── Kuaishou
     ├── Weibo
     ├── Tieba
     └── Zhihu
     ↓
Result Center ────────┘
     ↓
AI Analysis / Report Generator
```

未来权威任务调用链为 `User → AgentService → Task Planner → TaskService → CrawlerGateway → PlatformAdapter`。Multi Platform Orchestrator 负责把跨平台计划协调为对 TaskService 的调用，不替代或绕过该链路。Agent 层只编排现有能力；`TaskService`、`Scheduler`、`CrawlerGateway`、`PlatformAdapter` 与 `Result Center` 的职责和现有契约保持不变。

### Components

#### AI Agent Gateway / AgentService

接收用户自然语言需求，创建 Agent Task，协调 Agent Runtime、Task Planner 与 Report Planner，并向用户提供统一的任务状态。它不直接执行采集、查询数据库或生成 shell 命令。

#### Model Adapter

Model Adapter 是 Agent Runtime 连接外部模型服务的唯一边界，统一模型调用、超时、取消、流式响应、能力与错误映射。长期支持目标：

- OpenAI Compatible API；
- Qwen API；
- DeepSeek API；
- Claude API；
- Gemini API；
- Custom Endpoint。

本产品不部署或管理模型运行时；Custom Endpoint 只表示用户配置的兼容服务端点，不扩大本产品的本地运行职责。

Phase AI-1 已在 `backend/model_adapter.py` 实现文本模型边界：OpenAI、Qwen、DeepSeek 与 Custom Endpoint 使用 OpenAI-compatible Chat Completions，Claude 使用 Messages API，Gemini 使用 Generate Content API；统一普通/流式响应、总超时、取消传播、token usage 与稳定错误码。API key 只保存在调用方内存并通过对应认证 header 发送，配置 repr、校验错误与模型错误不回显输入、凭据、底层异常或远端响应体；携带 key 的 HTTP endpoint 仅允许 loopback。流式连接在正常结束、`[DONE]`、错误、超时和取消时关闭。当前没有 Model API 路由、设置持久化或 UI，也不支持 tools、embeddings、multimodal、重试或供应商 SDK。

#### Agent Runtime

模型负责 reasoning、planning 和 tool calling。Agent Runtime 维护受限的推理/工具调用循环，但不持有操作系统、crawler、数据库或 shell 能力；所有业务动作必须经过 Tool Registry。

#### Tool Registry

Agent 只能调用以下受控工具：

```text
platform_search()
platform_detail()
platform_comments()
query_results()
analyze_dataset()
generate_report()
```

`platform_*` 工具把已校验的计划交给 Multi Platform Orchestrator，并继续通过 `TaskService → CrawlerGateway → PlatformAdapter` 执行；`query_results()` 只通过 Result Center 查询任务归属的数据；分析和报告工具只处理明确选择、带来源的数据集。Tool Registry 不向模型暴露 crawler 对象、数据库连接、文件系统或进程执行能力。

#### Task Planner / Multi Platform Orchestrator

Task Planner 将用户目标拆成平台、时间范围、采集类型、关键词/内容目标、数量边界与依赖关系明确的计划。Multi Platform Orchestrator 把计划步骤转换为现有 TaskService 可接受的任务，并复用 Scheduler 的状态、FIFO、停止与恢复语义，不建立第二套任务系统。

#### Report Planner / AI Analysis / Report Generator

Report Planner 根据用户目标和 Result Center 中实际可用的数据定义分析问题、证据范围与报告结构。分析与报告产物是带来源的派生数据，不覆盖采集原始结果；缺失平台、失败任务或数据不足必须在报告中显式呈现。

#### Database Reservations

只预留以下未来表，不在本阶段创建 schema 或 migration：

```text
agent_tasks
- id
- user_prompt
- generated_plan
- status
- created_at

analysis_reports
- id
- agent_task_id
- model
- content
- sources
- created_at
```

`analysis_reports.agent_task_id` 关联 Agent Task；`sources` 保存报告所依据的 Result Center 数据来源。具体类型、索引、状态机和迁移只在获批实施阶段根据真实用例确定。

#### Platform Registry

Platform Registry 当前支持 XHS、Bilibili、Douyin、Kuaishou、Weibo、Tieba、Zhihu；七个平台均已完成 Adapter、Task、真实 Search、Result Center preview/export 和清理验证。AI 层未来只读取该注册表，不维护第二份平台清单。

### Non-goals

- 在 Phase AI-1 提前实现 AgentService、Agent Runtime、Tool Registry、Planner、分析或报告功能；
- 本地模型权重管理、GPU 管理、模型训练、模型文件导入或模型部署；
- 对 `../MediaCrawler-main/` 做未记录、非必要或扩大行为面的修改；
- 改变 CrawlerGateway、PlatformAdapter、Result Center、TaskService 或 Scheduler 的现有契约；
- 为尚未验证的新平台提前创建 Adapter、分支或空实现；

### Security Boundary

- AI 只能通过 Tool Registry 的六个 allowlisted 工具执行业务动作，不能直接调用 crawler、修改数据库、执行 shell 或访问任意文件；
- Tool Registry 在调用既有服务前负责输入 schema、平台能力、数量/时间范围、任务归属与权限校验；
- 外部模型只接收完成当前明确任务所需的最小、脱敏数据；Cookie、Bearer token、session credential、代理凭据、browser profile 和原始敏感 URL 不得发送给模型；
- Model Adapter 管理模型端点与凭据边界，凭据不得进入 Agent Task、分析报告、普通日志或导出；
- 每次工具调用、计划版本、结果来源和模型标识必须可追溯；模型输出不作为原始数据事实来源，也不能绕过 Result Center 写回采集数据。

### Future Phases

1. Phase AI-1 — Model Adapter（已完成）：仅通过 API 支持 OpenAI Compatible API、Qwen API、DeepSeek API、Claude API、Gemini API 与 Custom Endpoint；不管理权重、不训练模型、不部署 GPU、不保存模型文件。
2. Phase AI-2 — Tool Registry：只开放 `platform_search()`、`platform_detail()`、`platform_comments()`、`query_results()`、`analyze_dataset()`、`generate_report()`；禁止 AI 直接调用 crawler、修改数据库、执行 shell 或访问任意文件。
3. Phase AI-3 — Agent Task：把自然语言需求转换为分析目标、平台选择、采集计划与参数，再调用现有 TaskService。
4. Phase AI-4 — Report Generator：基于 Result Center 数据生成数据摘要、趋势分析、情绪分析、来源引用与报告文件。

各阶段继续保持 TaskService、CrawlerGateway、PlatformAdapter 和 Result Center 不可被 AI 绕过。AI-1 没有创建 AI-2 至 AI-4 的占位代码；下一步只进入 AI-2 Tool Registry。

## 14. 设计变更规则

实现与本文不一致时，不静默偏离：在同一变更中更新本文件，并在 `HANDOFF.md` 记录当前阶段和未决事项。未进入当前阶段的目录和抽象不提前创建。
