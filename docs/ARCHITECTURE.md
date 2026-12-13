# 个人爬虫研究平台架构

平台服务于个人研究者在本机完成小批量、多来源的采集和分析。核心是可拓展工具链、多爬虫引擎和大模型统一调度。任务、结果、账号与桌面界面为这三项能力提供运行基础。

## 当前流程

```mermaid
flowchart LR
    Q[研究问题或采集目标] --> M[模型规划]
    M --> W[研究步骤]
    W --> T[工具注册与执行]
    T --> E[引擎选择]
    E --> C[采集任务]
    C --> D[结果数据]
    D --> A[模型分析与报告]
    A --> W
```

桌面默认“自动工具研究”由 Agent 调用注册工具，另外提供生成计划、执行采集、选择结果分析的“分步研究”。两条路径共用模型连接、采集与结果服务。自动研究中的模型请求，包括工具内部发起的分析与报告请求，都计入当前研究的额度并响应取消。

## 可拓展工具链

`backend/tool_registry.py` 保存工具名称、说明、参数模型和执行函数，统一校验调用并返回有界结果。现有工具覆盖平台搜索、详情、评论、任务状态、结果查询、数据分析和报告生成。

扩展时先复用 TaskService、ResultService 或分析服务，再用 `ToolRegistry.register()` 登记参数与执行函数。默认自动研究会向模型提供注册后的工具目录；分步研究计划仍只接受现有采集操作。`backend/research_tools.py` 的 `dataset_overview` 是最小示例，读取记录总数和最多 20 个标题，不额外请求模型。

## 多爬虫引擎

`backend/engine.py` 定义引擎接口、能力登记、选择、启动、停止和运行结果映射。TaskService 通过登记的引擎执行任务，结果服务收集任务输出。

| 引擎 | 当前用途 | 使用条件 |
| --- | --- | --- |
| MediaCrawler | 七个社交平台的搜索、详情和作者采集 | 使用平台支持的操作与有效托管登录会话 |
| Crawl4AI | 用户给定公开网址的静态正文提取 | HTTP(S) HTML，每次最多 10 个网址 |
| yt-dlp | B 站单条详情元数据 | 安装可选引擎并选择它 |
| Public HTML example | 独立的公开网页文本提取示例 | 从源码运行或通过示例工厂注册，不随默认桌面启用 |

内置引擎由 `backend/api.py` 注册，可选引擎安装由 EngineLifecycleService 管理。新增引擎需要编写适配器、登记能力和输出格式；`examples/public_html_engine.py` 提供可运行的扩展及应用工厂。任务页已提供引擎选择，选择器调用适配器校验完整请求，再优先选择符合要求且不需要账号的引擎。任意第三方插件安装仍未实现。

## 大模型统一调度

ModelSettingsService 管理连接与凭据，ModelRouter 按用途选择模型，ModelAdapter 统一不同服务的请求与响应。显式研究的规划与分析使用 TEXT_RESEARCH，兼容 Agent 使用 TOOL_AGENT 执行工具调用。

| 路径 | 当前职责 | 当前边界 |
| --- | --- | --- |
| ResearchService / research_kernel | 保存问题、采集计划、调用记录与报告，直接分析本次或历史任务数据集 | 分步计划只编排现有采集操作 |
| AgentRuntime / ToolRegistry | 执行模型与注册工具的多轮交互 | 已用 DeepSeek 跑通两种网页引擎采集与自动报告，复杂研究仍需扩充样本 |
| ModelSettings / ModelRouter / ModelAdapter / model_dispatch | 复用连接、模型用途、协议、凭据，以及嵌套请求计数和取消 | 自定义服务需兼容现有协议 |

`complete_model` 是实际模型请求的共同入口。自动研究通过调用上下文在每次请求前登记次数，工具内部分析沿用该上下文；分步规划和分析各有持久调用记录。设置页可填写自建服务的完整端点、模型名称和可选密钥。

## 运行基础

- 桌面采用 Tauri 与 React，通过本地接口使用后端。浏览器开发入口默认展示内存示例数据。
- 后端采用 FastAPI，默认监听本机 `127.0.0.1:8765`，接口使用本地访问令牌。
- SQLite 保存任务、研究、设置与结果索引，文件目录保存采集结果和浏览器会话。
- TaskService 当前串行执行采集，重启时处理未完成任务，用户可查看状态并手动重新发起。
- ResultService 提供结果浏览、筛选和导出，模型凭据保存到当前 Windows 用户的凭据管理器。

本轮按单人、本机、小批量使用。分步分析直接接收数据集，界面已移除旧版材料绑定；后台保留旧记录读取和旧接口兼容。网址发现与动态页面采集仍待实现。两种网页引擎、注册工具、DeepSeek 自动报告和直接分析报告已经真实运行，两份报告在后端重启后保持一致，详见[运行记录](REFACTOR_REPORT.md)。

## 相关文档

- [开始使用](GETTING_STARTED.md)
- [工具与研究调度](RESEARCH_KERNEL_ARCHITECTURE.md)
- [引擎接入](ENGINE_LIFECYCLE.md)
- [任务运行](TASK_RUNTIME.md)与[结果使用](RESULT_CENTER.md)
- [项目审查与后续工作](REFACTOR_REPORT.md)
- [上游维护](UPSTREAM_PATCHES.md)与[第三方说明](THIRD_PARTY_NOTICES.md)
