# MediaCrawler Desktop SDD

> 状态：产品设计基线
>
> 更新日期：2026-09-07
>
> 当前进度：Phase 12.4 PASS，Phase 13 PASS，Phase AI-1 PASS，Phase AI-2 PASS。下一步从 Phase AI-3 Agent Runtime 设计开始。

## 1. 产品定位

MediaCrawler Desktop 是本地优先的多平台数据采集与分析平台。当前产品已完成 Windows 桌面打包、七平台采集闭环、Result Center、Account Center、Settings、Model Adapter 和 Tool Registry。

长期 AI 目标是：用户用自然语言提出研究需求，AI Agent 规划采集、调用受控工具、等待结果、分析 Result Center 数据并生成带来源的报告。

当前不是云产品，不部署远程 backend、云数据库或 worker；所有产品能力继续运行在本机。

## 2. 当前架构

```text
Desktop UI
→ localhost FastAPI
→ TaskService
→ Scheduler
→ CrawlerGateway
→ MediaCrawler CLI subprocess
→ PlatformAdapter / Platform Registry
→ Result Center + SQLite index
```

Tauri release 使用 bundled `backend.exe` 和 audited MediaCrawler runtime。SQLite、tasks、logs、exports、browser profiles 和 results 都写入 Tauri AppLocalData。开发模式仍使用仓库 Python/uv 和相邻 upstream engine。

强制边界：

- UI 不导入或调用 `media_platform/*`。
- TaskService 管业务状态；CrawlerGateway 管命令和进程。
- 新平台只能通过 `PlatformAdapter` 注册。
- Result Center 是结果读取、预览、导出和归属校验的唯一边界。
- AI 不得绕过 TaskService、Scheduler、CrawlerGateway、PlatformAdapter 或 Result Center。
- Cookie、token、完整命令和 browser profile 不得进入普通日志、任务 JSON、API 响应、报告或导出。

## 3. 当前平台

| Platform | ID | Search | Detail | Creator | Comments | SubComments | Real Search |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 小红书 | `xhs` | yes | yes | yes | yes | yes | PASS |
| 哔哩哔哩 | `bili` | yes | yes | no | yes | yes | PASS |
| 抖音 | `dy` | yes | yes | no | yes | yes | PASS |
| 快手 | `ks` | yes | yes | no | yes | yes | PASS |
| 微博 | `wb` | yes | yes | no | yes | yes | PASS |
| 百度贴吧 | `tieba` | yes | yes | yes | yes | yes | PASS |
| 知乎 | `zhihu` | yes | yes | no | yes | yes | PASS |

能力、数量边界、登录方式、结果集、命令映射、runtime marker 和错误映射的唯一权威是 `backend/platforms.py`。

## 4. 任务契约

创建任务输入：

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

任务状态：

```text
pending → queued → starting → waiting_login|running → completed|failed
running|waiting_login → stopping → cancelled
```

核心 API：

```text
GET    /api/health
GET    /api/platforms
POST   /api/tasks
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

本地控制面默认监听 `127.0.0.1:8765`。除 `/api/health` 外，HTTP 使用 Bearer token；WebSocket 通过 `Sec-WebSocket-Protocol` 传 token。

## 5. 数据与安全

生产数据根为 AppLocalData：

```text
data/
├── app.db
├── tasks/
├── exports/
├── logs/
├── browser_profiles/
└── results/
```

SQLite 当前 schema v7，保存任务、结果索引、非敏感账号状态、非敏感设置、数据根和可信删除根。历史推导 root 默认不授予递归删除权限。

清理和导出规则：

- 任务、日志、导出、结果目录必须位于已验证可信根内。
- Result Center 每次读取 indexed path 时重新做 canonical/trusted root 校验。
- 预览、`raw_sanitized`、JSON/JSONL/CSV export 共用递归脱敏边界。
- CSV export 防公式注入。
- Excel 当前只索引元数据，不做 record preview。

## 6. 已完成阶段

- Phase 1-8：CLI contract、process runtime、TaskService、API、Desktop scaffold、desktop/backend integration、XHS slice、Result Center。
- Phase 9：Platform Registry 与 Bilibili 多平台验证。
- Phase 10：Account Center 与 managed profile/session 状态。
- Phase 11：Settings、Data/Proxy/Advanced、Environment Doctor。
- Phase 12.1-12.4：生产 sidecar、audited runtime、Tauri NSIS installer、clean Windows verification。
- Phase 13：七平台统一采集闭环真实验证。
- Security & Build Hardening：脱敏、路径、清理、release runtime 和 upstream baseline 分类。
- Final Pre-AI Review：进入 AI 前的安全与架构边界复核。
- Phase AI-1：Model Adapter。
- Phase AI-2：Tool Registry。

## 7. Phase AI-1 Model Adapter

`backend/model_adapter.py` 是外部模型 API 的唯一边界，当前支持：

- OpenAI-compatible Chat Completions
- Qwen API
- DeepSeek API
- Claude Messages API
- Gemini Generate Content API
- Custom Endpoint

已实现普通响应、SSE 流式、总超时、取消传播、usage 归一化和稳定错误码。API key 使用 `SecretStr`，只进认证 header；配置 repr、校验错误、模型错误不回显输入、凭据、远端响应体或底层异常。

Model Adapter 只做协议翻译：`ToolDefinition` 映射到 provider tool schema，provider tool call 响应归一化为 `ToolCall`。它不执行工具、不调用 TaskService、不查 Result Center。

当前没有实现 Model API 路由、设置持久化、UI、embeddings、multimodal、retry、provider SDK、AgentService 或 Planner。

## 8. Long Term AI Agent Architecture

```text
User Request
→ AI Agent Gateway / AgentService
→ Task Planner
→ controlled Tool Registry
→ Multi Platform Orchestrator
→ TaskService
→ Scheduler
→ CrawlerGateway
→ PlatformAdapter / Platform Registry
→ Result Center
→ AI Analysis / Report Generator
```

未来组件职责：

- AgentService：接收自然语言需求，协调 Agent Runtime 和任务状态；不直接采集、不读数据库、不执行 shell。
- Agent Runtime：只做 reasoning/planning/tool calling，不持有 OS、crawler、database 或 filesystem 能力。
- Tool Registry：唯一业务工具边界。
- Task Planner：把目标转换为平台、时间范围、关键词、采集类型和数量边界。
- Multi Platform Orchestrator：把计划转成现有 TaskService 任务，不建立第二套任务系统。
- Report Generator：只分析 Result Center 明确归属的数据，输出带来源报告。

预留未来表，不在当前阶段创建：

```text
agent_tasks: id, user_prompt, generated_plan, status, created_at
analysis_reports: id, agent_task_id, model, content, sources, created_at
```

## 9. Phase AI-2 Tool Registry

`backend/tool_registry.py` 是 AI 工具定义和执行的唯一边界，统一内部契约：

```text
ToolDefinition: name, description, input_schema
ToolCall: id, name, arguments
ToolResult: call_id, tool_name, success, data, error_code, error_message
```

当前只实现以下 allowlisted 工具：

```text
platform_search()
platform_detail()
platform_comments()
query_results()
analyze_dataset()
generate_report()
```

验收边界：

- `platform_*` 只能通过 `TaskService` 创建/启动任务。
- `query_results()` 只能通过 `ResultService` 查询任务归属数据。
- `analyze_dataset()` 和 `generate_report()` 在 AI-2 中注册但返回 unavailable，不实现分析或报告引擎。
- 工具输入必须校验 allowlist、平台能力、crawler type、数量范围和任务归属。
- 不创建 Agent Task 表、不接自然语言 Planner、不接 Desktop AI UI、不改七平台采集链路。

稳定工具错误：

```text
TOOL_NOT_FOUND
TOOL_INVALID_ARGUMENTS
TOOL_UNAVAILABLE
TOOL_EXECUTION_FAILED
TOOL_FORBIDDEN
TOOL_BUSY
```

## 10. Non-goals

- 云部署、Docker server、远程 worker 或远程数据库。
- 本地模型权重管理、GPU 管理、训练、模型文件导入或模型部署。
- 未批准修改 `../MediaCrawler-main/`。
- 绕过现有 TaskService、Scheduler、CrawlerGateway、PlatformAdapter 或 Result Center。
- 为未来阶段创建空目录、空类或占位 API。

## 11. 设计变更规则

实现与本文不一致时，必须在同一变更中更新 `SDD.md` 和 `HANDOFF.md`。未进入当前阶段的目录、表和抽象不提前创建。
