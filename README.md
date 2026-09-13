# MediaCrawler Desktop

当前版本：**1.0.0-ai7**（V1 进度快照）。源码仓库：[tcnnllj/crawl-](https://github.com/tcnnllj/crawl-)。

MediaCrawler Desktop 是本地优先的多平台数据采集桌面应用。当前已验证 Windows 安装版，以及小红书、哔哩哔哩、抖音、快手、微博、百度贴吧、知乎七平台真实 Search 闭环。Phase AI-1～AI-6 已完成 Model Adapter、受控 Tool Registry、内存 Agent Runtime、受限分析/报告、本地 Model Settings / Agent API，以及 Desktop AI Workspace。

Desktop 现在支持在“设置 → AI 模型”中创建、编辑、删除和选择默认模型 Profile，安全地录入、替换或删除 API Key，并测试连接；API Key 只存入当前用户的 Windows Credential Manager，不写入 SQLite、浏览器存储或明文文件。Custom OpenAI-compatible Endpoint 可在服务端不要求凭据时无 Key 运行。通过“AI 工作区”可选择已启用模型，提交自然语言研究需求，并查看本次运行的安全文本结果/Markdown 报告原文。

AI-7 已完成最小产品加固：模型回显当前配置的 Key 会被脱敏，Agent 可受限地等待并发现本任务的数据集，结果未知或已调用工具的失败不会自动重放，Rust 只接受其子进程专属的就绪信号。受控的 `Agent → Task → Result → Analysis → Report` 回归和 installer build 均已通过。AI 对话和报告仍不持久化；当前没有用户配置的真实模型 Profile，且没有 clean Windows 环境，因此真实模型/平台 E2E 与 clean-install AI 验收仍未完成。

本快照同时加入深度审查与 V2 执行方案：[docs/DEEP_REVIEW_2026-09-13.md](docs/DEEP_REVIEW_2026-09-13.md)。V2 目标包括 API-only 模型接入、去除普通用户可见的模型名称和 endpoint、多平台多来源自适应加权、视频内容解析、AI-only 爬取、可替换可勾选爬虫引擎，以及前端精简；这些目前是执行计划，尚未进入产品代码。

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
