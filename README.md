# MediaCrawler Desktop

本地优先的多平台采集与 AI 分析桌面应用。源码仓库：[tcnnllj/crawl-](https://github.com/tcnnllj/crawl-)。

当前源码已完成 **V2-2 / N04 模型能力契约与多模态基础**、**V2-3 / N05 持久 Research Runtime 与异步 Research API**、**V2-4 / N06 Installable Multi-Engine Registry Foundation**、**V2-5 / N07 可信可安装多引擎运行时** 与 **V2-6 / N08 桌面引擎管理** 的本地验收，并已实现 **V2-7 / N09 版本化 Evidence**（N09-RF 架构级重构完成、等待独立复审：`N09_IMPLEMENTATION=ARCHITECTURE_REFACTORED_PENDING_REVIEW`、`N09_REVIEW=PENDING_REVIEW`、`V2_7_PASS=NO`、`N09_STATUS=N09_RF_COMPLETE_PENDING_INDEPENDENT_REVIEW`、`R04=REFACTORED_PENDING_INDEPENDENT_REVIEW`，详见 [Evidence 架构决策](docs/N09_EVIDENCE_ARCHITECTURE_REFACTOR.md)、[Evidence](docs/EVIDENCE.md) 与两轮整改记录）。N08 首次独立审核为 FAIL，后续整改已由第二次独立复审验收：`N08_IMPLEMENTATION=COMPLETE`、`N08_REVIEW=PASS`、`N08_ACCEPTED=YES`、`V2_6_PASS=YES`。N07 以受信目录中的 Windows-x64 `yt-dlp` PyPI wheel 加独立 CPython Embedded runtime 替换旧 GPL PyInstaller executable；本地 Bearer 控制面可安装、更新、卸载和显式启用，且只支持公开 Bilibili detail 元数据。2026-10-03 的新 Gate F 与实际安装 Tauri Gate L 已验证该 wheel/runtime；旧 executable 证据只保留作溯源，不能作为新运行时的验收。Engineering redistribution review 已对精确 N07 artifact set PASS，但这不是法律意见或商业发布批准；`COMMERCIAL_RELEASE_READY` 仍为 NO。版本快照仍为 `1.0.0-ai7`。支持七平台采集、任务/结果/账号管理、API 服务连接、单次 AI 工作区、可持久查询/取消/恢复的 Research 控制面，AI 工作区中的最小持久 Research 创建/引擎选择/历史快照区，以及 Settings 中的「引擎」管理页：受信目录查看、catalog-only 安装/更新/卸载（带确认）、显式启用/禁用、健康/版本/能力展示与安全错误提示；模型 API Key 仅持久化到当前用户 Windows Credential Manager，普通设置页不再要求填写模型名或 Endpoint。

兼容的 `/api/ai/agent/run` 与 AI Workspace 中的单次 Agent 仍是一次性内存运行；持久 Research 则保存安全的用户可见结果、预算、attempt/checkpoint 和服务器创建的子任务归属，且后台重启后可重新发现。它不保存 API Key、Cookie、原始 provider 错误或隐藏推理；未知中断结果暂停并要求显式恢复，不自动重放。真实模型/平台 Agent E2E 与 clean-install AI 验收仍为 NOT_RUN。N04 区分目录声明和当前连接已验证的 `TEXT`、`TOOL_CALLING`、`STRUCTURED_OUTPUT`、`VISION`、`AUDIO_INPUT` 状态，并提供受限内部图像/音频探测；这不是用户媒体上传或视频分析工作流。

版本化 Evidence 已由 N09 实现并经历 N09-RF 架构重构（`evidence_mode` managed/legacy 分类权威、EvidenceCapture/Read/Verification 服务分离、JSONL byte-span 定位、full-ID 身份 hash、单一 SafeSerializer 边界、SchemaManager 统一迁移权威；snapshot、verified/changed/missing/unverifiable/parse_error/legacy_unverifiable 状态、跨引擎 provenance 保留、共享 JSONL logical-record contract、统一历史读取契约——Evidence-backed 内容一律来自 immutable snapshot、当前 source 只做完整性验证、缺 EvidenceVersion 的 ordinal fail closed 绝不回退 raw——与 dataset-atomic capture + marker-first dataset state）；近似去重/转载分组、视频/时间轴证据、持久报告产品流程、N16 的完整 Research 导航/报告 UI 与 AI-only 创建迁移，以及更多真实多引擎安装/适配仍是后续 V2 目标。未来引擎目标是多个可安装引擎，MediaCrawler 只是其中一个；用户可启用/禁用，并在最小 Research 创建区选择允许集合。N06 已交付 Registry foundation、MediaCrawlerAdapter、fake-engine 架构证明、任务/Research engine 快照和 R13 输出一致性；N07 的 wheel/runtime lifecycle/adapter 已通过新的 Gate F、Gate L、最终回归、strict upstream verification 和 engineering redistribution review；N08 已验收创建时默认 Engine IDs 冻结、显式空/未知集合拒绝、最小持久 Research UI、Engine 异步状态保护和对应回归；R09/R14 仍 OPEN。历史 null 不伪造快照，不能 resume 或发起新采集。R-N08-10 保留为 artifact provenance schema 的 P3、非阻塞债务。N09 现在可被规划，但尚未在本次任务开始，详见 [N08 acceptance record](docs/N08_REMEDIATION.md)。

## 文档入口

- [HANDOFF](HANDOFF.md)：当前基线、待办和验证记录。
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
