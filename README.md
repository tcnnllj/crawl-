# MediaCrawler Desktop

MediaCrawler 的本地桌面产品层。上游爬虫本体位于相邻的 `../MediaCrawler-main/`，仅供调用和查看，不在本仓库修改。

Phase 4 已完成：CLI Contract、Process Runtime、SQLite Task Domain、单任务 FIFO Scheduler，以及本地 FastAPI / WebSocket 控制面。设计见 [SDD.md](SDD.md)，接手进度见 [HANDOFF.md](HANDOFF.md)。

```powershell
uv run pytest
```

启动本地 API（令牌只保存在当前进程环境中）：

```powershell
$env:MEDIACRAWLER_API_TOKEN = "replace-with-a-random-local-token"
uv run python -m backend.api
```

默认只监听 `127.0.0.1:8765`。除 `/api/health` 外，HTTP 请求使用 `Authorization: Bearer <token>`；WebSocket 认证见 [docs/API_CONTROL_PLANE.md](docs/API_CONTROL_PLANE.md)。
