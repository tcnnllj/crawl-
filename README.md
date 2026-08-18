# MediaCrawler Desktop

MediaCrawler 的本地桌面产品层。上游爬虫本体位于相邻的 `../MediaCrawler-main/`，仅供调用和查看，不在本仓库修改。

Phase 3 已完成：CLI Contract、Process Runtime、SQLite Task Domain 与单任务 FIFO Scheduler。设计见 [SDD.md](SDD.md)，接手进度见 [HANDOFF.md](HANDOFF.md)。

```powershell
uv run pytest
```
