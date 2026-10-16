# 2026-10-16 验收索引

| 范围 | 结果 | 工件 |
| --- | --- | --- |
| 采集、会话和浏览器结果界面 | 13/13 PASS | [说明](collection/README.md)、[判定](collection/verdict.json) |
| 显式研究全链路、故障、迁移与界面 | 18/18 PASS；附加分支通过 | [说明](kernel/README.md)、[判定](kernel/verdict.json) |
| 最终 portable 后端真实公网采集及重启 | 7/7 PASS | [判定](packaged/verdict.json)、[范围](../../PACKAGED_E2E_CASES.md) |
| 前端、Rust、sidecar、portable 构建 | PASS | [产物指纹](build/verdict.json) |
| 原目录保留 | 桌面 155、引擎 191 个文件均未改变 | [校验](build/source-preservation.json) |

每组保留原始运行来源和导出 SHA-256；完整临时数据库、浏览器资料及未脱敏路径不上传。当前受测产品源码与最终研究工件一致，非执行脚本的后续路径修正见 provenance。

真实平台账号、真实付费模型、原生 Tauri 窗口操作和 Windows 安装/卸载均未据此宣称通过。
