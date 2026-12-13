# MediaCrawler Desktop

面向个人研究者的本机爬虫研究框架：把研究问题、采集任务、数据集和模型分析放在同一个工作台中。通过可扩展工具链连接研究步骤，通过多种爬虫引擎获取内容，通过统一的大模型调度生成分析与报告。（纯vibe狗屎作品，轻喷，貌似还有个别平台的采集问题没解决但是我懒得搞了。）

适合个人、小批量、需要自己接入工具或调整采集流程的研究工作。桌面使用 Tauri + React，后端使用 Python + FastAPI，任务与研究状态保存在本机 SQLite 中。当前主要验证环境为 **Windows x64**。

## 核心能力

| 能力 | 可以做什么 | 扩展入口 |
| --- | --- | --- |
| 可扩展工具链 | 自动研究可调用采集、任务查询、结果读取、数据分析和报告工具 | `ToolRegistry.register()` 注册参数模型与处理函数 |
| 多爬虫引擎 | MediaCrawler、Crawl4AI、可选 yt-dlp 共用任务与结果入口；可手动指定或自动选择引擎 | `EngineAdapter` 声明能力，`EngineRegistry` 注册引擎 |
| 大模型统一调度 | 管理模型连接，按文本研究或工具调用用途路由，统一协议、调用额度和取消操作 | 模型目录、路由与 `complete_model()` |

工具内部的分析、报告等嵌套模型请求也计入同一研究的调用额度，并共享取消信号。采集结果可预览、搜索和导出，保存的研究报告可重新打开或下载为 Markdown。

## 快速开始

### 1. 准备环境

安装 Git、Python 3.12 和 uv。桌面开发还需要 Node.js 22.12+、npm、Rust MSVC 工具链、Visual Studio C++ 构建工具及 WebView2 运行时。

在 PowerShell 中执行：

```powershell
git clone https://github.com/tcnnllj/crawl-.git MediaCrawler-Desktop
cd MediaCrawler-Desktop

uv sync --frozen
uv sync --frozen --project vendor/mediacrawler
uv run --frozen --project vendor/mediacrawler python -m playwright install chromium
```

主后端与 MediaCrawler 使用各自的 Python 环境；依赖版本由对应目录的锁文件固定。

### 2. 先完成一次真实采集

以下命令无需模型或平台账号，通过真实任务服务访问公开网页、保存数据并读取结果：

```powershell
uv run --frozen python -m examples.public_html_engine
uv run --frozen python -m examples.public_html_engine --engine crawl4ai
```

第一条运行独立 HTML 引擎示例，第二条运行内置 Crawl4AI。成功时输出 `completed`、`Example Domain` 标题、网页正文和结果位置。可通过 `--url https://example.com/` 指定网页。两条命令于 2026-12-11 均完成了真实网页采集。

### 3. 启动桌面

首次从源码运行，需要先生成桌面构建所引用的后端程序和引擎资源。以下准备步骤会下载依赖并进行打包，首次执行需要一些时间：

```powershell
./scripts/build_backend_sidecar.ps1
npm --prefix desktop ci
npm --prefix desktop run tauri dev
```

桌面会启动和管理本地后端。在“新建任务”选择“公开网页 → 指定内容”，引擎选择 Crawl4AI，输入 `https://example.com/`，数量填 1，格式选择 JSONL。创建并启动任务后，在“结果中心”查看标题和正文。

社交平台采集需要先到“账号管理”完成相应平台登录。`npm --prefix desktop run dev` 仅启动使用示例数据的浏览器界面；完整采集流程请使用上面的 Tauri 命令。

### 只运行后端

完成 Python 环境准备后，也可以直接使用本地 HTTP 接口，无需构建桌面：

```powershell
$env:MEDIACRAWLER_API_TOKEN = [guid]::NewGuid().ToString('N')
uv run --frozen python -m backend.api
```

后端默认监听 `127.0.0.1:8765`，健康检查为 `/api/health`；其他业务接口使用 `Authorization: Bearer <token>`，其中 token 为上面设置的值。请求格式见[本地 API](docs/API_CONTROL_PLANE.md)。

## 使用模型开展研究

先在“设置 → AI / 模型设置”创建连接并选择默认连接。模型目录提供 OpenAI、通义千问、DeepSeek、Claude 和 Gemini 的连接配置，也可添加兼容 OpenAI Chat Completions 的自定义服务。自定义服务填写完整请求地址，例如 `http://127.0.0.1:8080/v1/chat/completions`；本地服务可不填 API Key。Windows 下的密钥保存在凭据管理器中。

研究工作台提供两种方式：

| 方式 | 使用流程 |
| --- | --- |
| 自动工具研究（默认） | 输入问题及需要采集的网址，模型选择已注册工具，执行采集、读取结果并生成回答；需要支持工具调用的模型 |
| 分步研究 | 分别生成计划、执行采集、选择数据集分析；也可直接选择本次或历史任务的数据集生成报告，无需先生成采集计划 |

直接数据集分析每次最多纳入 200 条记录、120,000 字节的输入记录，实际选入范围会保存到调用记录中。配置中列出某个模型或平台，不代表所有组合都已完成真实验证。

## 引擎与平台范围

| 引擎 | 当前接入范围 | 使用方式 |
| --- | --- | --- |
| MediaCrawler | 小红书、哔哩哔哩、抖音、快手、微博、百度贴吧、知乎；各平台的搜索、详情、作者及评论能力有所不同 | 仓库内置，复用应用管理的登录会话 |
| Crawl4AI | 给定公开 URL 的静态 HTML 正文，每任务最多 10 个网址，输出 JSONL | 主环境内置 |
| yt-dlp | 公开哔哩哔哩视频详情元数据 | Windows x64 可选引擎，在设置中安装并启用 |
| Public HTML example | 使用独立提取器读取公开静态正文 | 源码示例，需运行示例或自行注册 |

创建任务时会检查引擎是否支持完整请求，包括评论和输出格式等选项。自动选择优先使用符合条件且无需账号的引擎；手动选择可限制候选范围。各平台操作组合见[平台能力](docs/PLATFORMS.md)。

当前边界：

- 公开网页研究需要提供明确网址；网页关键词搜索、网址发现和脚本渲染页面采集尚未接入。
- 登录页、访问验证页和依赖脚本生成正文的网页可能无法采集；多个网址中部分成功时，已取得的结果仍可查看。
- 采集任务串行执行，面向本机小批量使用；任意第三方插件的一键安装尚未实现。
- 真实模型研究目前覆盖 DeepSeek 与简单静态网页。社交平台已有哔哩哔哩单条详情实测，不代表七个平台、搜索、评论或长时间采集全部验证完成。

## 扩展框架

**添加研究工具：** 在 [`backend/research_tools.py`](backend/research_tools.py) 中可看到最小的 `dataset_overview` 示例：接收任务和数据集标识，返回记录总数及最多 20 个标题。通过 `ToolRegistry.register(definition, input_model, handler)` 注册工具定义、Pydantic 参数模型和同步或异步处理函数，自动研究即可发现该工具。实现细节见[研究调度与工具扩展](docs/RESEARCH_KERNEL_ARCHITECTURE.md)。

**添加采集引擎：** [`examples/public_html_engine.py`](examples/public_html_engine.py) 展示适配器、独立采集进程和应用工厂的完整接入方式。引擎声明支持的平台与操作，实现请求检查和运行生命周期，再注册到 `EngineRegistry`。示例的两条运行命令见上方；将它接入 HTTP 服务的方法见[引擎生命周期](docs/ENGINE_LIFECYCLE.md)。

**调整模型调度：** [`model_catalog.py`](backend/model_catalog.py) 管理连接目录，[`model_router.py`](backend/model_router.py) 按用途选择模型，[`model_adapter.py`](backend/model_adapter.py) 适配协议，[`model_dispatch.py`](backend/model_dispatch.py) 统一实际请求、调用计数和取消操作。

```text
backend/              任务、结果、研究、工具、引擎与模型服务
desktop/              React 界面与 Tauri 桌面入口
examples/             可运行的引擎扩展示例
vendor/mediacrawler/  内置社交平台采集引擎
tests/                后端测试
scripts/              构建与实际运行检查
docs/                 架构、接口及使用说明
```

## 开发检查

```powershell
uv run --frozen pytest -q
npm --prefix desktop test
npm --prefix desktop run build
```

已有验证记录：后端 650 项常规测试通过，另 4 项依赖打包程序的条件测试补跑通过，共 654 项；桌面 90 项测试通过并完成构建（2026-12-07 至 2026-12-08）。默认后端命令会跳过未满足运行条件的检查，不能将通过测试数量视为全部平台采集成功。

## 更多文档

- [架构与服务职责](docs/ARCHITECTURE.md)
- [研究调度与工具扩展](docs/RESEARCH_KERNEL_ARCHITECTURE.md)
- [引擎生命周期](docs/ENGINE_LIFECYCLE.md)
- [本地 API](docs/API_CONTROL_PLANE.md)
- [结果中心](docs/RESULT_CENTER.md)
- [网页采集故障说明](docs/WEB_CRAWL_FAILURE_CASES.md)

## 第三方组件

本项目集成 MediaCrawler、Crawl4AI 等第三方组件，各组件继续适用其原有许可条款。内置 MediaCrawler 保留其 NON-COMMERCIAL LEARNING LICENSE 1.1；第三方来源与许可说明见[第三方声明](docs/THIRD_PARTY_NOTICES.md)及各组件目录中的原始许可文件。
