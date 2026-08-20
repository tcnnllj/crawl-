# MediaCrawler Desktop — 对话接手文档

> 给新对话：先读本文件，再读 `SDD.md`；不要把目标设计误认为已经实现。`../MediaCrawler-main/` 是只读参考，不得向其中新增或修改文件。
>
> 最后更新：2026-08-20

## 当前目标

在不修改各平台 crawler core 的前提下，把 MediaCrawler CLI 包装为 Windows 本地 GUI 数据采集软件。唯一调用链：`GUI → FastAPI → 后端服务 → CLI subprocess → MediaCrawler`。

## 当前真实状态

- `CURRENT_PHASE: Phase 6 complete`；
- 产品仓库已实现 Phase 1 CLI Contract：`backend/contract.py` 提供 `CrawlerRequest`、确定性命令构建和 Cookie 脱敏；
- `tests/test_contract.py` 覆盖 search/detail/creator、布尔值、数量边界、组合校验和 Cookie 脱敏；
- Phase 2 已实现 `ProcessManager`、`CrawlerGateway`、`MediaCrawlerCliEngine`、`RuntimeResolver`、stdout/stderr 独立捕获、有界脱敏日志和 Windows 进程树清理；
- Phase 3 已实现 `CrawlerTask`、集中状态转换、`SQLiteTaskRepository`、`TaskScheduler`、`TaskService`、启动恢复、任务快照和脱敏日志落盘；
- Phase 4 已实现产品 FastAPI composition root、任务 HTTP API、本地令牌认证、统一错误响应、脱敏日志读取和有界 WebSocket 事件；
- Phase 5 已实现 Tauri 2 + React + TypeScript + Vite + Ant Design 桌面骨架、HashRouter、全部主要页面，以及 Mock `TaskApiClient` 任务生命周期；
- Phase 6 已实现 Rust Backend 子进程生命周期、会话令牌、readiness、真实 `HttpTaskApiClient`、WebSocket 重连、关闭清理和断线重试 UI；
- 产品接口：`/api/health`、`/api/tasks`、`/api/tasks/{id}`、`start`、`stop`、`logs`、`events`，以及宿主专用的认证 `shutdown`；
- 上游本体自带的 `/api/crawler/*` 仅是只读参考，不属于产品调用链；
- CLI 的真实参数定义位于 `../MediaCrawler-main/cmd_arg/arg.py`；
- Tauri 默认使用真实本地 API；普通 Vite 浏览器开发和单元测试默认使用 Mock；
- 产品 Git 仓库位于 `E:\crawl\MediaCrawler-Desktop`；`../MediaCrawler-main/` 本体没有改动。

## 已确定决策

- V1：Windows；先完成小红书闭环，再接抖音和 Bilibili；
- 同时只运行一个采集进程；
- 不侵入 `media_platform/*`，UI 不接触 CLI 参数；
- 相同请求生成确定的参数数组；
- SQLite 保存任务元数据，每个任务使用独立结果目录；
- 不可靠的进度只显示计数，不显示伪百分比；
- 原始日志与用户日志分层，Cookie/凭据必须脱敏；
- 商业用途受仓库许可证限制，商业化前必须完成授权审查。

## 下一步（只做这一项）

Phase 7 — XHS Vertical Slice。只做小红书最小真实闭环，不提前扩平台或结果中心。

## 关键文件

```text
SDD.md                                                设计基线
HANDOFF.md                                            当前接手状态
backend/contract.py                                   产品请求校验、CLI 构建与日志脱敏
backend/runtime.py                                    异步进程、日志、退出结果与进程树清理
backend/engine.py                                     Gateway 与单实例 CLI Engine
backend/task.py                                       任务领域模型与合法状态转换
backend/task_repository.py                            SQLite schema v1 与任务查询
backend/task_service.py                               Service、FIFO Scheduler、恢复与日志
backend/events.py                                     有界任务事件 broker
backend/api.py                                        FastAPI composition、HTTP/WS、本地认证
tests/test_contract.py                                Phase 1 测试
tests/test_runtime.py                                 Phase 2 生命周期测试
tests/test_smoke.py                                   真实 CLI help Gateway smoke
tests/test_tasks.py                                   Phase 3 持久化与生命周期测试
tests/test_api.py                                     Phase 4 API、认证、事件与 lifespan 测试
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
desktop/src/pages.tsx                                 Dashboard、任务与占位页面
desktop/src-tauri/src/lib.rs                          Tauri Backend launcher、监控与关闭
tests/test_desktop_integration.py                     真实 Uvicorn 网络与持久化集成测试
docs/DESKTOP_BACKEND_INTEGRATION.md                   Phase 6 生命周期、安全与 sidecar 接缝
pyproject.toml                                        Python 项目与测试配置
../MediaCrawler-main/api/main.py                         FastAPI 入口与环境检查（只读）
../MediaCrawler-main/api/routers/crawler.py              当前控制 API（只读）
../MediaCrawler-main/api/schemas/crawler.py              当前请求/状态模型（只读）
../MediaCrawler-main/api/services/crawler_manager.py     当前命令构建与进程管理（只读）
../MediaCrawler-main/cmd_arg/arg.py                      CLI 参数事实来源（只读）
../MediaCrawler-main/main.py                             MediaCrawler CLI 入口（只读）
../MediaCrawler-main/LICENSE                             使用限制（只读）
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

需要验证本体时，从工作区进入其目录执行；只允许运行，不修改文件：

```powershell
Set-Location ..\MediaCrawler-main
uv run python main.py --help
uv run pytest
uv run uvicorn api.main:app --port 8080
```

真实平台 smoke test 会打开浏览器并访问平台，除非用户明确要求，否则不要自动执行。

## 接手检查清单

1. 读取 `SDD.md`、本文件和将要修改的完整代码；
2. 查看工作区变更并保留用户已有修改；不得修改或向 `../MediaCrawler-main/` 新增文件；
3. 搜索所有调用方后再改共享函数；
4. 只实现“下一步”，不要提前创建完整目标目录树；
5. 完成后运行最小相关测试，并更新本文件的真实状态、下一步、验证结果和未决事项；
6. 不在文档、日志或回复中粘贴 Cookie、令牌、代理密码、浏览器 Profile 数据。

## 持续交付规则

- 在一个 Phase 完成、下一步改变、设计边界改变或出现重要阻塞时，同步更新本文件；不要为无实质变化的中间步骤刷写文档。
- 每次交付前必须运行与改动范围匹配的最小测试；未运行或失败时必须在本文件和交付说明中明确记录原因。

## 最近验证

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

## 未决事项

- Windows Job Object 尚未引入；如果打包验证发现浏览器子进程会在树发现前脱离，再在打包阶段处理。
- Vite 生产构建当前有约 1.14 MB 单包警告；等真实页面或启动性能需要时再按路由拆包。
- SQLite schema v1 已确定；后续升级继续使用 `PRAGMA user_version`，不引入 Alembic。
- WebSocket 事件不重放；慢客户端收到 1013 后从 SQLite 任务详情恢复。
- Phase 6 开发 launcher 仍依赖仓库 `.venv` Python 环境；Phase 12 打包时替换为受控 sidecar。
- Backend 端口暂固定为 8765；占用时稳定报错，不接管或终止未知进程。
