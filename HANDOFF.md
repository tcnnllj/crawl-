# MediaCrawler Desktop — 对话接手文档

> 给新对话：先读本文件，再读 `SDD.md`；不要把目标设计误认为已经实现。`../MediaCrawler-main/` 当前是 upstream + 已批准 `XHS_BROWSER_001` 最小补丁；后续不得无明确理由继续修改。
>
> 最后更新：2026-08-23

## 新对话快速接手

```text
WORKSPACE: E:\crawl\MediaCrawler-Desktop
BRANCH: main
PHASE_8_PRODUCT_COMMIT: b7a7f32 feat: add task result center
CURRENT_PHASE: Phase 8 COMPLETE
NEXT_PHASE: Phase 9 — Other Platforms
PHASE_9_STARTED: NO
UPSTREAM: E:\crawl\MediaCrawler-main（XHS_BROWSER_001 approved patched；无新批准不得修改）
```

新对话按以下顺序接手：

1. 完整读取本文件和 `SDD.md`；结果实现细节再读 `docs/RESULT_CENTER.md`；
2. 执行 `git status`、`git branch --show-current`、`git log -5 --oneline`，保护已有修改；
3. 不重做 Phase 0–8，不把上游运行输出误判为产品源码；
4. Phase 9 开始前先选定一个平台和最小验收范围，不同时铺开抖音、Bilibili 等多个平台；
5. 合适的阶段节点更新本文件；每次交付前运行与改动匹配的测试，并记录真实结果；
6. 不在代码、文档、日志或回复中暴露 Cookie、token、真实采集内容或浏览器 Profile 数据。

Phase 8 最终基线：Python `56 passed`，Desktop `18 passed` + build，Rust `cargo check` + `2 passed`；真实 Tauri XHS Search + Comments A/B、Result Center、重启恢复、导出和清理均 PASS。产品提交后工作树已确认 clean，当前仅为本次交接文档收尾。

## 当前目标

以产品外层代码为主、仅允许已批准最小上游补丁，把 MediaCrawler CLI 包装为 Windows 本地 GUI 数据采集软件。唯一调用链：`GUI → FastAPI → 后端服务 → CLI subprocess → MediaCrawler`。

## 当前真实状态

- `CURRENT_PHASE: Phase 8 COMPLETE`；Result Center、任务增量归属、SQLite v2、预览/搜索/导出及真实 XHS Search + Comments A/B 验收通过；
- 产品仓库已实现 Phase 1 CLI Contract：`backend/contract.py` 提供 `CrawlerRequest`、确定性命令构建和 Cookie 脱敏；
- `tests/test_contract.py` 覆盖 search/detail/creator、布尔值、数量边界、组合校验和 Cookie 脱敏；
- Phase 2 已实现 `ProcessManager`、`CrawlerGateway`、`MediaCrawlerCliEngine`、`RuntimeResolver`、stdout/stderr 独立捕获、有界脱敏日志和 Windows 进程树清理；
- Phase 3 已实现 `CrawlerTask`、集中状态转换、`SQLiteTaskRepository`、`TaskScheduler`、`TaskService`、启动恢复、任务快照和脱敏日志落盘；
- Phase 4 已实现产品 FastAPI composition root、任务 HTTP API、本地令牌认证、统一错误响应、脱敏日志读取和有界 WebSocket 事件；
- Phase 5 已实现 Tauri 2 + React + TypeScript + Vite + Ant Design 桌面骨架、HashRouter、全部主要页面，以及 Mock `TaskApiClient` 任务生命周期；
- Phase 6 已实现 Rust Backend 子进程生命周期、会话令牌、readiness、真实 `HttpTaskApiClient`、WebSocket 重连、关闭清理和断线重试 UI；
- Phase 7 已实现 XHS 安全默认表单、QR `WAITING_LOGIN` best-effort 状态、集中错误映射、输出证据、XHS URL/响应 token 脱敏及 Desktop 中文错误 UX；
- Phase 8 已实现 `TaskResult`、`ResultService`、SQLite 结果索引、JSONL/JSON/CSV 读取、Excel 元数据、脱敏预览/导出和 Desktop Result Center；
- 上游 `XHS_BROWSER_001` 最小补丁增加 browser mode CLI override、owned/unowned CDP cleanup 和 XHS Search count slicing；默认兼容行为保持不变，未新增依赖；
- 产品接口：任务控制/事件、`/api/results`、任务结果/记录/导出/打开目录，以及宿主专用的认证 `shutdown`；
- 上游本体自带的 `/api/crawler/*` 仅是只读参考，不属于产品调用链；
- CLI 的真实参数定义位于 `../MediaCrawler-main/cmd_arg/arg.py`；
- Tauri 默认使用真实本地 API；普通 Vite 浏览器开发和单元测试默认使用 Mock；
- 产品 Git 仓库位于 `E:\crawl\MediaCrawler-Desktop`；上游补丁文件和 SHA256 见 `docs/UPSTREAM_PATCHES.md`。

## 已确定决策

- V1：Windows；先完成小红书闭环，再接抖音和 Bilibili；
- 同时只运行一个采集进程；
- UI 不接触 CLI 参数；平台 core 仅允许已批准并记录的最小兼容补丁；
- 相同请求生成确定的参数数组；
- SQLite 保存任务元数据，每个任务使用独立结果目录；
- 不可靠的进度只显示计数，不显示伪百分比；
- 原始日志与用户日志分层，Cookie/凭据必须脱敏；
- 商业用途受仓库许可证限制，商业化前必须完成授权审查。
- 原始结果文件继续由上游负责；SQLite v2 只保存任务结果索引和同日文件内的增量记录区间；
- 所有结果预览和导出在 API/落盘边界脱敏，目录操作只接受仓库已索引的允许路径。

## 下一步（只做这一项）

Phase 9 — Other Platforms。Phase 8 已完成；开始前必须另行确认首个平台与最小闭环，不要同时铺开全部平台。

## 关键文件

```text
SDD.md                                                设计基线
HANDOFF.md                                            当前接手状态
backend/contract.py                                   产品请求校验、CLI 构建与日志脱敏
backend/runtime.py                                    异步进程、日志、退出结果与进程树清理
backend/engine.py                                     Gateway 与单实例 CLI Engine
backend/task.py                                       任务领域模型与合法状态转换
backend/task_repository.py                            SQLite schema v2 迁移与任务查询
backend/task_service.py                               Service、FIFO Scheduler、恢复与日志
backend/result.py                                     结果领域模型与稳定错误
backend/result_repository.py                          SQLite 结果索引
backend/result_service.py                             快照归属、格式读取、预览、导出与目录安全
backend/xhs_runtime.py                               XHS runtime event parser、输出证据与错误映射
backend/events.py                                     有界任务事件 broker
backend/api.py                                        FastAPI composition、HTTP/WS、本地认证
tests/test_contract.py                                Phase 1 测试
tests/test_runtime.py                                 Phase 2 生命周期测试
tests/test_smoke.py                                   真实 CLI help Gateway smoke
tests/test_tasks.py                                   Phase 3 持久化与生命周期测试
tests/test_xhs_runtime.py                             Phase 7 XHS 状态与错误映射测试
tests/test_api.py                                     Phase 4 API、认证、事件与 lifespan 测试
tests/test_results.py                                 Phase 8 归属、格式、迁移、安全与 API 测试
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
desktop/src/pages.tsx                                 Dashboard、任务、Result Center 与占位页面
desktop/src-tauri/src/lib.rs                          Tauri Backend launcher、监控与关闭
tests/test_desktop_integration.py                     真实 Uvicorn 网络与持久化集成测试
docs/DESKTOP_BACKEND_INTEGRATION.md                   Phase 6 生命周期、安全与 sidecar 接缝
docs/XHS_VERTICAL_SLICE.md                            Phase 7 能力审计、补丁解析与真实 smoke
docs/UPSTREAM_PATCHES.md                              上游批准补丁、哈希与重放说明
docs/RESULT_CENTER.md                                 Phase 8 结果契约、限制与真实 smoke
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

## 未决事项

- 上游补丁无独立 Git，升级后必须按 `docs/UPSTREAM_PATCHES.md` 重新审计和重放，不得盲目覆盖。
- 上游结果仍写入共享的 `data/xhs/<format>/`；Phase 8 以记录区间归属，若无关外部进程在同一任务窗口写同一文件，无法区分该外部增量。
- Phase 7 历史文件未做猜测性回填；只有 Phase 8 后捕获到明确启动快照的任务进入索引。
- Excel 当前只索引文件元数据；产品没有加入 openpyxl，因而不提供 workbook record preview。
- 没有文件 watcher；预览时发现文件缺失会标记 `missing`，后续外部移动/改写不会主动推送事件。
- JSONL/CSV 预览和全部导出为流式；上游 JSON 数组预览仍需整文档解析，只有实测大文件需要时再引入流式 JSON parser。
- Sub-comments 未验证；只有选定内容确实包含二级评论时再做最小真实验证。
- managed profile 本次每个新 crawler 进程仍需要 QR 确认；未新增凭据数据库或登录绕过。
- `npm run tauri dev` 被 Ctrl+C 强制中断时可能绕过 Rust 正常退出清理；正常窗口关闭已通过。开发中强制中断后应检查 8765，打包阶段再验证 OS kill/崩溃恢复。
- Windows Job Object 尚未引入；如果打包验证发现浏览器子进程会在树发现前脱离，再在打包阶段处理。
- Vite 生产构建当前有约 1.14 MB 单包警告；等真实页面或启动性能需要时再按路由拆包。
- SQLite schema v2 已确定；后续升级继续使用 `PRAGMA user_version`，不引入 Alembic。
- WebSocket 事件不重放；慢客户端收到 1013 后从 SQLite 任务详情恢复。
- Phase 6 开发 launcher 仍依赖仓库 `.venv` Python 环境；Phase 12 打包时替换为受控 sidecar。
- Backend 端口暂固定为 8765；占用时稳定报错，不接管或终止未知进程。
