# MediaCrawler Desktop

MediaCrawler 的本地桌面产品层。上游爬虫本体位于相邻的 `../MediaCrawler-main/`；它包含一个经明确批准、记录哈希的 Phase 7 最小兼容补丁，详见 [docs/UPSTREAM_PATCHES.md](docs/UPSTREAM_PATCHES.md)。产品代码仍只放在本仓库。

Phase 10 已完成本地 Account Center：Desktop 可真实验证小红书和哔哩哔哩 session、发起 QR 登录/重新登录并安全清理应用专用会话；Task 复用同一 managed browser profile。SQLite 只保存非敏感状态和时间，不保存 Cookie、token 或密码。账号设计见 [docs/ACCOUNT_CENTER.md](docs/ACCOUNT_CENTER.md)，平台矩阵见 [docs/PLATFORMS.md](docs/PLATFORMS.md)，结果设计见 [docs/RESULT_CENTER.md](docs/RESULT_CENTER.md)；接手进度见 [HANDOFF.md](HANDOFF.md)。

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
