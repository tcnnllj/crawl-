# 本地 API

API 将桌面研究、工具调用、爬虫引擎和模型服务连接到本机后端。本文列出三项核心能力使用的入口及其现有行为。整体关系见[架构](ARCHITECTURE.md)。

## 启动与认证

后端默认监听 `127.0.0.1:8765`，独立运行时通过 `MEDIACRAWLER_API_TOKEN` 设置访问口令，通过 `MEDIACRAWLER_API_PORT` 设置端口。启动方式见[开始使用](GETTING_STARTED.md)。

`GET /api/health` 返回服务及工作线程状态。其余 HTTP 业务路由要求 `Authorization: Bearer <token>`。任务 WebSocket 使用 `mediacrawler` 和 token 两个子协议值，服务端选择 `mediacrawler`。桌面与本地开发页面通过已配置的来源访问后端。

## 采集任务

| 方法 | 路由 | 用途 |
| --- | --- | --- |
| GET | `/api/health` | 查看后端和工作线程状态 |
| GET | `/api/platforms` | 获取平台及支持的采集操作 |
| POST | `/api/tasks` | 创建任务 |
| POST | `/api/tasks/{task_id}/start` | 将任务加入执行队列 |
| POST | `/api/tasks/{task_id}/stop` | 停止任务 |
| GET | `/api/tasks` | 列出任务 |
| GET | `/api/tasks/{task_id}` | 查看任务状态及实际引擎 |
| GET | `/api/tasks/{task_id}/logs` | 查看日志，`limit` 范围为 1–1000 |
| WS | `/api/tasks/{task_id}/events` | 接收任务状态与日志事件 |

创建请求使用 `platform`、`crawlerType`、`input`，可设置 `maxItems`、评论、存储和浏览器等选项。`crawlerType` 为 `search`、`detail` 或 `creator`。平台定义决定支持的组合，任务服务负责应用默认值和排队。

下面的请求创建一个公开网页任务。创建后调用 `start`，任务完成后读取结果。

```json
{
  "platform": "web",
  "crawlerType": "detail",
  "input": "https://example.com/",
  "maxItems": 1,
  "saveOption": "jsonl",
  "allowedEngineIds": ["crawl4ai"]
}
```

`allowedEngineIds` 限定本次任务可选的引擎范围，桌面新建任务也提供对应选择。选择器检查安装、启用、健康状态及平台能力，再用适配器校验评论、输出格式等完整请求条件，优先选择符合要求且不需要账号的引擎。返回值中的 `engineId`、`engineVersion` 标识实际引擎。

## 多爬虫引擎

| 方法 | 路由 | 用途 |
| --- | --- | --- |
| GET | `/api/engines` | 获取引擎能力、版本和状态 |
| GET | `/api/engine-catalog` | 获取可选引擎目录 |
| POST | `/api/engines/{engine_id}/install` | 安装目录中的引擎 |
| POST | `/api/engines/{engine_id}/update` | 更新至目录版本 |
| POST | `/api/engines/{engine_id}/uninstall` | 卸载可选引擎 |
| POST | `/api/engines/{engine_id}/enable` | 启用可选引擎 |
| POST | `/api/engines/{engine_id}/disable` | 禁用可选引擎 |

变更路由接收空对象 `{}`，所需版本和下载位置来自后端引擎目录。当前可选安装实现支持 yt-dlp，新增引擎仍需编写适配器并注册。安装版本、是否启用和运行健康分别返回，使用中的引擎会拒绝生命周期变更。具体范围见[引擎生命周期](ENGINE_LIFECYCLE.md)。

社交平台通过 `GET /api/accounts` 和 `GET /api/accounts/{platform}` 查看会话。对 `/api/accounts/{platform}/login`、`verify`、`relogin`、`logout` 发起 POST 分别执行登录、验证、重新登录和退出。重启后会话状态可能为 `unknown`，验证结果决定是否可继续复用。

## 模型连接与统一调用

| 方法 | 路由 | 用途 |
| --- | --- | --- |
| GET | `/api/ai/providers` | 获取提供商预设和声明能力 |
| GET / POST | `/api/ai/connections` | 列出连接或按预设创建连接 |
| PUT / DELETE | `/api/ai/connections/{connection_id}` | 更新或删除连接 |
| PUT / DELETE | `/api/ai/connections/{connection_id}/credential` | 设置或删除连接凭据 |
| POST | `/api/ai/connections/{connection_id}/test` | 探测连接和模型能力 |
| GET / POST | `/api/ai/models` | 列出或创建兼容模型配置 |
| GET / PUT / DELETE | `/api/ai/models/{profile_id}` | 读取、更新或删除兼容配置 |
| PUT / DELETE | `/api/ai/models/{profile_id}/credential` | 设置或删除兼容配置凭据 |
| POST | `/api/ai/models/{profile_id}/test` | 探测兼容配置 |
| POST | `/api/ai/agent/run` | 执行一次模型驱动的工具流程 |

普通连接创建接收 `providerPresetId`、`credential`、可选 `enabled` 和 `isDefault`。兼容配置接收 `name`、`provider`、`model`、`baseUrl`、`timeoutSeconds`、`enabled`、`isDefault`，其中 `baseUrl` 为完整模型 POST 端点。桌面“添加自定义服务”通过该接口保存兼容 OpenAI Chat Completions 的服务，`provider` 为 `custom`，本地连接的凭据可省略。示例地址为 `http://127.0.0.1:8080/v1/chat/completions`。

连接使用同一组设置、用途路由和协议适配器。文本规划使用 `TEXT_RESEARCH`，工具执行使用 `TOOL_AGENT`。连接返回实际模型、路由及能力观察，凭据响应只返回是否已保存。Windows 环境使用当前用户的 Credential Manager 保存模型密钥。

连接探测会发送真实模型请求，可能产生模型服务费用。能力观察对应当次路由和凭据，配置变化后重新探测。单项能力的探测结果可为 `available`、`unknown` 或 `unavailable`。

`/api/ai/agent/run` 接收 `prompt`、可选 `connectionId` 或 `modelProfileId`、`maxSteps`（1–20）和 `timeoutSeconds`（大于 0 且不超过 600）。省略连接时使用默认连接。响应包含 `text`、`status`、`steps`、`toolCallsCount`、`errorCode` 和 `modelErrorCode`。状态为 `completed`、`incomplete` 或 `error`。

该入口在内存中执行一次流程，并发占用时返回 `AGENT_BUSY`。`steps` 表示外层模型轮数。持久自动研究另通过 `model_dispatch.complete_model` 将工具内部的分析与报告请求计入同一 `usage.modelCalls`，共用额度和取消信号。

## 可扩展工具链

工具通过 Python 的 `ToolRegistry.register(definition, input_model, handler)` 注册。定义用于向模型展示名称、描述和输入结构，输入模型验证参数，处理函数调用后端服务。

| 已有工具 | 作用 |
| --- | --- |
| `platform_search` | 创建平台关键词采集任务 |
| `platform_detail` | 创建指定内容采集任务 |
| `platform_comments` | 创建评论采集任务 |
| `get_task_status` | 查询任务并在限定时间内等待结果 |
| `query_results` | 分页查询采集结果 |
| `dataset_overview` | 返回结果总数和最多 20 个标题，不调用模型 |
| `analyze_dataset` | 分析指定结果 |
| `generate_report` | 根据分析生成报告 |

三个 `platform_*` 工具接受可选 `engineId`；工具定义动态提供当前可选引擎及平台，执行时仍检查完整请求。在持久研究中，指定引擎必须属于创建时保存的允许集合，不能通过工具扩大范围。

`get_task_status` 使用任务返回的 `taskId`，可通过 `waitSeconds` 等待至多 120 秒。`query_results` 使用 `taskId`、`datasetId`、`offset`、`limit` 和 `query`。`dataset_overview` 只需 `taskId`、`datasetId`，是可直接复用的只读扩展示例。工具返回统一的成功标志、数据或错误码。新增工具通过代码注册后进入自动研究目录，接入方式见[研究编排与扩展架构](RESEARCH_KERNEL_ARCHITECTURE.md)。

## 持久研究

| 方法 | 路由 | 用途 |
| --- | --- | --- |
| POST | `/api/research` | 创建持久研究，返回 202 |
| GET | `/api/research` | 分页列出研究 |
| GET | `/api/research/{research_id}` | 获取进度、预算和所属任务 |
| POST | `/api/research/{research_id}/cancel` | 取消研究及未完成任务 |
| POST | `/api/research/{research_id}/resume` | 恢复符合条件的兼容研究 |
| GET | `/api/research/{research_id}/kernel` | 获取已保存计划、调用记录和报告 |
| POST | `/api/research/{research_id}/plan` | 生成并保存显式采集计划 |
| POST | `/api/research/{research_id}/collect` | 执行已有计划并归集结果 |
| POST | `/api/research/{research_id}/analyze` | 分析当前研究输入并保存报告 |

创建请求接收 `question`、`depth`（`standard` / `deep`）、`idempotencyKey`、可选 `connectionId`、`allowedEngineIds` 和 `mode`。桌面和接口默认 `legacy`，对应“自动工具研究”，使用后台 Agent 执行。选择“分步研究”时发送 `explicit`，等待用户逐步发起规划、采集和分析，或直接选择历史结果分析。

同一个 `idempotencyKey` 与相同请求返回原研究，更改请求后复用同键会产生冲突。省略 `allowedEngineIds` 时保存创建时的可用引擎集合，显式空数组被拒绝。后续执行在已保存的集合内选择引擎。

`plan` 和 `analyze` 接收可选 `idempotencyKey`，`collect` 接收空对象。`analyze` 还接收 `datasets`，包含 1–20 个 `taskId`、`datasetId` 对。动作返回值中的 `modelRuns` 记录调用状态和错误，HTTP 200 也可能包含失败调用。重复采集动作复用已创建的所属任务，重启后中断的模型调用保存为 `interrupted`。

桌面分步分析直接发送选择的数据集，例如：

```json
{
  "idempotencyKey": "analysis-1",
  "datasets": [{"taskId": "task_…", "datasetId": "dataset_…"}]
}
```

数据集可来自本次或历史任务，所选任务必须已经结束，记录必须可读取。一次最多纳入 200 条记录、120,000 字节的输入记录；实际输入和样本限制会保存。该路径无需旧版材料绑定，省略 `datasets` 时保留旧接口兼容。2026-12-07 已使用现有 DeepSeek 连接分析两份真实网页数据，生成带双来源引用的报告，后端重启后内容保持一致，运行记录见[项目审查](REFACTOR_REPORT.md)。请求结构见[后端入口](../backend/api.py)。

## 结果与运行状态

| 方法 | 路由 | 用途 |
| --- | --- | --- |
| GET | `/api/results` | 列出任务结果 |
| GET | `/api/tasks/{task_id}/results` | 查看指定任务的数据集 |
| GET | `/api/tasks/{task_id}/results/{dataset_id}/records` | 按 `offset`、`limit`、`q` 读取或搜索记录 |
| POST | `/api/tasks/{task_id}/results/{dataset_id}/export` | 按 `format` 导出 JSON、JSONL 或 CSV |
| POST | `/api/tasks/{task_id}/results/open-folder` | 打开所属结果目录 |
| GET / PUT | `/api/settings` | 查看或更新本机设置 |
| GET | `/api/diagnostics` | 查看运行环境与诊断状态 |
| POST | `/api/diagnostics/report` | 生成诊断报告 |
| POST | `/api/data/clear` | 清除应用管理的任务与采集数据 |
| POST | `/api/shutdown` | 通过宿主回调关闭后端 |

`datasetId` 对应具体结果文件。结果读取和导出由结果服务执行，返回内容按现行规则过滤敏感字段。具体使用方式见[结果中心](RESULT_CENTER.md)。

任务 WebSocket 连接先返回 `TASK_SNAPSHOT`，随后发送 `STATUS_CHANGED`、`LOG`、`COMPLETED` 或 `FAILED`。重连后读取当前状态再订阅即可继续查看进度。

失败响应使用 `{"error":{"code":"TASK_NOT_FOUND","message":"Task not found."}}` 形式。调用方根据错误码显示任务、引擎或模型的失败原因，再由用户发起恢复或新任务。后端关闭时停止活动采集并释放运行资源。
