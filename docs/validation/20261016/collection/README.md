# 采集与持久登录验收工件

运行：`data/collection-e2e/20261014T045614Z-eab403d7`，13/13 PASS。复现：`uv run --no-sync python scripts/collection_e2e.py --ui`。

使用真实 Crawl4AI、Chromium、独立后端进程与受控站点，验证公开静态正文、私网拒绝、部分结果、跨任务/重启复用一次登录、失效处理、平台隔离和界面正确性。受控会话不证明七个平台真实账号或风控稳定性。

`contract-at-run.md` 保留当时失败契约；`verdict.json` 与 `original-artifact-sha256.json` 保持原始内容。`provenance.json` 列出后续源码差异，其中研究/结果目录调整另经最终 Kernel 与 portable 后端验收覆盖，不宣称全部源码均与本次旧运行逐字相同。实际会话 helper、Crawl4AI 和账号关键路径仍与该运行一致。

本目录仅保留脱敏判定、请求摘要、结果证据关系和截图；原始完整工件在本地 `data/`，不提交浏览器资料或凭据。`red-baseline-verdict.json` 保存实现前失败证明；`sha256.json` 校验本目录导出文件。
