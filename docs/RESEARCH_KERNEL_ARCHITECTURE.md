# 研究编排与扩展架构

本项目面向在本机开展采集和分析的个人研究者。框架围绕可扩展工具链、多爬虫引擎和大模型统一调度组织功能。研究任务保存问题、执行进度、采集结果与报告，桌面提供发起和查看工作的入口。

本文依据 2026-12-07 的代码状态更新。现有 DeepSeek 连接已跑通两种网页引擎采集、注册工具读取、自动报告和直接数据分析报告，两份报告在后端重启后保持一致。实际运行范围见[能力与运行核对](RESEARCH_MVP_ACCEPTANCE_MATRIX.md)。

## 三项核心能力

| 能力 | 已有实现 | 当前边界 |
| --- | --- | --- |
| 可扩展工具链 | 默认自动研究使用 `ToolRegistry` 和 `AgentRuntime`，附带 `dataset_overview` 工具示例 | 扩展通过 Python 注册，分步计划仍只接受采集操作 |
| 多爬虫引擎 | `EngineRegistry` 按完整请求选择引擎，任务页可手动限制范围；提供可运行扩展示例 | 任意插件安装、网址发现与动态网页仍待接入 |
| 大模型统一调度 | 共用连接、用途路由和协议，嵌套模型请求计入同一研究并支持取消；可配置自建服务 | 已用 DeepSeek 完成简单网页研究，其他模型和复杂研究仍需各自验证 |

## 自动研究工作流程

```mermaid
flowchart LR
    Q[研究问题] --> R[研究任务]
    R --> M[模型调度]
    M --> T[工具目录]
    T --> C[采集任务]
    C --> E[爬虫引擎]
    E --> D[采集结果]
    D --> T
    T --> M
    M --> O[分析与报告]
```

桌面默认“自动工具研究”使用该流程。另有“分步研究”，由用户分别生成计划、执行采集和选择数据集分析。已有历史结果也能直接进入分步分析，无需先生成采集计划。

## 当前服务职责

| 模块 | 当前职责 |
| --- | --- |
| `ResearchService`、`SQLiteResearchRepository` | 保存研究身份、问题、状态、预算、任务归属和已完成报告 |
| `research_kernel.py`、`research_repository_kernel.py` | 实现显式规划、采集、分析及相应存储操作 |
| `AgentRuntime` | 按模型响应调用工具，再把工具结果交回模型，达到步数或时间限制后结束 |
| `ToolRegistry` | 校验参数并执行已注册的工具，将采集请求交给任务服务 |
| `TaskService`、任务调度器 | 创建、排队、启动、停止采集任务，并保存执行状态 |
| `EngineRegistry`、各引擎适配器 | 按完整请求选择可用引擎，管理进程及输出 |
| `ResultService` | 发现、读取、搜索和导出采集结果 |
| `ModelSettings`、`ModelRouter`、`ModelAdapter`、`model_dispatch` | 管理连接、选择用途匹配的模型，统一实际请求入口及嵌套调用上下文 |

研究对象沿用 `ResearchRun`。计划、采集任务、模型调用和报告归属于该研究，任务状态与整体研究进度分别保存。SQLite 保存本机状态，已有任务和报告可在应用重启后读取。

## 工具链如何扩展

当前注册入口是 `ToolRegistry.register(definition, input_model, handler)`。工具定义包含名称、描述和输入结构，输入模型负责参数校验，处理函数可以同步或异步返回结果。工具通过已有服务读写任务与结果。现有实现包括平台搜索、详情、评论、任务状态、结果查询、数据分析和报告生成。[工具实现](../backend/tool_registry.py)

当前扩展需要修改 Python 注册代码。桌面默认发送 `mode: "legacy"`，进入自动工具研究；接口保留这个名称用于兼容。已注册工具会出现在模型目录中。示例 [`research_tools.py`](../backend/research_tools.py) 的 `register_tools` 注册了 `dataset_overview`：接收 `taskId`、`datasetId`，返回记录总数与最多 20 个标题，不产生额外模型请求。

平台采集工具支持可选 `engineId`，工具参数定义动态列出当前允许的引擎及平台。选择具体引擎只能缩小当前研究的允许范围，省略则由任务服务选择。分步研究使用 `mode: "explicit"`，其计划仍只接受 `search`、`detail`、`creator` 三类采集动作，规划和分析响应中的工具调用会被拒绝。[桌面入口](../desktop/src/researchPane.tsx)、[分步规划与分析](../backend/research_kernel.py)

## 直接分析数据集

分步分析接收 `datasets: [{"taskId": "…", "datasetId": "…"}]`，可选择本次研究或历史任务的结果。界面默认选中本次研究已有结果，并提供多选列表。后台要求所选任务已经结束、数据可以读取，最多纳入 200 条记录和 120,000 字节的输入记录，记录实际使用的样本及不足范围。

分析输入、调用状态和成功报告会保存。报告来源链接回结果中心，界面不再要求旧版材料绑定。未提供 `datasets` 的旧接口与历史记录继续使用兼容路径。[结果选择界面](../desktop/src/researchKernel.tsx)

## 引擎如何扩展

爬虫适配器声明平台和操作能力，并实现启动、等待、停止及结果映射。任务服务复用这一接口调用不同引擎。MediaCrawler 负责社交平台采集，Crawl4AI 负责公开静态网页正文，可选 yt-dlp 提供受限的哔哩哔哩详情采集。[引擎实现](../backend/engine.py)、[网页适配器](../backend/web_crawl.py)

新增引擎需要在后端启动时注册。`examples/public_html_engine.py` 提供独立提取器、任务运行命令和注册完整应用的工厂。选择器会先校验评论、结果格式等请求选项，再优先选择不需要账号的可用引擎；需要账号时继续检查平台会话。可选引擎安装器目前只构造 yt-dlp 适配器。具体能力及安装行为见[引擎生命周期](ENGINE_LIFECYCLE.md)。

## 模型如何统一调度

现有连接目录包含 OpenAI、通义千问、DeepSeek、Claude 和 Gemini。目录中的模型名和端点是仓库配置。路由按 `TEXT_RESEARCH` 和 `TOOL_AGENT` 两种用途选择候选模型，协议适配器统一文本、工具调用、用量和错误返回。设置页还支持兼容 OpenAI Chat Completions 的自定义完整端点、模型名称和可选密钥，本地服务可不填密钥。[连接目录](../backend/model_catalog.py)、[路由](../backend/model_router.py)、[协议适配](../backend/model_adapter.py)

模型请求统一经过 [`complete_model`](../backend/model_dispatch.py)。自动研究建立当前研究的调用上下文，每次实际请求前登记次数，嵌套的 `analyze_dataset` 和 `generate_report` 请求使用同一额度及取消信号。分步研究的规划和分析分别预留并保存一次模型调用，取消研究会中止正在执行的动作。单次 Agent 返回的 `steps` 表示外层轮数，持久研究的 `usage.modelCalls` 才是包含嵌套请求的次数。[自动研究](../backend/agent_runtime.py)、[分析服务](../backend/analysis_service.py)

## 真实运行与剩余工作

2026-12-07，现有 DeepSeek 连接通过工具创建 Crawl4AI 和示例引擎的两项任务，等待完成，再分别调用 `dataset_overview` 读取实际结果。两份数据各有 1 条记录，标题均为 `Example Domain`，最终报告与这些结果一致；用量为 4 次模型调用、6 次工具调用、2 项采集任务。另一次直接选择已有数据的分析生成了带双来源引用的报告。后端重启后，两份报告与重启前保持一致，验证摘要及原始记录、报告的本地位置见[项目审查](REFACTOR_REPORT.md)。

新构建的打包后端也已通过公开网页采集、现有 DeepSeek 连接生成报告和重启保留检查；安装后的桌面应用已通过启动、真实采集、重启和可选引擎卸载检查。另已使用哔哩哔哩登录资料的隔离副本完成会话验证和一条视频详情采集，原资料保持不变；其他平台和评论未验证。网址发现、动态页面采集及任意插件安装仍未实现。当前自动研究页面展示调用次数和最终文本，逐条工具执行过程的完整展示也可继续完善。本轮模型研究只覆盖简单静态网页样本。

安装入口见[开始使用](GETTING_STARTED.md)，调用方式见[本地 API](API_CONTROL_PLANE.md)。
