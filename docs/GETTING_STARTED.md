# 开始使用

MediaCrawler Desktop 面向个人研究者，在本机组织采集与分析。先完成一项采集任务，再配置模型生成计划或分析结果。

## 安装与启动

开发环境使用 Python 3.12、uv、Node.js/npm。运行 Tauri 桌面还需要 Rust 和 Windows 构建工具。社交平台引擎源码位于 `vendor/mediacrawler/`，公开网页提取使用主环境中的 Crawl4AI。

在 `MediaCrawler-Desktop` 目录执行以下命令。

```powershell
uv sync --frozen
uv sync --frozen --project vendor/mediacrawler
uv run --project vendor/mediacrawler python -m playwright install chromium
npm --prefix desktop ci
./scripts/build_backend_sidecar.ps1
npm --prefix desktop run tauri dev
```

首次启动前，构建脚本会准备桌面所需的后端程序和资源，这些生成文件不随仓库提供。桌面启动后会管理本地后端。依赖版本以各目录的锁文件为准。

## 亲自完成一次网页采集

1. 打开“新建任务”，平台选择“公开网页”，操作选择“指定内容”，“采集引擎”选择 Crawl4AI 或留空自动选择。
2. 输入 `https://example.com/`，数量填 1，保存格式选择 JSONL。
3. 创建任务，在任务详情中点击启动。
4. 等待任务完成，进入“结果中心”查看该任务，确认出现 `Example Domain` 的标题和正文。
5. 使用导出或打开结果目录查看保存的数据。

2026-12-06 已通过真实后端和公开网页完成采集及结果读取，Crawl4AI 与下方示例引擎各取得一条 `Example Domain`。2026-12-08 另已通过安装版桌面内的自动接口检查，完成启动、yt-dlp 真实采集、重启和可选引擎卸载；该检查通过 WebView2 调用接口，未逐按钮人工点击。具体范围见[项目审查](REFACTOR_REPORT.md)。

网页采集接受每行一个网址，每次最多 10 个。当前提取页面直接返回的 HTML 正文。需要登录、脚本渲染或访问验证的页面会显示具体失败状态。部分网址成功时，已经获取的结果仍可查看。只提供研究问题时，网页搜索和发现网址的能力仍待接入。

HTTPS 连接会加载系统证书和项目自带的公共证书列表。网页连接失败的排查方式见[网页故障说明](WEB_CRAWL_FAILURE_CASES.md)。

## 社交平台与引擎

在“账号管理”选择社交平台并登录，等待显示“已登录”，再创建采集任务。后续任务复用应用管理的浏览器会话，平台要求重新验证时可回到账号页操作。

2026-12-07 已用已有哔哩哔哩登录资料的隔离副本完成会话验证，随后由 MediaCrawler 采得一条视频详情，原登录资料保持不变。本轮未验证评论及其他社交平台，实际记录见[项目审查](REFACTOR_REPORT.md)。

浏览器会话保存在应用数据目录内，包含登录资料。开发模式默认位于 `data/browser_profiles/browser_data/`，桌面模式位于当前用户的应用数据目录。

“设置”的引擎页面展示可用引擎及安装状态。MediaCrawler 和 Crawl4AI 随应用提供，yt-dlp 提供可选的 B 站单条详情采集。新建任务的“采集引擎”可限制候选范围，留空则自动选择。后端会检查评论、输出格式等请求条件，并优先使用符合请求且不需要账号的引擎。范围见[平台支持](PLATFORMS.md)和[引擎说明](ENGINE_LIFECYCLE.md)。

## 模型与研究

在“设置 → AI / 模型设置”创建连接、填写密钥并选择默认连接。自建服务选择“添加自定义服务”，填写模型名称和完整请求地址，例如 `http://127.0.0.1:8080/v1/chat/completions`。该入口使用兼容 OpenAI Chat Completions 的协议，本地服务可留空 API Key。填写的密钥保存在 Windows 凭据管理器。模型调用产生的费用取决于使用的服务。

研究工作台默认使用“自动工具研究”：模型从已注册工具中选择采集、查询、分析等操作，页面显示实际模型调用次数、工具次数和结果。平台工具可选具体引擎，范围限于该研究创建时保存的允许引擎。

选择“分步研究”后，可逐步生成计划、执行采集，再在“选择分析结果”中选中数据集。也可直接选择历史任务的数据，点击“分析所选结果并保存报告”，无需先生成计划或绑定旧版材料。一次分析最多使用 200 条记录、120,000 字节的输入记录；实际选入范围会保存在调用记录中。报告保存后可以重新打开和下载 Markdown。

2026-12-07 已用现有 DeepSeek 连接完成自动研究：模型创建两种引擎的真实采集任务、等待完成、读取标题和条数，并生成报告。直接选择两份已有结果生成带双来源引用的报告也已通过；后端重启后两份报告保持一致。验证摘要与本地记录位置见[项目审查](REFACTOR_REPORT.md)。这些运行数据不随仓库提供；自行运行后，可在研究工作台打开报告，与结果中心的原文核对。

## 运行一个引擎扩展示例

以下命令分别通过同一任务与结果服务运行示例提取器和 Crawl4AI，默认访问 `https://example.com`，无需模型或账号。

```powershell
uv run python -m examples.public_html_engine
uv run python -m examples.public_html_engine --engine crawl4ai
```

输出应显示 `completed`、`Example Domain`、正文和结果文件位置。可添加 `--url https://example.com/` 指定页面，或使用 `--output .\data\my-engine-example` 保存到指定目录。示例源码及接入完整后端的命令见[引擎说明](ENGINE_LIFECYCLE.md)。

## 后端开发

独立接口调试可使用以下入口。

```powershell
$env:MEDIACRAWLER_API_TOKEN = [guid]::NewGuid().ToString('N')
uv run python -m backend.api
```

后端默认监听 `127.0.0.1:8765`，健康检查位于 `/api/health`。其他接口使用上面的本地令牌。研究、工具和引擎的接口说明见[本地接口](API_CONTROL_PLANE.md)。

`npm --prefix desktop run dev` 启动浏览器界面，默认使用内存示例数据。真实桌面流程使用 Tauri 启动命令。

现有脚本适合检查本地流程和错误处理。真实网页、平台登录和真实模型服务的验证进度记录在[项目审查](REFACTOR_REPORT.md)中。
