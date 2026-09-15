# MediaCrawler Desktop SDD

更新：2026-09-15。本文维护当前设计与 V2 迁移边界；阶段状态和验证记录见 [HANDOFF](HANDOFF.md)，问题与执行计划见 [Deep Review](docs/DEEP_REVIEW_2026-09-13.md)。

## CURRENT IMPLEMENTED BASELINE

当前是本地优先的多平台采集与分析桌面应用，已具备 Task、Result Center、Account Center、Settings、API Connections、内部 Model Catalog/Router 和单次内存 Agent 工作区。Windows 安装版基础链路、七平台真实 Search 已验证，AI-1 至 AI-6 已完成；AI-7 为源码快照，真实模型/平台 Agent E2E 与 clean-install AI 验收仍未完成。

V2-0 / V2-1 曾被标记完成，后续审查撤销了 R01、R02、R05 与 N03 的结论；V2-R1 已以回归和完整门禁重新验证。普通 API 接入仍是“选择内置服务商并保存 Key”，真实模型、Endpoint、协议和角色候选由内部目录/路由管理。当前采集仍持久化为 `CrawlerTask`，结果仍由 Result Center 索引；Research、版本化 Evidence、Engine Registry、多模态能力探测和持久 Report 尚未实现。

## 架构与边界

```text
Desktop UI -> TaskApiClient -> localhost FastAPI -> TaskService
-> Scheduler -> CrawlerGateway -> MediaCrawler CLI / PlatformAdapter
-> Result Center + SQLite index

AI Workspace -> AgentRuntime -> ModelAdapter + ToolRegistry
ToolRegistry -> TaskService / AnalysisService -> ResultService
```

| 边界 | 职责与权威来源 |
| --- | --- |
| Desktop | Tauri 2、React、TypeScript；页面通过统一 TaskApiClient 访问后端，Rust 管理子进程生命周期。见 [Desktop Architecture](docs/DESKTOP_ARCHITECTURE.md) |
| TaskService / Scheduler | 业务校验、默认配置、状态持久化和单采集进程 FIFO。见 [Task Runtime](docs/TASK_RUNTIME.md) |
| CrawlerGateway | CLI 参数和进程控制；Task/UI 不接触 shell、CLI flags 或上游模块。见 [Process Runtime](docs/PROCESS_RUNTIME.md) |
| PlatformRegistry / PlatformAdapter | 平台能力、数量边界、登录、结果集及错误映射只维护在 [platforms.py](backend/platforms.py)。见 [平台矩阵](docs/PLATFORMS.md)、[扩展规则](docs/MULTI_PLATFORM.md) |
| ResultService | 结果归属、读取、预览和导出的唯一业务边界。见 [Result Center](docs/RESULT_CENTER.md) |
| ModelAdapter / ToolRegistry | 模型协议翻译与受控工具执行分离；AI 沿用现有任务和结果链路 |

开发模式使用仓库 Python/uv 和相邻 `../MediaCrawler-main/`；release 使用 bundled `backend.exe` 和 audited engine，默认可写数据位于 AppLocalData。启动、就绪认证和关闭契约见 [Backend Integration](docs/DESKTOP_BACKEND_INTEGRATION.md)。

安全不变量：

- 本地控制面默认 `127.0.0.1:8765`；除 health 外 HTTP 必须 Bearer 认证，WebSocket token 只经 subprotocol 传递。完整端点和错误契约见 [API Control Plane](docs/API_CONTROL_PLANE.md)。
- Rust 只接受当前自有子进程匹配的一次性 readiness marker；WebView 仅有 `core:default`，没有 shell、filesystem、opener 或采集进程权限。
- Cookie、token、proxy credential、完整敏感命令和 browser profile 不进入普通日志、任务快照、API 响应、报告或导出；预览/导出复用递归脱敏，CSV 防公式注入。
- AI 只能通过 allowlisted 工具调用 TaskService、AnalysisService 和 ResultService，不获得任意文件、SQL、浏览器或 shell 能力。
- 采集内容和模型输出均是不可信数据，不能改变权限；Desktop 使用 React 转义文本展示回答，不执行模型返回的 HTML、脚本或链接。

## AI 契约

### 模型与凭据

[model_adapter.py](backend/model_adapter.py) 支持 OpenAI-compatible Chat Completions、Qwen、DeepSeek、Claude Messages、Gemini Generate Content 和 Custom Endpoint；提供普通响应、SSE、总超时、取消、usage 与工具调用归一化，只翻译协议而不执行工具。

工具调用/结果必须配对；不存储 reasoning/thought/signature。带 `thoughtSignature` 的 Gemini 工具响应在执行前返回 `MODEL_RESPONSE_INVALID`，需要签名续轮的模型暂不支持。当前工作区使用非流式调用；跨 SSE 片段的凭据脱敏缺口仍是 R16 OPEN。

[model_catalog.py](backend/model_catalog.py) 维护内置服务目录、允许目的域、已验证候选模型、协议和基础能力；[model_router.py](backend/model_router.py) 按 `TEXT_RESEARCH` / `TOOL_AGENT` 角色解析实际模型和 Endpoint。目录当前覆盖 OpenAI、通义千问、DeepSeek、Claude 和 Gemini 的文本/工具候选；N03 不宣称视频、语音、文件上传或结构化报告能力。

[model_settings.py](backend/model_settings.py) 管理非秘密 Profile/Connection、默认连接和凭据引用；[credential_store.py](backend/credential_store.py) 使用 stdlib ctypes 访问当前用户 Windows Credential Manager。API Key 仅在那里持久化，运行时短暂读取为 `SecretStr`，不进入 SQLite 或普通文件。Credential target 由服务端 Profile ID 派生，客户端不能指定或读取；内置服务保存凭据前必须匹配目录允许域，旧自定义 Profile 仅作为兼容连接保留。

当前 `/#/settings?tab=ai` 普通界面只显示 API 服务、API Key 状态、连接状态和目录版本；不再编辑模型名、Endpoint、协议或超时。API Key 输入是 password，创建或保存后立即清空；响应仅回显 `credentialPresent`。连接测试以 `TOOL_AGENT` 路由选择候选并记住成功路由，但只发送固定最小文本、不是 N04 的工具能力证明；失败只返回安全错误码。

### 工具与运行

[tool_registry.py](backend/tool_registry.py) 统一 `ToolDefinition`、`ToolCall`、`ToolResult`，仅允许：

```text
platform_search, platform_detail, platform_comments,
get_task_status, query_results, analyze_dataset, generate_report
```

`platform_*` 的平台枚举、名称和搜索下限派生自 PlatformRegistry。工具保留未提供字段的 unset 语义，交由 TaskService 解析默认配置；采集工具返回 `taskId/status`，不表示采集完成。`get_task_status` 仅经 TaskService 有界等待，终态经 ResultService 返回本任务脱敏 dataset 元信息；ID 必须来自工具返回或用户明确提供，未知 ID 为 `TOOL_INVALID_ARGUMENTS`。

[agent_runtime.py](backend/agent_runtime.py) 提供单次内存 `AgentRuntime.run(AgentRequest) -> AgentResponse`。每个 Agent HTTP 请求创建新的 ModelAdapter、ToolRegistry 和 Runtime，每个 API 进程同时只允许一个 Agent Run；重叠请求返回 `409 AGENT_BUSY`。

| 资源 | 当前限制 |
| --- | --- |
| 模型调用步数 | 默认 8，整数 1..20；steps 统计已开始的模型调用 |
| 每轮工具 | 最多 8 个，执行前检查数量和重复 ID，严格串行；tool_calls_count 统计已开始调用 |
| 总时限 | 默认 300 秒，范围 `(0,600]`，共用单调时钟 deadline |
| 上下文 / 最终文本 | 各最多 200,000 字符；上下文计入紧凑 JSON 消息和工具定义，不估算 token |
| 单次工具结果 | 最多 50,000 字符 |
| 等待任务 | 最多 120 秒，可传播取消 |
| query_results | 必须指定 taskId/datasetId；默认 20 条，最多 50 条 |

模型和异步工具等待传播取消；同步 handler 无法被 asyncio 抢占，返回后检查 deadline。取消 Agent 不自动撤销已排队采集任务。工具错误以安全 ToolResult 交回模型，模型错误终止运行，仅保留安全子码；普通响应和工具数据复用脱敏，并清理当前配置的精确 credential。

`POST /api/ai/agent/run` 只返回最终安全文本、状态、调用计数和错误码，没有步骤流、对话/报告持久化或断线自动取消。`/#/ai` 禁止重复提交，刷新、切页或后端重启会丢失内存结果；结果未知或已执行工具的失败不自动重放。路由持久状态改进仍属 R09。

### 分析与报告

[analysis_service.py](backend/analysis_service.py) 仅经 ResultService 分页读取明确归属 task/dataset 的脱敏记录，分块调用 ModelAdapter。AnalysisResult 包含摘要、observations/inferences、SourceRef、实际分析条数、warnings 和可用 usage；SourceRef 仅含 task/dataset/record/platform/脱敏 URL。

`generate_report` 只接受进程内已登记且完整匹配的 AnalysisResult，模型伪造或篡改来源返回 `REPORT_SOURCE_INVALID`。ReportResult 含 title、summary、sections、findings、limitations、sources 和 Markdown；此服务层校验尚不能保证最终 Agent 文本完整交付可信报告，R06 仍 OPEN。

| 分析资源 | 上限 |
| --- | --- |
| 记录 / 单次读取 | 200 / 50 条 |
| 单记录 / 单块 | 2,000 / 12,000 JSON 字符 |
| 分块 / 汇总输入 | 8 块 / 50,000 字符 |
| 内存 AnalysisResult | 最近 64 个，重启失效 |

模型输出使用普通 JSON 和 Pydantic 校验；格式错误返回 `ANALYSIS_RESPONSE_INVALID` / `REPORT_RESPONSE_INVALID`，模型/时限失败映射对应 MODEL_ERROR，超安全预算返回 `ANALYSIS_DATA_TOO_LARGE`。正文截断、采样限制传递和过重载荷仍由 R10/R11 跟踪，不把这些预算视为信息完整性保证。

## V2-0 基础规则

SQLite schema v9 是任务状态和索引权威，保存非敏感任务、账号、设置、数据根与 Model Profile；`storage_roots.owner_id` 将可信根绑定到 marker 的稳定 root ID，旧行默认不拥有删除权。迁移沿用 `PRAGMA user_version`。`task.json` 仅为脱敏诊断快照，原始采集文件仍是结果记录内容来源。

- **文件所有权（R01）**：用户选择数据/结果父目录，应用只认领自己刚创建并立即标记/登记的唯一子目录；已存在的同名目录、历史根和平台形状内容均不自动认领。`.mediacrawler-owner.json` 含 productId、formatVersion、rootId；删除同时要求 marker、root ID、登记和路径可信，并在递归删除前重新验证。
- **路径安全（R02）**：[path_safety.py](backend/path_safety.py) 先保留原始 root 身份并检查 root/祖先/目标的 reparse/junction，再做 canonical containment；清理、任务快照、日志、导出、结果打开和 packaged writable root 都复用它。关键 mkdir、写入/replace 和删除边界重新检查。未使用 Windows handle identity，检查与实际文件操作之间仍存在 TOCTOU 窗口。
- **任务入口（R03）**：HTTP、ToolRegistry 和未来 ResearchService 都是输入转换层；TaskService 统一默认数量、comments/subcomments、proxy、browser mode、平台校验和 account busy。明确值与 unset 分开；账号操作期间创建并启动/启动任务明确拒绝，HTTP 为 `ACCOUNT_BUSY`，工具为 `TOOL_BUSY`。
- **调度可靠性（R05）**：快照、日志、事件和结果捕获异常只产生安全诊断，不终止整个 worker。所有决定调度的 SQLite 读/写失败都会进入 `degraded` 并停止启动新任务（包括已唤醒队列）；health 暴露 `schedulerHealth`。已有 crawler run 保持受控停止/回收，worker 已退出或 degraded 时不自动冒险恢复造成重复采集。

任务日志/快照/导出位于有效数据根的 `tasks/<task-id>/`；SQLite 仍使用启动时数据库位置。结果根和历史索引归属见 [Result Center](docs/RESULT_CENTER.md)。当前范围索引不证明原文件不可变，R04 保持 OPEN，等待版本化 Evidence。

### V2-R1 状态提交与补偿

- **Settings**：SQLite 是持久设置权威，运行时服务是必须同步的应用状态。更新先保存可恢复快照，再保存并应用；任一步失败都恢复 SQLite、运行时和本次新建 owned roots。保存失败保留 `SETTINGS_SAVE_FAILED`；任一补偿不完整返回显式 `SETTINGS_APPLY_FAILED`，绝不返回成功。
- **默认连接**：先以非默认状态创建 B，再保存 B 的 Credential Manager secret，最后切换 SQLite 默认连接。失败时恢复旧默认并删除 B；若凭据/metadata 清理失败，B 保留为不可用的禁用、可追踪记录并返回 `MODEL_PROFILE_SAVE_FAILED`。更新默认/启用状态同样在默认切换失败时恢复原 profile。
- **N03 选择与路由**：AI Workspace 将它显示的可用 default 或 fallback `connectionId` 显式发送给 Agent；后端只在 ID 缺失时读取持久默认。连接测试成功的同 provider `TOOL_AGENT` 路由会持久为优先路由，Agent 使用同一解析器；状态仅为 `available` / `unknown` / `unavailable`，完整工具能力探测留给 N04。

## V2 TARGET

产品目标：本地运行的多来源 AI 研究工具。

```text
Research -> AI 规划 -> 平台/引擎采集 -> Evidence -> Analysis -> Report
```

| 概念 | 后续目标与迁移边界 |
| --- | --- |
| Research | 所有用户新发起采集归属 Research，底层复用现有 Task；V2-0 不建 Research 表 |
| Evidence | 报告引用版本化证据；当前 Result Center 继续运行，R04 留到 N09 |
| Engine | Platform 与 Engine 分离，未来可替换/勾选 MediaCrawler 和第二真实引擎；当前没有 Engine Registry |
| Model connection | N03 已完成普通“服务商 + API Key”连接；model/endpoint/protocol 内部管理；N04 后才完善多模态/能力状态 |
| 分析与前端 | 多平台多来源自适应加权、视频解析、可信报告、AI-only 创建和三导航均为后续目标 |

证据和权重必须可审计；视频解析必须保留来源、时间戳和覆盖率。V2-R1 已重新关闭 R01/R02/R05 并重新验证 N03；R03 保持 CLOSED，R08/R16 仍 OPEN。其他问题按 [Review Debt 账本及 N00-N19 执行表](docs/DEEP_REVIEW_2026-09-13.md#v2-execution-table) 推进，不提前创建表、空类或占位 API。

## 范围与维护

产品保持本机运行，不引入云 backend/worker/database、本地模型权重或 GPU 管理、训练与模型部署。相邻上游只允许 [已批准补丁](docs/UPSTREAM_PATCHES.md)，不得绕过既有服务边界。Account 会话规则见 [Account Center](docs/ACCOUNT_CENTER.md)。

实现契约变化时同步修改本文与 HANDOFF；API、平台矩阵、详细运行规则各自在专题文档维护。验证数字只更新 HANDOFF 最近基线，历史发布证据留在 [V1 快照](docs/releases/V1_AI7.md)、审计文档和 Git 历史。
