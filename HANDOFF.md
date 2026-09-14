# MediaCrawler Desktop 接手文档

更新：2026-09-14。先读本文，再读 [SDD](SDD.md) 和当前任务涉及的专题文档；原问题、修复证据与后续计划见 [Deep Review](docs/DEEP_REVIEW_2026-09-13.md)。

## 当前基线

```text
WORKSPACE: E:\crawl\MediaCrawler-Desktop
BRANCH: main
BASELINE_COMMIT: see current git HEAD for this N03 handoff
V1_SNAPSHOT: f09ab42 / v1.0.0-ai7
CURRENT_PHASE: V2-1 / N03 API Simplification + Internal Model Routing
V2_0_PASS: YES
N03_PASS: YES
AI_7_STATUS: SOURCE_SNAPSHOT; real E2E / clean-install AI gates remain open
NEXT_ALLOWED_WORK: N04 multimodal/capability probing or N05 Research persistence (待用户启动)
UPSTREAM: E:\crawl\MediaCrawler-main
```

当前源码已完成 V2-1 / N03；现有 installer 仍是此前 AI-7 构建，不能视为包含 V2-0 或 N03。文件名、SHA-256、NotSigned 状态和历史验证范围统一见 [V1 发布快照](docs/releases/V1_AI7.md)。

## 实现与待办

CURRENT IMPLEMENTED BASELINE：Task / Result Center / Account Center / Settings / API Connections / 内部 Model Catalog + Router / 单次内存 Agent；Windows 安装版基础链路、七平台真实 Search 和 AI-1 至 AI-6 已完成。V2-0 的应用所有权、统一路径检查、TaskService 默认配置/账号互斥和 scheduler 故障隔离已落地；N03 已将普通设置页改为“服务商 + API Key”，模型名、Endpoint 和协议由内部目录/路由管理。

V2 TARGET：Research、版本化 Evidence、Engine Registry、视频/权重、持久可信报告和三导航仍是后续目标。下一开发阶段范围以 Deep Review 的执行表为准；本次 N03 不包含 N04 多模态/finish reason/R16、不包含 N05 Research 持久化，也不创建 Engine Registry。

Review Debt 当前仅 R01、R02、R03、R05 CLOSED；R04、R06-R16 OPEN。N03 是 V2 执行表项完成，不关闭 R08/R16 或真实验收债务。优先级、计划关闭阶段和验证证据以 [Review Debt 账本](docs/DEEP_REVIEW_2026-09-13.md) 为准。

仍需保留的验收与限制：

- AI-7 尚缺至少一个真实 provider、真实平台 Agent 闭环和 clean Windows installed AI 验收；已有平台 Search/旧安装版 PASS 不替代这些验收。
- Installer 未签名，SmartScreen/reputation 和公开分发未完成；上游非商业用途许可约束仍需遵守。
- 上游完整套件不是全绿，见 [分类基线](docs/UPSTREAM_TEST_BASELINE.md)；Sub-comments 尚未完成真实 smoke。
- Agent 内存状态、Gemini 签名续轮、同步工具取消和报告完整性限制见 SDD；JSON 整文档解析、Excel 仅元数据、无 watcher 及历史文件变更风险见 [Result Center](docs/RESULT_CENTER.md)。

## 接手流程

1. 执行 `git status --short --branch`、`git branch --show-current`、`git log -5 --oneline`，确认真实 HEAD 并识别用户未提交改动，保留它们。
2. 阅读当前实现边界、对应 Rxx/Nxx 和相关代码；审查中的旧行号仅作历史线索。
3. 按用户本轮范围推进，沿用 TaskService、Scheduler、Gateway、PlatformAdapter、ResultService 和 DesktopRuntime 边界。
4. 运行与改动匹配的验证，交付时更新当前状态。已通过的七平台、installer 和历史审计仅在相关改动或明确要求下重跑。

## 最近验证

以下是 V2-1 / N03 的本地验证记录（2026-09-14）。

| 验证 | 结果 |
| --- | --- |
| Python full | 332 passed，4 skipped，1 已有 StarletteDeprecationWarning |
| compileall、根目录及 packaging lock check、diff check | PASS |
| Frontend test / build | 40 passed（4 files）/ PASS；已有 >500 kB chunk warning |
| Rust cargo check / test | PASS / 5 passed；cargo test 有 Windows linker informational warning |
| 真实平台 / 完整 packaging | NOT_RUN；未改 PlatformAdapter、爬虫行为或打包布局 |

AI-7 安全加固与模型可见工具契约修复的历史记录见 V1 快照和 Git；不在本文累积各阶段测试数字。

## 验证命令

以下命令均从产品仓库根目录执行，按改动范围选用：

```powershell
uv run pytest -q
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
