# MediaCrawler Desktop 接手文档

> 最后更新：2026-09-07
>
> 新对话请先读本文件，再读 `SDD.md`。这里记录当前可执行基线，不再保存逐阶段流水账；删减说明见 `docs/DOCUMENT_TRIM_REPORT.md`。

## 快速基线

```text
WORKSPACE: E:\crawl\MediaCrawler-Desktop
BRANCH: main
BASELINE_COMMIT: dffcc69 feat: add model adapter with deepseek support
PRE_AI_BASELINE: 1908674 fix: resolve final pre-ai review findings
RELEASE_VERSION: 1.0.0
RELEASE_ARTIFACT: MediaCrawler Desktop_1.0.0_x64-setup.exe
RELEASE_SHA256: 2765D0653DA2AB1D30B5C2091D263823DF76ED69A220B21252099E94BBB55DCF
RELEASE_SIGNATURE: NotSigned
FINAL_PRE_AI_REVIEW: PASS
AI_READY: YES
PHASE_12_4_STATUS: PASS
PHASE_13_STATUS: PASS
AI_1_STATUS: PASS
AI_2_STATUS: PASS
CURRENT_PHASE: Phase AI-3 — Agent Runtime
NEXT_ALLOWED_WORK: Agent Runtime design only; do not skip Tool Registry boundaries
PLATFORM_TARGETS: xhs, bili, dy, ks, wb, tieba, zhihu
MODEL_ADAPTER_TARGETS: OpenAI Compatible, Qwen, DeepSeek, Claude, Gemini, Custom Endpoint
UPSTREAM: E:\crawl\MediaCrawler-main
```

## 接手步骤

1. 运行 `git status --short --branch`、`git branch --show-current`、`git log -5 --oneline`，确认没有用户未提交改动。
2. 读取 `SDD.md` 的架构边界和当前阶段说明。
3. 不重做 Phase 12.4 installer、Phase 13 七平台、packaging review 或 Final Pre-AI Review，除非用户明确要求。
4. Phase AI-2 已完成；下一步从 Phase AI-3 设计开始，不得绕过 Tool Registry 边界实现 AgentService、Agent Task、Planner、自然语言入口、数据库迁移、AI UI 或 Report Generator。
5. 每次交付前运行与改动匹配的最小测试，并在本文件和 `SDD.md` 记录状态变化。

## 当前状态

- Windows installer verification 已 PASS；安装版真实 Result Center preview/export、AppLocalData、sidecar readiness、清理均通过。
- 七平台真实 Search 闭环已 PASS：XHS、Bilibili、Douyin、Kuaishou、Weibo、Tieba、Zhihu。
- 七平台继续通过 `PlatformRegistry / PlatformAdapter → TaskService → Scheduler → CrawlerGateway → Result Center` 执行。
- Phase AI-1 已完成 `backend/model_adapter.py`，支持 OpenAI-compatible、Qwen、DeepSeek、Claude、Gemini 与 Custom Endpoint。
- Phase AI-2 已完成 `backend/tool_registry.py`，提供统一 `ToolDefinition`、`ToolCall`、`ToolResult` 和 6 个 allowlisted 工具定义。
- 当前没有 Agent API、Agent Task、AI UI、AI 数据表、分析引擎或报告生成器。
- 相邻 `../MediaCrawler-main/` 只包含四组已批准最小补丁：`XHS_BROWSER_001`、`TIEBA_SEARCH_001`、`ZHIHU_LOG_001`、`KUAISHOU_GRAPHQL_001`。无新理由不得修改。

## 当前目标

长期目标：

```text
User natural language request
→ AgentService
→ Task Planner
→ controlled Tool Registry
→ TaskService
→ Scheduler
→ CrawlerGateway
→ PlatformAdapter
→ seven-platform crawling
→ Result Center
→ AI analysis
→ report
```

当前已完成：

```text
Phase AI-2 — Tool Registry
```

AI-2 的边界是实现 allowlisted 业务工具定义和调用入口：

- `platform_search()`
- `platform_detail()`
- `platform_comments()`
- `query_results()`
- `analyze_dataset()`
- `generate_report()`

采集类工具继续调用现有 `TaskService`；结果查询继续调用 `Result Center / ResultService`。`analyze_dataset()` 和 `generate_report()` 在 AI-2 中只注册为 unavailable future capability。AI 不允许直接控制 crawler、shell、SQLite、文件系统或上游平台对象。

## 已确定决策

- 当前支持平台：小红书、哔哩哔哩、抖音、快手、微博、百度贴吧、知乎。
- 同一时间只运行一个采集进程。
- UI 不接触 CLI 参数；CLI 参数只由后端构建。
- 新平台只能通过 `PlatformAdapter` 扩展。
- 替换采集引擎必须在 `CrawlerGateway` 后适配，不泄漏到 Task/UI/Result。
- 结果预览和导出必须脱敏；Cookie、token、session、proxy credential、browser profile 不得进普通日志、报告或导出。
- 模型调用只能通过 Model Adapter；模型凭据不持久化，除非后续阶段单独设计安全存储。
- SQLite 当前 schema v7；后续迁移继续用 `PRAGMA user_version`，不引入 Alembic。
- 项目许可证为非商业学习用途；商业化或公开分发前必须完成授权与签名审查。

## 关键文件

```text
SDD.md                                      设计基线
HANDOFF.md                                  当前接手状态
README.md                                   快速说明
backend/model_adapter.py                    AI-1 Model Adapter
backend/tool_registry.py                    AI-2 Tool Registry 与 Tool Contract
backend/platforms.py                        七平台注册表与适配器
backend/contract.py                         任务请求校验、CLI 参数构建、脱敏
backend/task_service.py                     TaskService、Scheduler、任务状态
backend/result_service.py                   Result Center 服务边界
backend/api.py                              本地 FastAPI 控制面
backend/account.py                          Account Center
backend/settings.py                         Settings 与 Environment Doctor
backend/task_repository.py                  SQLite schema v7
docs/PLATFORMS.md                           平台矩阵与扩展规则
docs/RESULT_CENTER.md                       结果契约
docs/UPSTREAM_PATCHES.md                    上游补丁哈希和重放说明
tests/test_model_adapter.py                 AI-1 测试
tests/test_tool_registry.py                 AI-2 Tool Registry 测试
tests/test_contract.py                      CLI contract 测试
tests/test_tasks.py                         TaskService 测试
tests/test_results.py                       Result Center 测试
tests/test_api.py                           API 测试
```

## 常用验证

```powershell
uv run pytest -q
uv run python -m compileall -q backend tests
uv lock --check
uv lock --project packaging --check
git diff --check
```

Desktop 和 installer 验证仅在实际改动相关区域或用户明确要求时运行：

```powershell
Set-Location desktop
npm test
npm run build
cargo test --manifest-path src-tauri/Cargo.toml

powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_tauri_installer.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke_tauri_installed.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke_installed_backend_functional.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\smoke_tauri_uninstall.ps1
```

## 最近验证

```text
Phase AI-1:
- focused AI-1 tests: 45 passed
- Product Python: 180 passed / 4 skipped / 1 existing StarletteDeprecationWarning
- compileall: PASS
- root + packaging lock check: PASS
- dedicated packaging environment import: PASS
- git diff --check: PASS
- real model/platform/installer/clean Windows: NOT_RUN

Phase AI-2:
- focused Model Adapter tests: 51 passed
- focused Tool Registry tests: 13 passed / 1 existing StarletteDeprecationWarning
- Product Python: 199 passed / 4 skipped / 1 existing StarletteDeprecationWarning
- compileall: PASS
- git diff --check: PASS
- real model/platform/installer/clean Windows: NOT_RUN

Final Pre-AI Review:
- Product Python: 135 passed / 4 skipped
- Frontend: 28 passed; production build PASS
- Rust: fmt/check PASS; tests 3 passed
- approved upstream focused tests: PASS
- upstream full: 31 failed / 85 passed / 8 skipped, classified as non-product baseline

Phase 13:
- seven-platform real Search/task/result/preview/JSONL export/session/redaction/cleanup: PASS

Phase 12.4:
- clean Windows install, sidecar readiness, AppLocalData, installed Result Center, export, cleanup: PASS
```

## 未决限制

- Installer 未签名；SmartScreen/reputation 和公开分发未完成。
- 上游非商业许可证限制仍存在。
- 上游完整测试套件不是全绿，保留已分类 baseline。
- Real platform、installer、clean Windows 验证不应在无关改动时重复运行。
- Account 重启后状态回到 `unknown` 是设计选择；需要用户重新验证。
- JSON 数组预览仍是整文档解析；只有实测需要再引入流式 JSON parser。
- Excel 只索引元数据，不做 workbook record preview。
- 无文件 watcher；历史结果移动/改写不会主动推送事件。
- Sub-comments 未做当前阶段真实 smoke。
