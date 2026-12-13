# 多爬虫引擎

[架构入口](ARCHITECTURE.md)

平台为个人研究者提供统一的任务入口。引擎适配器负责把任务转为各采集程序的请求，并将运行状态、日志和结果交回平台。

## 当前接入

| 引擎 | 当前能力 | 使用条件 |
| --- | --- | --- |
| MediaCrawler | 七个社交平台的搜索、详情及部分作者内容 | 仓库内置，使用应用托管的平台登录会话 |
| Crawl4AI 0.9.4 | 给定公开网页 URL，提取静态正文 | 仓库内置，每个任务最多 10 个 URL，输出 JSONL |
| yt-dlp | 公开 Bilibili 视频详情元数据 | 可选安装，Windows x64，首次安装后需启用 |
| Public HTML example | 用独立提取器读取公开静态正文 | 源码示例，需通过示例入口运行或注册 |

具体平台操作见 [平台能力](PLATFORMS.md)。Crawl4AI 当前处理直接返回的 HTML。yt-dlp 当前接入范围为公开详情元数据。

## 接口与选择

`backend/engine.py` 的 `EngineAdapter` 定义能力声明、健康检查、启动、等待、停止、日志解析和结果解释。`EngineRegistry` 保存引擎状态，`EngineSelector` 从已安装、已启用、健康且支持目标操作的候选中选择。`TaskService` 在创建时保存引擎 ID 和版本，调度器按该选择执行。

新建任务的“采集引擎”和 API 的 `allowedEngineIds` 可缩小候选集合。任务创建时调用适配器的 `validate_request`，检查评论、输出格式、代理与浏览器模式等该引擎支持的完整请求条件。在符合要求的候选中优先选择不需要账号的引擎，再按引擎 ID 排序；需要账号的候选仍须通过平台会话检查。

例如 yt-dlp 安装、启用且健康时，符合其要求的公开 Bilibili 详情可自动选中它。要求评论时，yt-dlp 在创建阶段被排除；如果只允许该引擎，则直接返回不支持的原因。研究工具的可选 `engineId` 从当前工具定义中发现，且只能缩小研究创建时已保存的允许范围。

## 增加一种引擎

1. 实现 `EngineAdapter`，声明平台、操作和是否需要账号，并实现 `validate_request` 检查完整请求。可参考 `backend/web_crawl.py` 的 `Crawl4AIAdapter`。
2. 使用 `ProcessManager` 管理子进程，提供启动、停止、错误解释和任务局部输出。
3. 将标准记录写到 `<task-directory>/engine-output/records.jsonl`，接入既有任务与结果服务。
4. 在后端启动时向 `EngineRegistry` 注册适配器，可用应用工厂组合注册。若增加平台或操作，同时维护 `backend/platforms.py` 的输入与输出定义。
5. 若需要独立安装，再补充安装目录和 `EngineLifecycleService._adapter_for` 的构造逻辑。当前该安装工厂只接入 yt-dlp。

以上是当前源码扩展方式。任意第三方插件的安装入口仍未实现。

## 可运行示例

[`examples/public_html_engine.py`](../examples/public_html_engine.py) 复用已有任务生命周期，使用 BeautifulSoup 独立提取正文，并注册为 `public-html-example`。默认运行示例引擎，传入 `--engine crawl4ai` 则改用内置引擎：

```powershell
uv run python -m examples.public_html_engine
uv run python -m examples.public_html_engine --engine crawl4ai
```

两条命令都经过真实任务创建、子进程采集、结果保存与读取，输出标题、正文、状态和文件路径。2026-12-06 两种引擎均已从 `https://example.com` 取得 `Example Domain`。

需要让 HTTP 任务接口和自动研究发现该扩展时，在项目目录启动示例应用工厂：

```powershell
$env:MEDIACRAWLER_API_TOKEN = [guid]::NewGuid().ToString('N')
$env:MEDIACRAWLER_DATA_ROOT = (Join-Path $PWD 'data\example-app')
uv run uvicorn examples.public_html_engine:create_example_app --factory --host 127.0.0.1 --port 8765
```

然后用本地令牌读取 `/api/engines`，确认出现 `public-html-example`，或在创建任务时发送 `allowedEngineIds: ["public-html-example"]`。示例扩展仅用于源码环境，默认桌面及打包应用不自动装入它。

## 安装与运行

设置页展示安装、启用、健康及支持能力。可选引擎从代码中的固定目录下载，先检查文件与运行时，再放入应用数据库旁的 `engines` 目录。更新失败时尽量保留可用旧版本。已有未结束任务绑定引擎时，生命周期操作会返回占用提示。

安装接口接收引擎 ID 和空对象。安装、更新、卸载及启停由用户在设置页操作。模型工具使用已经注册的采集能力。

引擎进程使用参数数组启动。Crawl4AI 和 yt-dlp 使用独立工作目录及精简环境。Crawl4AI 的 HTTPS 连接同时加载系统和项目证书；启动进程中的 `SSL_CERT_FILE`、`SSL_CERT_DIR` 等自定义配置目前没有传递入口。

任务状态与结果可用性分别保存。部分页面成功、之后失败时，任务显示失败，结果中心提供已取得的数据。停止任务会终止平台管理的进程树。恢复与排队行为见 [任务运行](TASK_RUNTIME.md)，分发内容见 [第三方说明](THIRD_PARTY_NOTICES.md)。
