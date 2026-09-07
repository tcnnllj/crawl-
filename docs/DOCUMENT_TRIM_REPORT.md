# Document Trim Report

> 日期：2026-09-07
>
> 范围：`HANDOFF.md`、`SDD.md`、`README.md`。

## 目标

把文档从“完整历史流水账”精简为“当前接手和设计基线”。保留能指导下一步开发的事实、边界、验证结论和命令；删除或合并已经过期、重复或可从专题文档/git 历史恢复的细节。

## 保留内容

- 当前基线：branch、关键 commit、release artifact、Phase 12.4/13/AI-1 PASS、Final Pre-AI Review PASS、AI_READY。
- 当前下一步：Phase AI-2 Tool Registry。
- 七平台清单、真实 Search PASS 结论、平台能力矩阵。
- AI 长期架构和 AI 不得绕过的边界。
- Model Adapter 已实现范围和未实现范围。
- TaskService、Scheduler、CrawlerGateway、PlatformAdapter、Result Center 的核心职责。
- 安全边界：凭据脱敏、可信路径、Result Center 归属校验、禁止 shell/database/filesystem 直通。
- 常用验证命令和仍需保留的未决限制。

## 删减或合并内容

- `HANDOFF.md` 中 Phase 2 到 Phase 12.3 的逐阶段交付摘要：已合并为 `SDD.md` 的“已完成阶段”一节。
- `HANDOFF.md` 中 Phase 12.4 和 Phase 13 的逐任务真实验收流水账：保留 PASS 结论、范围和关键限制；具体任务 ID、记录数和现场日志不再放在接手首页。
- `HANDOFF.md` 中 2026-08-27、2026-08-28、Security & Build Hardening、Final Pre-AI Review 的长修复记录：合并为最近验证和安全边界摘要。
- `HANDOFF.md` 中超长关键文件说明：缩为当前阶段常用文件清单。
- `HANDOFF.md` 中重复出现的 AI-1 NEXT / AI not started 历史文字：删除，统一为 AI-1 PASS / AI-2 NEXT。
- `SDD.md` 中 Phase 10、11、12 的 Goal/Scope/Acceptance 长段落：合并为已完成阶段列表，只保留当前架构仍依赖的 Account、Settings、Packaging 事实。
- `SDD.md` 中安装版 clean Windows、installer、Result Center 的详细验收叙述：保留 PASS 结论和 release 边界。
- `SDD.md` 中 Security & Build Hardening 与 Final Pre-AI Review 的逐条 finding：合并为数据与安全规则。
- `README.md` 中重复的 Phase 12.4/13 解释：缩短为当前能力、关键链接和命令。

## 未删除的专题来源

被压缩掉的细节仍可从这些位置追溯：

- Git 历史：`dffcc69`、`1908674`、`308e356`、`8329339`、`dbd543b`。
- `docs/UPSTREAM_PATCHES.md`
- `docs/PLATFORMS.md`
- `docs/RESULT_CENTER.md`
- `docs/ACCOUNT_CENTER.md`
- `docs/API_CONTROL_PLANE.md`
- 相关测试文件和脚本。

## 明确未改

- 未修改 backend、desktop、tests、scripts 或 lock 文件。
- 未推进 Phase AI-2 实现。
- 未重跑七平台、installer、packaging review 或 Final Pre-AI Review。

## Specialized Docs Follow-up

本轮只做专题文档一致性清理，没有修改代码或实现。

- `docs/TASK_RUNTIME.md` 改为当前 task runtime contract：完整状态机、真实 `WAITING_LOGIN`、SQLite schema v7、runtime-only credentials、FIFO、restart recovery、ResultService 归属、`task.json` 非 authority、单 crawler process。
- `docs/DESKTOP_ARCHITECTURE.md` 和 `docs/DESKTOP_BACKEND_INTEGRATION.md` 改为当前 desktop/runtime contract：Phase 12.4 已 PASS，production 使用 bundled sidecar/runtime 和 AppLocalData；browser dev/单测仍可用 Mock。
- `docs/API_CONTROL_PLANE.md` 按 `backend/api.py` 补齐实际存在的 `POST /api/data/clear`。
- `docs/PRODUCTION_PACKAGING_AUDIT.md` 保留原 Phase 12.1 audit findings，只在顶部标记 Historical Snapshot，并声明当前 release/runtime 以 `HANDOFF.md` 和 `SDD.md` 为准。
- `docs/XHS_VERTICAL_SLICE.md` 保留 Phase 7 真实历史证据，只在顶部标记 Historical Snapshot。
- `docs/RESULT_CENTER.md` 修正为当前 Result Center 契约：production 结果根在 AppLocalData，当前 SQLite schema 为 v7，folder opening 使用 trusted result roots。
- `docs/ACCOUNT_CENTER.md` 修正过期的 `HANDOFF.md` Phase 13 摘要引用，改指当前 `HANDOFF.md` 和 `docs/PLATFORMS.md`。
- `docs/PROCESS_RUNTIME.md` 删除 packaging-future 语气；保留当前 ProcessManager/CrawlerGateway 边界。
- `docs/MULTI_PLATFORM.md`、`docs/PLATFORMS.md`、`docs/UPSTREAM_PATCHES.md`、`docs/UPSTREAM_TEST_BASELINE.md` 未发现需要修改的当前误导性陈述。

未删除真实历史证据：Phase 7 XHS smoke、Phase 8 Result Center smoke、Phase 10 Account smoke、Phase 12.1 packaging audit findings、Phase 13 platform verification details、upstream patch hashes 和 upstream baseline 分类均保留。
