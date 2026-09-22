# MediaCrawler Desktop 接手文档

更新：2026-09-22。先读本文，再读 [SDD](SDD.md) 和当前任务涉及的专题文档；原问题、修复证据与后续计划见 [Deep Review](docs/DEEP_REVIEW_2026-09-13.md)。

## 当前基线

```text
WORKSPACE: E:\crawl\MediaCrawler-Desktop
BRANCH: main
BASELINE_COMMIT: see current git HEAD for the V2-R1 handoff
V1_SNAPSHOT: f09ab42 / v1.0.0-ai7
CURRENT_PHASE: V2-4 / N06 — Installable Multi-Engine Registry Foundation
V2_0_PASS: YES
V2_1_PASS: YES
N03_PASS: YES — revalidated
N04_STATUS: PASS — local capability-contract gates complete; real provider/platform E2E remains NOT_RUN
N05_STATUS: PASS — persistent Research runtime/API local acceptance complete; real provider/platform E2E remains NOT_RUN
N06_STATUS: PASS — registry/adapter/provenance foundation and R13 local acceptance complete; N07 real second engine remains NOT_RUN
AI_7_STATUS: SOURCE_SNAPSHOT; real E2E / clean-install AI gates remain open
NEXT_ALLOWED_WORK: proceed only to the user-selected next V2 stage
UPSTREAM: E:\crawl\MediaCrawler-main
```

V2-0 / V2-1 的先前 PASS 在后续审查中被撤销；V2-R1 已以回归测试重新验证 R01、R02、R05 与 N03，并修复 Settings 与默认连接的补偿路径。现有 installer 仍是此前 AI-7 构建，不能视为包含 V2-R1。文件名、SHA-256、NotSigned 状态和历史验证范围统一见 [V1 发布快照](docs/releases/V1_AI7.md)。

## 实现与待办

CURRENT IMPLEMENTED BASELINE：Task / Result Center / Account Center / Settings / API Connections / 内部 Model Catalog + Router / 单次内存兼容 Agent，以及 N05 的持久 Research 控制面和 N06 的 Engine Registry/Adapter 基础。V2-R1 证明应用只删除自身新建且登记的根、所有受控写入拒绝 reparse/junction、SQLite 读写故障使 scheduler 明确降级且不重复启动；N03 的 UI 会把实际显示的 default/fallback connectionId 传给 Agent，连接测试与 Agent 使用同一 TOOL_AGENT 路由。N04 已将目录声明与当前实际路由的能力快照分开，并加入受限图像/音频请求、资源边界、finish 归一化和跨 SSE 片段脱敏；N06 以 EngineCatalog/Registry/Selector、MediaCrawlerAdapter、任务/Research provenance 和开发/打包一致的结果目录关闭 R13。

N05 已以 SQLite schema v10 保存 `ResearchRun`、`research_attempts` 和 Research 子任务归属；N06 在不改变历史行语义的前提下增加允许引擎集合、任务/attempt 的 engineId/engineVersion 快照，以及只读 `GET /api/engines`。引擎启用状态持久化在应用数据库的 side table；未来安装只允许受信 Catalog 身份，N06 不实现安装/更新/卸载 UI。Research 创建与采集操作均有持久幂等边界，采集归属只能由服务端 Research context 写入；不保存凭据、原始 provider 错误、隐藏推理或完整隐藏 transcript。完整 Python 回归、前端测试/构建、Rust 检查/测试和包装源校验均已通过；真实 provider/platform Research E2E 仍未运行。

V2 TARGET：版本化 Evidence、真实多引擎安装/适配、视频/权重、持久可信报告和三导航仍是后续目标。未来目标是多个可安装引擎，MediaCrawler 只是其中一个；用户将可安装、更新、卸载、启用/禁用，并为每次 Research 选择允许的引擎集合。N06 只交付 Registry foundation、MediaCrawlerAdapter、fake-engine 架构证明和只读 Engine API；多个真实可安装引擎与前端安装管理属于 N07/N08。N04 仅覆盖 `TEXT`、`TOOL_CALLING`、`STRUCTURED_OUTPUT`、`VISION`、`AUDIO_INPUT` 的模型契约与受限内部图像/音频基础；它不宣称用户媒体上传、视频分析、抽帧、字幕、时间轴证据或视频研究流程。下一开发阶段范围以 Deep Review 的执行表为准。

Review Debt 当前 R01、R02、R03、R05、R08、R13、R16 CLOSED（R13 由 N06 的统一 configured output root 回归关闭）；R04、R06、R07、R09-R12、R14、R15 仍 OPEN。N05 的持久后端尚未迁移现有 UI，因此 R09 与 R14 仍 OPEN；真实 provider、第二个真实引擎、媒体/视频和安装验收债务也未由 N06 关闭。优先级、计划关闭阶段和验证证据以 [Review Debt 账本](docs/DEEP_REVIEW_2026-09-13.md) 为准。

仍需保留的验收与限制：

- AI-7 尚缺至少一个真实 provider、真实平台 Agent 闭环和 clean Windows installed AI 验收；已有平台 Search/旧安装版 PASS 不替代这些验收。
- N04 capability probe 仅发送最多五个固定 32-token、无副作用请求和微小内部 image/audio bytes；目录能力不是帐户能力证明，`available` 必须来自当前实际路由的探测。没有 VIDEO capability 或视频 UI/API。
- Research 问题是受限长度（最多 10,000 字符）的产品数据，不进入普通诊断日志。兼容 `POST /api/ai/agent/run` 仍是一次性内存运行；现有 AI Workspace 尚未迁移为持久 Research UI。
- Research 恢复只从已持久化 attempt、剩余总预算和已拥有任务继续。未知的中断模型结果会暂停并要求显式 resume；不自动重放，也不重新归属手动/历史任务。
- Installer 未签名，SmartScreen/reputation 和公开分发未完成；上游非商业用途许可约束仍需遵守。
- 上游完整套件不是全绿，见 [分类基线](docs/UPSTREAM_TEST_BASELINE.md)；Sub-comments 尚未完成真实 smoke。
- Agent 内存状态、Gemini 签名续轮、同步工具取消和报告完整性限制见 SDD；JSON 整文档解析、Excel 仅元数据、无 watcher 及历史文件变更风险见 [Result Center](docs/RESULT_CENTER.md)。

## 接手流程

1. 执行 `git status --short --branch`、`git branch --show-current`、`git log -5 --oneline`，确认真实 HEAD 并识别用户未提交改动，保留它们。
2. 阅读当前实现边界、对应 Rxx/Nxx 和相关代码；审查中的旧行号仅作历史线索。
3. 按用户本轮范围推进，沿用 TaskService、Scheduler、Gateway、PlatformAdapter、ResultService 和 DesktopRuntime 边界。
4. 运行与改动匹配的验证，交付时更新当前状态。已通过的七平台、installer 和历史审计仅在相关改动或明确要求下重跑。

## 最近验证

以下是 N04 完成本地契约门禁后的验证记录（2026-09-16）。

| 验证 | 结果 |
| --- | --- |
| Python full | 433 passed，4 skipped |
| compileall / `git diff --check` | GREEN |
| 根目录及 packaging lock check | GREEN；packaging 无新增依赖 |
| Frontend test / build | 42 passed / GREEN |
| Rust `cargo check` / `cargo test` | GREEN |
| REAL MODEL / 平台 Agent E2E | NOT_RUN；未以 mock/local 门禁替代真实验收 |

AI-7 安全加固与模型可见工具契约修复的历史记录见 V1 快照和 Git；不在本文累积各阶段测试数字。N04 的本地门禁关闭 R08/R16 的模型契约范围，但不证明真实服务商、真实平台或 clean-install AI 流程。

## 验证命令

以下命令均从产品仓库根目录执行，按改动范围选用：

```powershell
uv run pytest -q
uv run pytest tests/test_model_adapter.py tests/test_model_capabilities.py tests/test_agent_runtime.py tests/test_tool_registry.py tests/test_analysis_service.py -q
uv run python -m compileall -q backend tests
uv lock --check
uv lock --project packaging --check
git diff --check

npm --prefix desktop test
npm --prefix desktop run build
cargo check --manifest-path desktop/src-tauri/Cargo.toml
cargo test --manifest-path desktop/src-tauri/Cargo.toml
```

启动和 installer 命令见 [README](README.md)。上游补丁 hash、重放与测试入口见 [UPSTREAM_PATCHES](docs/UPSTREAM_PATCHES.md)，不因文档整理修改上游或运行真实采集。
