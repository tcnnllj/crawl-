# MediaCrawler Desktop

MediaCrawler 的本地桌面产品层。上游爬虫本体位于相邻的 `../MediaCrawler-main/`，仅供调用和查看，不在本仓库修改。

Phase 6 已完成 Desktop 与本地 Backend 接线：Tauri 自动管理 FastAPI 生命周期和会话令牌，React 通过真实 `HttpTaskApiClient` 使用 SQLite 任务系统。真实平台采集闭环仍留在 Phase 7。设计见 [SDD.md](SDD.md)，接手进度见 [HANDOFF.md](HANDOFF.md)。

```powershell
uv run pytest
```

Backend 单独调试（通常无需手工启动）：

```powershell
$env:MEDIACRAWLER_API_TOKEN = "replace-with-a-random-local-token"
uv run python -m backend.api
```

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
