# MediaCrawler Desktop

当前版本：**1.0.0**。源码仓库：[tcnnllj/crawl-](https://github.com/tcnnllj/crawl-)。

MediaCrawler Desktop 是本地优先的多平台数据采集桌面应用。当前已验证 Windows 安装版，以及小红书、哔哩哔哩、抖音、快手、微博、百度贴吧、知乎七平台真实 Search 闭环。Phase AI-1～AI-5 已完成 Model Adapter、受控 Tool Registry、内存 Agent Runtime、受限分析/报告和本地 Model Settings / Agent API。模型 API Key 只存入当前用户的 Windows Credential Manager，不写入 SQLite 或明文文件。Desktop AI Workspace、Agent/Report 持久化和真实模型端到端验证仍是后续阶段。

上游爬虫本体在 `../MediaCrawler-main/`，只包含已批准补丁。接手状态见 [HANDOFF.md](HANDOFF.md)，设计基线见 [SDD.md](SDD.md)，平台矩阵见 [docs/PLATFORMS.md](docs/PLATFORMS.md)，结果契约见 [docs/RESULT_CENTER.md](docs/RESULT_CENTER.md)，上游补丁见 [docs/UPSTREAM_PATCHES.md](docs/UPSTREAM_PATCHES.md)。

## 常用命令

```powershell
uv run pytest

$env:MEDIACRAWLER_API_TOKEN = "replace-with-a-random-local-token"
uv run python -m backend.api

Set-Location desktop
npm install
npm test
npm run build
npm run tauri dev
```

默认测试不访问真实平台。Backend 默认监听 `127.0.0.1:8765`；除 `/api/health` 外需要 Bearer token，WebSocket 认证见 [docs/API_CONTROL_PLANE.md](docs/API_CONTROL_PLANE.md)。普通 `npm run dev` 默认使用 Mock，Tauri dev 会自动启动和关闭 Backend。

## Installer

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_tauri_installer.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke_tauri_installed.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke_installed_backend_functional.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke_tauri_uninstall.ps1
```

Installer 位于 `desktop/src-tauri/target/release/bundle/nsis/`。Release 使用 bundled audited engine，并把 SQLite、tasks、results、exports、logs 与 browser profiles 写入 AppLocalData。
