# MediaCrawler Desktop — 软件设计说明（SDD）

> 状态：V1 设计基线
>
> 实现进度：Phase 9 COMPLETE；SDD 未定义后续阶段，等待明确指令
>
> 更新日期：2026-08-23
>
> 产品边界：MediaCrawler 是可替换的采集引擎；GUI 只通过本地 API 使用它。

产品代码位于本仓库。相邻的 `../MediaCrawler-main/` 是上游本体加经批准的 `XHS_BROWSER_001` 最小兼容补丁；补丁范围与哈希记录在 `docs/UPSTREAM_PATCHES.md`。桌面软件的新代码、测试和文档仍只放在本仓库，后续上游修改必须有新的明确理由。

## 1. 目标与范围

V1 将现有 MediaCrawler CLI 包装成本地可视化采集软件，使用户可以创建、停止和查看采集任务，而无需接触 Python、uv、Playwright 或 CLI 参数。

首个完整闭环覆盖 Windows + 小红书；Phase 9 已以哔哩哔哩作为第二个真实平台验证多平台架构。V1 同一时间只运行一个采集进程。

不在 V1 范围：多任务并发、远程/SaaS 部署、数据分析、定时任务、自动更新、验证码或风控绕过。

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
                                  上游结果文件 + SQLite 任务区间索引
```

Desktop 当前链路为 `Tauri Runtime → React Pages → TaskApiClient → HttpTaskApiClient → localhost FastAPI`。Tauri 生成仅限会话的随机令牌、启动并监控 Backend、等待服务身份/readiness，并在窗口关闭时请求 Uvicorn 正常退出；页面和组件仍只依赖 Task API 接口。浏览器开发和单元测试继续使用 Mock 实现。

强制边界：

- UI 不导入或调用 `media_platform/*`；
- 除已批准并记录的最小兼容补丁外，不修改 `../MediaCrawler-main/`，平台采集 core 不感知 GUI；
- CLI 参数只由后端构建；
- TaskService 管业务状态，CrawlerGateway 只管命令和进程；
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

任务元数据使用 SQLite。产品为每个任务建立独立元数据/日志目录：

```text
data/tasks/<task-id>/
├── task.json
├── logs/crawler.log
├── raw/
├── exports/
└── media/
```

SQLite 是任务列表的事实来源；`task.json` 用于导出和故障恢复。删除任务不得默认删除结果文件，文件删除需单独明确操作。

MediaCrawler 的采集结果仍写入引擎自身 `data/<platform>/<format>/`，并继续作为记录事实来源。Phase 8 通过启动前/终止后快照把新增记录区间归属到任务；JSONL/JSON/CSV 保存 `start_record + record_count`，Excel 保存文件元数据。SQLite 是结果索引事实来源，任务目录只保存元数据、日志和用户显式生成的脱敏导出，不搬运或改写上游文件。

标准库 SQLite schema v2 保留 `crawler_tasks`，并新增 `task_results`、`result_files`；v1 到 v2 使用 `PRAGMA user_version` 事务迁移。含 Cookie 的配置只在当前进程内存中保留明文；持久层仅保存脱敏值，因此这类排队任务重启后以 `MISSING_RUNTIME_SECRET` 失败。

## 6. 进程、日志与错误

- 只允许一个活动进程，其余任务保持 `pending`；
- 应用退出时先终止采集进程，再清理其浏览器子进程；
- 日志分为用户日志与原始日志；原始日志落到任务目录，API 默认返回脱敏日志；
- 无可靠总量时只显示计数，不伪造百分比；
- 后端错误统一映射为 `AUTH_REQUIRED`、`AUTH_EXPIRED`、`NETWORK_ERROR`、`PLATFORM_LIMIT`、`BROWSER_ERROR`、`PROXY_ERROR`、`INVALID_INPUT`、`PROCESS_CRASH`、`OUTPUT_ERROR`、`UNKNOWN`。

Phase 2 已实现 `asyncio.create_subprocess_exec` 运行时：stdout/stderr 并行独立消费，合并日志使用有界队列；停止时用 `psutil` 仅递归处理当前 crawler 的进程树，超时后强杀残留。开发环境由 `RuntimeResolver` 定位相邻引擎或 `MEDIACRAWLER_ENGINE_ROOT` 覆盖值，并使用 `uv` 启动。

Phase 4 的 HTTP 错误统一为 `{ "error": { "code": "...", "message": "..." } }`。任务响应是显式投影，不返回持久化配置、Cookie 或运行时凭据；日志从任务目录按尾部行数读取，并在 API 边界再次脱敏。

Phase 7 在产品层集中加入 XHS runtime event parser 和 error mapper。稳定 QR 等待/成功标记驱动 best-effort `WAITING_LOGIN`，稳定 store 标记提供最小输出证据；真实 Search、Detail、Creator、Comments、队列、停止和浏览器所有权验收见 `docs/XHS_VERTICAL_SLICE.md`。XHS URL 中的 token 与 Cookie 一样只在当前进程内存使用，进入内存日志、持久化或 API 前脱敏。

Phase 9 将平台差异集中到 `PlatformDefinition` / `PlatformAdapter` 注册表：任务能力与数量边界、runtime 标记、错误映射、结果目录/别名/字段归一化由同一权威源提供；Task、Scheduler、API、Desktop 和 Result Center 不新增平台专用状态机。`GET /api/platforms` 是 Desktop 表单的能力来源。产品当前只注册 XHS 与 Bilibili；审计矩阵和扩展规则见 `docs/PLATFORMS.md`、`docs/MULTI_PLATFORM.md`。

上游 `XHS_BROWSER_001` 仅增加 browser mode CLI override、managed/existing ownership cleanup 和 XHS Search remaining-count slicing。默认上游行为保持 existing；Desktop 显式选择 managed，并复用上游已有的系统 Chrome/Edge 启动器和隔离 profile，不新增 Playwright browser dependency。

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

Phase 8 已完成：任务增量归属、SQLite v2、格式适配、脱敏预览/导出、结果 API 与 Desktop Result Center 均通过自动化和真实 XHS Search + Comments 验收。

Phase 9 已完成：完整审计上游七个平台；产品注册 XHS 与 Bilibili；动态 New Task、平台能力校验、通用 runtime/error 映射和结果归一化通过自动化及真实 Tauri 验收。Bilibili Search 按其上游完整分页约束请求最小 20 条，两次结果区间不重叠；QR、FIFO、Stop、持久化、筛选、预览、导出和进程清理通过。第三个平台未加入，以避免在未完成同等真实验证时扩大产品支持面。SDD 未定义 Phase 9 之后的阶段，完成后停止并等待明确指令。

每阶段至少通过：确定性命令单测、进程启停测试、API 测试；真实平台 smoke test 使用平台可可靠支持的最低数量（XHS 为 1–3，Bilibili Search 为一页 20 条请求上限）。

## 9. 设计变更规则

实现与本文不一致时，不静默偏离：在同一变更中更新本文件，并在 `HANDOFF.md` 记录当前阶段和未决事项。未进入当前阶段的目录和抽象不提前创建。
