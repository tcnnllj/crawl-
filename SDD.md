# MediaCrawler Desktop SDD

> 状态：产品设计基线
>
> 更新日期：2026-09-13
>
> 当前进度：Phase 12.4 PASS，Phase 13 PASS，Phase AI-1 PASS，Phase AI-2 PASS，Phase AI-3 Agent Runtime PASS，Phase AI-4 Analysis / Report Generator PASS，Phase AI-5 Model Settings + Windows Secure Credential Store + Local Agent API PASS，Phase AI-6 Desktop AI Workspace PASS；AI-7 最小安全加固、模型可见工具契约修复、全量回归与 installer build 已完成并作为 V1 源码快照提交，但真实模型/平台与 clean-install 验收尚未完成。V2 产品需求已形成执行方案，尚未实现。

## 1. 产品定位

MediaCrawler Desktop 是本地优先的多平台采集与分析平台。当前产品已完成 Windows 桌面打包、七平台采集闭环、Result Center、Account Center、Settings、Model Adapter、Tool Registry、内存 Agent Runtime、bounded Analysis/Report、本地 Bearer-protected 模型设置 / Agent API，以及 Desktop AI Workspace。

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

SQLite 当前 schema v8，保存任务、结果索引、非敏感账号状态、非敏感设置、数据根、可信删除根和非秘密 Model Profile 元数据/默认 profile 引用；模型 API key 仅存 Windows Credential Manager。历史推导 root 默认不授予递归删除权限。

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
- Phase AI-3：Agent Runtime（独立内存服务与 mocked 测试，无产品 API/UI 入口）。
- Phase AI-4：受限 Result Center 分析和带来源 Markdown 报告（内存结果、mocked 测试，无产品 API/UI 入口）。
- Phase AI-5：非秘密 Model Profile SQLite 配置、当前用户 Windows Credential Manager API Key 存储和受保护的本地 Agent API。
- Phase AI-6：Desktop AI Workspace 与 AI 模型设置 UI；复用现有 `TaskApiClient`、AI-5 API、DesktopRuntime 和 Tauri 安全边界，不新增后端协议、持久化或 WebView 权限。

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

AI-3 补齐了统一 `ModelMessage.tool_calls/tool_result` 对话往返及调用/结果配对校验，供应商格式继续只由 Model Adapter 翻译。只读普通文本和工具调用，忽略 reasoning/thought；带 `thoughtSignature` 的 Gemini 工具响应在执行前返回 `MODEL_RESPONSE_INVALID`，本阶段不保留此元数据，因此不支持需要签名续轮的 Gemini 模型。

AI-1 本身没有引入 embeddings、multimodal、retry、provider SDK、AgentService、Planner 或云端产品入口；Desktop AI Workspace 已在 AI-6 完成。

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
get_task_status()
query_results()
analyze_dataset()
generate_report()
```

验收边界：

- `platform_*` 只能通过 `TaskService` 创建/启动任务。
- 三个 `platform_*` 的模型可见 `platform` enum/名称直接派生自现有 `PlatformRegistry`，不维护第二份平台列表；`platform_search.maxItems` 同时说明当前平台的最小值。Registry/`CrawlerRequest` 仍是实际执行时的唯一校验权威。
- `get_task_status()` 只能通过 `TaskService` 查询状态并在总等待上限内轮询；终态时只经 `ResultService` 返回脱敏 dataset metadata，不读取 SQLite、不检查进程、不控制 crawler。
- `get_task_status.taskId` 应来自 `platform_*` 的返回值或用户明确提供的 ID，不能用猜测 ID 作健康检查；不存在的 ID 归为 `TOOL_INVALID_ARGUMENTS`，不泄露底层异常。
- `query_results()` 只能通过 `ResultService` 查询任务归属数据。
- `analyze_dataset()` 和 `generate_report()` 由 AI-4 实现；它们只经 `AnalysisService → ResultService` 处理 task/dataset 明确归属的脱敏数据。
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

## 10. Phase AI-3 Agent Runtime

状态：**PASS**。Model Adapter 80、Tool Registry 13、Agent Runtime 54 项通过；完整 Python 282 passed / 4 skipped，保留 1 个已有 StarletteDeprecationWarning。compileall、diff check、focused review 均 PASS（P0/P1/重要 P2 open = 0）；没有新增依赖，没有运行真实模型或平台。

`backend/agent_runtime.py` 提供独立、单次运行的内存服务：

```text
AgentRuntime(model: ModelAdapter, registry: ToolRegistry)
  .run(AgentRequest) -> AgentResponse

AgentRequest: prompt, max_steps=8, system_instruction?, timeout_seconds=300
AgentResponse: text, status, steps, tool_calls_count, error_code?, model_error_code?
```

模型引用绑定到 Runtime，不在每个请求中重复配置。`steps` 是已开始的模型调用数，`tool_calls_count` 是已开始的 Registry 调用数。没有 AgentStep 历史、日志、完整 prompt/参数/结果记录或内部推理存储；运行结束后上下文释放。

- `max_steps` 只接受整数 1..20，每轮最多 8 个 ToolCall；整批数量和重复调用 ID 在任何工具执行前检查。
- 工具严格串行，仅经 `ToolRegistry.execute()` 做 allowlist/schema/handler 校验；每次模型调用只发送 Registry 的 `ToolDefinition`。
- `platform_search/detail/comments` 仍然只创建并排队现有任务，返回 `taskId/status`，不意味着采集完成。`get_task_status(taskId, waitSeconds?)` 是唯一等待桥接：最多等待 120 秒、固定轮询、传播取消，且只在终态返回 Result Center 已归属的 dataset ID/type/format/count；已排队任务的生命周期继续由 TaskService 管理。
- `query_results` 仍要求已有 `taskId/datasetId`，默认 20 条、最多 50 条，继续使用 ResultService 归属校验和 Registry 50,000 字符结果上限。
- Runtime 在有 ResultService 时将其 Model Adapter 绑定到 Registry 的内存 `AnalysisService`；`analyze_dataset` 和 `generate_report` 不改变现有 loop、也不创建第二个 Agent loop。
- 整次运行使用同一个单调时钟 deadline，默认 300 秒、可配置范围 `(0, 600]`；等待模型/工具时传播取消。现有同步 handler 不能被 asyncio 抢占，返回后立即检查 deadline，不继续执行后续调用；Runtime 不创建线程或管理 crawler 进程。
- `CancelledError` 直接向上传播到调用方/现有工具取消路径。取消 Agent 不自动撤回此前已排队任务，不引入第二套任务所有权或 stop 语义。
- 上下文上限为 200,000 个 JSON 字符（`ensure_ascii=False`、紧凑分隔符，计入工具定义和消息的统一契约序列化）；每次追加后和模型调用前检查。最终文本另限 200,000 字符。这是字符预算，不估算 token，不引入 tokenizer。
- prompt、普通 assistant text、工具回传复用 `redact_text/sanitize_recursive`；Model Adapter 也会按当前配置的精确 credential 再次清理 provider-controlled text/ToolCall data。工具失败只回传安全错误码和静态消息；对平台参数和 taskId 有固定的纠正提示，但不回显异常、traceback 或 provider body。
- 未知/无效/unavailable/handler 失败作为 ToolResult 交回模型，允许下一轮纠正；模型错误终止运行，仅保留 allowlisted 子码。

稳定 Runtime 错误：`AGENT_REQUEST_INVALID`（请求构造异常）、`AGENT_MODEL_ERROR`、`AGENT_STEP_LIMIT`、`AGENT_TOOL_CALL_LIMIT`、`AGENT_CONTEXT_LIMIT`、`AGENT_TIMEOUT`、`AGENT_ERROR`。运行错误返回 `status=error`、空文本和已开始的调用计数；成功返回 `status=completed`。

AI-5 已提供只绑定现有本地 Bearer session 的 HTTP Agent API；AI-6 已提供单次 Desktop AI Workspace。当前仍没有 durable Agent Task、conversation persistence、完整 Planner 或云端入口。

## 11. Phase AI-4 Analysis / Report Generator

状态：**PASS**。`backend/analysis_service.py` 通过 Model Adapter 对 Result Center 的 task/dataset 数据做受限分析，并把结构化报告能力接回现有 Tool Registry。没有新增依赖、表、迁移、文件输出或 API/UI。

```text
analyze_dataset(taskId, datasetId, analysisGoal, maxRecords?, timeoutSeconds?)
→ AnalysisService
→ ResultService.get_records()（每页最多 50）
→ bounded chunks → ModelAdapter → AnalysisResult

generate_report(AnalysisResult, timeoutSeconds?)
→ in-memory allowlisted AnalysisResult
→ ModelAdapter → ReportResult + Markdown
```

- `AnalysisRequest` 只接受 `taskId/datasetId`、目标和受限参数；`AnalysisResult` 返回摘要、observations/inferences、`SourceRef`、已分析条数、warnings 和真实模型 usage（若有）。`SourceRef` 只包含 task/dataset/record/platform/已脱敏 URL，不含路径或 SQLite 信息。
- `ReportResult` 返回 title、executive summary、sections、findings、limitations、sources 和受限 Markdown。报告的 sources 来自本次 AnalysisResult；内存 `analysisId` 与完整结构必须匹配，模型伪造/篡改 record ID、task ID 或数据集会返回 `REPORT_SOURCE_INVALID`。
- 分析上限：最多 200 records、每次 ResultService 读取最多 50、单 record 2,000 JSON chars、单 chunk 12,000 chars、最多 8 chunks、汇总输入 50,000 chars。超过安全上限返回 `ANALYSIS_DATA_TOO_LARGE`；不使用 provider context 最大值或 tokenizer。
- 模型输出是普通 JSON，经 Pydantic 校验；不使用 provider JSON mode。malformed 输出分别映射 `ANALYSIS_RESPONSE_INVALID` / `REPORT_RESPONSE_INVALID`；ModelAdapter/总 deadline 失败映射 `ANALYSIS_MODEL_ERROR` / `REPORT_MODEL_ERROR`；取消继续向上传播。
- Dataset 和 analysis/report 文本持续经 `sanitize_recursive/redact_text`。system prompt 明确将采集记录和已分析内容视为不可信 DATA，不能改变工具或系统权限。
- 没有 `analysis_reports` 表。AnalysisResult allowlist 仅限进程内最近 64 个结果，重启后失效；没有任意文件、SQL、数据库直连、crawler、browser 或 shell 能力。

## 12. Phase AI-5 Model Settings + Windows Secure Credential Store + Local Agent API

状态：**PASS**。SQLite schema v8 新增 `model_profiles` 和 `application_settings.default_model_profile_id`，仅保存名称、现有 `ModelProvider` 值、模型名、可选 endpoint、timeout、enabled、内部 credential reference 与时间戳。API key、token、Authorization header、password 与 credential blob 不进入 SQLite、日志、任务文件或普通文件。

`backend/credential_store.py` 以 stdlib `ctypes` 调用 Windows Credential Manager 的 current-user generic credential API；无需管理员、服务、provider SDK 或新增依赖。稳定 target 格式为 `mediacrawler-desktop:model:<uuid4-hex>`，只能由服务端从 profile ID 派生，API 永远不能提交或读取 target。Profile 删除先删 credential（缺失视作成功），再删 SQLite；数据库失败时 profile 保留为无 credential 的可重试状态。

`backend/model_settings.py` 是唯一的 Model Profile / credential orchestration 边界。它复用 `ModelProvider`、`ModelConfig` 与 API-key header-safe validation；运行时才将短暂读取的 secret 放入 `SecretStr → ModelConfig → ModelAdapter`。`ModelAdapter`、`ToolRegistry` 和 `AgentRuntime` 不知道 Credential Manager。Connection Test 只发送固定最小文本请求，不执行 Agent 或工具。

本地 API 继续仅监听 loopback，并使用现有 Bearer session token：Model Profile CRUD、credential set/delete、connection test 与 `POST /api/ai/agent/run` 都是本阶段后端入口。每个 Agent request 创建新的 `ModelAdapter`、`ToolRegistry` 和 in-memory `AgentRuntime`，防止 profile 间 adapter/analysis 状态复用；没有 Agent/Report 数据表、运行持久化或自动断线取消。

## 13. Phase AI-6 Desktop AI Workspace

状态：**PASS**。Desktop 使用现有 `TaskApiClient` / `HttpTaskApiClient` 为 AI-5 的真实 HTTP 契约增加 Model Profile CRUD、凭据写入/删除、连接测试和单次 Agent 运行；没有新增 `AiApiClient`、直接 `fetch`、WebSocket 或 Desktop backend 生命周期。

- `/#/settings?tab=ai` 提供 Profile 列表、新建、编辑、删除、默认模型、启用状态、凭据状态、凭据更新/删除和连接测试。提供商值与 AI-5 的 `ModelProvider` 一致；模型名是文本输入，不伪造模型发现列表。
- API Key 仅是受控 `Input.Password` 的当前表单内存值；保存成功后立即清空。页面不读取、显示、持久化、日志化或在错误提示中回显 API Key；只使用后端的 `credentialPresent` 投影。
- 已有凭据时，Desktop 禁止在 UI 中修改 provider 或 endpoint，并提示先删除 API Key；后端仍为唯一权威。删除 Profile/凭据均需确认。
- `/#/ai` 对已启用的 Profile 提供选择，默认选择后端 `isDefault`；Custom Endpoint 在服务端允许时可没有凭据，其他 provider 仍要求凭据。无可用模型时显示设置入口；单次同步运行只有 idle/running/completed/failed 状态，并禁止重复提交。
- Agent 输出是 React 转义的预格式化文本，不执行模型返回的 HTML、脚本或链接；不显示 hidden reasoning、chain of thought 或 scratchpad。当前结果只保留在页面内存，后端重启或刷新会丢失。
- Tauri capability 保持 `core:default`，无 shell、filesystem、opener、sidecar 或 crawler 权限扩张；无新增依赖。

## 14. Non-goals

- 云部署、Docker server、远程 worker 或远程数据库。
- 本地模型权重管理、GPU 管理、训练、模型文件导入或模型部署。
- 未批准修改 `../MediaCrawler-main/`。
- 绕过现有 TaskService、Scheduler、CrawlerGateway、PlatformAdapter 或 Result Center。
- 为未来阶段创建空目录、空类或占位 API。

## 15. V2 Planning Snapshot

V2 需求已整理到 `docs/DEEP_REVIEW_2026-09-13.md`。计划范围包括：模型调用只保留 API 入口、普通用户界面隐藏模型名称与 endpoint、多平台多消息源自适应权重、视频内容解析、AI-only 爬取、可替换可勾选爬虫引擎，以及面向新手的前端精简。

这些能力尚未进入产品代码。实现时必须继续沿用本 SDD 的安全边界：模型凭据不落明文，AI 不绕过 TaskService / Scheduler / CrawlerGateway / PlatformAdapter / Result Center，证据和权重必须可审计，视频解析必须保留来源、时间戳和覆盖率。

### V2-0 Contract Freeze

CURRENT IMPLEMENTED BASELINE:

- Product is a local-first desktop crawler and analysis workbench. It has Task, Result Center, Account Center, Settings, Model Profiles, one-shot in-memory Agent runs, and seven verified platform adapters.
- New crawler work still persists as `CrawlerTask`; there is no durable Research database, Evidence table, Engine Registry, or persistent Report entity.
- Result Center still indexes current crawler output ranges. It can preserve legacy/unowned files during clear, but it does not yet prove immutable historical Evidence content.
- Model Settings still expose provider/model/endpoint fields to the technical settings UI.

V2 TARGET:

- Product positioning: a local multi-source AI research tool.
- Target user flow: `Research -> AI planning -> platform/engine collection -> Evidence -> Analysis -> Report`.
- Future Research: all new user-initiated collection belongs to a Research. V2-0 does not create Research tables.
- Future Evidence: reports cite versioned Evidence. V2-0 does not create Evidence tables and leaves R04 open for N09.
- Future Engine: Platform (`xhs`, `bili`, `dy`, `ks`, `wb`, `tieba`, `zhihu`) and Engine are separate concepts. V2-0 does not implement an Engine Registry.
- Future model connection: ordinary users should see service provider + API Key; model/endpoint/protocol move internal later. V2-0 does not migrate the Model Settings UI.

V2-0 closes only the foundation safety/runtime items R01, R02, R03, and R05. R04, R06, and the remaining review debt stay open for their planned later stages.

## 16. 设计变更规则

实现与本文不一致时，必须在同一变更中更新 `SDD.md` 和 `HANDOFF.md`。未进入当前阶段的目录、表和抽象不提前创建。
