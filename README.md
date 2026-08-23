# MediaCrawler Desktop

MediaCrawler 的本地桌面产品层。上游爬虫本体位于相邻的 `../MediaCrawler-main/`；它包含一个经明确批准、记录哈希的 Phase 7 最小兼容补丁，详见 [docs/UPSTREAM_PATCHES.md](docs/UPSTREAM_PATCHES.md)。产品代码仍只放在本仓库。

Phase 8 已完成 Result Center：按任务索引上游 JSONL/JSON/CSV/Excel 输出，提供内容/评论预览、分页搜索、脱敏导出和打开结果目录。原始结果仍由上游文件负责，SQLite 保存每个任务的增量记录区间，不复制或改写原文件。结果设计与真实验收见 [docs/RESULT_CENTER.md](docs/RESULT_CENTER.md)，XHS 闭环见 [docs/XHS_VERTICAL_SLICE.md](docs/XHS_VERTICAL_SLICE.md)；接手进度见 [HANDOFF.md](HANDOFF.md)。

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
