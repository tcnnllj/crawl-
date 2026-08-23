# MediaCrawler Desktop

MediaCrawler 的本地桌面产品层。上游爬虫本体位于相邻的 `../MediaCrawler-main/`；它包含一个经明确批准、记录哈希的 Phase 7 最小兼容补丁，详见 [docs/UPSTREAM_PATCHES.md](docs/UPSTREAM_PATCHES.md)。产品代码仍只放在本仓库。

Phase 12.2 已完成 Backend sidecar 原型：现有 FastAPI 控制面可构建为 PyInstaller onedir `backend.exe`，API、localhost Bearer 认证、WebSocket 和 shutdown 契约保持不变。该原型尚未连接 Tauri，也未捆绑 MediaCrawler engine 或制作 installer。账号设计见 [docs/ACCOUNT_CENTER.md](docs/ACCOUNT_CENTER.md)，平台矩阵见 [docs/PLATFORMS.md](docs/PLATFORMS.md)，结果设计见 [docs/RESULT_CENTER.md](docs/RESULT_CENTER.md)；接手进度见 [HANDOFF.md](HANDOFF.md)。

```powershell
uv run pytest
```

Backend 单独调试（通常无需手工启动）：

```powershell
$env:MEDIACRAWLER_API_TOKEN = "replace-with-a-random-local-token"
uv run python -m backend.api
```

Backend sidecar 原型构建与 smoke：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build_backend_sidecar.ps1
$env:MEDIACRAWLER_SIDECAR_EXE = (Resolve-Path .\dist\backend\backend.exe).Path
uv run --frozen pytest tests\test_backend_sidecar.py -q
```

`dist/backend/` 是可重建且已忽略的原型产物。启动 crawler 仍需通过 `MEDIACRAWLER_ENGINE_ROOT` 指向当前外部 engine；资源捆绑和用户数据目录由 Phase 12.3 处理。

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
