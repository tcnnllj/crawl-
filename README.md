# MediaCrawler Desktop

本地优先的多平台采集与 AI 分析桌面应用。源码仓库：[tcnnllj/crawl-](https://github.com/tcnnllj/crawl-)。

当前源码已完成 **V2-2 / N04**、**V2-3 / N05**、**V2-4 / N06**、**V2-5 / N07** 与 **V2-6 / N08** 的相应本地验收，并已实现 **V2-7 / N09 版本化 Evidence** 的 v15 架构与最终阻断项整改；它仍待独立复审，当前状态见下文。N08 已由第二次独立复审验收（`N08_IMPLEMENTATION=COMPLETE`、`N08_REVIEW=PASS`、`N08_ACCEPTED=YES`、`V2_6_PASS=YES`）。N07 的 catalog-only `yt-dlp` wheel/isolated runtime 技术验收不构成商业发布批准；`COMMERCIAL_RELEASE_READY=NO`。支持七平台采集、任务/结果/账号管理、API 服务连接、单次 AI 工作区、持久 Research 控制面与 Settings「引擎」管理页；模型 API Key 仅持久化到当前用户 Windows Credential Manager。

兼容的 `/api/ai/agent/run` 与 AI Workspace 中的单次 Agent 仍是一次性内存运行；持久 Research 则保存安全的用户可见结果、预算、attempt/checkpoint 和服务器创建的子任务归属，且后台重启后可重新发现。它不保存 API Key、Cookie、原始 provider 错误或隐藏推理；未知中断结果暂停并要求显式恢复，不自动重放。真实模型/平台 Agent E2E 与 clean-install AI 验收仍为 NOT_RUN。N04 区分目录声明和当前连接已验证的 `TEXT`、`TOOL_CALLING`、`STRUCTURED_OUTPUT`、`VISION`、`AUDIO_INPUT` 状态，并提供受限内部图像/音频探测；这不是用户媒体上传或视频分析工作流。

N09 的 managed 内容始终来自 immutable snapshot；当前 source 只可提供完整性验证，不能成为 raw fallback。近似去重/转载分组、视频/时间轴证据、持久报告、完整 N16 Research 导航/UI 与更多真实引擎仍是后续 V2 目标。R09/R14 仍 OPEN；R-N08-10 保留为 artifact provenance schema 的 P3、非阻塞债务。

## N09-RF final blocker remediation status

This section supersedes the older v14/history wording above. Schema v15 scopes every Evidence instance to the exact `ResultFile.id` / API `datasetId`; task/type are provenance and filters, never a shared dataset key. An unprovable v10-v14 mapping stays quarantined, while every ambiguous live candidate fails closed as `managed + unverifiable + EVIDENCE_MIGRATION_AMBIGUOUS`. A `verified` summary requires bounded content verification even when size/mtime match; source IDs retain exact whitespace and Unicode input; the sole safe projection boundary redacts malformed URLs, escaped secrets and folded credential headers without unbounded serializer work. Desktop shares the backend evidence-status contract, treats unknown status or mode as a visible verification warning, and enables export only for known status/mode with no evidence metadata error.

```text
N09_IMPLEMENTATION=REMEDIATED_PENDING_REVIEW
N09_REVIEW=PENDING_REVIEW
V2_7_PASS=NO
N09_STATUS=N09_RF_FINAL_REMEDIATION_PENDING_INDEPENDENT_REVIEW
R04=REFACTORED_PENDING_INDEPENDENT_REVIEW
COMMERCIAL_RELEASE_READY=NO
NEXT_ALLOWED_WORK=N09-RF independent review
```

RF-FINAL adds shared manifest consistency validation, secret-free opaque locators, exact `my_token` SSE redaction, incremental UTF-8 identity hashing, bounded external-engine persistence and authentic historical-schema migration proof. Unsafe locators and incomplete metadata fail closed. Manifest checks detect inconsistency; they are not cryptographic protection against coordinated database rewrites. Findings remain `FIX_IMPLEMENTED_PENDING_INDEPENDENT_REVIEW`; [the final report](docs/N09_RF_FINAL_BLOCKER_REMEDIATION.md) records evidence and remaining acceptance boundaries. The next step is independent review.

## 文档入口

- [HANDOFF](HANDOFF.md)：当前基线、待办和验证记录。
- [N09-RF 最终阻断项整改](docs/N09_RF_FINAL_BLOCKER_REMEDIATION.md)：RF-FINAL-01–07、专项验证与独立复审状态。
- [SDD](SDD.md)：实现契约、安全边界与 V2 目标。
- [Deep Review](docs/DEEP_REVIEW_2026-09-13.md)：R01-R16 账本和 V2 执行表。
- [平台矩阵](docs/PLATFORMS.md)、[结果契约](docs/RESULT_CENTER.md)、[版本化 Evidence](docs/EVIDENCE.md)、[引擎生命周期](docs/ENGINE_LIFECYCLE.md)、[API](docs/API_CONTROL_PLANE.md)、[上游补丁](docs/UPSTREAM_PATCHES.md)。

## 开发

以下命令从本仓库根目录执行。开发模式的上游位于 `../MediaCrawler-main/`，仅包含已批准补丁。

```powershell
uv run pytest -q

$env:MEDIACRAWLER_API_TOKEN = "replace-with-a-random-local-token"
uv run python -m backend.api
```

Backend 默认监听 `127.0.0.1:8765`，除 health 外需要 Bearer token。默认测试不访问真实平台。

N07 的网络 E2E 会为每个受信 yt-dlp 版本下载精确 hash-pinned 的 PyPI wheel
和 CPython Embedded runtime，并查询公开 Bilibili detail；它不读取浏览器 Cookie。
运行命令和可复核 artifact 约定见 [引擎生命周期](docs/ENGINE_LIFECYCLE.md)。旧
executable 的 2026-09-26 Gate F artifact 仅保留作历史溯源。wheel runtime 的
2026-10-03 Gate F 已通过；要重新验证可在准备扫描 QR 后运行 `uv run python
scripts/n07_e2e.py --media-crawler-overlap`，授权或清理未完成时会如实保留失败 artifact。

```powershell
npm --prefix desktop install
npm --prefix desktop test
npm --prefix desktop run build
npm --prefix desktop run tauri dev
```

Tauri dev 自动管理 Backend，无需同时手动启动；普通 `npm --prefix desktop run dev` 默认使用 Mock。完整回归命令见 HANDOFF。

## Installer

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_tauri_installer.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke_tauri_installed.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke_installed_backend_functional.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke_tauri_uninstall.ps1
```

产物位于 `desktop/src-tauri/target/release/bundle/nsis/`；release 使用 bundled backend/audited engine，默认可写数据位于 AppLocalData。现有 AI-7 installer 尚未包含 V2-0，hash 与未完成验收见 [V1 快照](docs/releases/V1_AI7.md)。
