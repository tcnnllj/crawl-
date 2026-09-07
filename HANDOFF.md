# MediaCrawler Desktop — Local AI Agent-powered Multi-platform Data Acquisition and Analysis Platform 接手文档

> 给新对话：先读本文件，再读 `SDD.md`；不要把目标设计误认为已经实现。`../MediaCrawler-main/` 当前是 upstream + 已批准 `XHS_BROWSER_001`、`TIEBA_SEARCH_001`、`ZHIHU_LOG_001`、`KUAISHOU_GRAPHQL_001` 最小补丁；后续不得无明确理由继续修改。
>
> 最后更新：2026-09-07

## 新对话快速接手

```text
WORKSPACE: E:\crawl\MediaCrawler-Desktop
BRANCH: main
RELEASE_VERSION: 1.0.0
RELEASE_ARTIFACT: MediaCrawler Desktop_1.0.0_x64-setup.exe (130793188 bytes)
RELEASE_SHA256: 2765D0653DA2AB1D30B5C2091D263823DF76ED69A220B21252099E94BBB55DCF
RELEASE_SIGNATURE: NotSigned
RELEASE_REPOSITORY: https://github.com/tcnnllj/crawl-
PHASE_8_PRODUCT_COMMIT: b7a7f32 feat: add task result center
PHASE_9_PRODUCT_COMMIT: 047fb52 feat: add multi-platform crawler support
PHASE_10_PRODUCT_COMMIT: afde3ab feat: add platform account center
PHASE_11_PRODUCT_COMMIT: bde0a0d feat: add local settings and diagnostics
PHASE_12_2_PRODUCT_COMMIT: bf8e664 feat: add backend sidecar prototype
PHASE_12_3_IMPLEMENTATION_COMMIT: 68304d6 feat: integrate packaged backend runtime
PHASE_12_4_IMPLEMENTATION_COMMIT: 27dcedb build: add Windows NSIS installer verification
CURRENT_PHASE: Phase AI-1 — Model Adapter COMPLETE
PHASE_12_4_STATUS: PASS
PHASE_13_STATUS: PASS
CURRENT_HOTFIX: 2026-09-07 Phase AI-1 Final Review findings fixed; product regression PASS
FINAL_PRE_AI_REVIEW: PASS
AI_READY: YES
AI_1_STATUS: PASS
NEXT_PHASE: Phase AI-2 — Tool Registry
PHASE_9_STARTED: YES — COMPLETE
PHASE_10_STARTED: YES — COMPLETE
PHASE_11_STARTED: YES — COMPLETE
ROADMAP: Phase 12.1 Audit COMPLETE → Phase 12.2 Sidecar Prototype COMPLETE → Phase 12.3 Resource/Data COMPLETE → Phase 12.4 Installer Verification PASS → Phase 13 Multi Platform Completion PASS → Phase AI-1 PASS → Phase AI-2 NEXT
NO_CLOUD_DEPLOYMENT_REQUIRED: YES
LONG_TERM_POSITIONING: Local AI Agent-powered Multi-platform Data Acquisition and Analysis Platform
ARCHITECTURE_STATUS: Architecture Updated
AI_AGENT_ARCHITECTURE: APPROVED FOR PHASED IMPLEMENTATION — AI-1 PASS / AI-2 NEXT
MODEL_ADAPTER_TARGETS: OpenAI Compatible API, Qwen API, DeepSeek API, Claude API, Gemini API, Custom Endpoint
PLATFORM_TARGETS: xhs, bili, dy, ks, wb, tieba, zhihu
REAL_VERIFIED_PLATFORMS: xhs, bili, dy, ks, wb, tieba, zhihu
REAL_VERIFIED: Phase 12.4 clean install/result PASS; Phase 13 all seven real Search/task/result/preview/JSONL export/session/redaction/cleanup PASS
CAPABILITY_REGISTRY: backend/platforms.py; authenticated GET /api/platforms
RESULT_NORMALIZATION: adapter-owned dataset aliases, directories and normalized fields
UPSTREAM: E:\crawl\MediaCrawler-main（XHS_BROWSER_001 + TIEBA_SEARCH_001 + ZHIHU_LOG_001 + KUAISHOU_GRAPHQL_001 approved patched；无新理由不得修改）
```

新对话按以下顺序接手：

1. 完整读取本文件和 `SDD.md`；结果实现细节再读 `docs/RESULT_CENTER.md`；
2. 执行 `git status`、`git branch --show-current`、`git log -5 --oneline`，保护已有修改；
3. 不重做 Phase 0–13 已通过项，不把上游运行输出误判为产品源码；
4. Phase AI-1 已 PASS；下一步只做 Phase AI-2 Tool Registry，不提前实现 Agent Task、Planner 或 Report Generator；
5. 合适的阶段节点更新本文件；每次交付前运行与改动匹配的测试，并记录真实结果；
6. 不在代码、文档、日志或回复中暴露 Cookie、token、真实采集内容或浏览器 Profile 数据。

Phase 12.4 安装基线保持 PASS。Phase 13 在现有 Platform Registry、TaskService、Scheduler、CrawlerGateway、Account Center 与 Result Center 上完成七平台统一接入；XHS、Bilibili、Douyin、Kuaishou、Weibo、Tieba、Zhihu 的真实 Search、preview、JSONL export、session 复用、递归脱敏和关闭清理均 PASS。

## 当前目标

长期定位为 Local AI Agent-powered Multi-platform Data Acquisition and Analysis Platform。AI Agent 的长期角色是数据采集与分析任务的大脑，通过受控工具规划采集、等待结果并生成报告。现有 `TaskService`、`Scheduler`、`CrawlerGateway`、`PlatformAdapter`、`Result Center` 黑箱边界保持不变。Phase AI-1 Model Adapter 已 PASS，下一步进入 Phase AI-2 Tool Registry；不拆分 V1/V2。

## 当前真实状态

- `PHASE_12_4_STATUS: PASS`；clean Windows、安装版真实 Result Center preview/export 与清理证据齐全；
- `PHASE_13_STATUS: PASS`；七平台注册、统一 Adapter 接口、Task/Account/Result 链路、真实 Search、preview/export、脱敏与清理证据齐全；
- 产品仓库已实现 Phase 1 CLI Contract：`backend/contract.py` 提供 `CrawlerRequest`、确定性命令构建和 Cookie 脱敏；
- `tests/test_contract.py` 覆盖 search/detail/creator、布尔值、数量边界、组合校验和 Cookie 脱敏；
- Phase 2 已实现 `ProcessManager`、`CrawlerGateway`、`MediaCrawlerCliEngine`、`RuntimeResolver`、stdout/stderr 独立捕获、有界脱敏日志和 Windows 进程树清理；
- Phase 3 已实现 `CrawlerTask`、集中状态转换、`SQLiteTaskRepository`、`TaskScheduler`、`TaskService`、启动恢复、任务快照和脱敏日志落盘；
- Phase 4 已实现产品 FastAPI composition root、任务 HTTP API、本地令牌认证、统一错误响应、脱敏日志读取和有界 WebSocket 事件；
- Phase 5 已实现 Tauri 2 + React + TypeScript + Vite + Ant Design 桌面骨架、HashRouter、全部主要页面，以及 Mock `TaskApiClient` 任务生命周期；
- Phase 6 已实现 Rust Backend 子进程生命周期、会话令牌、readiness、真实 `HttpTaskApiClient`、WebSocket 重连、关闭清理和断线重试 UI；
- Phase 7 已实现 XHS 安全默认表单、QR `WAITING_LOGIN` best-effort 状态、集中错误映射、输出证据、XHS URL/响应 token 脱敏及 Desktop 中文错误 UX；
- Phase 8 已实现 `TaskResult`、`ResultService`、SQLite 结果索引、JSONL/JSON/CSV 读取、Excel 元数据、脱敏预览/导出和 Desktop Result Center；
- Phase 9 已实现 `PlatformDefinition`、`PlatformAdapter`、平台注册表、认证 `GET /api/platforms`、按能力动态表单、通用 runtime/error mapper 及平台结果归一化；
- Phase 13 已将注册表扩展为 `xhs/bili/dy/ks/wb/tieba/zhihu`，Adapter 统一提供 capabilities/validation/task/command/result parsing/normalization，未在 TaskService、CrawlerGateway、Result Center 或 UI 增加平台分支；
- Phase 10 已实现 `AccountStatus`、`PlatformSession`、`AccountService`、SQLite v3、认证 account API、真实 Accounts 页面和安全 managed profile 清理；
- Phase 11 已实现 `SettingsService`、认证 settings/diagnostics API、General/Browser/Data/Proxy/Advanced 页面、Environment Doctor 与 allowlisted report；当前 schema v7 明确区分历史读取根与可信删除根；
- Long Term AI Agent Architecture 已在 SDD 定义 AgentService、Planner、受控 Tool Registry、Multi Platform Orchestrator、Model Adapter 和报告链路；AI-1 已实现 `backend/model_adapter.py`，当前仍没有 Agent API、Tool Registry、Agent Task、数据表或 AI UI；
- 上游只保留四组已记录最小补丁：`XHS_BROWSER_001`（browser ownership/count）、`TIEBA_SEARCH_001`（Search 签名开关）、`ZHIHU_LOG_001`（大型响应改为计数日志）、`KUAISHOU_GRAPHQL_001`（模块相对 GraphQL 资源）；未新增依赖；
- 产品接口：平台能力、账号 session、任务控制/事件、`/api/results`、任务结果/记录/导出/打开目录，以及宿主专用的认证 `shutdown`；
- 上游本体自带的 `/api/crawler/*` 仅是只读参考，不属于产品调用链；
- CLI 的真实参数定义位于 `../MediaCrawler-main/cmd_arg/arg.py`；
- Tauri release 通过 `resource_dir` 启动 externalBin sidecar，通过 `app_local_data_dir/data` 保存用户数据；Tauri dev 仍使用动态发现的产品 Python/uv/sibling engine，普通 Vite 浏览器开发和单元测试默认使用 Mock；
- 产品 Git 仓库位于 `E:\crawl\MediaCrawler-Desktop`；上游补丁文件和 SHA256 见 `docs/UPSTREAM_PATCHES.md`。

## 已确定决策

- Windows 本地产品当前支持小红书、哔哩哔哩、抖音、快手、微博、百度贴吧、知乎；
- 同时只运行一个采集进程；
- UI 不接触 CLI 参数；平台 core 仅允许已批准并记录的最小兼容补丁；
- 新平台必须通过 `PlatformAdapter` 扩展；替换爬虫引擎必须在 `CrawlerGateway` 后通过 Crawler Engine Adapter 完成；
- Agent Runtime 的模型调用未来必须经过 `Model Adapter`，支持 OpenAI Compatible API、Qwen API、DeepSeek API、Claude API、Gemini API 与 Custom Endpoint；
- AI 业务动作未来必须经过 Tool Registry，不能直接调用 crawler、修改数据库或执行 shell；
- 不管理本地模型权重、GPU、模型训练、模型文件导入或模型部署；Phase AI-1 只调用外部 API；
- 相同请求生成确定的参数数组；
- SQLite v7 保存任务、结果索引、非敏感账号状态、非敏感应用设置、采集结果目录与历史根信任标记；历史推导根默认不可递归删除，每个任务使用独立任务/日志/导出目录；
- 不可靠的进度只显示计数，不显示伪百分比；
- 原始日志与用户日志分层，Cookie/凭据必须脱敏；
- 商业用途受仓库许可证限制，商业化前必须完成授权审查。
- 原始结果文件继续由上游负责；SQLite 的结果表只保存任务结果索引和同日文件内的增量记录区间；
- 所有结果预览和导出在 API/落盘边界脱敏，目录操作只接受仓库已索引的允许路径。
- production immutable resources 为 `backend.exe`、`_internal`、engine license/JS/manifest；SQLite、tasks、exports、logs、browser profiles 与 results 只写 Tauri AppLocalData。

## 下一步（只做这一项）

Phase AI-2 — Tool Registry：只实现 SDD 已批准的 allowlisted 业务工具边界；所有采集动作继续进入现有 TaskService，结果查询继续进入 Result Center。不得提前实现 Agent Task、自然语言 Planner 或 Report Generator。

## 已批准路线

- Phase 10 — Account Center / Login Management：本地平台 session 状态、QR 登录/重新登录/验证、Task session 复用和安全凭据边界；不是 Desktop 用户账号系统。
- Phase 11 — Settings / Diagnostics：General、Browser、Data、Proxy、Advanced 本地设置和脱敏 Environment Doctor。
- Phase 12 — Production Packaging：self-contained Backend sidecar、审计后的 MediaCrawler runtime、Tauri Windows installer 和用户数据目录迁移。
- 传统 Release Gate 不作为当前下一阶段；既有发布检查项只在实际发布时复用，不阻塞 AI 方向，也不拆分 V1/V2。
- Phase AI-1 — Model Adapter；Phase AI-2 — Tool Registry；Phase AI-3 — Agent Task；Phase AI-4 — Report Generator。

当前阶段继续使用 `Windows Desktop → Local FastAPI → Local SQLite → CrawlerGateway → MediaCrawler`；No cloud deployment required，不部署产品服务器、云数据库或远程 Backend。Phase AI-1 只增加外部模型 API 适配边界，不改变本地采集架构。

## Long Term AI Agent Architecture

### Goal

用户提交自然语言需求后，AI Agent 负责理解需求、分解分析目标、选择平台、生成采集计划、调用受控采集工具、等待结果、分析数据并生成带来源的报告。Phase 13 与 Phase AI-1 已 PASS，下一步为 AI-2 Tool Registry，不改变现有七平台采集行为。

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
CrawlerGateway → PlatformAdapter / Platform Registry
     ↓
Result Center ────────┘
     ↓
AI Analysis / Report Generator
```

未来权威任务调用链是 `User → AgentService → Task Planner → TaskService → CrawlerGateway → PlatformAdapter`。Multi Platform Orchestrator 只把跨平台计划协调为对 TaskService 的调用；现有 TaskService、Scheduler、CrawlerGateway、PlatformAdapter 和 Result Center 均保留。

### Components

- Model Adapter：连接 OpenAI Compatible API、Qwen API、DeepSeek API、Claude API、Gemini API 或 Custom Endpoint；不负责模型部署；
- Agent Runtime：让模型执行 reasoning、planning 和 tool calling，但不授予操作系统能力；
- Tool Registry：唯一允许的工具为 `platform_search()`、`platform_detail()`、`platform_comments()`、`query_results()`、`analyze_dataset()`、`generate_report()`；
- Task Planner / Multi Platform Orchestrator：把计划转换为现有 TaskService 任务，不建立第二套任务系统；
- Report Planner / AI Analysis / Report Generator：只使用 Result Center 中明确归属的数据，生成带来源的派生报告；
- Platform Registry：XHS、Bilibili、Douyin、Kuaishou、Weibo、Tieba、Zhihu 当前均已真实验证并受同一注册表管理。

数据库只预留设计，不创建 schema 或 migration：

```text
agent_tasks: id, user_prompt, generated_plan, status, created_at
analysis_reports: id, agent_task_id, model, content, sources, created_at
```

### Non-goals

- 在 Phase AI-1 提前实现 AgentService、Agent Runtime、Tool Registry、Planner、分析、报告或新平台；
- 本地模型权重管理、GPU 管理、模型训练、模型文件导入或模型部署；
- 修改 `../MediaCrawler-main/` 或改变 CrawlerGateway、PlatformAdapter、Result Center；
- 改写或绕过 Phase 13 已验证的采集链路。

### Security Boundary

AI 只能通过六个 allowlisted 工具行动，不能直接调用 crawler、修改数据库、执行 shell 或访问任意文件。Tool Registry 负责输入、平台能力、范围和任务归属校验；外部模型只接收完成明确任务所需的最小脱敏数据。模型凭据、Cookie、token、session credential、proxy credential 与 browser profile 不得进入 Agent Task、报告、普通日志或导出；计划、工具调用、模型与来源必须可追溯。

### Future Phases

按既定顺序推进：AI-1 Model Adapter（PASS）→ AI-2 Tool Registry → AI-3 Agent Task → AI-4 Report Generator。下一步只实现 AI-2；其余阶段不得提前创建占位代码。AI 必须通过现有七平台注册表与 TaskService 调用采集能力。

```text
STATUS:
Phase AI-1 PASS

NEXT:
Phase AI-2 — Tool Registry
```

## 关键文件

```text
SDD.md                                                设计基线
HANDOFF.md                                            当前接手状态
backend/contract.py                                   产品请求校验、CLI 构建与日志脱敏
backend/model_adapter.py                              AI-1 外部模型 API、流式、超时与错误边界
backend/platforms.py                                  平台能力注册表、适配器、runtime/error 与结果归一化
backend/runtime.py                                    异步进程、日志、退出结果与进程树清理
backend/engine.py                                     Gateway 与单实例 CLI Engine
backend/account.py                                    Account 状态、SQLite repository 与 session 操作编排
backend/settings.py                                   SettingsService、目录/代理校验、Doctor 与 allowlisted report
backend/task.py                                       任务领域模型与合法状态转换
backend/task_repository.py                            SQLite schema v7 迁移、根信任标记与任务查询
backend/task_service.py                               Service、FIFO Scheduler、恢复与日志
backend/result.py                                     结果领域模型与稳定错误
backend/result_repository.py                          SQLite 结果索引
backend/result_service.py                             快照归属、格式读取、预览、导出与目录安全
backend/events.py                                     有界任务事件 broker
backend/api.py                                        FastAPI composition、HTTP/WS、本地认证
scripts/backend_sidecar.py                            frozen backend/crawler 双模式入口
scripts/build_backend_sidecar.ps1                     PyInstaller onedir、upstream hash gate 与 Tauri resource staging
scripts/build_tauri_portable.ps1                      无 installer 的 portable Tauri release 构建
scripts/smoke_tauri_portable.ps1                      无开发工具 PATH 的 health/AppLocalData/关闭清理 smoke
scripts/build_tauri_installer.ps1                     Tauri NSIS current-user installer 构建
scripts/smoke_tauri_installed.ps1                     安装版 Desktop health/AppLocalData/immutable resource/关闭 smoke
scripts/smoke_installed_backend_functional.ps1        安装版 Account/FIFO start-stop/Doctor/进程 smoke
scripts/smoke_tauri_uninstall.ps1                     静默卸载、快捷方式清理与 AppLocalData 整树保留 smoke
tests/test_contract.py                                Phase 1 测试
tests/test_model_adapter.py                           Phase AI-1 mocked provider/stream/security 测试
tests/test_runtime.py                                 Phase 2 生命周期测试
tests/test_smoke.py                                   真实 CLI help Gateway smoke
tests/test_tasks.py                                   Phase 3 持久化与生命周期测试
tests/test_xhs_runtime.py                             Phase 7 XHS 状态与错误映射测试
tests/test_api.py                                     Phase 4 API、认证、事件与 lifespan 测试
tests/test_results.py                                 Phase 8 归属、格式、迁移、安全与 API 测试
tests/test_accounts.py                                Phase 10 状态、API、互斥、持久化与清理安全测试
tests/test_settings.py                                Phase 11 持久化、认证、校验、权限与报告安全测试
tests/fixtures/fake_process.py                        可控测试子进程
docs/PROCESS_RUNTIME.md                               Phase 2 运行时说明
docs/TASK_RUNTIME.md                                  Phase 3 任务运行时说明
docs/API_CONTROL_PLANE.md                             Phase 4 本地控制面说明
docs/DESKTOP_ARCHITECTURE.md                          Phase 5 桌面架构与 Phase 6 接口边界
desktop/src/taskApi.tsx                               前端 TaskApiClient 与 Provider
desktop/src/mockTaskApi.ts                            Phase 5 内存任务客户端
desktop/src/httpTaskApi.ts                            Phase 6 HTTP/WebSocket TaskApiClient
desktop/src/desktopRuntime.tsx                        Backend 状态、Client 选择和错误/重试 UI
desktop/src/App.tsx                                   Tauri Desktop AppShell 与路由
desktop/src/pages.tsx                                 Dashboard、任务、Results、Accounts、Settings 与 Doctor
desktop/src-tauri/src/lib.rs                          Tauri Backend launcher、监控与关闭
tests/test_desktop_integration.py                     真实 Uvicorn 网络与持久化集成测试
docs/DESKTOP_BACKEND_INTEGRATION.md                   Phase 6 生命周期、安全与 sidecar 接缝
docs/XHS_VERTICAL_SLICE.md                            Phase 7 能力审计、补丁解析与真实 smoke
docs/UPSTREAM_PATCHES.md                              上游批准补丁、哈希与重放说明
docs/RESULT_CENTER.md                                 Phase 8 结果契约、限制与真实 smoke
docs/PLATFORMS.md                                     上游七平台审计与产品能力矩阵
docs/MULTI_PLATFORM.md                                Phase 9 平台架构、API 与扩展规则
docs/ACCOUNT_CENTER.md                                Phase 10 状态、API、安全与真实验证
pyproject.toml                                        Python 项目与测试配置
../MediaCrawler-main/api/main.py                         FastAPI 入口与环境检查（只读）
../MediaCrawler-main/api/routers/crawler.py              当前控制 API（只读）
../MediaCrawler-main/api/schemas/crawler.py              当前请求/状态模型（只读）
../MediaCrawler-main/api/services/crawler_manager.py     当前命令构建与进程管理（只读）
../MediaCrawler-main/cmd_arg/arg.py                      CLI 参数事实来源（XHS_BROWSER_001）
../MediaCrawler-main/tools/cdp_browser.py                CDP ownership cleanup（XHS_BROWSER_001）
../MediaCrawler-main/media_platform/xhs/core.py          Search count slicing（XHS_BROWSER_001）
../MediaCrawler-main/main.py                             MediaCrawler CLI 入口
../MediaCrawler-main/LICENSE                             使用限制
```

## 常用验证

产品仓库：

```powershell
uv run pytest -q
```

本地 API（令牌示例必须替换，且不得提交真实值）：

```powershell
$env:MEDIACRAWLER_API_TOKEN = "replace-with-a-random-local-token"
uv run python -m backend.api
```

默认监听 `127.0.0.1:8765`。HTTP 使用 Bearer token；WebSocket 以 `mediacrawler` 和 token 两个子协议值认证，不使用 query token。

Desktop 开发：

```powershell
Set-Location desktop
npm test
npm run build
npm run tauri dev
```

`npm run tauri dev` 自动启动并停止真实本地 Backend；`npm run dev` 默认使用 Mock。Phase 6 不启动真实平台 crawler。

Phase 12.3 production boundary（只生成 portable artifact，不生成 installer）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_tauri_portable.ps1
$env:MEDIACRAWLER_SIDECAR_EXE = (Resolve-Path dist\desktop\backend.exe).Path
uv run pytest tests\test_backend_sidecar.py -q
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\smoke_tauri_portable.ps1
```

`build_backend_sidecar.ps1` 构建前校验 `XHS_BROWSER_001` 六文件 SHA256；release runtime 不读取 Python、uv、Node、Rust、`.venv`、sibling repository 或 build-machine absolute path。

Phase 12.4 NSIS installer 构建与本机验收：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_tauri_installer.ps1
# 安装 setup 后：
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\smoke_tauri_installed.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\smoke_installed_backend_functional.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\smoke_tauri_uninstall.ps1
```

构建产物位于 `desktop/src-tauri/target/release/bundle/nsis/`。installer smoke 会写入本机 AppLocalData 测试任务，并验证卸载保留；运行前必须确认没有已有安装或占用 8765 的进程。以上本机脚本不能替代 clean Windows 证据。

需要验证本体时，从工作区进入其目录执行；默认只允许运行，新的修改需要明确批准：

```powershell
Set-Location ..\MediaCrawler-main
uv run python main.py --help
uv run pytest
uv run uvicorn api.main:app --port 8080
```

真实平台 smoke test 会打开浏览器并访问平台，除非用户明确要求，否则不要自动执行。

## 接手检查清单

1. 读取 `SDD.md`、本文件和将要修改的完整代码；
2. 查看工作区变更并保留用户已有修改；后续不得无新批准修改或向 `../MediaCrawler-main/` 新增文件；
3. 搜索所有调用方后再改共享函数；
4. 只实现“下一步”，不要提前创建完整目标目录树；
5. 完成后运行最小相关测试，并更新本文件的真实状态、下一步、验证结果和未决事项；
6. 不在文档、日志或回复中粘贴 Cookie、令牌、代理密码、浏览器 Profile 数据。

## 持续交付规则

- 在一个 Phase 完成、下一步改变、设计边界改变或出现重要阻塞时，同步更新本文件；不要为无实质变化的中间步骤刷写文档。
- 每次交付前必须运行与改动范围匹配的最小测试；未运行或失败时必须在本文件和交付说明中明确记录原因。

## 最近验证

- 2026-09-07：Phase AI-1 Final Review PASS。P1 关闭配置/请求校验错误可能通过结构化错误回显敏感输入，现统一为无异常链的 `MODEL_INVALID_CONFIG` / `MODEL_REQUEST_INVALID`；P2 关闭畸形 provider payload 漏出 `AttributeError`，统一为稳定 `MODEL_RESPONSE_INVALID`。API key 额外拒绝非 header-safe 字符；没有增加 provider SDK、架构层或 AI-2 占位代码。
- 2026-09-07：AI-1 mocked provider/security/lifecycle 测试 `45 passed`；Product Python `180 passed / 4 skipped`，仅 1 个既有 StarletteDeprecationWarning；compileall、root/packaging lock check、dedicated packaging environment import 与 `git diff --check` PASS。
- 2026-09-07：未运行真实模型、真实平台、installer、packaging build 或 clean Windows。`TaskService`、`Scheduler`、`CrawlerGateway`、`PlatformAdapter`、`Result Center`、SQLite/API/UI 和 `../MediaCrawler-main/` 均未修改；Phase 12.4/13 既有真实验收证据保持。
- 2026-09-04：Phase AI-1 Model Adapter 完成。OpenAI/Qwen/DeepSeek/Custom 统一走 OpenAI-compatible Chat Completions，Claude 走 Messages，Gemini 走 Generate Content；普通/流式响应、总超时、取消传播、usage 和稳定错误映射均由一个只出站边界处理。API key 仅以内存 SecretStr 和认证 header 使用，错误不回显远端 body；未新增供应商 SDK、API/UI、数据库或 Agent/Tool/Planner 占位代码。
- 2026-09-04：AI-1 mocked provider/security 测试 `12 passed`；Product Python `147 passed / 4 skipped`，仅 1 个既有 StarletteDeprecationWarning；compileall、root/packaging lock 同步 PASS。未运行真实模型、真实平台、installer、packaging build 或 clean Windows；既有七平台链路相关模块零修改。
- 2026-09-02：Security & Build Hardening reviewer findings 全部关闭。统一敏感键/URL/递归脱敏覆盖普通文本、嵌套 dict/list、Result preview、`raw_sanitized`、JSON/JSONL/CSV export 与 task log，测试明文命中 0；Platform Registry 拒绝未声明 saveOption；Desktop crawler type/platform 切换会按 Registry min/max clamp。
- 2026-09-02：SQLite schema v7 将迁移推导的 historical roots 设为 `trusted=0`，只有通过当前 Settings 安全校验的根可递归删除；filesystem/drive/UNC/Home 根、`..`、畸形路径、历史 drive-root 推导及 symlink/junction 逃逸均返回拒绝。Backend/portable build 只清理 repo 内显式 allowlisted staging，旧哨兵复验为 0。
- 2026-09-02：Product Python `122 passed / 4 skipped`；Frontend `27 passed` + production build PASS（既有 bundle warning）；Rust fmt/check PASS + tests `3 passed`；dedicated locked packaging environment、sidecar、schema v2 runtime manifest、packaged resource tests 与 portable build PASS。未运行 installer 安装、clean Windows 或真实平台。
- 2026-09-02：approved upstream focused tests `24 passed`；完整 upstream 为 `31 failed / 85 passed / 8 skipped`，分类 Redis external dependency 6、Windows portability 2、upstream test/implementation contract mismatch 23；product regressions 0、approved patch regressions 0，记录在 `docs/UPSTREAM_TEST_BASELINE.md`。未修改 upstream。
- 2026-08-31：reviewer 后续报告的 5 项问题已修复：清理成功后剪除失效历史根、超限日志整行省略、精确凭据键匹配、CSV 公式转义、GraphQL 资源非空校验；完整源码树哈希改为 PowerShell 5.1/7 一致的 ordinal 排序。本轮 review 进一步将生产 `cache` 包纳入完整源码树门禁，并补回 `STOKEN`、`PTOKEN` 与 `sessionid` 脱敏。未新增依赖、抽象或上游修改。
- 2026-08-31：Python `98 passed / 3 skipped`，Frontend `25 passed`，TypeScript/Vite production build PASS，backend sidecar 完整重建 PASS；manifest 为 `325 files / sourceTreeSha256 f139aa074da7c986e84752c50bb1a88a7f8fb83509fd17c398bbc99add59cb81`，sidecar auth/resource smoke `4 passed / 1 skipped`，`git diff --check` PASS。未运行真实平台、installer 构建/安装或 clean Windows smoke。
- 2026-08-30：reviewer 报告的 7 项问题已修复：完整结果凭据键脱敏、64 KiB 单行日志有界截断、完整审计源码树打包门禁、SQLite v6 历史根持久化、ResultViewer 跨任务状态隔离、异构字段 CSV 导出、任务列表终态刷新；未新增依赖或上游修改。
- 2026-08-30：Python `97 passed / 3 skipped`，Frontend `25 passed`，TypeScript/Vite production build PASS，Rust fmt/check PASS + `3 passed`，`git diff --check` PASS。
- 2026-08-30：backend sidecar 完整重建 PASS；manifest 为 `320 files / sourceTreeSha256 54f98356ca4f1d3b5a74142ea629b9cc89672cae83f079ce2c3e2c24c0f6b6e3`，sidecar auth/resource smoke `2 passed`。未运行真实平台、installer 构建/安装或 clean Windows smoke。
- 2026-08-27：快手安装版故障根因已关闭：`media_platform/kuaishou/graphql.py` 改为从模块目录读取 7 个 GraphQL 查询，PyInstaller 显式打包资源并以 SHA256 门禁登记 `KUAISHOU_GRAPHQL_001`；不再依赖进程工作目录。
- 2026-08-27：设置页可分别配置“任务、日志与导出目录”和“采集结果目录”；设置经 schema v5 持久化并同时驱动 ResultService 与 packaged CrawlerGateway，历史数据不自动迁移。
- 2026-08-27：新增受认证的数据清理入口与 UI 二次确认；只清除任务历史、结果索引、任务日志、导出和已知平台结果目录，保留应用设置、7 个账号状态与浏览器登录 Profile；运行中或排队操作会拒绝清理。
- 2026-08-27：实际数据清理完成并复核：`crawler_tasks/task_results/result_files=0/0/0`，AppLocalData tasks/results、旧开发结果目录及自定义任务目录文件均为 0；`application_settings=1`、`account_sessions=7` 保留，SQLite schema=5。
- 2026-08-27：最终回归 PASS：Python `89 passed / 3 skipped`，Frontend `23 passed`，TypeScript/Vite production build PASS，packaged sidecar + GraphQL resource + 真实快手客户端初始化/自定义路径/清理 smoke `4 passed`，`git diff --check` PASS。
- 2026-08-27：NSIS x64 installer 构建 PASS；`MediaCrawler Desktop_1.0.0_x64-setup.exe` 为 130767408 bytes，SHA256 `81D9432C2A8E8D48F4C6FC13D1499548B23AC71F7F7CC0B17C048ACC9D2562DB`，仍为 NotSigned。
- 2026-08-25：第三个全新 Windows Sandbox（Windows 11 企业版 10.0.26100 x64）独立复验 PASS；启动前删除 host-side `done.flag`，排除旧结果复用。Python/uv/Node/npm/Rust/Cargo/Git/Visual Studio Build Tools 命令与已安装产品匹配均为 0；installer SHA256 `EB24D5363D1E0FA68653173CA8A5D8693807777C71C4FE3CE3191FC31916184D`，静默安装 exit 0。
- 2026-08-25：clean Sandbox Desktop first launch、backend `health=ok`、AppLocalData `app.db/tasks/exports/logs/browser_profiles/results`、Doctor `PACKAGED/SIDECAR_READY/ENGINE_OK`、immutable install tree、graceful close、backend/crawler/owned browser=0 与 8765 释放均 PASS。
- 2026-08-25：安装版 XHS session 由 `expired` 真实重新登录为 `logged_in`；真实 Search 任务 `task_5b5de0e3ce084503ad6ed1216d8e811a` 为 `completed / exit 0`，Result Center `available / 1 record`，API preview 1 条且递归脱敏 PASS。
- 2026-08-25：安装版 WebView 结果中心显示目标任务、可用状态、1 行 preview 和“原始记录（已脱敏）”详情抽屉；API 与 UI JSONL export 均为 1 条，路径位于 AppLocalData `data/tasks/<task-id>/exports/`，导出递归脱敏 PASS。
- 2026-08-25：安装版 UI 正常关闭 exit 0；Desktop/backend/crawler/owned browser=0，8765 释放，独立 Edge 验证 PID 在关闭后存活；记录证据后仅关闭验证器自行创建的 Edge。Phase 12.4 最终 PASS；本轮未修改产品/上游代码，未重跑产品测试。
- 2026-08-23：Phase 12.4 Tauri NSIS x64 current-user setup 完整构建 PASS；`MediaCrawler Desktop_0.1.0_x64-setup.exe` 为 130150173 bytes，SHA256 `EB24D5363D1E0FA68653173CA8A5D8693807777C71C4FE3CE3191FC31916184D`，MSI 产物 0。首次官方 NSIS tool 下载遇到网络 timeout；经官方 GitHub API 下载并按 Tauri 固定 SHA1 校验 NSIS 3.11 与 `nsis_tauri_utils` 后，完整脚本重跑 PASS。
- 2026-08-23：本机 current-user 静默安装与重新安装均 exit 0；安装目录为 `%LOCALAPPDATA%\MediaCrawler Desktop`，Desktop/Start Menu shortcuts、首次启动、system-only child PATH health、AppLocalData 必需目录和 immutable install tree 零写入 PASS。
- 2026-08-23：安装资源 Backend XHS/Bilibili status=`unknown`（fresh profile 的真实状态）；双任务 FIFO queue/start/stop 均 `cancelled`，Result list 可见，Doctor 为 `PACKAGED/SIDECAR_READY/ENGINE_OK`。没有 `result_files`，真实 preview/export NOT_RUN。
- 2026-08-23：两次静默卸载均 exit 0；最终安装目录/registry/shortcuts 删除，AppLocalData 在卸载前后 `8 files / 271951 bytes / SHA256 d83a34e1...a704` 完全一致。Desktop/backend/crawler/owned browser=0，8765 释放，原有 7 个浏览器 PID 全部存活。
- 2026-08-23：installer/payload denylist 扫描 0；未发现 Cookie/profile、数据库、任务、结果、日志、test result 或 credential 文件。installer `NotSigned`，不得视为公开发布产物。
- 2026-08-23：当前验证主机为 Windows 11 企业版 x64 build 26200，WebView2 151.0.4129.101、Edge/Chrome 可用，但 Python/uv/Node/Rust/Cargo 均已安装；Windows Sandbox、Hyper-V module、VirtualBox 均不可用。因此 clean-machine gate BLOCKED，不伪造 PASS。
- 2026-08-23：Phase 12.4 回归：Python 73 passed（1 个既有 Starlette 弃用警告）；Desktop 23 passed + production build PASS（既有约 1.16 MiB chunk warning）；Rust fmt check PASS + 3 passed。
- 2026-08-23：Phase 11 `pytest -q` 71 passed（1 个既有 Starlette 弃用警告）；`npm test -- --run` 23 passed；`npm run build` PASS（既有约 1.18 MB chunk 警告）；`cargo check` PASS；`cargo test` 2 passed（既有 Windows linker 信息）。
- 2026-08-23：真实 Tauri Settings 五分区、保存、Environment Doctor 与 allowlisted report PASS；报告 11 项 OK，唯一 warning 是开发模式预期的 `SIDECAR_PLACEHOLDER`。报告未发现 Cookie、API token、proxy credential、session credential、browser storage 或敏感 URL。
- 2026-08-23：真实 Tauri 正常关闭后 Desktop/backend owned processes cleared，8765 released；Phase 11 未新增依赖或修改上游。
- 2026-08-23：Phase 10 `uv run python -m compileall -q backend tests` PASS；`uv run pytest -q` 67 passed（1 个既有 Starlette 弃用警告）；`npm test -- --run` 21 passed；`npm run build` PASS（既有约 1.17 MB chunk 警告）；`cargo test` 2 passed（既有 Windows linker 信息）。
- 2026-08-23：真实 API XHS 与 Bilibili session 均 `verifying → logged_in`；随后 XHS Search `queued → running → completed` / exit 0，未进入 `waiting_login`，结果索引 available / 1 条，证明 Account 与 Task 复用同一 managed profile。
- 2026-08-23：真实 Tauri Account Center 页面、状态卡片和验证操作由用户确认无问题；关闭后 8765/1420/9222/9223 无监听，Desktop/backend/crawler/account probe 无残留。未执行 logout/relogin，未删除现有真实会话。
- 2026-08-23：Phase 10 未新增依赖或上游修改；SQLite/API/测试凭据泄漏检查通过。
- 2026-08-23：只更新 `SDD.md` 与 `HANDOFF.md`，正式定义 Phase 10–13；`git diff --check` 与 Markdown 人工审阅 PASS。未修改/测试产品代码，未运行真实平台，未新增依赖。
- 2026-08-23：Phase 9 `uv run python -m compileall -q backend tests` PASS；`uv run pytest -q` 63 passed（1 个既有 Starlette 弃用警告）；`npm test -- --run` 19 passed；`npm run build` PASS（既有约 1.17 MB chunk 警告）；`cargo check` PASS；`cargo test` 2 passed（既有 Windows linker 信息）。
- 2026-08-23：真实 Tauri Bilibili Search A/B 均 COMPLETED / exit 0；请求最小 20，实际新增分别为 19 / 18，JSONL 记录区间 `0+19` / `19+18` 严格不重叠，解析错误 0；QR 稳定标记、结果重启发现、19 行预览、脱敏导出及平台筛选 PASS。
- 2026-08-23：真实 Bilibili 单进程 FIFO / Stop：运行任务取消后排队任务自动推进并 COMPLETED / exit 0；crawler/owned browser 无残留，未影响原有 7 个 Edge PID。
- 2026-08-23：当前代码真实 XHS Search 回归 COMPLETED / exit 0，新增 3 条、解析错误 0；正常关闭后 Desktop/backend/crawler 进程为 0，8765/1420/9222/9223 均释放，原有 7 个 Edge PID 全部存活。
- 2026-08-23：Phase 9 未修改上游源码或新增依赖；`XHS_BROWSER_001` 六个记录文件哈希复核一致。
- 2026-08-23：Phase 8 `uv run python -m compileall -q backend tests` PASS；`uv run pytest -q` 56 passed（1 个既有 Starlette 弃用警告）；`npm test` 18 passed；`npm run build` PASS（既有约 1.17 MB chunk 警告）；`cargo check` PASS；`cargo test` 2 passed（既有 Windows linker 信息）。
- 2026-08-23：真实 Tauri-owned Backend 连续完成两次 XHS Search + Comments；每次 3 条内容 + 30 条评论，A/B 同日文件记录区间严格不重叠，分页、脱敏预览、JSON/JSONL/CSV 导出、打开目录和 SQLite v2 重启恢复通过。真实 Tauri WebView 进入 Result Center 后可见内容/评论 tabs，内容表为 3 行，raw drawer 脱敏及 UI export PASS。
- 2026-08-23：Phase 8 未修改上游源码/依赖/测试/文档；只产生真实采集输出和 managed profile 运行状态。正常 Desktop 关闭后 Desktop/backend/crawler 与 8765/1420/9222/9223 全部释放，原有 7 个 Chrome/Edge PID 未变化。
- 2026-08-23：真实关闭复验发现并修复 Rust 对后续 `CloseRequested` 无条件拦截的根因；修复后正常关闭 PASS。
- 2026-08-23：Phase 7 最终 `uv run python -m compileall -q backend tests` PASS；`uv run pytest -q`，50 passed（1 个既有 Starlette 弃用警告）。
- 2026-08-23：最终 `npm test` 16 passed；`npm run build` PASS（既有约 1.14 MB chunk 警告）；`cargo check` PASS；`cargo test` 2 passed（既有 Windows linker 信息）。
- 2026-08-23：upstream 修改模块 compileall PASS；相关单测 21 passed（1 个既有 SQLAlchemy 警告）；未新增 dependency 或 Playwright browser。
- 2026-08-23：真实 managed Search / Detail / Creator / Comments 均 COMPLETED / exit 0；输出计数分别为 3、1、3、10；QR `WAITING_LOGIN → RUNNING`、日志脱敏和 managed browser cleanup 通过。
- 2026-08-23：真实 managed FIFO/Stop 通过，A `RUNNING`、B `QUEUED`，停止 A 后 B 进入 `RUNNING`；两者无 `TargetClosedError`，crawler/managed browser 无残留，无关 7 个 browser PID 未变化。
- 2026-08-23：existing-CDP 连续两次极小任务均 exit 0；外部 context/process 在两次结束后保持存活，随后按测试 root PID 精确清理。
- 2026-08-23：正常窗口关闭路径仍释放 Desktop/backend/crawler 和 8765/9222/9223/1420；本次 Ctrl+C 中断开发进程绕过正常清理，遗留 Backend 已按验证过的 PID 树精确清除。
- 2026-08-23（补丁前基线）：`uv run python -m compileall -q backend tests`，PASS；`uv run pytest -q`，48 passed（1 个既有 Starlette 弃用警告）。
- 2026-08-23：`npm test`，16 passed；`npm run build`，PASS（既有约 1.14 MB chunk 警告）。
- 2026-08-23：`cargo check`，PASS；`cargo test`，2 passed（既有 Windows linker 信息）。
- 2026-08-23：真实 Tauri Search 从 UI 创建/启动，`PENDING → QUEUED → RUNNING → FAILED`；exit 1 稳定映射为 `BROWSER_ERROR`。真实 stdout/stderr WebSocket、详情重连、错误 UX 均工作。
- 2026-08-23：真实 crawler stop 与 FIFO 通过：A `RUNNING`、B `QUEUED`，停止 A 后 B 进入 `RUNNING`；两者均 `CANCELLED / exit 15` 且 PID 清除，无关 Chrome/Edge 的 7 个 PID 未变化。
- 2026-08-23：正常关闭 Desktop 后 Backend/crawler 无残留，8765/9222/9223/1420 均释放。
- 引擎核验（Phase 7 补丁前）：仍为 12088 个文件、603108407 字节、最新写入 UTC 2026-08-15 08:20:23；`MEDIA_CRAWLER_MAIN_MODIFIED: NO`。
- 2026-08-20：`npm test`，13 passed（Phase 5 UI + HTTP mapping/error + WebSocket reconnect + runtime selection）。
- 2026-08-20：`npm run build`，PASS；Vite 仍有约 1.14 MB 单包警告。
- 2026-08-20：`cargo test`，2 passed；`cargo check`，PASS。
- 2026-08-20：`uv run pytest -q`，40 passed；真实 Uvicorn/Fake Engine/临时 SQLite 集成覆盖 HTTP、认证、WebSocket、日志脱敏、关闭与持久化。
- 2026-08-20：`npm run tauri dev`，Tauri 自动启动 Backend 并 readiness 成功；UI 真实创建 `pending` 任务，重启后 Dashboard 仍显示历史；窗口关闭后 Desktop/Backend 无残留且 8765 已释放。
- 引擎核验：Phase 6 前后均为 12088 个文件、603108407 字节，最新写入时间未变化；`MEDIA_CRAWLER_MAIN_MODIFIED: NO`。
- 2026-08-20：`npm test`，9 passed（Mock client 与主要任务 UI 流程）。
- 2026-08-20：`npm run build`，PASS；Vite 报告单包约 1.14 MB 的非阻塞体积警告。
- 2026-08-20：`cargo check`，PASS。
- 2026-08-20：`npm run tauri dev`，真实 Desktop 进程启动并响应，Ctrl+C 后无残留进程。
- 2026-08-20：`uv run python -m compileall -q backend tests`，Phase 5 Python 回归通过。
- 2026-08-20：`uv run pytest -q`，39 passed（Phase 1 + Phase 2 + Phase 3 + Phase 4 回归）；仅有 Starlette TestClient 的上游弃用警告。
- 2026-08-20：`uv run python -m compileall -q backend tests`，Phase 4 通过。
- 2026-08-20：`uv run pytest -q`，39 passed（Phase 1 + Phase 2 + Phase 3 + Phase 4）；仅有 Starlette TestClient 的上游弃用警告。
- 2026-08-20：启动真实 loopback API，`GET /api/health` 返回 `status=ok`、`scheduler=running`；未启动 crawler。
- 引擎核验：Phase 4 前后均为 12088 个文件、603108407 字节，最新写入时间未变化；`MEDIA_CRAWLER_MAIN_MODIFIED: NO`。
- 2026-08-18：`uv run python -m compileall -q backend tests`，Phase 3 通过。
- 2026-08-18：`uv run pytest -q`，32 passed（Phase 1 + Phase 2 + Phase 3）。
- 2026-08-18：`uv run python -m compileall -q backend tests`，通过。
- 2026-08-18：`uv run pytest -q`，23 passed（Phase 1 + Phase 2）。
- 2026-08-18：通过 `CrawlerGateway.start_help()` 与 `ProcessManager` 运行真实 `uv run python main.py --help`，PASS；未访问平台。
- 引擎核验：`MEDIA_CRAWLER_MAIN_MODIFIED: NO`；smoke 前后均为 12088 个文件、603108407 字节，最新写入时间未变化。

## Phase 2 交付摘要

```text
IMPLEMENTED:
- ProcessManager / ProcessSpec / ProcessHandle / ProcessResult
- CrawlerGateway / MediaCrawlerCliEngine / RuntimeResolver
- process tree cleanup / stdout and stderr capture / bounded redacted logs

DEPENDENCIES ADDED:
- psutil (runtime)
  reason: reliable Windows child process tree termination
  packaging impact: bundle into backend later

REAL CLI SMOKE:
PASS — side-effect-free --help through Gateway/ProcessManager

MEDIA_CRAWLER_MAIN_MODIFIED:
NO

NEXT:
Phase 3 — Task Domain / SQLite Persistence / Scheduler
```

## Phase 3 交付摘要

```text
IMPLEMENTED:
- CrawlerTask / TaskRepository / SQLiteTaskRepository
- TaskScheduler / TaskService / startup recovery
- task.json snapshot / task-specific redacted crawler log

SQLITE:
- default path: data/app.db (constructor override supported)
- schema version: 1
- tables: crawler_tasks
- authority: SQLite; task.json is diagnostic only

TASK STATES:
- pending / queued / starting / waiting_login / running / stopping
- completed / failed / cancelled

DEPENDENCIES ADDED:
- none

MEDIA_CRAWLER_MAIN_MODIFIED:
NO

NEXT:
Phase 4 — FastAPI Task Control Plane / WebSocket Events
```

## Phase 4 交付摘要

```text
IMPLEMENTED:
- FastAPI app / lifespan / composition root
- authenticated task CRUD/start/stop/log routes
- bounded WebSocket task events
- stable error envelope / response secret omission

AUTH:
- HTTP: Authorization: Bearer <token>
- WebSocket: Sec-WebSocket-Protocol values `mediacrawler`, `<token>`
- health: unauthenticated

RUNTIME:
- bind: 127.0.0.1
- port: 8765
- overrides: MEDIACRAWLER_API_HOST / MEDIACRAWLER_API_PORT / MEDIACRAWLER_API_TOKEN

DEPENDENCIES ADDED:
- fastapi, uvicorn, websockets (runtime)
- httpx (test)

MEDIA_CRAWLER_MAIN_MODIFIED:
NO

NEXT:
Phase 5 — Desktop Scaffold
```

## Phase 5 交付摘要

```text
DESKTOP:
- Tauri 2 minimal Rust shell
- React 19 / strict TypeScript / Vite / Ant Design
- HashRouter / Simplified Chinese UI
- MockTaskApiClient only; no real Backend connection

PAGES:
- Dashboard / New Task / Tasks / Task Detail
- Results / Accounts / Settings scaffolds

TESTS:
- frontend: 9 passed
- frontend build: PASS
- cargo check: PASS
- Desktop smoke: PASS
- Python regression: 39 passed

MEDIA_CRAWLER_MAIN_MODIFIED:
NO

NEXT:
Phase 6 — Desktop ↔ Backend Integration
```

## Phase 6 交付摘要

```text
DESKTOP BACKEND:
- launcher: Rust std::process::Command → .venv Python -m backend.api
- host/port: 127.0.0.1:8765
- token: 256-bit per-session OS randomness; env + WebView memory only
- readiness: service-identity health poll, 200 ms / 10 s total
- shutdown: authenticated API, 8 s graceful timeout, owned-PID-tree kill fallback

CLIENT:
- HttpTaskApiClient: health/create/list/detail/start/stop/logs
- WebSocket: mediacrawler + token subprotocols
- reconnect: GET snapshot + finite 250/500/1000/2000 ms backoff

TESTS:
- frontend: 13 passed
- Rust: 2 passed / cargo check PASS
- Python: 40 passed
- real Desktop/backend/persistence/shutdown smoke: PASS

REAL PLATFORM:
NOT_RUN

MEDIA_CRAWLER_MAIN_MODIFIED:
NO

NEXT:
Phase 7 — XHS Vertical Slice
```

## Phase 7 交付摘要

```text
IMPLEMENTED:
- XHS Search / Detail / Creator Desktop 表单与安全默认值
- QR WAITING_LOGIN best-effort parser、集中 ErrorMapper、最小输出证据
- XHS URL token / quoted response token / Cookie 持久化和日志脱敏
- Desktop 中文错误 UX、1000 条 live log 上限
- XHS_BROWSER_001：browser mode、CDP ownership、Search item cap

REAL DESKTOP:
- Backend health / task API / WebSocket / reconnect: PASS
- Search: COMPLETED / exit 0 / requested 3 / actual 3
- Detail: COMPLETED / 1 output row
- Creator: COMPLETED / 3 output rows
- Comments: PASS / 10 small-scope rows; sub-comments NOT_VERIFIED
- stop / FIFO advance / crawler PID cleanup / managed cleanup / unrelated browser safety: PASS
- existing-CDP: two sequential runs PASS; external context/process remained alive

MEDIA_CRAWLER_MAIN_MODIFIED:
APPROVED PATCHED
- cmd_arg/arg.py
- tools/cdp_browser.py
- media_platform/xhs/core.py
- focused upstream tests

NEXT:
Phase 8 — Result Center
```

## Phase 8 交付摘要

```text
IMPLEMENTED:
- TaskResult / ResultDataset / ResultFile / ResultRecord
- 启动前 + 终止后快照归属；同日追加文件使用 start_record + record_count
- SQLite schema v2：task_results / result_files
- JSONL / JSON / CSV preview，Excel metadata-only
- authenticated Result API、分页搜索、脱敏流式 JSON/JSONL/CSV export、safe open-folder
- Desktop Result Center、任务详情 deep link、normalized/raw drawer

REAL DESKTOP:
- Tauri-owned Backend XHS Search + Comments A/B：两次均 COMPLETED / exit 0
- each: contents 3 / comments 30
- rendered Result Center / content+comment tabs / 3-row preview / sanitized raw drawer / UI export: PASS
- A/B attribution / restart persistence / export / cleanup: PASS

MEDIA_CRAWLER_MAIN_MODIFIED:
NO — only normal real-run output/profile state changed

DEPENDENCIES ADDED:
none

NEXT:
Phase 9 — Other Platforms
```

## Phase 9 交付摘要

```text
IMPLEMENTED:
- upstream 七平台能力审计与产品矩阵
- PlatformDefinition / PlatformAdapter / registry，GET /api/platforms
- capability-driven contract、动态 New Task、平台显示名与 Result Center 筛选
- XHS 迁移到通用 runtime/error path，无行为回退
- Bilibili Search / Detail、QR、managed/existing、comments/sub-comments、结果目录/别名/字段归一化

REAL DESKTOP:
- XHS Search regression：COMPLETED / exit 0 / actual 3
- Bilibili Search A/B：COMPLETED / exit 0 / actual 19 + 18 / non-overlapping attribution
- Bilibili QR / FIFO / Stop / persistence / preview / filter / export / cleanup: PASS

THIRD PLATFORM:
NOT_DONE — 未牺牲第二平台真实闭环质量来凑平台数量

MEDIA_CRAWLER_MAIN_MODIFIED:
NO — only normal real-run output/profile state changed

DEPENDENCIES ADDED:
none

NEXT:
Phase 10 — Account Center / Login Management
```

## Phase 10 交付摘要

```text
IMPLEMENTED:
- AccountStatus / PlatformSession / AccountService 与 SQLite v3 account_sessions
- authenticated accounts GET + verify/login/relogin/logout API
- XHS/Bilibili real pong marker、QR 登录状态与同一 managed profile 复用
- Account/Task 全局单进程互斥
- exact app-owned profile logout/relogin cleanup + in-use refusal
- Desktop Account Center、HTTP/Mock clients 与轮询状态

REAL VERIFIED:
- XHS account: verifying → logged_in
- Bilibili account: verifying → logged_in
- XHS Task reuse: queued → running → completed / exit 0 / no waiting_login / result 1
- Tauri Account Center UI + process/port cleanup: PASS

MEDIA_CRAWLER_MAIN_MODIFIED:
NO — only normal real-run output/profile state changed

DEPENDENCIES ADDED:
none

NEXT:
Phase 11 — Settings / Diagnostics
```

## Phase 11 交付摘要

```text
IMPLEMENTED:
- SettingsService 唯一边界与 SQLite v4 application_settings migration
- authenticated GET/PUT settings、GET diagnostics、POST allowlisted report API
- General / Browser / Data / Proxy / Advanced 设置与 Environment Doctor
- Chrome/Edge、managed profiles、SQLite、目录写权限、engine/runtime、port 与 active crawler 检查
- 数据目录只影响后续新任务；旧 data root 保留安全导出能力，不自动迁移历史数据
- manual proxy 只保存无凭据 HTTP(S) host:port，并映射上游已有 static proxy CLI

REAL VERIFIED:
- Tauri Settings 五分区与保存：PASS
- Environment Doctor：11 checks OK；开发 sidecar placeholder 为预期 warning
- allowlisted diagnostics report：PASS，无 Cookie/token/proxy credential/session/browser storage/sensitive URL
- normal close：Desktop/backend owned processes cleared；8765 released

AUTOMATED:
- Python: 71 passed
- Desktop: 23 passed + production build PASS
- Rust: cargo check PASS + 2 passed

MEDIA_CRAWLER_MAIN_MODIFIED:
NO

DEPENDENCIES ADDED:
none

NEXT:
Phase 12.1 — Production Packaging Audit
```

## Phase 12.1 交付摘要

```text
AUDITED:
- current development launcher / Backend / engine runtime dependency chain
- PyInstaller / Nuitka / Embedded Python sidecar options
- engine resources, user data, Tauri bundle, Windows prerequisites and installer choices
- upgrade, security, dependency and future build pipeline boundaries
- upstream XHS_BROWSER_001 integrity: 6/6 SHA256 MATCH

DECISIONS:
- first prototype: PyInstaller onedir, one executable with backend/crawler modes
- preserve existing Rust lifecycle; resolve resource/data paths through Tauri
- user data: Tauri app_local_data_dir; immutable resources: bundle resource_dir
- first installer: Tauri NSIS current-user; no auto-update

IMPLEMENTED:
- docs/PRODUCTION_PACKAGING_AUDIT.md only; no product/upstream code or packaging artifact

BLOCKED BEFORE RELEASE:
- upstream redistribution/commercial license approval
- frozen crawler mode and explicit resource/result/profile roots
- clean Windows native/runtime, signing and installer verification

DEPENDENCIES ADDED:
none

NEXT:
Phase 12.2 — Backend Sidecar Prototype（已完成）
```

## Phase 12.2 交付摘要

```text
IMPLEMENTED:
- PyInstaller 6.22.2 onedir 可重复构建脚本与薄 executable entry
- frozen mode 的 data/engine 相对路径默认值；显式环境变量仍可覆盖
- Backend 启动与 engine/uv 验证解耦；真正启动 crawler 时仍执行原有完整验证
- executable health/auth/WebSocket/shutdown smoke

BUILD:
- scripts/build_backend_sidecar.ps1: PASS twice
- output: dist/backend/backend.exe (onedir, 50 files, 32.1 MiB)

AUTOMATED:
- Python: 72 passed
- executable smoke after final rebuild: 1 passed

UNCHANGED:
- Tauri files, API/CLI contracts, platform adapters and MediaCrawler-main

DEPENDENCIES ADDED:
- dev/build only: pyinstaller 6.22.2

LIMITATIONS:
- Backend only; crawler engine/runtime is not bundled and task start still requires external MediaCrawler-main + uv
- packaged data defaults beside backend.exe are prototype-only; Tauri app_local_data_dir belongs to Phase 12.3
- no Tauri externalBin/resource integration, installer, signing or clean-machine verification

NEXT:
Phase 12.3 — Tauri Resource + User Data Integration（尚未开始，需用户明确要求）
```

## Phase 12.3 交付摘要

```text
STATUS:
IMPLEMENTED

IMPLEMENTED:
- Tauri bundle.externalBin/resources 接入 backend.exe、PyInstaller _internal 与 engine resources
- release 使用 Tauri resource_dir；删除 CARGO_MANIFEST_DIR 与编译机路径假设
- AppLocalData data/app.db、tasks、exports、logs、browser_profiles、results 幂等初始化
- RuntimeResolver development/packaged 双模式；packaged crawler 复用 backend.exe crawler 入口
- production result/profile/work 路径与 immutable resources 分离；上游既有 CLI/API/Adapter 契约不变
- Environment Doctor 真实报告 DEVELOPMENT/PACKAGED、SIDECAR_PLACEHOLDER/SIDECAR_READY 与 engine resource 状态
- upstream XHS_BROWSER_001 六文件 build-time hash gate 与完整 source tree manifest
- 无 installer portable build/smoke 脚本

BUILD:
- scripts/build_backend_sidecar.ps1: PASS（PyInstaller 6.22.2 onedir）
- scripts/build_tauri_portable.ps1: PASS（frontend production + cargo release；未调用 installer bundler）
- dist/backend: 2762 files / 405.15 MiB
- dist/desktop: 2763 files / 413.42 MiB
- backend.exe SHA256: F4E2B94AA6202FB841998404F7C16C128DBFBA8E6F09965B74CFACFC93C10D21
- mediacrawler-desktop.exe SHA256: 9459ED8555E0532298A4CA491AED261ED48F0EE2F33969FF23561775AC5A0187

TESTS:
- Python full suite with executable smoke: 73 passed
- Backend executable: health/auth/WebSocket/task SQLite/packaged Doctor/shutdown/process children/8765 PASS
- packaged crawler --help with system-only PATH: PASS
- Desktop Vitest: 23 passed
- frontend production build: PASS（既有约 1.16 MiB chunk warning）
- Rust: cargo fmt --check PASS；cargo test 3 passed
- portable Tauri with system-only PATH: health/AppLocalData/normal close/backend PID cleanup/8765 release PASS

MEDIA_CRAWLER_MAIN:
UNCHANGED
- before/after: 13911 files / 926133596 bytes
- full-tree SHA256: d3a49191fa634b5763132824222d8f9918ff81ec21986b3784daf3f0d025b70e
- six approved XHS_BROWSER_001 hashes: MATCH

DEPENDENCIES ADDED:
none（继续使用 Phase 12.2 已固定的 PyInstaller 6.22.2 与现有 upstream lock/runtime）

LIMITATIONS:
- 本阶段是 portable release，不是 installer；安装/升级/卸载、签名与真正 clean Windows VM 属于 Phase 12.4
- 当前 onedir 为完整七平台依赖闭包，约 405 MiB；仅在测量证明必要后再做排除/拆分
- PyInstaller 6 对跨现有 venv pathex 有弃用警告；升级 PyInstaller 7 前需合并专用 packaging environment
- AppLocalData 初始化不覆盖/删除已有文件；source-tree 历史 data 不自动复制，避免猜测性迁移
- upstream 许可证仍限制非商业学习/研究用途，分发或商业化前必须取得明确授权

GIT:
- 68304d6 feat: integrate packaged backend runtime

NEXT:
Phase 12.4 — Installer Verification
```

## Phase 12.4 交付摘要

```text
PHASE:
Phase 12.4 — Installer Verification

STATUS:
PASS

INSTALLER:
- Tauri official NSIS x64 / currentUser / downloadBootstrapper
- setup build、install、reinstall、first launch、Desktop/Start Menu shortcuts、uninstall：PASS
- MSI：NOT_BUILT

CLEAN WINDOWS:
- Windows Sandbox：Windows 11 Enterprise 10.0.26100 x64
- Python / uv / Node / npm / Rust / Cargo / Git / Visual Studio Build Tools：ABSENT
- installer exit 0 / first launch / backend readiness / AppLocalData：PASS
- Environment Doctor：PACKAGED / SIDECAR_READY / ENGINE_OK
- fresh run guard：old done.flag removed before launch；third independent Sandbox run PASS

REAL INSTALLED RESULT:
- XHS session：expired → real login → logged_in
- task task_5b5de0e3ce084503ad6ed1216d8e811a：completed / exit 0
- Result Center：available / 1 content record / API preview 1 / installed UI preview row 1
- detail drawer：raw record redacted label visible
- JSONL export：API PASS + installed UI PASS / 1 record
- export path：AppLocalData data/tasks/<task-id>/exports

SECURITY:
- installed tree / staged payload denylist：0
- Cookie/token/API credential/browser profile/SQLite/test result/log payload：NOT_FOUND
- preview/export recursive sensitive-value check：PASS
- AppLocalData uninstall retention：PASS，before/after tree SHA256 MATCH
- installer signature：NotSigned（local verification only）

PROCESS CLEANUP:
- Desktop/backend/crawler/owned browser：0
- unrelated Edge validation PID：survived installed Desktop close
- 8765：released

MEDIA_CRAWLER_MAIN:
UNCHANGED
- 13911 files / 926133596 bytes
- source-tree SHA256: 14a50a5d634793967c7b7d8e1665746c5b9413cea5745812391b2ea4003cfa9b
- approved patch hashes: 6/6 MATCH

TESTS:
- no product code changed; product tests not rerun
- prior baseline retained：Python 73 / Desktop 23 + build / Rust 3 PASS

LIMITATIONS:
- installer is unsigned; SmartScreen/reputation and public distribution not qualified
- upstream non-commercial license still requires approval before distribution/commercial use

GIT:
- 27dcedb build: add Windows NSIS installer verification

NEXT:
- Phase AI-1 — Model Adapter
- no V1/V2 split; traditional Release Gate is not the current next stage
```

## Phase 13 交付摘要

```text
PHASE:
Phase 13 — Multi Platform Completion

STATUS:
PASS

ARCHITECTURE:
- Platform Registry 是七平台能力、参数、command、runtime marker 与结果映射的唯一权威
- PlatformAdapter: capabilities / validate_request / create_task / build_command / parse_result / normalize_result
- Desktop / API / TaskService / Scheduler / CrawlerGateway / Account Center / Result Center 原链路保持
- UNSUPPORTED_CAPABILITY 在 API 边界稳定返回

REAL SEARCH / RESULT CENTER / JSONL EXPORT:
- xhs task_b55ba43967594a288f71cc2f015f9079: completed / 3 / preview 3 / export 3 / session reused
- bili task_43b9199caed244019b09fcdc215c4bcf: completed / 18 / preview 3 / export 18 / session reused
- dy task_27825c1c67a24eee90f31d7a4cb6e943: completed / 13 / preview 3 / export 13 / Account session reused
- ks task_2c448459effc4cebae2debf1db153766: completed / 20 / preview 3 / export 20 / Account session reused
- wb task_015b1f41996c4a46851bd5b7c5cf41b0: completed / 15 / preview 3 / export 15
- tieba task_fe74f47b8f764774b8e0ad2a31a9baca: completed / 10 / preview 3 / export 10
- zhihu task_a39739caf6d84383a6dd422f94f2bfdf: completed / 18 / preview 3 / export 18 / session reused across Desktop restart
- reuse confirmation: wb task_f6cb329e3241443497f4d94883d799c4; tieba task_6f769ac61bfe42cca55775e91c0c9644; xhs task_b55ba43967594a288f71cc2f015f9079

NORMALIZED RECORD:
- required fields: id / platform / dataset / author / content / timestamp / metrics / source_url / raw_sanitized
- all seven previews: missing required fields 0

SECURITY:
- all seven preview/export/task-log recursive scans: no plaintext Cookie, Authorization, password, token, session, sign/signature or URL credential
- Account persistence remains non-sensitive status/timestamp only; no plaintext cookies added

UPSTREAM EXCEPTIONS:
- TIEBA_SEARCH_001: media_platform/tieba/client.py + focused pagination test; unsigned Search returned real thread cards, signed request returned no usable threads; risk limited to Tieba Search request parameters
- ZHIHU_LOG_001: media_platform/zhihu/client.py and core.py; full response/list logs replaced by counts because a >64 KiB stdout line blocked the backend reader; risk limited to reduced diagnostic payload
- build hash gate includes all XHS_BROWSER_001 / TIEBA_SEARCH_001 / ZHIHU_LOG_001 files

CLEANUP:
- Desktop / backend / crawler / owned browser: 0
- ports 8765 / 9222: released
- unrelated browser processes: untouched

TESTS / BUILD:
- Python: 87 passed / 1 skipped
- Frontend: 23 passed; production build PASS (existing bundle-size warning only)
- Rust: cargo check PASS; cargo test 3 passed
- Upstream focused patches: 25 passed
- backend sidecar rebuild: PASS; runtime manifest patch set/hash gate PASS
- git diff --check: PASS

AI:
- NOT_STARTED

NEXT:
- Phase AI-1 — Model Adapter
```

## 2026-08-27 快手、数据路径与清理修复记录

```text
STATUS:
PASS

ROOT CAUSE:
- installed sidecar 缺少 7 个 Kuaishou GraphQL 文件
- KuaiShouGraphQL 以 cwd 相对路径读取资源；packaged cwd 位于 AppLocalData，因此即使浏览器/CDP 正常也会 FileNotFoundError
- 原 sidecar/installer smoke 没有启动快手客户端，测试只覆盖了通用健康检查和 XHS 队列

CHANGES:
- KUAISHOU_GRAPHQL_001: module-relative resource lookup + per-instance query state
- build_backend_sidecar.ps1: 7-file completeness check + PyInstaller add-data + approved hash gate
- SQLite schema v5: persist results_directory
- Settings: separate task/log/export root and crawler result root; both require existing writable absolute directories
- POST /api/data/clear + Settings UI confirmation: clear task/result records and owned task/platform paths; preserve settings/accounts/profiles
- installed functional smoke now starts Kuaishou and fails immediately on terminal error

PONYTAIL AUDIT:
- Lean already. No dependency, architecture split, speculative abstraction or broad refactor added.
- Existing SettingsService, RuntimeResolver, ResultService, TaskService and API/UI patterns were reused.

VERIFICATION:
- Python: 89 passed / 3 skipped
- Frontend: 23 passed; production build PASS
- Packaged sidecar/Kuaishou live smoke: 4 passed
- NSIS installer: PASS, 130767408 bytes, SHA256 81D9432C2A8E8D48F4C6FC13D1499548B23AC71F7F7CC0B17C048ACC9D2562DB
- Actual local task/log/result data: cleared and independently recounted as zero

NOT DONE:
- New installer was built but not silently installed over the user's current installation.
- Public signing and clean-machine requalification were not implied by this hotfix.
```

## 2026-08-28 测试 Review 修复记录

```text
STATUS:
PASS

FIXED:
- Results root changes are rejected while any task is non-terminal, so capture snapshots cannot switch roots mid-task.
- Historical result folders open from the exact SQLite-indexed file after a later root change.
- Sidecar builds fail unless all seven non-empty Kuaishou GraphQL resources are present in both source and packaged output.
- Installed functional smoke waits for a real Kuaishou client initialization marker instead of accepting a generic running state.
- Python package, FastAPI, Desktop diagnostics, Tauri and Rust release versions are unified at 1.0.0.
- Data clear rejects active operations, filesystem roots, malformed task/result paths and partial deletion failures; settings, account rows and managed profiles remain intact.
- Live packaged Kuaishou smoke uses an available ephemeral port and fails immediately if the backend exits.

VERIFICATION:
- Python compileall: PASS
- Python: 92 passed / 3 explicit environment-gated skips
- Frontend: 23 passed; production build PASS (existing bundle-size warning only)
- Rust: cargo fmt --check and cargo check PASS; cargo test 3 passed (existing linker message only)
- Backend sidecar rebuild and approved patch/resource gate: PASS
- Packaged sidecar/auth/resource tests: 3 passed / 1 explicit live skip
- Packaged Kuaishou real client initialization and configurable path/clear smoke: 1 passed
- Installed smoke PowerShell parser: PASS
- NSIS installer build: PASS, 130793188 bytes, SHA256 2765D0653DA2AB1D30B5C2091D263823DF76ED69A220B21252099E94BBB55DCF

NOT RUN:
- The new setup was not installed over the user's current Windows installation; clean-machine installation remains a release qualification action.
```

## Security & Build Hardening Review Fix

```text
STATUS:
PASS

REVIEW FINDINGS:
- P1-1 FIXED: one sensitive-key/URL/recursive sanitizer; plaintext leak count 0 across logs, preview, raw_sanitized and JSON/JSONL/CSV exports
- P1-2 FIXED: SQLite v7 historical roots are untrusted until current Settings validation; unsafe roots and link escapes rejected
- P1-3 CLASSIFIED: UPSTREAM_FULL_SUITE=BASELINE_NOT_GREEN; product/approved-patch regressions both 0
- P2-1 FIXED: Registry result_formats enforced by model and local API
- P2-2 FIXED: allowlisted clean staging; stale sentinels absent after rebuild
- P2-3 FIXED: packaging/uv.lock -> clean packaging-venv; runtime manifest schema 2 records actual packages and resource hashes
- P3 FIXED: maxItems clamps on mode and platform changes while preserving legal values

VERIFICATION:
- Product Python: 122 passed / 4 environment-gated skips
- Frontend: 27 passed; production build PASS (existing bundle-size warning only)
- Rust: fmt/check PASS; tests 3 passed
- Sidecar: clean rebuild PASS; manifest/package/resource verification PASS
- Portable: clean rebuild PASS; old dist/desktop sentinel absent
- Upstream focused: 24 passed
- Upstream full: 31 failed / 85 passed / 8 skipped; classified in docs/UPSTREAM_TEST_BASELINE.md

UNCHANGED:
- MediaCrawler-main source and four approved patch hashes
- Phase 12.4/13 real acceptance evidence
- NEXT: Phase AI-1 — Model Adapter

NOT RUN:
- real platform task, installer build/install, clean Windows requalification
```

## Final Pre-AI Review（2026-09-03）

```text
STATUS:
PASS

COMMIT:
fix: resolve final pre-ai review findings (本次提交)

FINDINGS / FIXES:
- P0 CLOSED: cookies[]、大小写/camelCase 变体、tuple 与异常文本可绕过脱敏；统一 key normalization 与递归处理后 adversarial plaintext hit 为 0。
- P1 CLOSED: Result Center 可经目录链接或历史索引读取/导出/打开可信结果根之外的文件；发现与每次使用均验证 canonical path 和 trusted result root。
- P1 CLOSED: repo/upstream/AppData 父目录可被登记为 owned root，删除前缺少最后一次 canonical/link 复核；保护目录拒绝，历史根不提升权限，删除前重新验证并在 clear 后收缩内存 trusted roots。
- P1 CLOSED: graceful exit 后按数字 PID 重新取进程存在误杀复用 PID 的窗口；终止/强杀只使用启动时捕获并由 psutil 校验身份的 Process 对象。
- P2 CLOSED: localhost API 接受超长/NUL input 与未知字段；Backend 现在是最终校验 authority。
- P2 CLOSED: schema v5 历史 NUL/畸形路径会中断迁移；无效历史 root 推导被安全跳过。
- P2 CLOSED: XHS/Tieba 支持 Creator 但 Registry 漏报 creators 结果集；已按 Adapter 实际能力补齐。
- P3 CLOSED: 任务完成事件可能早于结果归档，单次 100 ms 查询会永久空白；改为单链路、有限 15 秒重试并在卸载时清理 timer。
- P3 CLOSED: README 把长期 AI 定位写成当前能力，Account 文档只列 XHS/Bilibili；已按当前七平台、AI 尚未实现的事实修正。

SECURITY / DATA:
- credential leak: PASS；plain text、URL/query、nested dict/list/tuple、exception、logs、preview/raw_sanitized 与 JSON/JSONL/CSV export 共用脱敏边界。
- unsafe deletion: PASS；只允许 validated trusted owned roots 下的确定目录，historical roots 默认 untrusted，junction/symlink escape 拒绝。
- cross-task/result leak: PASS；start_record/record_count 归属回归通过，索引文件还必须位于对应平台/格式的 trusted result root。

ARCHITECTURE:
- 七平台仍由 backend/platforms.py 的 PlatformDefinition/PlatformAdapter 统一管理。
- TaskService、CrawlerGateway、ResultService 和 Desktop 未新增平台分支；无新依赖、抽象层或上游修改。
- AI implementation: NOT_STARTED。

VERIFICATION:
- Product Python: 135 passed / 4 environment-gated skips；1 个既有 StarletteDeprecationWarning。
- Frontend: 28 passed；production build PASS；仅既有 bundle-size warning。
- Rust: cargo fmt --check / cargo check PASS；cargo test 3 passed；仅既有 MSVC linker message。
- Sidecar / portable: clean builds PASS；runtime manifest deterministic；stale staging/resource/hash gates PASS。
- Approved upstream focused tests: PASS。
- Upstream full: 31 failed / 85 passed / 8 skipped；Redis external 6、Windows portability 2、upstream contract mismatch 23。
- PRODUCT_INTRODUCED_REGRESSION=0；APPROVED_PATCH_REGRESSION=0。

NOT RUN:
- Real platforms：未改平台 command/runtime/session/result parser，仅修正 Registry 结果集声明；保留 Phase 13 七平台真实验收。
- Installer / clean Windows：未改 installer、packaging runtime layout 或 Tauri release lifecycle；保留 Phase 12.4 安装基线。

REMAINING LIMITATIONS:
- upstream full suite 的 31 个已分类非产品回归仍保留，不能表述为 all upstream tests pass。
- installer 未签名；公开分发/商业使用仍受签名与 upstream 非商业许可证约束。
- shared upstream daily result file 的外部并发写入、Excel metadata-only、无 watcher、未验证 sub-comments 等既有边界保持不变。

FINAL_PRE_AI_REVIEW: PASS
AI_READY: YES
NEXT_PHASE: Phase AI-1 — Model Adapter
```

## Phase AI-1 交付摘要

```text
PHASE:
Phase AI-1 — Model Adapter

STATUS:
PASS — FINAL REVIEW PASS

IMPLEMENTED:
- backend/model_adapter.py：ModelConfig / ModelRequest / ModelResponse / ModelChunk / ModelAdapterError / ModelAdapter
- OpenAI Compatible、Qwen、DeepSeek、Custom Endpoint：OpenAI-compatible Chat Completions
- Claude：Messages API
- Gemini：Generate Content / Stream Generate Content API
- 非流式 + SSE 流式、总超时、取消传播、token usage、稳定错误码
- SecretStr 配置、header-only credential、endpoint 校验、校验错误隐藏输入、无远端错误体或底层异常回显

FINAL REVIEW FINDINGS:
- P0: none
- P1 CLOSED: Pydantic validation details could retain sensitive config/request input; public construction errors now use stable MODEL_INVALID_CONFIG / MODEL_REQUEST_INVALID without raw exception chaining
- P2 CLOSED: malformed provider payloads could escape as AttributeError; all malformed response/event shapes now map to MODEL_RESPONSE_INVALID without raw exception chaining
- P3 CLOSED: current-status documentation still contained AI-1 NEXT / AI not implemented wording

NOT IMPLEMENTED:
- AgentService / Agent Runtime / Tool Registry / Planner / Agent Task / Report Generator
- Model API route / Desktop AI UI / settings or credential persistence / SQLite migration
- tools / embeddings / multimodal / automatic retry / provider SDK

VERIFICATION:
- focused AI-1: 45 passed
- Product Python: 180 passed / 4 skipped / 1 existing StarletteDeprecationWarning
- compileall: PASS
- root + packaging lock check: PASS
- dedicated packaging environment import: PASS (httpx 0.28.1 / ModelAdapter / DeepSeek)
- git diff --check: PASS
- real model/platform/installer/clean Windows: NOT_RUN

UNCHANGED:
- TaskService / Scheduler / CrawlerGateway / PlatformAdapter / Result Center
- MediaCrawler-main
- Phase 12.4 / Phase 13 acceptance evidence

NEXT:
Phase AI-2 — Tool Registry
```

## 未决事项

- Phase 12.4 clean Windows 与真实安装版 Result/export blocker 已关闭；Phase 13 七平台真实 Search blocker 也已关闭。签名与许可证仍限制公开分发/商业使用，但不改变两阶段 PASS。
- Phase AI-1 已完成最小 Model Adapter；没有创建空 Agent、Tool、Planner 或 AI-2 至 AI-4 占位代码。
- 外部模型必须经用户明确选择，只通过 Model Adapter 发送明确范围的脱敏数据；AI-1 不持久化模型凭据。未来若增加凭据持久化或派生分析，需在实施前单独审计安全与来源边界。
- upstream 许可证限制非商业学习/研究用途；安装包分发和任何商业用途须先获得书面授权/法律确认。
- release launcher 已移除 `CARGO_MANIFEST_DIR` 与 `.venv`/uv/sibling engine 运行依赖；debug Tauri 仍有意使用动态发现的产品 `.venv` 与 sibling engine。
- Release sidecar 已固定从 `packaging/uv.lock` 重建专用 `build/packaging-venv`，不再拼接产品或 upstream 开发 `.venv`；升级 Python、PyInstaller 或任一依赖时必须显式更新锁文件并复核 runtime manifest。
- production immutable engine resource、AppLocalData crawler work/profile 与 result root 已分离；三个 JS 在 crawler 启动前复制到 writable work root，7 个 Kuaishou GraphQL 查询随 frozen module 打包。
- 上游补丁无独立 Git，升级后必须按 `docs/UPSTREAM_PATCHES.md` 重新审计和重放 `XHS_BROWSER_001`、`TIEBA_SEARCH_001`、`ZHIHU_LOG_001`、`KUAISHOU_GRAPHQL_001`，不得盲目覆盖。
- 上游结果仍写入共享的 `data/xhs/<format>/`；Phase 8 以记录区间归属，若无关外部进程在同一任务窗口写同一文件，无法区分该外部增量。
- Phase 7 历史文件未做猜测性回填；只有 Phase 8 后捕获到明确启动快照的任务进入索引。
- Excel 当前只索引文件元数据；产品没有加入 openpyxl，因而不提供 workbook record preview。
- 没有文件 watcher；预览时发现文件缺失会标记 `missing`，后续外部移动/改写不会主动推送事件。
- JSONL/CSV 预览和全部导出为流式；上游 JSON 数组预览仍需整文档解析，只有实测大文件需要时再引入流式 JSON parser。
- Sub-comments 未验证；只有选定内容确实包含二级评论时再做最小真实验证。
- Account 状态在 Backend 重启后有意回到 `unknown`，只保留最后验证时间；目录存在不作为登录证据，用户需再次验证。
- Account verify 复用上游 CLI 的真实 `pong()`，并以无效内部 creator 哨兵避免采集；若上游 CLI 或稳定日志标记变化，须同步更新适配器与真实 smoke。
- 每个平台当前只管理一个应用专用 profile；未新增凭据数据库、Windows credential store 或登录绕过。
- Bilibili Search 上游按完整 20 条分页请求，Desktop 因而不伪造 1–3 条上限；平台返回可能少于请求数，本次实际为 19 / 18。
- Bilibili Creator 会无界抓取作者全部视频，产品明确拒绝；Detail、comments 与 sub-comments 已做能力/契约测试，但未纳入本次真实 smoke。
- 七个平台均已加入；后续新平台仍须完成 Adapter、Task、真实 Search、结果归属、preview/export 和清理验证后才可标记 supported。
- `npm run tauri dev` 被 Ctrl+C 强制中断时可能绕过 Rust 正常退出清理；正常窗口关闭已通过。开发中强制中断后应检查 8765，打包阶段再验证 OS kill/崩溃恢复。
- Windows Job Object 尚未引入；如果打包验证发现浏览器子进程会在树发现前脱离，再在打包阶段处理。
- Vite 生产构建当前有约 1.14 MB 单包警告；等真实页面或启动性能需要时再按路由拆包。
- SQLite schema v7 已确定；后续升级继续使用 `PRAGMA user_version`，不引入 Alembic。
- production 首次启动只幂等创建 AppLocalData，不覆盖/删除已有文件；source-tree 历史 data 不自动复制，Phase 12.4 installer 如需导入必须设计显式、可回滚且不覆盖的迁移。
- 代理设置不保存凭据：manual 仅支持无用户名/密码的 HTTP(S) host:port，system 依赖浏览器/系统已有行为；只有明确需要代理认证时才选择并审计 Windows 安全存储。
- Environment Doctor 在开发模式继续如实报告 `SIDECAR_PLACEHOLDER` warning；packaged executable 已验证报告 `PACKAGED`、`SIDECAR_READY`、`ENGINE_OK` 与 bundled runtime。
- WebSocket 事件不重放；慢客户端收到 1013 后从 SQLite 任务详情恢复。
- Phase 6 开发 launcher 仍依赖仓库 `.venv` Python 环境；production launcher 已替换为 resource-dir sidecar，debug/release 两种状态不得混报。
- Backend 端口暂固定为 8765；占用时稳定报错，不接管或终止未知进程。
