# MediaCrawler Desktop 接手文档

> 最后更新：2026-09-10
>
> 新对话请先读本文件，再读 `SDD.md`。这里记录当前可执行基线，不再保存逐阶段流水账；删减说明见 `docs/DOCUMENT_TRIM_REPORT.md`。

## 快速基线

```text
WORKSPACE: E:\crawl\MediaCrawler-Desktop
BRANCH: main
BASELINE_COMMIT: 7d05f03 chore: reconcile GitHub history (AI-3 starting baseline)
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
AI_3_STATUS: PASS
AI_4_STATUS: PASS
AI_5_STATUS: PASS
AI_6_STATUS: PASS
CURRENT_PHASE: Phase AI-6 — Desktop AI Workspace PASS
NEXT_ALLOWED_WORK: Phase AI-7 — Real Model E2E + Final AI Product Hardening only when separately started
PLATFORM_TARGETS: xhs, bili, dy, ks, wb, tieba, zhihu
MODEL_ADAPTER_TARGETS: OpenAI Compatible, Qwen, DeepSeek, Claude, Gemini, Custom Endpoint
UPSTREAM: E:\crawl\MediaCrawler-main
```

## 接手步骤

1. 运行 `git status --short --branch`、`git branch --show-current`、`git log -5 --oneline`，确认没有用户未提交改动。
2. 读取 `SDD.md` 的架构边界和当前阶段说明。
3. 不重做 Phase 12.4 installer、Phase 13 七平台、packaging review 或 Final Pre-AI Review，除非用户明确要求。
4. Phase AI-6 Desktop AI Workspace 已 PASS。后续不得跳过 Model Adapter / Tool Registry / Result Center / DesktopRuntime 边界；在单独启动 AI-7 前，不得实现 durable Agent/Report、真实模型认证或其他未批准产品工作。
5. 每次交付前运行与改动匹配的最小测试，并在本文件和 `SDD.md` 记录状态变化。

## 当前状态

- Windows installer verification 已 PASS；安装版真实 Result Center preview/export、AppLocalData、sidecar readiness、清理均通过。
- 七平台真实 Search 闭环已 PASS：XHS、Bilibili、Douyin、Kuaishou、Weibo、Tieba、Zhihu。
- 七平台继续通过 `PlatformRegistry / PlatformAdapter → TaskService → Scheduler → CrawlerGateway → Result Center` 执行。
- Phase AI-1 已完成 `backend/model_adapter.py`，支持 OpenAI-compatible、Qwen、DeepSeek、Claude、Gemini 与 Custom Endpoint。
- Phase AI-2 已完成 `backend/tool_registry.py`，提供统一 `ToolDefinition`、`ToolCall`、`ToolResult` 和 6 个 allowlisted 工具定义。
- AI-3 的 `backend/agent_runtime.py` 是单次运行的内存 Agent Loop，仅调用 Model Adapter 和 Tool Registry，模型引用绑定 Runtime，响应仅包含最终安全文本、状态、调用计数和安全错误码。
- AI-4 的 `backend/analysis_service.py` 通过 ResultService 分页读取 task/dataset 明确归属的脱敏数据，分块调用 Model Adapter，返回内存 AnalysisResult 和带来源 Markdown ReportResult。
- AI-5 的 `backend/model_settings.py` 管理 SQLite 中的非秘密 Model Profile、默认 profile 和 Windows Credential Manager 中的凭据；`backend/credential_store.py` 只使用 ctypes 调用 current-user generic credential API。
- 当前已有本地 Bearer-protected Model Profile / credential / connection-test / Agent Run API；每次 Agent Run 都临时构造 ModelAdapter、ToolRegistry 和内存 AgentRuntime。
- AI-6 已在现有 DesktopRuntime 与 TaskApiClient 上提供 `/#/settings?tab=ai` 的模型设置和 `/#/ai` 的单次自然语言 Agent 工作区；使用 React 转义文本展示最终回答/报告，不新增 HTTP client、WebSocket、持久化或 Tauri 权限。
- 当前仍没有 durable Agent Task、conversation persistence、durable Agent/Report 表、报告持久化、文件输出、实时 Agent progress 或完整 Planner。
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
Phase AI-6 — Desktop AI Workspace PASS
```

AI-5 延续 AI-4 / AI-3 的受控 Agent Loop 和原有 allowlist：

- `platform_search()`
- `platform_detail()`
- `platform_comments()`
- `query_results()`
- `analyze_dataset()`
- `generate_report()`

采集类工具继续调用现有 `TaskService`；结果查询和 AI-4 数据读取均通过 `Result Center / ResultService`。`analyze_dataset()` 与 `generate_report()` 已可用，但只有绑定 Model Adapter 和 ResultService 的内存 Runtime 可以执行。它们没有文件、SQLite、crawler、browser 或 shell 能力。AI-6 只给现有 AI-5 API 增加 Desktop 入口；下一步只能在单独开始后进入 AI-7。

## 已确定决策

- 当前支持平台：小红书、哔哩哔哩、抖音、快手、微博、百度贴吧、知乎。
- 同一时间只运行一个采集进程。
- UI 不接触 CLI 参数；CLI 参数只由后端构建。
- 新平台只能通过 `PlatformAdapter` 扩展。
- 替换采集引擎必须在 `CrawlerGateway` 后适配，不泄漏到 Task/UI/Result。
- 结果预览和导出必须脱敏；Cookie、token、session、proxy credential、browser profile 不得进普通日志、报告或导出。
- 模型调用只能通过 Model Adapter；模型凭据只持久化到 current-user Windows Credential Manager，不进入 SQLite、文件、日志、task.json 或 API response。
- SQLite 当前 schema v8；Model Profile 仅保存非秘密 metadata 与服务端生成的 credential reference。后续迁移继续用 `PRAGMA user_version`，不引入 Alembic。
- 项目许可证为非商业学习用途；商业化或公开分发前必须完成授权与签名审查。

## 关键文件

```text
SDD.md                                      设计基线
HANDOFF.md                                  当前接手状态
README.md                                   快速说明
backend/model_adapter.py                    AI-1 Model Adapter
backend/tool_registry.py                    AI-2 Tool Registry 与 Tool Contract
backend/agent_runtime.py                    AI-3 受控内存 Agent Loop
backend/analysis_service.py                 AI-4 bounded analysis / sourced report
backend/model_settings.py                   AI-5 non-secret Model Profile service
backend/credential_store.py                 AI-5 Windows Credential Manager boundary
backend/platforms.py                        七平台注册表与适配器
backend/contract.py                         任务请求校验、CLI 参数构建、脱敏
backend/task_service.py                     TaskService、Scheduler、任务状态
backend/result_service.py                   Result Center 服务边界
backend/api.py                              本地 FastAPI 控制面
backend/account.py                          Account Center
backend/settings.py                         Settings 与 Environment Doctor
backend/task_repository.py                  SQLite schema v8
desktop/src/task.ts                         Desktop domain projections, including AI profiles/runs
desktop/src/taskApi.tsx                     Unified TaskApiClient boundary
desktop/src/httpTaskApi.ts                  Authenticated local API transport
desktop/src/mockTaskApi.ts                  Browser/test fake without plaintext credentials
desktop/src/pages.tsx                       Settings AI tab and one-shot AI Workspace
desktop/src/App.tsx                         Desktop navigation and routes
docs/PLATFORMS.md                           平台矩阵与扩展规则
docs/RESULT_CENTER.md                       结果契约
docs/UPSTREAM_PATCHES.md                    上游补丁哈希和重放说明
tests/test_model_adapter.py                 AI-1 测试
tests/test_tool_registry.py                 AI-2 Tool Registry 测试
tests/test_agent_runtime.py                 AI-3 Agent Runtime 测试
tests/test_analysis_service.py              AI-4 Analysis / Report 测试
tests/test_model_settings.py                AI-5 Model Profile / SQLite 测试
tests/test_credential_store.py              AI-5 fake + Windows Credential Store 测试
tests/test_ai_api.py                        AI-5 local model / Agent API 测试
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
Phase AI-6 — Desktop AI Workspace PASS (2026-09-10):
- Frontend: 35 passed across 3 files; profile CRUD/default/credential/test and Agent Workspace behavior use MockTaskApiClient only.
- Frontend production build: PASS.
- Rust: cargo check PASS; cargo test 3 passed (one existing linker message warning).
- Product Python: 310 passed / 4 skipped / 1 existing StarletteDeprecationWarning; compileall PASS.
- git diff --check: PASS.
- P0 open = 0 / P1 open = 0 / important P2 open = 0: no credential persistence/log/DOM leak outside credential request, no raw HTML execution, no TaskApiClient bypass, no capability expansion, and duplicate Agent submission is guarded.
- new dependencies: none; backend API, crawler, packaging, runtime and Tauri capabilities unchanged.
- real model/platform: NOT_RUN; AI Desktop tests use MockTaskApiClient and no real credential is written.
- clean Windows installer: NOT_RUN; runtime layout is unchanged.

Phase AI-5 — Model Settings + Windows Secure Credential Store + Local Agent API PASS (2026-09-09):
- focused Model Adapter tests: 80 passed
- focused Tool Registry tests: 13 passed / 1 existing StarletteDeprecationWarning
- focused Agent Runtime tests: 54 passed
- focused Analysis / Report tests: 11 passed / 1 existing StarletteDeprecationWarning
- focused Model Settings tests: 7 passed
- focused Credential Store tests: 3 passed (Windows current-user generic credential write/read/has/delete with random target and cleanup)
- focused AI API tests: 7 passed / 1 existing StarletteDeprecationWarning
- Product Python: 310 passed / 4 skipped / 1 existing StarletteDeprecationWarning
- compileall, root/package lock checks, and git diff --check: PASS
- packaged backend sidecar: PASS (Credential Store import; profile/credential lifecycle; health; SQLite/stdout/stderr contain no test secret)
- P0 open = 0 / P1 open = 0; no new dependency, Desktop/Rust/installer changes, or plaintext secret persistence
- real model/platform: NOT_RUN; fake adapters cover the model paths
- clean Windows installer: NOT_RUN; runtime layout is unchanged

Phase AI-4 — Analysis / Report Generator PASS (2026-09-08):
- focused Model Adapter tests: 80 passed
- focused Tool Registry tests: 13 passed / 1 existing StarletteDeprecationWarning
- focused Agent Runtime tests: 54 passed
- focused Analysis / Report tests: 11 passed / 1 existing StarletteDeprecationWarning
- Product Python: 293 passed / 4 skipped / 1 existing StarletteDeprecationWarning
- no new dependencies, persistence, API/UI, file output, or crawler changes
- real model/platform: NOT_RUN; all AI-4 tests use fakes
- Desktop/Rust/packaging/installer/clean Windows: NOT_RUN; these areas were not changed

Phase AI-3 — Agent Runtime PASS (2026-09-08):
- focused Model Adapter tests: 80 passed
- focused Tool Registry tests: 13 passed / 1 existing StarletteDeprecationWarning
- focused Agent Runtime tests: 54 passed
- Product Python: 282 passed / 4 skipped / 1 existing StarletteDeprecationWarning
- compileall: PASS
- git diff --check: PASS
- focused review: P0 open = 0 / P1 open = 0 / important P2 open = 0
- new dependencies: none
- real model/platform: NOT_RUN; all AI-3 tests use fakes/MockTransport
- Desktop/Rust/packaging/installer/clean Windows: NOT_RUN; these areas were not changed
- README: unchanged; no new user-visible entrypoint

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

- Agent Runtime 默认 8 步（整数 1..20），每轮最多 8 个工具调用、串行执行；整次默认 300 秒（可配置 `(0,600]`）。现有同步工具不能被 asyncio 抢占，返回后检查 deadline，禁止继续后续调用。
- Agent 上下文限 200,000 个紧凑 JSON 字符（消息与工具定义），最终文本另限 200,000 字符；Registry 结果 50,000 字符上限和 query_results 分页仍有效。没有 tokenizer、压缩器或步骤/推理存储。
- 采集工具只返回 `taskId/status`，不等待完成；query_results 需要已有 `taskId/datasetId`。取消 Agent 不自动撤销已排队采集任务，生命周期继续由现有 TaskService 管理。
- Model Adapter 补齐通用工具对话和 OpenAI-compatible/Claude/Gemini 映射；不保留 reasoning/thought/signature。带 `thoughtSignature` 的 Gemini 工具响应返回 `MODEL_RESPONSE_INVALID`，需要签名续轮的模型不在当前支持范围。
- AI Workspace 仅调用同步 `POST /api/ai/agent/run`，没有 WebSocket/SSE 或内部步骤流；刷新页面或 Backend restart 后当前内存结果会丢失。
- 尚未做真实 provider/model 端到端认证；AI-6 的 Desktop 测试只使用 MockTaskApiClient，且没有写入 Windows Credential Manager。
- Installer 未签名；SmartScreen/reputation 和公开分发未完成。
- 上游非商业许可证限制仍存在。
- 上游完整测试套件不是全绿，保留已分类 baseline。
- Real platform、installer、clean Windows 验证不应在无关改动时重复运行。
- Account 重启后状态回到 `unknown` 是设计选择；需要用户重新验证。
- JSON 数组预览仍是整文档解析；只有实测需要再引入流式 JSON parser。
- Excel 只索引元数据，不做 workbook record preview。
- 无文件 watcher；历史结果移动/改写不会主动推送事件。
- Sub-comments 未做当前阶段真实 smoke。
