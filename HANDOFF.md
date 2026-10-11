# MediaCrawler Desktop 接手文档

更新：2026-10-11。先读本文，再读 [SDD](SDD.md) 和当前任务涉及的专题文档；原问题、修复证据与后续计划见 [Deep Review](docs/DEEP_REVIEW_2026-09-13.md)。

## 当前基线

```text
WORKSPACE: E:\crawl\MediaCrawler-Desktop
BRANCH: main
BASELINE_COMMIT: see current git HEAD for the V2-R1 handoff
V1_SNAPSHOT: f09ab42 / v1.0.0-ai7
CURRENT_PHASE: V2-7 / N09 — RF-FINAL remediation implemented, awaiting independent review
V2_0_PASS: YES
V2_1_PASS: YES
V2_5_PASS: YES
V2_6_PASS: YES
ENGINEERING_REDISTRIBUTION_REVIEW: PASS — exact N07 wheel/runtime artifact set only; not legal advice or commercial-release approval
COMMERCIAL_RELEASE_READY=NO
N03_PASS: YES — revalidated
N04_STATUS: PASS — local capability-contract gates complete; real provider/platform E2E remains NOT_RUN
N05_STATUS: PASS — persistent Research runtime/API local acceptance complete; real provider/platform E2E remains NOT_RUN
N06_STATUS: PASS — registry/adapter/provenance foundation and R13 local acceptance complete
N07_IMPLEMENTATION: COMPLETE
N07_TECHNICAL_ACCEPTANCE: PASS
N07_STATUS: COMPLETE — isolated wheel/runtime supersedes the old GPL executable; 2026-09-26 Gate F/L remain historical only
N08_IMPLEMENTATION: COMPLETE
N08_REVIEW: PASS — second independent review accepted the remediation
N08_STATUS: COMPLETE
N08_ACCEPTED: YES
N08_ARTIFACT_PROVENANCE_DEBT: R-N08-10 / P3 / NON-BLOCKING
N09_IMPLEMENTATION=REMEDIATED_PENDING_REVIEW
N09_REVIEW=PENDING_REVIEW
V2_7_PASS=NO
N09_STATUS=N09_RF_FINAL_REMEDIATION_PENDING_INDEPENDENT_REVIEW
R04=REFACTORED_PENDING_INDEPENDENT_REVIEW
REAL_MULTI_ENGINE_PROOF: YES
AI_7_STATUS: SOURCE_SNAPSHOT; real E2E / clean-install AI gates remain open
NEXT_ALLOWED_WORK=N09-RF independent review
UPSTREAM: E:\crawl\MediaCrawler-main
```

V2-0 / V2-1 的先前 PASS 在后续审查中被撤销；V2-R1 已以回归测试重新验证 R01、R02、R05 与 N03，并修复 Settings 与默认连接的补偿路径。现有 installer 仍是此前 AI-7 构建，不能视为包含 V2-R1。文件名、SHA-256、NotSigned 状态和历史验证范围统一见 [V1 发布快照](docs/releases/V1_AI7.md)。

## 实现与待办

CURRENT IMPLEMENTED BASELINE：Task / Result Center / Account Center / Settings / API Connections / 内部 Model Catalog + Router / 单次内存兼容 Agent，以及 N05 的持久 Research 控制面和 N06 的 Engine Registry/Adapter 基础。V2-R1 证明应用只删除自身新建且登记的根、所有受控写入拒绝 reparse/junction、SQLite 读写故障使 scheduler 明确降级且不重复启动；N03 的 UI 会把实际显示的 default/fallback connectionId 传给 Agent，连接测试与 Agent 使用同一 TOOL_AGENT 路由。N04 已将目录声明与当前实际路由的能力快照分开，并加入受限图像/音频请求、资源边界、finish 归一化和跨 SSE 片段脱敏；N06 以 EngineCatalog/Registry/Selector、MediaCrawlerAdapter、任务/Research provenance 和开发/打包一致的结果目录关闭 R13。

N05 已以 SQLite schema v10 保存 `ResearchRun`、`research_attempts` 和 Research 子任务归属；N06 在不改变历史行语义的前提下增加允许引擎集合、任务/attempt 的 engineId/engineVersion 快照，以及只读 `GET /api/engines`。N07 将 `yt-dlp` 作为 catalog-only 的 Windows-x64 可选引擎：每个版本下载固定 SHA-256 的 PyPI wheel 和 CPython 3.13.15 Embedded runtime，使用 product-owned `python313._pth`、全文件 manifest 和无继承环境直接执行 `python.exe -m yt_dlp`。安装根 marker/SQLite root ID、任务 `engine-output/records.jsonl`、与非终态任务互斥的生命周期操作、rollback 和 legacy executable fail-closed migration 均保留。2026-09-26 的 Gate F/L 是旧 PyInstaller executable 的历史溯源，不能证明该新运行时；2026-10-03 的 timestamped Gate F/L 已通过 wheel/runtime 的真实重叠和 installed-app lifecycle 证据。2026-10-03 engineering redistribution review 已对当前实际 artifact 集合 PASS：旧 executable、FFmpeg、pip、Chromium/browser runtime 和额外 yt-dlp optional dependencies 均不属于 N07 实际下载/分发集合；核心 installer 不捆绑 yt-dlp wheel 或 CPython Embedded runtime。N08 已把该控制面交付到桌面 UI：Settings 新增「引擎」页，展示受信 catalog 与已注册引擎的安装状态、版本、健康、能力与启用状态，提供 catalog-only 安装/更新/卸载（带确认）与显式启用/禁用，错误只按安全错误码映射展示；`/api/engine-catalog` 增加 `currentVersion` 投影以推导 updateAvailable。TaskApiClient/http/mock 客户端补齐引擎与 Research `allowedEngineIds` 契约，新 Research 的 omitted allowlist 在创建时由服务端解析并保存实际 IDs；显式非空可信 IDs 保存为允许范围，显式空/未知 IDs 在持久化前拒绝。后续选择仍受当前健康/启用/安装/能力限制。历史 null 不伪造快照，禁止 resume 与新采集。AI Workspace 新增最小 Research 创建、Engine picker、服务端查询/加载与只读历史快照；Engine 刷新按 generation 排序，pending 按 Engine 独立保护。第二次独立复审已关闭 R-N08-01–09，Gates A–O PASS，N08 已正式验收，V2_6_PASS=YES；R09/R14 保持 OPEN。R-N08-10 保留为 artifact provenance schema 的 P3、非阻塞债务。Research 创建与采集操作均有持久幂等边界，采集归属只能由服务端 Research context 写入；不保存凭据、原始 provider 错误、隐藏推理或完整隐藏 transcript。真实 provider/platform Research E2E 仍未运行。

V2 TARGET：版本化 Evidence、更多真实可安装引擎/适配、视频/权重、持久可信报告和三导航仍是后续目标。未来目标是多个可安装引擎，MediaCrawler 只是其中一个；用户将可安装、更新、卸载、启用/禁用，并为每次 Research 选择允许的引擎集合。N06 已交付 Registry foundation、MediaCrawlerAdapter、fake-engine 架构证明和只读 Engine API；N07 已交付首个真实可安装可选引擎并完成工程验收；N08 已交付桌面引擎管理 UI（Settings「引擎」页）与最小持久 Research 创建/查询 UI；完整 N16 仍未交付。N04 仅覆盖 `TEXT`、`TOOL_CALLING`、`STRUCTURED_OUTPUT`、`VISION`、`AUDIO_INPUT` 的模型契约与受限内部图像/音频基础；它不宣称用户媒体上传、视频分析、抽帧、字幕、时间轴证据或视频研究流程。下一开发阶段范围以 Deep Review 的执行表为准。

Review Debt 当前 R01、R02、R03、R05、R08、R13、R16 CLOSED（R13 由 N06 的统一 configured output root 回归关闭）；R04 = REFACTORED_PENDING_INDEPENDENT_REVIEW。本轮 RF-FINAL findings 仅记为 `FIX_IMPLEMENTED_PENDING_INDEPENDENT_REVIEW`，不得写 CLOSED/PASS/ACCEPTED，直到独立复审。R06、R07、R09-R12、R14、R15 仍 OPEN。N08 最小持久 Research 区不关闭完整研究状态/AI-only 创建债务，R09 与 R14 仍 OPEN；真实 provider、第二个真实引擎、媒体/视频和安装验收债务也未由 N06 关闭。优先级、计划关闭阶段和验证证据以 [Review Debt 账本](docs/DEEP_REVIEW_2026-09-13.md) 为准。

仍需保留的验收与限制：

- AI-7 尚缺至少一个真实 provider、真实平台 Agent 闭环和 clean Windows installed AI 验收；已有平台 Search/旧安装版 PASS 不替代这些验收。
- N04 capability probe 仅发送最多五个固定 32-token、无副作用请求和微小内部 image/audio bytes；目录能力不是帐户能力证明，`available` 必须来自当前实际路由的探测。没有 VIDEO capability 或视频 UI/API。
- N07 的 remediated technical evidence：Gate F `data/n07-e2e/20261003T085602Z/artifact.json` 已完成真实同目标 Bilibili overlap；Gate L `data/n07-tauri-installed/20261003T094443Z-d3cbdab83b474f488369456051f5a7b4/artifact.json` 已在 ordinary interactive Windows user context 完成 installed-app lifecycle、runtime/wheel/license/launcher provenance、清理和 secret scan。历史 Gate F `data/n07-e2e/20260926T100635Z/artifact.json` 和 Gate L `data/n07-tauri-installed/20260926T083309Z/artifact.json` 仅记录旧 GPL PyInstaller executable，不改写也不当作新运行时证据。重新验证 Gate F 时先准备 QR，再运行 `uv run python scripts/n07_e2e.py --media-crawler-overlap`；Gate L 必须使用新的测试 product identity 和 normal-user context。Engineering redistribution review 只覆盖当前 N07 定向下载/保留的精确 artifact 集合，不是法律意见或商业发布批准。它不把同一 Windows 用户下并发恶意进程当作 sandbox threat model。
- Research 问题是受限长度（最多 10,000 字符）的产品数据，不进入普通诊断日志。AI Workspace 现有单次 Agent 保留，另有最小持久 Research 创建/查询区；完整 N16 导航、AI-only 创建与报告流程尚未交付。
- Research 恢复只从已持久化 attempt、剩余总预算和已拥有任务继续。未知的中断模型结果会暂停并要求显式 resume；不自动重放，也不重新归属手动/历史任务。
- Installer 未签名，SmartScreen/reputation 和公开分发未完成；上游非商业用途许可约束仍需遵守。`COMMERCIAL_RELEASE_READY` 仍为 `NO`。
- 上游完整套件不是全绿，见 [分类基线](docs/UPSTREAM_TEST_BASELINE.md)；Sub-comments 尚未完成真实 smoke。
- Agent 内存状态、Gemini 签名续轮、同步工具取消和报告完整性限制见 SDD；JSON 整文档解析、Excel 仅元数据、无 watcher 及历史文件变更风险见 [Result Center](docs/RESULT_CENTER.md)。

## 接手流程

1. 执行 `git status --short --branch`、`git branch --show-current`、`git log -5 --oneline`，确认真实 HEAD 并识别用户未提交改动，保留它们。
2. 阅读当前实现边界、对应 Rxx/Nxx 和相关代码；审查中的旧行号仅作历史线索。
3. 按用户本轮范围推进，沿用 TaskService、Scheduler、Gateway、PlatformAdapter、ResultService 和 DesktopRuntime 边界。
4. 运行与改动匹配的验证，交付时更新当前状态。已通过的七平台、installer 和历史审计仅在相关改动或明确要求下重跑。

## N08 closeout / status freeze

首审 FAIL（2 个 P1、7 个阻断验收的 P2）后的整改已由第二次独立复审通过：R-N08-01 至 R-N08-09 全部 CLOSED，N08_REVIEW=PASS、N08_ACCEPTED=YES、V2_6_PASS=YES，Gates A–O 均 PASS。见 [N08 remediation and acceptance record](docs/N08_REMEDIATION.md)。复审确认本次整改未修改 N07 lifecycle、Selector 算法、runtime、installer、Tauri 启动或 Gate F/L harness，因此未重跑 Gate F/L。R-N08-10 保留为 P3、非阻塞 artifact provenance schema 债务；下一步可进行 N09 planning，但本次 freeze 不开始 N09。

## N09 first + second review remediation（awaiting independent re-review）

N09 已实现版本化 Evidence（SQLite schema v13：`evidence_versions` 不可变行 + `evidence_verifications` 当前 source observation + `evidence_datasets`）。首次独立审核（Codex）FAIL，7 项 findings 已按整改矩阵 [N09_FIRST_REVIEW_REMEDIATION.md](docs/N09_FIRST_REVIEW_REMEDIATION.md) 整改：

- R-N09-01 统一历史读取契约：Evidence-backed 的 preview/search/pagination/export/Analysis 一律从 immutable snapshot 投影；当前 raw source 只用于重算 fingerprint 与更新 verification；changed/missing 返回 snapshot A + 当前状态（绝不返回 mutation 后的 B）；source 缺失时 snapshot 仍可读。
- R-N09-02 统一 sanitizer（`contract.py`）：补齐 modelApiKey/api_key/X-API-Key/auth/sig/signature/refreshToken/proxyPassword 等（按 normalized 全词 part 判断，绝不 substring "key"，monkey/keyboard/keyCount 不受影响）；URL fragment 逐 key redact、无法安全解析时保守删除；header 文本（X-API-Key/Authorization/Cookie）清理；测试直接扫描 SQLite bytes/rows、Result API JSON、export 输出，sentinel 0 hits。
- R-N09-03 资源边界全部按 UTF-8 bytes 执行（record 32 KiB / snapshot 16 KiB / content 8 KiB / title 1 KiB / author 512 B / url 2 KiB / metric raw 256 B），bounded sanitizer 遍历中实时消费 MAX_DEPTH 16 / MAX_NODES 4096 / MAX_LIST_ITEMS 1024 / MAX_DICT_ITEMS 512 / MAX_STRING_BYTES / MAX_TOTAL_BYTES；9000 emoji（36 KiB）不再被 fingerprint，1000 层嵌套无 RecursionError，最终 `len(snapshot.encode("utf-8")) <= 16 KiB` 硬验证。
- R-N09-04 dataset capture 单事务原子提交：所有 version insert + dataset marker 同一 `BEGIN IMMEDIATE`；任一 record 失败（normalize 异常、task-owned JSONL 行 parse 失败、DB 失败）整体 ROLLBACK，无部分 verified rows；失败 marker 独立事务写入，Result Center 不受影响；并发 capture 由 UNIQUE + 单事务保护（测试覆盖双线程同 dataset）。
- R-N09-05 EvidenceVersion 插入后永不 UPDATE：captured datasetId/provenance/snapshot/hash/capture 状态全部冻结；当前 observation（status/lastVerifiedAt/current locators/error）在独立 `evidence_verifications` 表可 UPDATE；v11 → v12 forward migration + 幂等回填，fresh/v10/v11 → v12 均有迁移测试。
- R-N09-06 重复 platform ID 在 capture 层获得确定性唯一身份：首个 `xhs:contents:dup`，后续 `xhs:contents:dup~dup:<absoluteOrdinal>`；分页/restart/re-capture 稳定；Analysis SourceRef recordId 直接使用 Evidence logical identity，不再依赖临时 collision repair。（二次整改已整体替换为 digest + `#occ:` 结构性隔离模型，见下。）
- R-N09-07 pre-fix 复现绑定 N08 frozen baseline `4cccd86`：`scripts/r04_repro_baseline.py` 在 detached git worktree 内以 assertions 证实旧 failure modes（replacement 读 B/仍 available、reorder 静默、truncate 静默丢失、append 为合法基线）并生成 provenance artifact；`scripts/n09_e2e.py` 扩展 replacement/reorder/truncate/missing/append 全链检查（integrity + snapshot 内容 + Result 投影内容 + dataset status）+ SQLite bytes sentinel 扫描 + schema v12，28/28 checks、`automatedPass=true`。

### N09 second-review remediation

第二次独立复审（Codex）结果：N09_REVIEW = FAIL、V2_7_PASS_SUPPORTED = NO、N09_ACCEPTED = NO、R04_CLOSURE_SUPPORTED = NO、COMMERCIAL_RELEASE_READY = NO；旧 findings 5 项未闭（R-N09-01/02/03/04/06）并新增 3 项（R-N09-08 JSONL logical-record contract、R-N09-09 stale summary、R-N09-10 failed re-capture authority）。本轮按三个统一底层合同整改（见 [N09 second-review remediation](docs/N09_SECOND_REVIEW_REMEDIATION.md)）：

- **JSONL logical-record contract**：单一权威 parser `backend/jsonl_records.py`（logical ordinal 只对有效 dict record 递增、blank 不计、malformed 产生带 physical line 的 parse-failure），result count / range read / Evidence capture / verification / preview / pagination / search / export 全部共用，physical/logical 语义不再分裂；A+blank+B → 2 行、ordinals 0,1，无 raw fallback。
- **Dataset state authority**：`dataset_status()` 先读 authoritative dataset marker，不再由 verified rows 反推；failed re-capture 写 parse_error marker 后旧 snapshot 保留但 dataset 不假装 verified；每次 capture/verification 单事务写一个 dataset observation（marker + metadata + verification updates + dataset_id 限定的 truncation）。
- **Summary freshness（R-N09-09）**：marker 记录 source size/mtime_ns（schema v13），summary 返回前 stat 一次，metadata 变化才执行 task-owned range 的 targeted verification（碰到 range 末尾即停，不扫共享日文件，malformed tail 不解析）；missing 直接 missing；无 background watcher。
- **No raw fallback invariant（R-N09-01）**：Evidence-backed dataset 的 ordinal 缺 EvidenceVersion → 空 integrity record（content null），整个 dataset unverifiable，绝不投影 raw B；preview/search/pagination/export/Analysis 全覆盖。
- **Structured secret redaction（R-N09-02）**：敏感 key 的 value 整体替换 `***`（`auth=Bearer SECRET` → `auth=***`，覆盖 URL-encoded/header/fragment 变体）；sentinel 增加 `SECRET_BEARER_321`，SQLite/API/export/E2E artifact 0 hits。
- **Truly bounded traversal（R-N09-03）**：宽 dict 用 `itertools.islice` 边迭代边预算（instrumented 250k-key mapping 访问计数 == MAX_DICT_ITEMS），绝不先 materialize；巨大 string 单次 encode；final byte boundary 硬验证不变。
- **Identity 结构性隔离（R-N09-06）**：base logical identity = `platform:datasetType:<sha256(canonical JSON tuple)>`，evidenceId = `source:<digest>` / duplicate `source:<digest>#occ:<absoluteOrdinal>`；真实 ID `dup~dup:3` 与合成 duplicate 标记不可能碰撞；cross-engine 同源 identity 相同、provenance 分离；duplicate detection 由 persistent rows seed，re-capture/restart/pagination deterministic；Analysis 引用 evidenceId。
- **R04 E2E 再扩展**：`scripts/n09_e2e.py` 增加 blank JSONL、malformed rollback、failed re-capture、stale summary、no raw fallback、crafted duplicate、wide-dict instrumentation、spaced-Bearer sentinel，38/38 checks、`automatedPass=true`、sentinel 0 hits、schema v13。
- 回归记录属于第二轮的历史证据，不代表本次 v15 整改验收；R-N09-05/07 仅保留为 `FIX_IMPLEMENTED`，本轮 findings 全部 `FIX_IMPLEMENTED`。

文档见 [Evidence](docs/EVIDENCE.md)。这是第二轮的历史状态，已由下列 v15 N09-RF 整改状态取代；不得提前标记 N09 findings 为 CLOSED/PASS/ACCEPTED 或开始 N10。R-N08-10 仍 OPEN（P3、非阻塞）。

## N09-RF Evidence Architecture Refactor（awaiting independent re-review）

第三次独立复审（Codex）判定第二轮整改仍 FAIL（旧 findings R-N09-01/02/03/06/09/10 未闭，新增 R-N09-11/12/13/14），且根因不是独立 edge case 而是架构问题（Result Center 与 Evidence 双权威、marker 推断模式、raw fallback、读取与验证耦合、truncate-before-hash、多套 sanitizer、迁移权威分散）。N09-RF 按 [N09_EVIDENCE_ARCHITECTURE_REFACTOR.md](docs/N09_EVIDENCE_ARCHITECTURE_REFACTOR.md) 执行架构级重构，不再 patch symptom：

- **分类与 namespace（schema v15）**：`result_files.evidence_mode`（legacy/managed，不可逆）仍是 managed/legacy 的唯一权威；`ResultFile.id` / API `datasetId` 是 Evidence 的唯一 instance namespace，`task_id` / `dataset_type` 只作 provenance/filter。`evidence_versions` 使用 `UNIQUE(dataset_id, record_ordinal)`，datasets/captures 以 datasetId 唯一；同 task/type 的 native 与 engine-output 永不共享 Evidence。迁移只允许 exact legacy id 或唯一 candidate 绑定；歧义历史 quarantine，所有 live candidates 均为 `managed + unverifiable + EVIDENCE_MIGRATION_AMBIGUOUS`。
- **服务边界**：ResultDiscoveryService / RecordReaderRegistry / EvidenceCaptureService / EvidenceReadService / EvidenceVerificationService / LegacyResultReader；ResultService 退为 facade（lookup + mode dispatch）。EvidenceReadService 绝不打开 raw source；verification 绝不输出历史 payload。
- **JSONL byte-span 与 verification proof**：capture 记录 immutable `physical_line`/`source_byte_start`/`source_byte_end`；verification 用 `seek(byteStart)` + 精确 span 读取（append 不读 tail、重写 → changed、截断 → missing、span 无法 parse → parse_error）。size/mtime 只提示 freshness，stat 相等从不证明 `verified`；任何 `verified` summary 都必须完成 bounded content verification，无 span 的迁移行诚实 `verification_required`。
- **身份四层分离（EvidenceIdentityService）**：FULL ID 绝不 truncate、trim、strip 或 normalize 后再 hash；`A`、` A`、`A `、`\tA\n` 与非规范化 Unicode 都是不同输入。SourceIdentity = SHA256(full ID)；OccurrenceIdentity = SHA256(source, captureId, ordinal)，evidenceId = `occ:<hex>` —— `#occ:`/`~dup:` 字符串 suffix 删除，crafted ID 不可能碰撞；跨引擎 SourceIdentity 相同、occurrence 各自独立。
- **唯一安全边界**：SafeSerializer 对 Mapping/Sequence 只做 budget + 一次探测，对巨大 string 仅处理 bounded UTF-8 prefix；StructuredRedactor 采用 exact semantic key 分类、malformed URL fail-closed placeholder、escaped quoted value 与 folded header 逐值脱敏。AnalysisService 的 `_compact` 第二套递归 policy 删除；secret 不得进入 SQLite、API、export、analysis 或 E2E artifact。
- **迁移权威**：DatabaseSchemaManager 唯一执行 DDL/backfill/`PRAGMA user_version`；Repository 纯 CRUD；应用启动先 migrate。fresh/v10/v11/v12/v13/v14 → v15 的归属歧义一律 fail closed，不能猜测或 raw fallback。
- **验证范围**：v15 E2E artifact 必须覆盖同 task/type native + engine-output 隔离、ambiguity migration fail-closed、same-size/restored-mtime mutation、exact source-ID whitespace、malformed URL/escaped quote/folded header secret 零持久化、sequence/large-string work bounds 和 frontend status contract。历史 v14 回归记录不构成 v15 通过结论。

本节记录此前架构整改；当前状态由以下 RF-FINAL 交付更新。N09/R04 仍待独立复审，R07 仍 OPEN（byte-span verification 减少部分扫描，但 N18 才正式关闭 performance debt）。R-N08-10 仍 OPEN（P3、非阻塞）。

## N09-RF final blocker remediation（2026-10-11，待独立复审）

审核起点为 `38bae1eefc38d351b1ea13ebe628a2812c0e44d6`，本轮本地追踪为 RF-FINAL-01–07。原审核曾重复使用 R-N09-15～21，未猜测或重写其编号映射；旧审核目录、artifact 和历史记录保留。详见 [最终整改报告](docs/N09_RF_FINAL_BLOCKER_REMEDIATION.md)。

- Manifest：managed records 与 summary 共用 validator，检查正式 capture/status/schema、ResultFile scope、count/range/unique ordinals/version 与 snapshot provenance；矛盾为 `EVIDENCE_METADATA_CORRUPT + unverifiable`。仅证明归属的历史 snapshot 保守可读，绝不 false verified 或 raw fallback。该一致性检查不是恶意数据库全量重写的密码学保护。
- Locator：Result/Capture/Verification 持久化 opaque parent digest + safe leaf；credential-like filename 保存不可解析 blocked locator并返回 `EVIDENCE_LOCATOR_UNSAFE`。重启仅在既有可信目录中 resolve，仍执行 containment/reparse 检查；旧 v15 字段幂等修复。Settings 清理只在已知平台布局 resolve，无法证明定位就保留文件，不扩张删除权。
- Redaction / identity / engine bounds：精确 `my_token` 整值 SSE 脱敏且 benign keys 保留；完整 identity 按 4096 字符增量 UTF-8 编码，原 canonical domain 不变；外部 metadata 仅一次 finite SafeSerializer，超限在写入前沿 `ENGINE_OUTPUT_ERROR` 拒绝，正常完整 metadata 保持可 capture。
- 历史迁移：固定 commit 的 `git show` 加载真实 v10–v14 source/DDL、代表性旧行；验证 exact/unique、ambiguous/orphan quarantine、immutable history、失败 rollback 与幂等重启。v10 不补造当时不存在的 Evidence。
- 测试合同：旧 task/type singleton 测试迁移至显式 ResultFile.id；missing-ID 格式断言改为正式身份不变量；schema/summary 采用真实历史迁移和 owned-span 内容依据；保留 SSE `my_token` 防泄漏断言。没有通过 skip/xfail 或恢复错误生产 API 隐藏失败。

N07/N08 影响仅为外部 metadata writer 的有界投影与超限拒绝；lifecycle、Selector、runtime、installer、Research allowlist 和 UI 未修改。真实平台 Gate F 与 installed-app Gate L 本轮未重跑，metadata SQLite/Service/API/E2E 不是这些真实 Gate 的替代验收。完整 `cargo test --manifest-path desktop/src-tauri/Cargo.toml` 返回 0，5 library tests / 0 main tests / 0 doctests；本轮未复现审核中的 OUT_DIR 问题，未禁用 doctest或修改冻结 Tauri 配置。

```text
N09_IMPLEMENTATION=REMEDIATED_PENDING_REVIEW
N09_REVIEW=PENDING_REVIEW
V2_7_PASS=NO
N09_STATUS=N09_RF_FINAL_REMEDIATION_PENDING_INDEPENDENT_REVIEW
R04=REFACTORED_PENDING_INDEPENDENT_REVIEW
COMMERCIAL_RELEASE_READY=NO
NEXT_ALLOWED_WORK=N09-RF independent review
```

## 最近验证

### RF-FINAL 当前验证（2026-10-11，完整门禁结果由最终报告记录）

| 验证 | 已执行结果 |
| --- | --- |
| RF-FINAL 对抗 E2E | `scripts/n09_rf_final_e2e.py` 36/36 checks、automatedPass=true；manifest/snapshot/hash/deep-JSON/count/span fault、同类型隔离、locator语法及重启/WAL边界、SSE、identity和engine bounds；所有最终surface sentinel 0 hits。 |
| 真实历史 migration-only | v10/v11/v12/v13/v14 → v15 全绿；历史 source commit/hash、row preservation、quarantine、rollback和幂等结果由 `migration-artifact.json` 可复核。 |
| Frontend | 91 tests passed；production build exit 0。 |
| Rust | 完整 cargo check / cargo test exit 0；5 library tests，0 main / 0 doctests，无测试禁用。 |
| Root / packaging lock | 两项 `uv lock --check` 绿。 |
| Python full / focused / compileall / diff / 新旧 N09 E2E | Python 611passed/4既有skip/0failed/0errors；focused269passed；compileall/diff exit0；新旧E2E及完整复現与artifact索引见 [整改报告](docs/N09_RF_FINAL_BLOCKER_REMEDIATION.md)。 |

### Historical N09-RF v14 verification（2026-10-07; superseded by v15 remediation, not a current acceptance claim）

| 验证 | 结果 |
| --- | --- |
| Python full | **611 passed / 4 skipped**（`--basetemp` 隔离跑；research 套件在无背景负载下 4/4 全绿，3 秒 wait 窗口对机器负载敏感，非本改动回归——基线 674fef8 对照 3/3 通过但本树 2 次失败均与并行 full suite 负载重合） |
| Focused evidence/identity/serializer/security | test_evidence + test_evidence_remediation + test_n09_second_remediation + test_evidence_invariants（54 项）+ test_contract + test_analysis_service + test_results 全绿 |
| N09-RF architecture E2E | `scripts/n09_refactor_e2e.py` automatedPass=true，21 checks + architectureInvariants 全 true，sentinel 0 hits，schema v14 |
| N09 legacy regression E2E | `scripts/n09_e2e.py` 38/38 checks、automatedPass=true、sentinel 0 hits（更新至新身份/byte-span 契约） |
| compileall / locks / diff check | backend+tests+scripts 全绿；根与 packaging `uv.lock --check` 绿；`git diff --check` 绿（仅 LF/CRLF warning） |
| Frontend | `npm test` 86/86；`npm run build` 绿（首次全量并行负载下 2 个 5s 超时 flake，单独与无负载重跑全绿） |
| Rust | `cargo check` 绿；`cargo test` 5/5 |
| 对抗性探针 | Probe A managed+marker 删除→snapshot A；B repo 故障→EvidenceUnavailable；C `auth=Bearer SECRET}`→SQLite/export 0 hits；D 250k custom Mapping→513 polls（budget+probe）；E 10k 前缀 A/B→不同 SourceIdentity；F 100k malformed tail→2 span reads、verified |

Commits：`ecb8237`（backend 重构 + 回归套件）、`3d23f85`（不变量测试 + 架构 E2E）、`98a8e6e`（文档）。已推送 origin/main。reviewer temp 目录（.codex-n08-* / .codex-n09-*）保留未动。

以下是旧 executable N07 closeout 的历史验证记录（2026-09-27）；它们不覆盖本次 wheel/runtime remediation。

| 验证 | 结果 |
| --- | --- |
| Python full | 433 passed，4 skipped，1 warning |
| compileall / `git diff --check` | GREEN |
| 根目录及 packaging lock check | GREEN；packaging 无新增依赖 |
| strict upstream source verification | GREEN；`30a77952d7e195a3adf5a38bd52f2a737dea1028a76d8e88f3964bc26caabc26` |
| Frontend test / build | 44 passed / GREEN |
| Rust `cargo check` / `cargo test` | GREEN；5 tests passed |
| Gate F / Gate L | 历史 GREEN；只覆盖 rejected executable runtime |
| Focused engine / result / runtime / packaged-sidecar | 42 passed，1 skipped |
| Scoped P0 / P1 review | 0 / 0；Gate L provenance caveat is P2 |
| ENGINEERING_REDISTRIBUTION_REVIEW | Historical executable review BLOCKED；旧 runtime 结论不迁移到最终 wheel/runtime |
| N08 full regression（2026-10-03） | Python 434 passed / 4 skipped / 1 warning；Frontend 61/61 passed；Frontend build PASS；Rust cargo check PASS；Rust cargo test 5 passed；compileall PASS；root 与 packaging `uv.lock` PASS；`git diff --check` PASS（仅 LF/CRLF warning） |

### N08 remediation verification and independent acceptance（2026-10-05）

| 验证 | 结果 |
| --- | --- |
| Python full | 447 passed / 4 skipped / 1 existing TestClient deprecation warning；首次默认临时目录 cleanup 权限失败，fresh `--basetemp` 完整重跑 exit 0 |
| Frontend test / build | 86 passed / production build PASS；既有大 chunk 提示 |
| Rust / compileall / locks | cargo check PASS；cargo test 5 passed；compileall、root/packaging lock PASS |
| N08 integration | 目标 artifact 与当前 HEAD 独立重跑均为 21/21 checks true、automatedPass=true，临时 DB 已清理；合成外部 adapters，不代表真实平台/provider 或 installed-app 验收。R-N08-10 记录 artifact schema 缺少 commit/command/platform/timestamps 的 P3 provenance debt |
| Focused / matrix / diff | Research/Engine/API 41 passed；Engine UI 17、Research UI 12、Http/Mock 28 passed；[完整整改报告](docs/N08_REMEDIATION.md)；diff check PASS |
| Acceptance | N08_IMPLEMENTATION=COMPLETE；N08_REVIEW=PASS；N08_ACCEPTED=YES；V2_6_PASS=YES；Gates A–O PASS；下一步可进行 N09 planning，不在本次 closeout 开始 |

### Remediated N07 technical evidence（2026-10-03）

| 验证 | 结果 |
| --- | --- |
| Base lifecycle E2E | `data/n07-e2e/20260927T102957Z/artifact.json`：`automatedPass=true`；安装、rollback、update、partial cancellation、uninstall 和 core isolation 通过 |
| Gate F real overlap | `data/n07-e2e/20261003T085602Z/artifact.json`：`automatedPass=true`、`realOverlapPass=true`；同一 `BV13x41117TL` 的 yt-dlp / packaged MediaCrawler 均完成且 `aid=8903802` |
| Gate L installed Tauri | `data/n07-tauri-installed/20261003T094443Z-d3cbdab83b474f488369456051f5a7b4/artifact.json`：`automatedPass=true`、`cleanShutdown=true`；normal-user installed lifecycle、restart、uninstall、cleanup 和 secret scan 通过 |
| Final full regression | 用户在最终 wheel/runtime 工作树重新执行：Python 433 passed / 4 skipped / 1 warning；Frontend 44/44 passed；Frontend production build PASS；Rust cargo check PASS；Rust cargo test 5 passed；compileall PASS；root 与 packaging `uv.lock` PASS；`git diff --check` PASS（仅 LF/CRLF warning） |
| strict upstream verification | `scripts/build_backend_sidecar.ps1 -VerifyOnly` PASS；approved upstream digest `30a77952d7e195a3adf5a38bd52f2a737dea1028a76d8e88f3964bc26caabc26` |
| ENGINEERING_REDISTRIBUTION_REVIEW | PASS；精确 N07 artifact set 为 yt-dlp PyPI wheel + CPython Embedded runtime，license files/notices retained；不是法律意见或商业发布批准 |

AI-7 安全加固与模型可见工具契约修复的历史记录见 V1 快照和 Git；不在本文累积各阶段测试数字。N04 的本地门禁关闭 R08/R16 的模型契约范围，但不证明真实服务商、真实平台或 clean-install AI 流程。

## 验证命令

以下命令均从产品仓库根目录执行，按改动范围选用：

```powershell
uv run pytest -q
uv run pytest tests/test_model_adapter.py tests/test_model_capabilities.py tests/test_agent_runtime.py tests/test_tool_registry.py tests/test_analysis_service.py -q
uv run python -m compileall -q backend tests scripts
uv lock --check
uv lock --project packaging --check
git diff --check

npm --prefix desktop test
npm --prefix desktop run build
cargo check --manifest-path desktop/src-tauri/Cargo.toml
cargo test --manifest-path desktop/src-tauri/Cargo.toml

uv run python scripts/n09_rf_final_e2e.py --artifact .codex-n09-rf-final-e2e-20261011/artifact-final.json
uv run python scripts/n09_refactor_e2e.py --migration-only
uv run python scripts/n09_refactor_e2e.py
uv run python scripts/n09_e2e.py
```

启动和 installer 命令见 [README](README.md)。上游补丁 hash、重放与测试入口见 [UPSTREAM_PATCHES](docs/UPSTREAM_PATCHES.md)，不因文档整理修改上游或运行真实采集。
