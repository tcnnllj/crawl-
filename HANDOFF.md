# MediaCrawler Desktop — 对话接手文档

> 给新对话：先读本文件，再读 `SDD.md`；不要把目标设计误认为已经实现。`../MediaCrawler-main/` 是只读参考，不得向其中新增或修改文件。
>
> 最后更新：2026-08-18

## 当前目标

在不修改各平台 crawler core 的前提下，把 MediaCrawler CLI 包装为 Windows 本地 GUI 数据采集软件。唯一调用链：`GUI → FastAPI → 后端服务 → CLI subprocess → MediaCrawler`。

## 当前真实状态

- `CURRENT_PHASE: Phase 3 complete`；
- 产品仓库已实现 Phase 1 CLI Contract：`backend/contract.py` 提供 `CrawlerRequest`、确定性命令构建和 Cookie 脱敏；
- `tests/test_contract.py` 覆盖 search/detail/creator、布尔值、数量边界、组合校验和 Cookie 脱敏；
- Phase 2 已实现 `ProcessManager`、`CrawlerGateway`、`MediaCrawlerCliEngine`、`RuntimeResolver`、stdout/stderr 独立捕获、有界脱敏日志和 Windows 进程树清理；
- Phase 3 已实现 `CrawlerTask`、集中状态转换、`SQLiteTaskRepository`、`TaskScheduler`、`TaskService`、启动恢复、任务快照和脱敏日志落盘；
- 已有 FastAPI 和单例 `CrawlerManager`，可启动/停止一个 CLI 进程并读取日志；
- 已有接口：`/api/crawler/start`、`stop`、`status`、`logs`，以及 WebSocket 和数据路由；
- API 请求模型位于 `../MediaCrawler-main/api/schemas/crawler.py`，CLI 构建位于 `../MediaCrawler-main/api/services/crawler_manager.py::_build_command`；
- CLI 的真实参数定义位于 `../MediaCrawler-main/cmd_arg/arg.py`；
- 尚无 FastAPI 产品控制面、结果路由和桌面 GUI；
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

Phase 4 — FastAPI Task Control Plane / WebSocket Events。不要在未明确开始 Phase 4 前实现。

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
tests/test_contract.py                                Phase 1 测试
tests/test_runtime.py                                 Phase 2 生命周期测试
tests/test_smoke.py                                   真实 CLI help Gateway smoke
tests/test_tasks.py                                   Phase 3 持久化与生命周期测试
tests/fixtures/fake_process.py                        可控测试子进程
docs/PROCESS_RUNTIME.md                               Phase 2 运行时说明
docs/TASK_RUNTIME.md                                  Phase 3 任务运行时说明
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

## 未决事项

- Windows Job Object 尚未引入；如果打包验证发现浏览器子进程会在树发现前脱离，再在打包阶段处理。
- 桌面壳最终采用 Tauri + React，还是先沿用现有 WebUI 做 MVP；在后端黑箱链路稳定前无需决定。
- SQLite schema v1 已确定；后续升级继续使用 `PRAGMA user_version`，不引入 Alembic。
- 操作系统安全存储方案留到账号中心阶段决定。
