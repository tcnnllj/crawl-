# 本地控制平面 API

[架构入口](ARCHITECTURE.md)

本专题说明当前桌面运行方式下的控制契约。API 将研究编排、采集任务、模型连接、引擎管理与结果读取连接到产品服务层。显式 Research Kernel 使用一次规划/分析调用，不向模型开放工具；兼容 Agent 仍通过受限工具调用服务。模型均不直接控制进程、文件或数据库。

## 运行与认证

控制平面默认监听 `127.0.0.1:8765`。`MEDIACRAWLER_API_HOST` 仅接受回环名称或地址；`MEDIACRAWLER_API_PORT` 可覆盖端口。独立运行前设置 `MEDIACRAWLER_API_TOKEN`。嵌入式启动未传入 token 时生成仅驻留内存的 token，不写日志。

`GET /api/health` 无需认证，返回服务标识 `mediacrawler-desktop`、API 版本 `1`、调度器和研究工作线程健康信息。其余 HTTP 路由要求 `Authorization: Bearer <token>`。WebSocket 客户端提交两个 `Sec-WebSocket-Protocol` 值：`mediacrawler` 和 token；服务端仅选择 `mediacrawler`，不接受查询参数中的 token。CORS 限于 Tauri 应用来源和本地 Vite 开发来源。

当前是本地桌面控制平面，不需要部署服务器。研究工作线程和队列运行在本地后端，并不表示已有分布式执行或远程访问能力。

## 已有路由

表中的参数名称与服务路由一致。查询参数仅用于分页、搜索或日志限额。

### 任务、平台与账户

| 方法 | 路由 | 语义 |
| --- | --- | --- |
| GET | `/api/health` | 服务与工作线程健康 |
| GET | `/api/platforms` | 支持的平台及能力 |
| POST | `/api/tasks` | 创建采集任务 |
| POST | `/api/tasks/{task_id}/start` | 启动已有任务 |
| POST | `/api/tasks/{task_id}/stop` | 停止指定任务 |
| GET | `/api/tasks` | 按创建时间倒序列出任务 |
| GET | `/api/tasks/{task_id}` | 任务安全投影 |
| GET | `/api/tasks/{task_id}/logs` | 日志；`limit` 默认 200，范围 1–1000 |
| WS | `/api/tasks/{task_id}/events` | 任务状态与日志事件 |
| GET | `/api/accounts` | 平台账户状态 |
| GET | `/api/accounts/{platform}` | 指定平台账户状态 |
| POST | `/api/accounts/{platform}/verify` | 验证账户状态 |
| POST | `/api/accounts/{platform}/login` | 开始登录 |
| POST | `/api/accounts/{platform}/relogin` | 重新登录 |
| POST | `/api/accounts/{platform}/logout` | 退出登录 |

`POST /api/tasks` 接收 `CrawlerRequest` 字段及可选 `allowedEngineIds`。采集请求包含 `platform`、`crawlerType`、`input`，以及条目数、评论、存储、登录、浏览器和代理选项；`crawlerType` 为 `search`、`detail` 或 `creator`。平台适配器验证组合，TaskService 统一应用默认值、平台规则与账户占用限制。任务响应省略配置和凭据；日志保留 `STDOUT` / `STDERR` 分类并在 API 边界再次脱敏。

平台会话状态与任务状态分离；后端重启后会话状态为 `unknown`，目录存在不代表已登录。账户操作和采集任务共用内置引擎的单实例锁，互相占用时拒绝执行。数据库仅保存会话状态、时间和脱敏错误，不保存 Cookie、token 或验证码；登出与重新登录只清理受信 `browser_data` 下的应用专属 profile，正在使用或无法安全确认占用时拒绝删除。

### 引擎

| 方法 | 路由 | 语义 |
| --- | --- | --- |
| GET | `/api/engines` | 已注册引擎的安装、启用、健康、版本与能力 |
| GET | `/api/engine-catalog` | 产品控制的可选引擎目录 |
| POST | `/api/engines/{engine_id}/install` | 安装目录指定版本 |
| POST | `/api/engines/{engine_id}/update` | 更新至目录指定版本 |
| POST | `/api/engines/{engine_id}/uninstall` | 卸载受信安装 |
| POST | `/api/engines/{engine_id}/enable` | 启用可选引擎 |
| POST | `/api/engines/{engine_id}/disable` | 禁用可选引擎 |

五个变更路由只接受目录中的引擎 ID 和空 JSON 对象 `{}`，不接受路径、URL、版本、命令、凭据或环境变量。`currentVersion` 与 `installedVersion` 分别代表目录版本和安装版本；安装、启用、健康是三个独立状态。存在已绑定该引擎的非终态任务时拒绝生命周期变更。生命周期操作不注册为模型工具。具体受信目录、回滚与执行隔离契约见 [引擎生命周期](ENGINE_LIFECYCLE.md)。

### 模型连接与 Agent

| 方法 | 路由 | 语义 |
| --- | --- | --- |
| GET | `/api/ai/providers` | 提供商预设与能力声明 |
| GET | `/api/ai/connections` | 连接状态和能力观察 |
| POST | `/api/ai/connections` | 从预设创建连接 |
| PUT | `/api/ai/connections/{connection_id}` | 更新连接 |
| DELETE | `/api/ai/connections/{connection_id}` | 删除连接及其产品凭据 |
| PUT | `/api/ai/connections/{connection_id}/credential` | 写入连接凭据 |
| DELETE | `/api/ai/connections/{connection_id}/credential` | 删除连接凭据 |
| POST | `/api/ai/connections/{connection_id}/test` | 有界连接与能力探测 |
| GET | `/api/ai/models` | 兼容模型配置列表 |
| GET | `/api/ai/models/{profile_id}` | 兼容模型配置详情 |
| POST | `/api/ai/models` | 创建兼容模型配置 |
| PUT | `/api/ai/models/{profile_id}` | 更新兼容模型配置 |
| DELETE | `/api/ai/models/{profile_id}` | 删除兼容配置及凭据 |
| PUT | `/api/ai/models/{profile_id}/credential` | 写入兼容配置凭据 |
| DELETE | `/api/ai/models/{profile_id}/credential` | 删除兼容配置凭据 |
| POST | `/api/ai/models/{profile_id}/test` | 兼容配置连接探测 |
| POST | `/api/ai/agent/run` | 单次内存 Agent 执行 |

普通连接创建接收 `providerPresetId`、`credential`、可选 `enabled` 和 `isDefault`。端点必须符合预设目录，再写凭据与默认连接；失败恢复原默认值并清理新连接，清理失败时保留禁用且可追踪的配置。凭据路由只返回 `credentialPresent`，不返回秘密。兼容配置的非秘密字段为 `name`、`provider`、`model`、`baseUrl`、`timeoutSeconds`、`enabled` 和 `isDefault`；`baseUrl` 为完整模型 POST 端点。已有凭据时需先删除凭据才能改变提供商或端点。删除配置先删凭据，再删配置，数据库失败时保留可重试记录。

提供商目录声明不等于连接实际可用。连接投影中的 `capabilities` 包含 `TEXT`、`TOOL_CALLING`、`STRUCTURED_OUTPUT`、`VISION` 和 `AUDIO_INPUT` 的 `available` / `unknown` / `unavailable`、目录声明与验证时间。`available` 仅表示当前实际路由完成相应有界探测；文本成功不证明其他能力。观察驻留内存，凭据、配置、启用状态或路由变化会失效。这些字段不代表视频能力或本地模型已经实现。

连接探测选定文本可用的 `TOOL_AGENT` 路由后，对同一实际路由最多进行五个固定的 32-token 能力探测；只使用固定文本、JSON schema、不执行的工具声明及内部微小图像/音频。响应限于 `provider`、`model`、`success`、`latencyMs`、`errorCode`；HTTP 成功仍可能携带安全的模型错误码。探测不读取用户文件，也不证明完整平台研究流程。

Model Adapter 对请求与响应设置上限：非流式响应和完整流为 1 MiB，单个 SSE 事件 64 KiB，内部媒体最多四项、每项 4 MiB、合计 8 MiB，结构化载荷 64 KiB，工具参数 32 KiB。媒体不是公开路径或上传接口。流式文本跨片段脱敏，失败或取消不输出未经处理的尾部缓冲。

`POST /api/ai/agent/run` 接收 `prompt`、可选 `connectionId` 或兼容 `modelProfileId`、`maxSteps`（1–20）和 `timeoutSeconds`（大于 0 且不超过 600）。显式连接必经验证，省略才使用持久默认值。每次运行创建独立的 Model Adapter、ToolRegistry 与内存 AgentRuntime，返回 `text`、`status`、`steps`、`toolCallsCount`、`errorCode` 和 `modelErrorCode`。`status` 为 `completed`、`incomplete` 或 `error`；长度截断为 `incomplete`，不自动续跑或重放工具调用。该路由无持久运行记录，与 Research 共用执行门控，重叠请求返回 `AGENT_BUSY`。

### 持久 Research

| 方法 | 路由 | 语义 |
| --- | --- | --- |
| POST | `/api/research` | 持久化研究请求并返回 HTTP 202 |
| GET | `/api/research` | 倒序发现；`limit` 默认 20、最大 100，`offset` 非负 |
| GET | `/api/research/{research_id}` | 安全详情、预算、任务和尝试记录 |
| POST | `/api/research/{research_id}/cancel` | 取消研究及其未完成的所属任务 |
| POST | `/api/research/{research_id}/resume` | 从持久检查点显式恢复 |
| GET | `/api/research/{research_id}/kernel` | 已保存计划、精确绑定、模型调用账本和报告 |
| POST | `/api/research/{research_id}/plan` | 一次显式文本规划并冻结合法计划 |
| POST | `/api/research/{research_id}/collect` | 按冻结计划创建/启动任务，归并已完成任务的证据 |
| POST | `/api/research/{research_id}/bind` | 原子绑定一批精确 EvidenceVersion |
| POST | `/api/research/{research_id}/analyze` | 一次显式文本分析，校验并持久保存报告 |

创建请求接受 `question`（1–10,000 字符）、`depth`（`standard` / `deep`）、可选 `connectionId`、可选 `allowedEngineIds`、必填 `idempotencyKey`（1–200 字符），以及 `mode`（`legacy` / `explicit`，省略时保持旧 `legacy` 语义）。先持久化再返回 `researchId`、`state`、`createdAt`；legacy 排入 Agent worker，explicit 处于等待规划状态，不自动调用模型。同键同规范请求返回同一研究；同键不同请求为 `RESEARCH_IDEMPOTENCY_CONFLICT`。桌面新建研究显式发送 `mode: "explicit"`。

`plan` / `analyze` 接收 `{ "idempotencyKey": "..." }`；`collect` 接收 `{}`；`bind` 接收 `{ "evidenceVersionIds": ["..."] }`（1–100 项）。拒绝额外字段，不接受客户端提供的计划、模型路径或原始证据内容。动作响应及 kernel 详情为 `{plan, bindings, modelRuns, report}`。模型调用失败可返回 HTTP 200 和失败账本，客户端必须读取 `modelRuns[].status/errorCode`，不能只按 HTTP 判定成功。

`plan` 冻结允许引擎、默认参数、绝对时间范围及操作指纹；后续设置变化不会改写任务请求。`collect` 重复调用复用所属任务，仅启动明确 pending 的任务；不会自动重采终态/未知任务。`bind` 只接受本研究所属任务或尚未归属的历史版本；混入非法或他人版本时整批回滚，历史版本首次归属后不能被另一研究认领。

`analyze` 要求所属采集任务均已结束，从受控读取取得精确历史投影，冻结实际 ModelRequest、安全输入清单、哈希、路由、覆盖和当前一致性观察。模型不得调用工具。报告只能引用本次实际入模的版本；报告、成功 ModelRun 和研究完成状态在同一事务提交。成功资产只读；同键重试查询原账本，失败后用新键才会产生新调用。重启将正在执行的 ModelRun 标为 interrupted，不自动重放。

研究详情包含问题、深度、独立的状态与阶段、时间、固定预算和使用量、所属任务、当前尝试、可恢复/取消标志、安全结果文本和路由信息。尝试摘要保留检查点、使用量、完成信息和未知结果标记，不包含内部提示、原始工具参数、模型原始错误、隐藏推理或完整对话。

兼容 legacy 模式中，深度选择服务端有界的模型调用、工具调用、采集任务数量与截止时间。调用前预留使用量；恢复只使用剩余预算与原截止时间。达到限制保存已有工作并返回 `partial` / `budget_reached`。重启将中断中的尝试标为未知结果并暂停，不盲目重放。两种模式的取消均仅影响当前研究及其所属非终态任务。服务端操作指纹防止同一研究重建相同任务，模型不能指定或更改 `researchId`。健康降级可见于 `/api/health`。

`allowedEngineIds` 的创建快照是执行边界：

- 省略或兼容 `null` 时，创建时解析当前符合安装、启用、健康和非账户采集能力的引擎，保存排序后的实际 ID；无可用默认集合返回 `RESEARCH_ENGINES_UNAVAILABLE`。
- 显式非空受信 ID 按选择保存，即使当前不可用；执行时仍在此固定集合内检查能力与可用性，不回退到集合外。
- 显式 `[]` 返回 `RESEARCH_ALLOWED_ENGINES_EMPTY`，未知 ID 返回 `RESEARCH_ENGINE_UNKNOWN`；检查早于幂等重放、持久化与预算使用。
- 请求指纹保留原始省略语义；注册表后来变化，同键重放仍返回原研究。重启和恢复保留集合、预算、截止时间及任务来源。
- 历史缺失（`null`）的集合快照表示范围未知，不补造默认值；详情不可恢复，恢复或新采集返回 `RESEARCH_ENGINE_SNAPSHOT_MISSING`，已确认所属操作仍可返回原任务。显式空数组 `[]` 与历史缺失分别处理，创建时拒绝空数组。

### 结果、设置与诊断

| 方法 | 路由 | 语义 |
| --- | --- | --- |
| GET | `/api/results` | 任务结果数据集摘要 |
| GET | `/api/tasks/{task_id}/results` | 指定任务的数据集摘要 |
| GET | `/api/tasks/{task_id}/results/{dataset_id}/records` | `offset` / `limit` / `q` 分页搜索 |
| POST | `/api/tasks/{task_id}/results/{dataset_id}/export` | 导出安全结果投影 |
| POST | `/api/tasks/{task_id}/results/open-folder` | 打开经过验证的所属结果目录 |
| GET | `/api/settings` | 非秘密设置 |
| PUT | `/api/settings` | 持久设置与运行状态共同应用 |
| POST | `/api/data/clear` | 清理当前产品所有的存储根 |
| GET | `/api/diagnostics` | 允许列出的诊断字段 |
| POST | `/api/diagnostics/report` | 生成脱敏诊断报告 |
| POST | `/api/shutdown` | 宿主支持时请求正常后端退出 |

`datasetId` 是精确的 `ResultFile.id`；任务和数据类型只是来源与筛选字段，不能合并不同文件实例。数据集返回 `evidenceStatus`、`evidenceVersions`、`evidenceMode`、`evidenceErrorCode`；记录返回 `evidence` 及其 `evidenceId`、`evidenceVersionId`、`integrityStatus`、`logicalIdentity` 和来源字段，历史未托管记录可为 `null`。分析引用可携带对应 Evidence 标识。

托管结果历史内容只来自不可变快照，当前源文件只供完整性验证。摘要、记录、导出和分析共用元数据一致性与归属检查；不明归属不投影内容，缺快照不回读当前源文件，存储异常返回 `EVIDENCE_UNAVAILABLE`。文件大小和修改时间相等不证明 `verified`。未知模式/状态显示需验证，元数据错误禁用界面导出；已知验证警告可导出可证明归属的快照。直接导出也只含安全快照投影，分析在元数据损坏时拒绝输入。完整保证与限制见 [Evidence](EVIDENCE.md)，结果目录与所有权见 [结果中心](RESULT_CENTER.md)。当前无 `/api/evidence/*` 写入接口。

SQLite 持久化任务、结果、研究、Evidence、引擎与会话状态及非秘密设置。模型凭据存在当前用户的 Windows Credential Manager，运行时秘密保留在内存；数据库仅保留产品生成的凭据内部引用。设置成功需数据库和运行状态均应用；失败恢复此前状态与新建存储根，补偿不完整显式返回 `SETTINGS_APPLY_FAILED`。历史存储根可用于索引读取，但递归删除要求当前产品所有的 `MediaCrawlerDesktop` 根及有效 `.mediacrawler-owner.json`；路径受信并不授予删除权。手动代理拒绝凭据。诊断允许列表省略 API token、Cookie、代理密码、会话凭据、浏览器存储、模型秘密、研究问题和完整敏感 URL。

## 工具和事件边界

模型工具的支持平台与输入 schema 来自注册表，默认值由 TaskService 统一处理。`get_task_status(taskId, waitSeconds?)` 仅通过 TaskService 读取，最多等待 120 秒，返回任务状态和脱敏数据集摘要；任务 ID 必须来自工具响应或用户明确提供。模型工具没有 shell、直接 SQLite、任意文件路径、进程控制或引擎生命周期能力。提供商文本和工具参数在进入响应、配置或持久化前也按当前凭据脱敏。

每次 WebSocket 连接先接收 `TASK_SNAPSHOT`，随后接收 `STATUS_CHANGED`、`LOG`、`COMPLETED` 或 `FAILED`。事件均有 `type`、`taskId`、`timestamp`、`data`。SQLite 是持久状态权威，内存事件队列有界；积压客户端以 `1013` 断开，重连先读取任务再订阅。认证失败为 `4401`，任务不存在为 `4404`。当前不提供持久事件重放。

## 错误与生命周期

错误使用统一安全封装：

```json
{"error":{"code":"TASK_NOT_FOUND","message":"Task not found."}}
```

主要映射为 `400 INVALID_INPUT`、`401 UNAUTHORIZED`、`404 TASK_NOT_FOUND`、`409 INVALID_TASK_STATE` 和安全 `500` 失败。模型、研究、引擎和结果使用各自稳定错误码，不序列化底层异常、凭据、提示、原始提供商错误或媒体字节。连接不可用与执行限制不会被表现为成功完成。

应用启动恢复任务与调度，关闭时停止活动采集并关闭本地执行资源。`/api/shutdown` 仅宿主配置退出回调时可用，其他嵌入方式返回 `SHUTDOWN_UNAVAILABLE`。当前控制面不提供远程服务、任意路径读取或未脱敏原始结果导出。
