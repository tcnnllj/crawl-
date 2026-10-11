# MediaCrawler Desktop SDD

更新：2026-10-11。本文维护当前设计与 V2 迁移边界；阶段状态和验证记录见 [HANDOFF](HANDOFF.md)，问题与执行计划见 [Deep Review](docs/DEEP_REVIEW_2026-09-13.md)。

## CURRENT IMPLEMENTED BASELINE

当前是本地优先的多平台采集与分析桌面应用，已具备 Task、Result Center、Account Center、Settings、API Connections、内部 Model Catalog/Router、单次内存兼容 Agent、N05 持久 Research 控制面和 N06 Engine Registry foundation。N07 已将 catalog-only `yt-dlp` 从旧 GPL PyInstaller executable 迁移到精确 PyPI wheel 加独立 CPython Embedded runtime；安装、更新、取消、任务隔离和卸载仍沿用同一受信 lifecycle/adapter 边界。2026-10-03 的 timestamped Gate F 与实际安装 Gate L 已验证 wheel runtime；历史 Gate F/L 只证明旧 executable。2026-10-03 engineering redistribution review 已对精确 N07 artifact set PASS，但这不是法律意见或商业发布批准。商业发布仍为 `COMMERCIAL_RELEASE_READY=NO`，阻塞项包括 MediaCrawler upstream commercial authorization、Windows code signing、SmartScreen/reputation 和最终 release acceptance。Windows 安装版基础链路、七平台真实 Search 已验证，AI-1 至 AI-6 已完成；AI-7 为源码快照，真实模型/平台 Agent E2E 与 clean-install AI 验收仍未完成。

V2-0 / V2-1 曾被标记完成，后续审查撤销了 R01、R02、R05 与 N03 的结论；V2-R1 已以回归和完整门禁重新验证。普通 API 接入仍是“选择内置服务商并保存 Key”，真实模型、Endpoint、协议和角色候选由内部目录/路由管理。N04 已将模型能力快照、受限探测、结束状态和内部图像/音频请求表示加入此边界，且其本地契约门禁已通过；它不创建用户媒体上传、视频处理或持久 Report。N05 已通过本地持久性/API 验收；N06 提供受信 EngineCatalog、EngineRegistry/Selector、MediaCrawlerAdapter、能力/健康过滤、任务与 Research 快照和统一 dev/release 输出根。N07 进一步提供 hash-pinned optional `yt-dlp` wheel/runtime lifecycle/adapter；新的 Gate F/Gate L 技术验证、最终 full regression、strict upstream verification 和 engineering redistribution review 均已完成。N08 已在 Settings 交付「引擎」管理页（catalog 查看、安装/更新/卸载/启用禁用、健康/版本/能力展示、安全错误码映射与本地轮询）以及 Research `allowedEngineIds` 契约；整改增加当前 AI Workspace 内的最小持久 Research 创建/选择/查询区，完整 N16 导航与 AI-only 创建仍待实施。第二次独立复审已关闭 R-N08-01–09：N08_IMPLEMENTATION=COMPLETE、N08_REVIEW=PASS、N08_ACCEPTED=YES、V2_6_PASS=YES；`/api/engine-catalog` 新增 `currentVersion` 投影。R-N08-10 是 artifact provenance schema 的 P3、非阻塞债务。N09 已实现版本化 Evidence 并经 N09-RF 架构级重构（SQLite schema v15：`result_files.evidence_mode` 不可逆 managed/legacy 分类权威；`ResultFile.id` / `datasetId` 是 `evidence_versions`、`evidence_captures` 和 `evidence_datasets` 的唯一 instance namespace；`evidence_versions` 不可变行 + byte-span locator 列、`evidence_verifications` 当前观察、`evidence_datasets` marker（source size/mtime 仅 freshness hint）；服务边界：ResultDiscovery / RecordReaderRegistry / EvidenceCapture / EvidenceRead / EvidenceVerification / LegacyResultReader，ResultService 退为 facade；identity 四层分离（FULL ID 绝不 truncate-before-hash，OccurrenceIdentity = SHA256(source, captureId, ordinal)）；唯一 SafeSerializer + StructuredRedactor 边界；DatabaseSchemaManager 唯一迁移权威）。核心不变量：managed 永不回退 raw、元数据故障 fail closed、历史 payload 不可变、verification 不改历史、summary 不 stale verified、append 不需要 tail scan、不同完整 ID 不碰撞。N09_IMPLEMENTATION=REMEDIATED_PENDING_REVIEW（等待独立复审），R04=REFACTORED_PENDING_INDEPENDENT_REVIEW；详见 [Evidence 架构决策](docs/N09_EVIDENCE_ARCHITECTURE_REFACTOR.md) 与 [Evidence](docs/EVIDENCE.md)。真实模型/平台 Agent E2E 仍为 NOT_RUN，完整证据见 [HANDOFF](HANDOFF.md)。

### N09-RF final blocker remediation state

The current Evidence namespace is `ResultFile.id` / `datasetId`: v15 makes `evidence_versions` unique by `(dataset_id, record_ordinal)`, makes `evidence_datasets` datasetId-primary-keyed, and makes `evidence_captures` datasetId-unique. `task_id` and `dataset_type` cannot join two ResultFiles into one dataset. Migration only binds an exact legacy ID or unique candidate; unresolved history is quarantined and each live candidate is `managed + unverifiable + EVIDENCE_MIGRATION_AMBIGUOUS`. Size/mtime is a hint rather than verification proof, so a displayed `verified` state requires bounded content verification. Source identity preserves exact whitespace/Unicode inputs; SafeSerializer bounds actual string/sequence/mapping work; StructuredRedactor fails closed for malformed URLs and protects escaped/folded header secrets. Desktop renders an unknown status or mode conservatively and enables export only for known status/mode without an evidence metadata error.

RF-FINAL adds one manifest validator shared by read/summary: contradictory scope, capture status/schema/ID, counts, owned ordinal ranges or version/snapshot provenance produce `EVIDENCE_METADATA_CORRUPT + unverifiable`; unproven ownership fails closed. It detects metadata inconsistency, while current source hash detects source mutation; neither prevents a database writer from coherently replacing every table.

`LocatorPersistencePolicy` persists an opaque parent digest and safe leaf instead of absolute indexed/capture/verification paths. The digest resolves only within already trusted candidate directories and grants no read/delete authority. Credential-like filenames receive an unresolvable blocked locator and safe `EVIDENCE_LOCATOR_UNSAFE`; original external files are left untouched. Existing v15 rows are safely converted at startup. Settings clearing resolves only its known platform layouts and preserves any unresolved file.

Identity hashing uses bounded 4096-character incremental UTF-8 chunks, without full-input bytes copies, strip/normalization or identity truncation; canonical domains at 64KiB remain compatible. Exact `my_token` SSE values are redacted while ordinary status/counter names remain visible. External-engine metadata uses one finite projection (depth16/nodes4096/map512/sequence1024/string32KiB/metadata32KiB/output64KiB); truncation rejects before writes with existing `ENGINE_OUTPUT_ERROR`, so partial metadata cannot become verified. This changes only metadata persistence, not N07/N08 lifecycle/Selector/runtime/installer/Research contracts. Real Gate F/L were not rerun; local bounded-writer proof is not a live platform or installed-app acceptance.

Authentic v10–v14 migration fixtures execute source retrieved by fixed historical `git show` commits, retaining source hashes, representative rows, scope/quarantine assertions and rollback/idempotence evidence. Full Rust testing currently exits 0 with 5 library tests / 0 main / 0 doctests; OUT_DIR failure was not reproduced, and no doctests were disabled. See [the final blocker report](docs/N09_RF_FINAL_BLOCKER_REMEDIATION.md) for current proof and regression boundaries.

```text
N09_IMPLEMENTATION=REMEDIATED_PENDING_REVIEW
N09_REVIEW=PENDING_REVIEW
V2_7_PASS=NO
N09_STATUS=N09_RF_FINAL_REMEDIATION_PENDING_INDEPENDENT_REVIEW
R04=REFACTORED_PENDING_INDEPENDENT_REVIEW
COMMERCIAL_RELEASE_READY=NO
NEXT_ALLOWED_WORK=N09-RF independent review
```

RF-FINAL findings are `FIX_IMPLEMENTED_PENDING_INDEPENDENT_REVIEW`; independent review is required before any acceptance claim, and the next allowed work is that review.

## 架构与边界

```text
Desktop UI -> TaskApiClient -> localhost FastAPI -> TaskService
-> Scheduler -> CrawlerGateway -> MediaCrawler CLI / PlatformAdapter
-> Result Center + SQLite index

Research API -> ResearchService -> SQLiteResearchRepository
-> AgentRuntime -> ToolRegistry -> TaskService -> Scheduler

AI Workspace compatibility route -> AgentRuntime -> ModelAdapter + ToolRegistry
ToolRegistry -> TaskService / AnalysisService -> ResultService
```

| 边界 | 职责与权威来源 |
| --- | --- |
| Desktop | Tauri 2、React、TypeScript；页面通过统一 TaskApiClient 访问后端，Rust 管理子进程生命周期。见 [Desktop Architecture](docs/DESKTOP_ARCHITECTURE.md) |
| TaskService / Scheduler | 业务校验、默认配置、状态持久化和单采集进程 FIFO。见 [Task Runtime](docs/TASK_RUNTIME.md) |
| CrawlerGateway | CLI 参数和进程控制；Task/UI 不接触 shell、CLI flags 或上游模块。见 [Process Runtime](docs/PROCESS_RUNTIME.md) |
| PlatformRegistry / PlatformAdapter | 平台能力、数量边界、登录、结果集及错误映射只维护在 [platforms.py](backend/platforms.py)。见 [平台矩阵](docs/PLATFORMS.md)、[扩展规则](docs/MULTI_PLATFORM.md) |
| ResultService | 结果归属、读取、预览和导出的唯一业务边界。见 [Result Center](docs/RESULT_CENTER.md) |
| EvidenceRepository | 不可变 Evidence snapshot、稳定身份、版本、provenance、来源完整性与规范化证据元数据；capture 只发生在 ResultService 受信边界内。见 [Evidence](docs/EVIDENCE.md) |
| ResearchService / SQLiteResearchRepository | 持久 Research 生命周期、总预算、attempt/checkpoint、取消、恢复、Research→Task 归属和安全投影；不复制 CrawlerTask 状态机，也不直接控制 crawler PID。见 [Task Runtime](docs/TASK_RUNTIME.md) 和 [API Control Plane](docs/API_CONTROL_PLANE.md) |
| ModelAdapter / ToolRegistry | 模型协议翻译与受控工具执行分离；Research 用仅服务端可构造的 context 将子任务交给既有 TaskService，模型工具参数不能提供 `researchId` |

开发模式使用仓库 Python/uv 和相邻 `../MediaCrawler-main/`；release 使用 bundled `backend.exe` 和 audited engine，默认可写数据位于 AppLocalData。启动、就绪认证和关闭契约见 [Backend Integration](docs/DESKTOP_BACKEND_INTEGRATION.md)。

安全不变量：

- 本地控制面默认 `127.0.0.1:8765`；除 health 外 HTTP 必须 Bearer 认证，WebSocket token 只经 subprotocol 传递。完整端点和错误契约见 [API Control Plane](docs/API_CONTROL_PLANE.md)。
- Rust 只接受当前自有子进程匹配的一次性 readiness marker；WebView 仅有 `core:default`，没有 shell、filesystem、opener 或采集进程权限。
- Cookie、token、proxy credential、完整敏感命令和 browser profile 不进入普通日志、任务快照、API 响应、报告或导出；预览/导出复用递归脱敏，CSV 防公式注入。
- AI 只能通过 allowlisted 工具调用 TaskService、AnalysisService 和 ResultService，不获得任意文件、SQL、浏览器或 shell 能力；Evidence capture 只由 ResultService/EvidenceRepository 受信边界执行，AI 只能通过产品服务层使用 Evidence ID，不能写 Evidence 或指定任意路径。
- 引擎生命周期只接受受信 catalog 引擎 ID 和固定动作；Desktop 引擎 UI 只发送 `engineId` + 空对象，不接触或展示下载 URL、运行时归档、解释器命令、安装根与 argv，ToolRegistry 也不注册生命周期操作。
- 采集内容和模型输出均是不可信数据，不能改变权限；Desktop 使用 React 转义文本展示回答，不执行模型返回的 HTML、脚本或链接。

## AI 契约

### 模型与凭据

[model_adapter.py](backend/model_adapter.py) 支持 OpenAI-compatible Chat Completions、Qwen、DeepSeek、Claude Messages、Gemini Generate Content 和 Custom Endpoint；提供普通响应、SSE、总超时、取消、usage 与工具调用归一化，只翻译协议而不执行工具。`ModelFinish` 将供应商结束原因归一化为 `COMPLETE`、`TRUNCATED`、`CONTENT_FILTERED_OR_REFUSED`、`CANCELLED`、`FAILED` 或 `TOOL_CALL`；未知或缺失的供应商结束原因不能被解析后的响应当成成功完成。

工具调用/结果必须配对；不存储 reasoning/thought/signature。带 `thoughtSignature` 的 Gemini 工具响应在执行前返回 `MODEL_RESPONSE_INVALID`，需要签名续轮的模型暂不支持。SSE 文本先经过有界跨片段脱敏边界，才会组成 `ModelChunk`；只有干净 EOF、`COMPLETE` 或 `TOOL_CALL` 终态才刷新安全尾部，截断、过滤/拒绝、取消、失败和异常绝不刷新可能包含秘密的尾部。

[model_capabilities.py](backend/model_capabilities.py) 定义唯一的能力枚举：`TEXT`、`TOOL_CALLING`、`STRUCTURED_OUTPUT`、`VISION` 与 `AUDIO_INPUT`。`VISION` 是受限图像输入，`AUDIO_INPUT` 是受限音频输入；二者不表示视频上传、抽帧、字幕、时间轴证据或视频研究流程已经存在。`ModelMediaInput` 只接受由受信内部边界准备的字节和受限 MIME 类型，不能携带本地路径；当前产品 UI 没有用户媒体上传 API。

[model_catalog.py](backend/model_catalog.py) 维护内置服务目录、允许目的域、候选模型、协议和**目录声明**；[model_router.py](backend/model_router.py) 按 `TEXT_RESEARCH` / `TOOL_AGENT` 角色解析实际模型和 Endpoint。目录声明是版本化知识，不是当前帐号/实际路由的能力证明。目录当前覆盖 OpenAI、通义千问、DeepSeek、Claude 和 Gemini 的候选；没有任何目录或 UI 状态宣称视频工作流可用。

| 目录预设 | N04 目录声明 |
| --- | --- |
| OpenAI、通义千问、DeepSeek、Claude | `TEXT`、`TOOL_CALLING` |
| Gemini Generate Content | `TEXT`、`TOOL_CALLING`、`STRUCTURED_OUTPUT`、`VISION`、`AUDIO_INPUT` |
| Legacy Custom / 不匹配目录的旧连接 | 无目录声明；保守显示为未知或不可用，直到后续受信适配 |

[model_settings.py](backend/model_settings.py) 管理非秘密 Profile/Connection、默认连接、凭据引用和内存能力快照；[credential_store.py](backend/credential_store.py) 使用 stdlib ctypes 访问当前用户 Windows Credential Manager。API Key 仅在那里持久化，运行时短暂读取为 `SecretStr`，不进入 SQLite 或普通文件。Credential target 由服务端 Profile ID 派生，客户端不能指定或读取；内置服务保存凭据前必须匹配目录允许域，旧自定义 Profile 仅作为兼容连接保留。

每个连接响应携带非秘密 `capabilities` 快照：`connectionId`、provider、`actualModel`、`catalogVersion`、能力名、`available` / `unknown` / `unavailable`、`catalogDeclared`、`verifiedAt` 与安全 `errorCode`。`available` 只表示该 connection 的当前实际路由已经通过该能力的受限探测；目录未声明或连接禁用的能力为 `unavailable`，声明但尚未成功验证或无法验证的能力为 `unknown`。凭据、启用状态、profile、路由或删除操作会使旧验证失效，不能把目录知识或一次其他模型的验证挪用到新路由。

当前 `/#/settings?tab=ai` 普通界面只显示 API 服务、API Key 状态、连接状态、能力状态和目录版本；不再编辑模型名、Endpoint、协议或超时。API Key 输入是 password，创建或保存后立即清空；响应仅回显 `credentialPresent`。连接测试先以 `TOOL_AGENT` 选择并记住文本可用的同服务候选，再对该已选路由运行最多五个固定 32-token 的能力探测：文本、仅声明的工具调用/结构化输出，以及仅声明的内部图像/音频样例。工具探测绝不执行工具，媒体样例不来自用户文件；失败只返回安全错误码。

### N04 能力、媒体与资源边界

探测使用固定短提示、固定 JSON schema 和微小有效内部样例，不扫描目录、不读取用户媒体、不创建任务，也不把探测提示、模型回答、远端错误体或二进制保存到 SQLite、日志或普通 API 响应。每个探测都有既有连接总超时和单一实际路由；它是连接时的有界证据，而不是模型的永久保证或真实视频验收。

| ModelAdapter 资源 | 上限 |
| --- | --- |
| 非流式响应 / 整个 SSE 流 | 1 MiB / 1 MiB |
| 单个 SSE event | 64 KiB |
| 内部媒体 | 最多 4 项、每项 4 MiB、合计 8 MiB |
| 结构化 schema/输出载荷 | 64 KiB |
| 单个模型工具参数 | 32 KiB |

超限、无效媒体、无效结构化输出、未支持协议和异常流分别产生稳定、无秘密的 `MODEL_*` 错误；Adapter 不会为绕过限制而缓冲完整流。当前多模态编码仅在已实现的协议翻译中使用受限内联字节表示，其他协议明确返回不支持，而非静默丢弃媒体或 schema。

### 工具与运行

[tool_registry.py](backend/tool_registry.py) 统一 `ToolDefinition`、`ToolCall`、`ToolResult`，仅允许：

```text
platform_search, platform_detail, platform_comments,
get_task_status, query_results, analyze_dataset, generate_report
```

`platform_*` 的平台枚举、名称和搜索下限派生自 PlatformRegistry。工具保留未提供字段的 unset 语义，交由 TaskService 解析默认配置；采集工具返回 `taskId/status`，不表示采集完成。`get_task_status` 仅经 TaskService 有界等待，终态经 ResultService 返回本任务脱敏 dataset 元信息；ID 必须来自工具返回或用户明确提供，未知 ID 为 `TOOL_INVALID_ARGUMENTS`。

[agent_runtime.py](backend/agent_runtime.py) 是有界的单次执行原语。兼容 `POST /api/ai/agent/run` 为每个请求创建新的 ModelAdapter、ToolRegistry 和 Runtime；N05 的 ResearchService 也为其已持久化的 attempt 创建受控 Runtime。二者共享同一服务端 Agent gate，因此不会重叠执行或各自另建并发锁。

| 资源 | 当前限制 |
| --- | --- |
| 模型调用步数 | 默认 8，整数 1..20；steps 统计已开始的模型调用 |
| 每轮工具 | 最多 8 个，执行前检查数量和重复 ID，严格串行；tool_calls_count 统计已开始调用 |
| 总时限 | 默认 300 秒，范围 `(0,600]`，共用单调时钟 deadline |
| 上下文 / 最终文本 | 各最多 200,000 字符；上下文计入紧凑 JSON 消息和工具定义，不估算 token |
| 单次工具结果 | 最多 50,000 字符 |
| 等待任务 | 最多 120 秒，可传播取消 |
| query_results | 必须指定 taskId/datasetId；默认 20 条，最多 50 条 |

模型和异步工具等待传播取消；同步 handler 无法被 asyncio 抢占，返回后检查 deadline。兼容 Agent 取消不自动撤销已排队采集任务；Research 的取消仅经 TaskService 停止本 Research 已拥有的非终态子任务。工具错误以安全 ToolResult 交回模型，模型错误终止运行，仅保留安全子码；普通响应和工具数据复用脱敏，并清理当前配置的精确 credential。`TRUNCATED` 结果返回 `incomplete` 和安全的 `AGENT_MODEL_TRUNCATED` / `MODEL_OUTPUT_TRUNCATED`，可保留已安全脱敏的部分文本，但不标记完成、不自动续写，也不重放已经执行的工具；过滤、取消和未知结束原因同样不会落入 `completed`。

`POST /api/ai/agent/run` 仍是兼容的一次性路径：只返回最终安全文本、状态、调用计数和错误码，没有步骤流、对话/报告持久化或断线自动取消。`/#/ai` 禁止重复提交，刷新、切页或后端重启会丢失该内存结果；结果未知或已执行工具的失败不自动重放。持久 Research 另有最小创建/detail 区，Engine picker 来自后端 Engine API；omitted 由服务端在创建时解析并持久化实际 IDs，显式非空可信集合保留，显式空/未知集合安全拒绝。冻结允许范围与当前运行 eligibility 取交集；Settings 变化不改历史 detail。原始请求幂等指纹与解析快照分离。历史 null 不编造快照，resume/新采集 fail closed。完整 N16 状态/报告/AI-only 创建未交付，R09 与 R14 保持 OPEN。

### N05 Research control plane（本地验收已通过）

SQLite schema v10 增加 `ResearchRun`、`research_attempts` 与 `crawler_tasks.research_id` / `operation_fingerprint`。ResearchRun 保存问题（最多 10,000 字符）、深度、独立的 state 与 phase、时间戳、连接 ID、总预算和使用量、当前 attempt、停止原因/安全错误码、可恢复性、已脱敏的用户可见结果，以及在实际路由解析后才记录的 provider、实际模型、目录版本和角色。attempt 保存 ordinal、状态、路由元数据、checkpoint fingerprint、调用/任务计数、完成水位、安全错误码和未知结果标记。它们不保存 API Key、Credential Manager secret、Authorization/Cookie/proxy password、原始 provider 错误、隐藏推理、内部 prompt 或完整隐藏 transcript；问题也不进入普通诊断日志。

Research state 为 `queued`、`running`、`paused`、`completed`、`partial`、`failed`、`cancelling` 或 `cancelled`；业务 phase 仅为当前路径可真实达到的 `planning`、`collecting`、`reporting` 和 `budget_reached`。state 不与 phase 混用：例如预算耗尽为 `partial` / `budget_reached`。`standard` 与 `deep` 仅映射到服务端固定总预算（模型调用、工具调用、采集任务和 deadline）；客户端不能提交底层模型参数。使用量先在持久边界预留，resume 只能消耗剩余预算和原 deadline，不会静默重置。

`POST /api/research` 先持久创建，再由后台 worker 排队执行并立即返回 `researchId`。显式 `idempotencyKey` 与规范请求绑定：同键同请求返回原 Research，同键不同请求返回安全冲突。启动恢复会把中断中的 attempt 标为结果未知、Research 暂停并要求显式 resume；不会自动重放模型调用。resume 创建新的 attempt，并重用已确认的任务操作。worker/repository 故障会通过安全 health/error 状态显式降级，而非把 queued Research 静默搁置。

Research 子任务的 `researchId` 只从服务端 Research context 传入 TaskService，不能由模型 ToolCall 提供。每个 Research 采集操作以 Research ID、工具名和已验证且保留 unset 语义的显式参数生成确定性 fingerprint，发生 TaskService 默认填充之前；已存在的相同 Research-owned 操作返回既有任务。`research_id` 和 fingerprint 不可重新指派，Research A 不能控制或收养 Research B 的任务，手动和历史任务保持 `researchId=null`。ResearchService 只查询/停止这些已拥有任务，TaskService、Scheduler 和 CrawlerGateway 仍是任务状态、默认值、平台/账号校验和进程控制的权威来源。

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

SQLite schema v10 是任务状态、Research 控制面和索引权威，保存非敏感任务、Research 元数据/attempt、账号、设置、数据根与 Model Profile；`storage_roots.owner_id` 将可信根绑定到 marker 的稳定 root ID，旧行默认不拥有删除权。迁移沿用 `PRAGMA user_version`。v9 升级保留既有任务、结果、设置、存储根、连接和凭据引用；历史/手动任务不补造 Research 归属。`task.json` 仅为脱敏诊断快照，原始采集文件仍是结果记录内容来源。

- **文件所有权（R01）**：用户选择数据/结果父目录，应用只认领自己刚创建并立即标记/登记的唯一子目录；已存在的同名目录、历史根和平台形状内容均不自动认领。`.mediacrawler-owner.json` 含 productId、formatVersion、rootId；删除同时要求 marker、root ID、登记和路径可信，并在递归删除前重新验证。
- **路径安全（R02）**：[path_safety.py](backend/path_safety.py) 先保留原始 root 身份并检查 root/祖先/目标的 reparse/junction，再做 canonical containment；清理、任务快照、日志、导出、结果打开和 packaged writable root 都复用它。关键 mkdir、写入/replace 和删除边界重新检查。未使用 Windows handle identity，检查与实际文件操作之间仍存在 TOCTOU 窗口。
- **任务入口（R03）**：HTTP、ToolRegistry 和 ResearchService 都是输入转换层；TaskService 统一默认数量、comments/subcomments、proxy、browser mode、平台校验和 account busy。明确值与 unset 分开；账号操作期间创建并启动/启动任务明确拒绝，HTTP 为 `ACCOUNT_BUSY`，工具为 `TOOL_BUSY`。Research ownership/fingerprint 在 TaskService 默认填充前由服务端 context 计算，不能通过模型参数伪造。
- **调度可靠性（R05）**：快照、日志、事件和结果捕获异常只产生安全诊断，不终止整个 worker。所有决定调度的 SQLite 读/写失败都会进入 `degraded` 并停止启动新任务（包括已唤醒队列）；health 暴露 `schedulerHealth`。已有 crawler run 保持受控停止/回收，worker 已退出或 degraded 时不自动冒险恢复造成重复采集。

任务日志/快照/导出位于有效数据根的 `tasks/<task-id>/`；SQLite 仍使用启动时数据库位置。结果根和历史索引归属见 [Result Center](docs/RESULT_CENTER.md)。N09 起每次 capture 以单事务写入版本化 Evidence（canonical 指纹 + 有界规范化 snapshot + dataset marker，任一 record 失败——含 task-owned span 内 malformed JSONL 行——整体 rollback，绝不 best-effort 部分 capture），读取路径就地验证指纹并把当前观察写入 evidence_verifications；覆盖/重排/截断/缺失被标记为 changed/missing 且历史内容仍来自 snapshot，合法 append 不影响旧 range；dataset state 以 authoritative marker 为准（failed re-capture 不被旧 verified rows 掩盖），size/mtime 仅为 freshness hint，任何 `verified` summary 必须先完成 bounded content verification；Evidence-backed ordinal 缺 EvidenceVersion 时 fail closed 绝不回退 raw source；N09 之前的旧数据诚实报告 legacy_unverifiable。R04 = REFACTORED_PENDING_INDEPENDENT_REVIEW，相关 findings 仅为 `FIX_IMPLEMENTED`，详见 [Evidence](docs/EVIDENCE.md)。

### V2-R1 状态提交与补偿

- **Settings**：SQLite 是持久设置权威，运行时服务是必须同步的应用状态。更新先保存可恢复快照，再保存并应用；任一步失败都恢复 SQLite、运行时和本次新建 owned roots。保存失败保留 `SETTINGS_SAVE_FAILED`；任一补偿不完整返回显式 `SETTINGS_APPLY_FAILED`，绝不返回成功。
- **默认连接**：先以非默认状态创建 B，再保存 B 的 Credential Manager secret，最后切换 SQLite 默认连接。失败时恢复旧默认并删除 B；若凭据/metadata 清理失败，B 保留为不可用的禁用、可追踪记录并返回 `MODEL_PROFILE_SAVE_FAILED`。更新默认/启用状态同样在默认切换失败时恢复原 profile。
- **N03/N04 选择、路由与能力**：AI Workspace 将它显示的可用 default 或 fallback `connectionId` 显式发送给 Agent；后端只在 ID 缺失时读取持久默认。连接测试成功的同 provider `TOOL_AGENT` 路由会持久为优先路由，Agent 使用同一解析器。N04 在这个实际路由上保留每项能力的目录声明和验证快照；文本可用不自动推导工具、结构化、图像或音频可用。

## V2 TARGET

产品目标：本地运行的多来源 AI 研究工具。

```text
Research -> AI 规划 -> 平台/引擎采集 -> Evidence -> Analysis -> Report
```

| 概念 | 后续目标与迁移边界 |
| --- | --- |
| Research | N05 当前实现已持久化 Research 与其 attempt/子任务归属，底层复用现有 Task；N08 已验收 AI Workspace 内最小 Research 创建/查询；手动创建与兼容 Agent 保留，完整导航与 AI-only 创建仍属 N16 |
| Evidence | N09 已实现版本化 Evidence 并经 N09-RF 架构重构和 RF-FINAL 阻断项整改（ResultFile scope、manifest validation、opaque locator、bounded identity/engine metadata、真实历史迁移；见 [Evidence](docs/EVIDENCE.md) 与 [最终报告](docs/N09_RF_FINAL_BLOCKER_REMEDIATION.md)）；N09_IMPLEMENTATION=REMEDIATED_PENDING_REVIEW；R04=REFACTORED_PENDING_INDEPENDENT_REVIEW；近似去重/转载分组属 N10 |
| Engine | Platform 与 Engine 分离；N06 已实现受信目录、Registry/Selector、MediaCrawlerAdapter、能力/健康过滤、启用状态和 provenance 快照。N07 以 catalog-only hash-pinned `yt-dlp` wheel 加隔离 runtime 实现安装/更新/卸载和 task-scoped result adapter；2026-10-03 新 Gate F/Gate L 已验证该运行时，历史 executable 证据不迁移为新证据；engineering redistribution review 已对精确 N07 artifact set PASS，但 commercial release 仍为 NO。N08 已验收 Settings「引擎」管理 UI 与最小 Research allowed-engine 创建/查询区，状态 COMPLETE / PASS，V2_6_PASS=YES；R-N08-10 provenance schema debt 是非阻塞 P3。 |
| Model connection | N03 已完成普通“服务商 + API Key”连接；N04 增加目录声明与实际路由验证快照、受限图像/音频输入和结束状态；model/endpoint/protocol 仍内部管理，视频工作流仍在 N11/N12 |
| 分析与前端 | 多平台多来源自适应加权、视频解析、可信报告、AI-only 创建和三导航均为后续目标 |

证据和权重必须可审计；视频解析必须保留来源、时间戳和覆盖率。V2-R1 已重新关闭 R01/R02/R05 并重新验证 N03；N04 处理 R08 的截断完成语义和 R16 的跨 SSE 秘密边界，但不替代真实 provider、媒体/视频或完整报告验收。N05 当前实现不使 R09/R14 提前关闭，也不把未来 Evidence 或多引擎目标写成已实现。其他问题按 [Review Debt 账本及 N00-N19 执行表](docs/DEEP_REVIEW_2026-09-13.md#v2-execution-table) 推进，不提前创建空类或占位 API。

## 范围与维护

产品保持本机运行，不引入云 backend/worker/database、本地模型权重或 GPU 管理、训练与模型部署。相邻上游只允许 [已批准补丁](docs/UPSTREAM_PATCHES.md)，不得绕过既有服务边界。Account 会话规则见 [Account Center](docs/ACCOUNT_CENTER.md)。

实现契约变化时同步修改本文与 HANDOFF；API、平台矩阵、详细运行规则各自在专题文档维护。验证数字只更新 HANDOFF 最近基线，历史发布证据留在 [V1 快照](docs/releases/V1_AI7.md)、审计文档和 Git 历史。
