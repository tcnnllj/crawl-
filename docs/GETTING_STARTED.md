# 开始使用 MediaCrawler Desktop

当前应用是本机运行的采集与研究工作台。研究流程从问题开始，经采集计划、任务和精确历史证据生成可重新加载的报告；任务、结果、平台会话和兼容 Agent 功能继续保留。实现边界见[架构](ARCHITECTURE.md)，验证范围见[验收矩阵](RESEARCH_MVP_ACCEPTANCE_MATRIX.md)。

## 桌面运行

准备 Python 3.12、uv、Node.js/npm；Tauri 桌面开发还需要 Rust 和 Windows 构建环境。修改后的 MediaCrawler 引擎随仓库放在 `vendor/mediacrawler/`，不再依赖原项目目录。Crawl4AI 固定为 0.9.4，随主环境安装。

在仓库根目录执行：

```powershell
uv sync --frozen
uv sync --frozen --project vendor/mediacrawler
uv run --project vendor/mediacrawler python -m playwright install chromium
npm --prefix desktop ci
npm --prefix desktop run tauri dev
```

Tauri 管理本地后端。需要模型功能时，在应用的 AI 连接中配置服务和凭据；API Key 由当前 Windows 用户的 Credential Manager 保存。

## 完成一项研究

先在设置中配置默认模型连接，再到“研究工作台”输入问题、选择允许的引擎并创建研究。点击“生成采集计划”并检查平台、目标、数量和时间范围，然后点击“执行计划 / 归并证据”。所属任务结束后再次归并，检查证据版本，最后点击“分析并保存报告”。报告附带来源版本、捕获内容指纹和采样限制，可下载 Markdown，重启后仍可查看。

每次规划或分析只调用模型一次。若网络断开导致结果未知，使用“重试原操作”查询原调用；已确认失败后才重新发起。失败任务已生成的安全证据仍可参与分析，报告会说明覆盖不足。时间范围是对已捕获样本的本地筛选，不代表平台完整检索。

研究 E2E：`uv run --no-sync python scripts/kernel_e2e.py --ui`。该命令通过真实后端、SQLite、任务子进程和浏览器界面验证流程；模型端使用受控协议服务，验收工件写入 `data/research-mvp-e2e/`。

## 采集与登录

公开网页选择“公开网页 / 指定内容”，每行一个 HTTP(S) URL。Crawl4AI 提取页面直接返回的正文，不使用账号、不执行页面脚本。登录墙、仅靠 JavaScript 展示正文的页面、失败链接会留下明确失败状态；部分成功的任务保留成功记录。

社交平台先进入“账号管理”，选择平台并登录一次，等待“已登录”。登录、验证和后续采集使用同一个应用托管的浏览器目录；关闭应用或重启后目录仍保留。“未知”只表示本次启动尚未验证。任务发现会话已失效时会提示 `ACCOUNT_LOGIN_REQUIRED`，在账号管理登录后新建任务。

本机浏览器配置保存 Cookie、LocalStorage 等登录资料，账号数据库只保存状态。开发模式默认位于 `data/browser_profiles/browser_data/`，Tauri 位于当前用户的应用数据目录。不要上传或分享这些目录。“退出登录”和“重新登录”会清理所选平台的托管会话。平台主动过期、撤销登录或要求验证时，不能保证永久免登录。

可重复验收：`uv run --no-sync python scripts/collection_e2e.py`。每次运行在 `data/collection-e2e/` 留下独立证据目录；受控站点的验证范围和未执行项见 [E2E 契约](COLLECTION_E2E_CASES.md)。

## 独立开发

浏览器界面运行 `npm --prefix desktop run dev`，使用内存 Mock；真实 UI 连接需经 Tauri 宿主。独立启动后端供 API 调试前设置本地认证 token：

```powershell
$env:MEDIACRAWLER_API_TOKEN = "replace-with-a-random-local-token"
uv run python -m backend.api
```

后端默认监听 `127.0.0.1:8765`。除健康检查外，HTTP 使用 Bearer token；任务 WebSocket 使用受认证的子协议。接口细节见 [API 契约](API_CONTROL_PLANE.md)，桌面与后端的边界见 [Desktop Client](DESKTOP_CLIENT.md)。
