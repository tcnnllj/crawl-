# MediaCrawler Desktop

MediaCrawler 的本地桌面产品层。上游爬虫本体位于相邻的 `../MediaCrawler-main/`，仅供调用和查看，不在本仓库修改。

Phase 5 已完成前端骨架：Tauri 2、React、TypeScript、Vite、Ant Design，以及基于 Mock `TaskApiClient` 的任务页面。真实 Desktop ↔ Backend 接线仍留在 Phase 6。设计见 [SDD.md](SDD.md)，接手进度见 [HANDOFF.md](HANDOFF.md)。

```powershell
uv run pytest
```

启动本地 API（令牌只保存在当前进程环境中）：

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

Phase 5 默认且仅使用 Mock API，不会启动或请求真实 Backend。运行 Tauri 需要先按官方要求安装 Rust 与 Windows prerequisites。
