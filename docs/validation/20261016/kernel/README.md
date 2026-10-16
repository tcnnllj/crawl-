# Research Kernel 验收工件

最终运行：`data/research-mvp-e2e/20261016T015538Z-a3edf33b`。命令：`uv run --no-sync python scripts/kernel_e2e.py --ui`。

18 项顶级判定、21 个附加分支及 18 种非法输出分支全部 PASS。验收使用独立后端进程、真实 HTTP/SQLite/采集子进程与 Chromium，模型为受控 HTTP 服务。真实平台账号、真实模型服务、原生桌面安装器不在此范围。

- `verdict.json` 保留原判定和运行时源码指纹；`contract-at-run.md` 对应其矩阵指纹，保留字节不改写，其中相对文档链接以原 `docs/` 目录解析。
- `relation-manifest.json`、`provider-calls.json`、报告 Markdown 与截图用于核对精确引用、实际输入及重启一致性。
- `http-trace-summary.json` 以响应哈希替代完整正文；完整轨迹与测试数据库保留在本地原始工件。
- `migration.json` 和 `source-mutations.json` 记录迁移回滚/还原与源文件变化证明。
- `red-baseline-verdict.json` 是实现前的失败基线；`provenance.json` 如实列出运行后非产品源码差异。历史 `n07_e2e.py` 的引擎目录修正未参与本次执行。
- `sha256.json` 校验本目录导出文件；`original-artifact-sha256.json` 对应本地原始完整工件，二者用途不同。

不包含浏览器资料、真实凭据或 SQLite 数据库。未来复跑产生新的随机 ID，应核对关系与指纹，不要求不同运行的 ID 一致。
