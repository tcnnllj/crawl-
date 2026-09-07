# MediaCrawler Desktop

当前发布版本：**V1.0.0**。源码仓库：[tcnnllj/crawl-](https://github.com/tcnnllj/crawl-)。

Local-first Multi-platform Data Acquisition Platform。当前已验证 Windows 安装版，以及小红书、哔哩哔哩、抖音、快手、微博、百度贴吧、知乎七平台真实采集闭环；Phase AI-1 只实现了模型 API 适配边界，完整 AI Agent 仍是后续路线。上游爬虫本体位于相邻的 `../MediaCrawler-main/`，只包含经批准并记录哈希的最小兼容补丁，详见 [docs/UPSTREAM_PATCHES.md](docs/UPSTREAM_PATCHES.md)。

Phase 12.4 Installer Verification 已 PASS：NSIS current-user installer 在无开发工具链的 Windows Sandbox 中完成安装、首次启动、sidecar readiness、AppLocalData 与 Environment Doctor 验证，安装版真实 XHS Result Center 也已通过。Phase 13 Multi Platform Completion 进一步完成七平台统一 Registry/Adapter、真实 Search、session 复用、Result Center preview、JSONL export、脱敏与清理；当前还支持分别配置任务目录和采集结果目录，以及保留设置、账号与 profiles 的安全数据清理。Phase AI-1 已实现只出站的 Model Adapter，支持 OpenAI Compatible、Qwen、DeepSeek、Claude、Gemini 与 Custom Endpoint；Agent、Tool Registry、自然语言规划和报告尚未实现。账号设计见 [docs/ACCOUNT_CENTER.md](docs/ACCOUNT_CENTER.md)，平台矩阵见 [docs/PLATFORMS.md](docs/PLATFORMS.md)，结果设计见 [docs/RESULT_CENTER.md](docs/RESULT_CENTER.md)；接手进度见 [HANDOFF.md](HANDOFF.md)。

```powershell
uv run pytest
```

默认测试不访问真实平台；sidecar 资源完整性由构建脚本强制校验，真实安装版/平台验证只通过下方显式 smoke 命令运行。

Backend 单独调试（通常无需手工启动）：

```powershell
$env:MEDIACRAWLER_API_TOKEN = "replace-with-a-random-local-token"
uv run python -m backend.api
```

Windows installer 构建与安装版 smoke：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_tauri_installer.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke_tauri_installed.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke_installed_backend_functional.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke_tauri_uninstall.ps1
```

Installer 位于 `desktop/src-tauri/target/release/bundle/nsis/`。Release 通过 Tauri resources 使用 bundled audited engine，并把 SQLite、tasks、results、exports、logs 与 browser profiles 写入 AppLocalData；开发模式仍使用仓库环境。

默认只监听 `127.0.0.1:8765`。除 `/api/health` 外，HTTP 请求使用 `Authorization: Bearer <token>`；WebSocket 认证见 [docs/API_CONTROL_PLANE.md](docs/API_CONTROL_PLANE.md)。

Desktop 开发：

```powershell
Set-Location desktop
npm install
npm test
npm run build
npm run tauri dev
```

`npm run tauri dev` 会自动生成会话令牌、通过仓库 `.venv` 启动 Backend、等待 readiness，并在窗口关闭时停止 Backend。普通 `npm run dev` 默认使用 Mock；可显式设置 `VITE_API_MODE=mock`。运行 Tauri 需要 Rust、Windows prerequisites 和本仓库 Python 环境。
