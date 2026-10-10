**MediaCrawler Desktop 深度审查与改进方案**

**阅读提示**：前半部分为原始深度审查；后半部分是新增的 V2 产品需求方案。后续执行以 [V2 具体执行表](#v2-execution-table) 为准，原问题的历史状态保留。

审查日期：2026-09-12 至 2026-09-13。审查对象：[MediaCrawler-Desktop](../)，包括当前工作区尚未提交的 AI-7 改动，以及必要的相邻 MediaCrawler 引擎契约。Git HEAD 为 5ad3a74；本报告针对工作区内容，不代表该提交本身的状态。

先读了 [SDD](../SDD.md)、[HANDOFF](../HANDOFF.md)、[README](../README.md)，再审查后端、桌面前端、Rust sidecar、测试、结果契约与打包脚本。本次交付为审查和方案，未修改产品代码、原有设计文档或上游引擎。

**总体判断**

这个项目已经具备可保留的本地产品骨架：平台注册表、任务状态机、受控子进程、Result Center、模型适配器和统一桌面 API 边界都有明确职责。继续沿着这套模块化单体架构演进是合理选择。

目前最需要补齐的是三个闭环：不同入口执行同一套业务规则；历史结果始终能证明属于原任务；报告中的结论、限制和来源能完整交付到用户。现有测试通过，并不能覆盖本次发现的这些跨模块问题。建议先修数据删除、导出路径、AI 代理设置和调度可靠性，再完成可信报告与用户流程，随后优化大数据性能。

| 维度 | 当前基础 | 主要缺口 | 建议方向 |
| --- | --- | --- | --- |
| 架构 | TaskService / Scheduler / Gateway / Registry 分层清楚 | 默认设置、账号互斥留在 HTTP 层，AI 入口行为不同；快照异常可终止调度器 | 把业务不变量收回服务层；SQLite 为状态权威；调度器可诊断、可恢复 |
| 安全 | loopback、Bearer、CSP、Credential Manager、递归脱敏、平台工具白名单 | 清理范围超出应用所有权；导出 junction 可越界；流式脱敏存在跨片段缺口 | 统一文件所有权与 canonical 校验；对流式数据做跨片段处理 |
| 使用 | 采集、账号、结果、模型设置都有页面 | AI 切页丢运行上下文；导出后找不到文件；断线和重复提交处理不完整 | 让用户看得到进度、找得到产物、理解失败并安全恢复 |
| 效率 | 单采集进程控制资源，JSONL 可逐行读取 | 分页仍全量扫描；同步 I/O 阻塞控制面；AI 重复发送原始正文与完整分析对象 | 先减少无效扫描和重复序列化，再基于测量增加索引、连接复用 |
| 信息可用性 | 有统一字段与 SourceRef、分析条数限制 | 最终文本脱离结构化报告；截断和采样限制会丢；评论关系、指标类型不足 | 建立可核验的报告产物和数据质量说明，计算与解释分工 |

**审查证据与边界**

本次实际执行结果如下；前端测试和构建由并行审查完成。

| 验证 | 结果 |
| --- | --- |
| uv run pytest -q | 321 passed / 4 skipped / 1 warning，22.91 秒 |
| Desktop npm test | 40 passed，4 个测试文件 |
| Desktop npm run build | 通过；主 JS 1,210.56 kB，gzip 386.88 kB，有大于 500 kB 的构建警告 |
| cargo test --manifest-path desktop/src-tauri/Cargo.toml | 5 项通过；存在 linker message warning |
| 根目录与 packaging 的 uv lock --check | 均通过 |
| git diff --check | 通过；另有 Windows 换行转换提示 |
| 额外局部验证 | 临时目录、合成记录、fake engine/model、MockTransport；结果见下文 |
| 真实模型、真实平台 Agent E2E、全新 Windows 安装 AI 验收 | 本次未执行；交接文档中的这些验收仍未完成 |

没有读取用户真实 API Key 或采集内容来验证问题，没有调用真实模型或真实平台。既有 Windows 凭据测试使用临时测试 target 并自行清理。上游完整套件的 31 failed / 85 passed / 8 skipped 是 [历史基线](../docs/UPSTREAM_TEST_BASELINE.md)，本次没有重跑，也不将其宣称为全绿。

下面的“已复现”表示实际用隔离输入触发；“静态确认”表示执行路径在代码中可直接确认，但未增加动态验收；“设计建议”表示产品演进方向。P1 表示建议在下一轮实际使用或发布前修复，P2 表示随后优先改进。相同等级内部仍有先后顺序。

**改进事项总表**

| 编号 | 优先级 | 问题 | 证据类型 |
| --- | --- | --- | --- |
| R01 | P1 | 清理数据会删除自选根目录中应用未创建的同名平台目录 | CLOSED — V2-R1 revalidated（V2-0 结论曾撤销） |
| R02 | P1 | exports junction 可使导出写到可信根外 | CLOSED — V2-R1 revalidated（V2-0 结论曾撤销） |
| R03 | P1 | AI 创建任务未应用全局代理等设置，账号 busy 规则也不一致 | CLOSED — V2-0 |
| R04 | P1 | 原路径文件替换后，历史任务仍读取新内容并显示可用 | 已复现（pre-fix repro 绑定 N08 frozen baseline 4cccd86，worktree 隔离 + assertions）；N09-RF v15 remediation is `FIX_IMPLEMENTED` and `REFACTORED_PENDING_INDEPENDENT_REVIEW`; it is not independently accepted. |
| R05 | P1 | 快照写失败可终止唯一调度 worker，后续任务持续排队 | CLOSED — V2-R1 revalidated（V2-0 结论曾撤销） |
| R06 | P1 | 已校验的来源与报告未作为权威产物交付到最终界面 | 静态确认，部分契约已复现 |
| R07 | P2 | 预览、导出和结果捕获同步阻塞控制面，分页扫描完整数据 | 已测量 |
| R08 | P2 | 模型因长度限制中断，Agent 仍返回 completed | CLOSED — N04 本地模型契约门禁（2026-09-16） |
| R09 | P2 | AI 路由卸载即丢失输入、运行状态与结果 | 静态确认 |
| R10 | P2 | 分析静默截断正文，采样限制不保证进入报告 | 已复现 |
| R11 | P2 | AI 查询载荷重复、超限后数据全丢、报告参数过重、错误码被吞并 | 已复现及静态确认 |
| R12 | P2 | 导出成功提示和打开目录动作未形成完整流程 | 静态确认 |
| R13 | P2 | 开发模式设置结果目录后，采集写入位置与索引位置可能分离 | CLOSED — N06 统一 Gateway 输出参数并以开发/打包 command-spec 回归 |
| R14 | P2 | 新建任务缺少提交期间保护 | 静态确认 |
| R15 | P2 | WebSocket 重连次数累计耗尽后静默停止恢复 | 静态确认 |
| R16 | P2，接入流式 UI 前修复 | API Key 跨 SSE 片段时可绕过逐片段精确脱敏 | CLOSED — N04 本地模型契约门禁（2026-09-16） |

**V2-0 Review Debt Ledger**

| 编号 | 状态 | planned close stage | verification |
| --- | --- | --- | --- |
| R01 | CLOSED — V2-R1 revalidated | N01 | V2-0 初判 CLOSED 后重开；`tests/test_settings.py` 覆盖 pre-existing collision 不认领、owner/root-ID、marker replacement、parent/root substitution 与 clear preservation |
| R02 | CLOSED — V2-R1 revalidated | N01 | V2-0 初判 CLOSED 后重开；`tests/test_results.py`、`tests/test_tasks.py`、`tests/test_runtime.py` 覆盖 root/task/log/export/account/package reparse 边界 |
| R03 | CLOSED — V2-0 | N02 | `tests/test_tool_registry.py` 比较 HTTP / ToolRegistry / direct TaskService effective config，并覆盖 account busy 一致拒绝 |
| R04 | REFACTORED_PENDING_INDEPENDENT_REVIEW | N09-RF Evidence Architecture | `FIX_IMPLEMENTED` only: v15 scopes Evidence by ResultFile/datasetId, quarantines ambiguous migration history, requires bounded content proof for `verified`, preserves exact source-ID input, and uses the single bounded/redacting projection boundary. The E2E artifact covers isolation, ambiguity, restored-mtime mutation, secret persistence, work bounds, and the frontend status contract. Independent re-review remains required. |
| R05 | CLOSED — V2-R1 revalidated | N02 | V2-0 初判 CLOSED 后重开；`tests/test_tasks.py` 覆盖 queue/read/write、post-launch、wait、snapshot/log/result capture fault、health 与无重复启动 |
| R06 | OPEN | N15 Sourced Report Delivery | Not fixed in V2-0 |
| R07 | OPEN | N18 Performance Baseline | Not fixed in V2-0 |
| R08 | CLOSED — N04 | N04 Model finish reason/resource budget | Original reproduction retained below; normalized `TRUNCATED` is `incomplete`, never completed or replayed; full local gate passed |
| R09 | OPEN | N16 Research UI state | Not fixed in V2-0 |
| R10 | OPEN | N15 Report limitations | Not fixed in V2-0 |
| R11 | OPEN | N10/N15 analysis payload/report contract | Not fixed in V2-0 |
| R12 | OPEN | N15 export/report flow | Not fixed in V2-0 |
| R13 | CLOSED — N06 | N06 engine/output consistency | Gateway 在 dev/release 都传入配置的 product-owned result root；legacy rows 保留无引擎 provenance |
| R14 | OPEN | N16 AI-only create/idempotency | Not fixed in V2-0 |
| R15 | OPEN | N16 UI recovery | Not fixed in V2-0 |
| R16 | CLOSED — N04 | N04 streaming redaction boundary | Original MockTransport reproduction retained below; cross-SSE configured-secret regression and full local gate passed |

**V2-R1 回归修复与重新验收（2026-09-15）**

R01、R02、R05 的历史顺序均为：原始问题 → V2-0 初次标记 CLOSED → 后续审查重新打开 → 在旧实现上先复现并加入回归 → 修复 → 完整门禁重新验证。R01 改为只信任应用刚创建、marker/rootId 与 SQLite 登记一致的根；R02 将 raw root/reparse 检查扩展到任务快照、日志、导出、删除、账号 profile 与 packaged writable root；R05 让所有调度权威 SQLite 读写故障进入可见 `degraded`，保留已启动 run 的安全所有权并阻止自动重复启动。

**N09-RF v15 remediation status (2026-10-09).** The earlier v14 narrative is historical. Evidence instance identity is the exact `ResultFile.id` / API `datasetId`; task/type are filters and provenance only. Ambiguous v10-v14 ownership remains quarantined and live candidates fail closed as `managed + unverifiable + EVIDENCE_MIGRATION_AMBIGUOUS`. Equal size/mtime never proves `verified`; bounded content verification does. Exact source-ID whitespace/Unicode is hash input; SafeSerializer bounds actual work; the redactor prevents malformed URL, escaped-quote and folded-header secret persistence; the Desktop contract renders unknown status or mode as a warning and enables export only for known status/mode with no evidence metadata error. All N09-RF findings are `FIX_IMPLEMENTED`, not independently accepted:

```text
N09_IMPLEMENTATION=ARCHITECTURE_REFACTORED_PENDING_REVIEW
N09_REVIEW=PENDING_REVIEW
V2_7_PASS=NO
N09_STATUS=N09_RF_REMEDIATED_PENDING_INDEPENDENT_REVIEW
R04=REFACTORED_PENDING_INDEPENDENT_REVIEW
COMMERCIAL_RELEASE_READY=NO
NEXT_ALLOWED_WORK=N09-RF independent re-review
```

N10 is not part of this remediation.

N03 的历史顺序为：初始 PASS → 后续审查撤销 → 先复现 UI fallback 未传 ID 和 connection-test/Agent 选不同候选 → 修复 → 重新验证。工作区现在把显示的 usable default/fallback `connectionId` 显式发送；连接测试和 Agent 共享 `TOOL_AGENT` Router，成功 fallback 被记为优先路由。Settings 的 save/apply 失败会恢复 SQLite/运行时/新 root，默认连接创建和更新在失败时保持旧默认并补偿新 profile；补偿不完整返回明确错误，绝不报告成功。

**N04 实现状态（2026-09-16；本地契约门禁已完成）**

N04 以一个公共能力枚举收敛 `TEXT`、`TOOL_CALLING`、`STRUCTURED_OUTPUT`、`VISION` 和 `AUDIO_INPUT`。目录预设保存的是版本化声明；连接响应保存的是当前实际路由、catalog 版本和逐能力的内存验证快照，只有固定探测成功才显示 `available`。探测最多五个 32-token 的无副作用请求：工具仅要求一个声明而绝不执行，图像/音频仅为微小内部字节。它不读取用户文件、不新增公开上传接口，也不包含 VIDEO、视频抽帧、字幕、时间轴证据或视频研究流程。

Adapter 对普通响应、SSE event/总流、内部媒体、结构化载荷和工具参数施加边界；流式脱敏在片段拼接前工作，并且只有干净 EOF、`COMPLETE` 或 `TOOL_CALL` 才刷新尾部。结束原因归一化后，`TRUNCATED` 由 Agent 返回 `incomplete` / `AGENT_MODEL_TRUNCATED` / `MODEL_OUTPUT_TRUNCATED`；不自动续写，也不重放已执行工具。最终本地门禁为 Python **417 passed，4 skipped**、Desktop **42 passed** 且 build green、`compileall`、根目录与 packaging lock check、`git diff --check`、`cargo check` 与 `cargo test` 全部 green；packaging 没有新增依赖。由此 R08/R16 在 N04 本地模型契约范围内 CLOSED。REAL MODEL / 平台 Agent E2E 仍为 NOT_RUN，不能以这些 mock/local 门禁代替；视频、媒体工作流和安装验收同样未关闭。

**R01 · 清理目录需要验证“应用所有权”**

[settings.py:382](../backend/settings.py#L382) 枚举所有平台注册目录，再在 [第 410 行](../backend/settings.py#L410) 无条件把这些目录加入删除集合。即使没有任务和结果索引，可信根下的同名目录也会被递归删除。路径确实位于可信根内，只能证明位置合法，不能证明其中内容属于应用。

复现：在临时 user-documents 根预先放入 xhs/manual-research.txt；把该根设为结果目录；没有创建任何任务；调用清理后返回 tasks=0、paths=1，原有文件被删除。界面文案说删除任务历史、日志、导出和采集结果，成功提示还会说“已清除 0 个任务及其数据”，没有表达会删除用户既有资料。[界面证据](../desktop/src/pages.tsx#L525)

建议：用户选择的目录作为父目录，在其中创建带应用所有权标记的专属子目录。删除权只授予应用创建并登记的目录；历史根与导入目录默认只读。旧版未能证明所有权的内容保留。清理先产生明确清单，界面显示任务数、文件数和范围，再执行当前已有的确认流程。

验收：零任务时保留既有同名目录；删除真实应用目录；覆盖历史根、混合内容、junction、目录替换和中途失败场景。应同时验证“该删的删掉”和“用户的文件完整保留”。

**R02 · 导出目录自身缺少 canonical 校验**

[result_service.py:255](../backend/result_service.py#L255) 先 resolve 任务目录，再拼接 exports。后续 is_relative_to 比较的是未解析 exports 的路径，无法发现 exports 本身指向根外的 Windows junction。

复现：建立正常临时任务和结果，将其 exports 设为指向另一个临时目录的 junction，再调用真实 export 方法。导出成功，返回路径看起来仍在任务目录内，文件实际写到了可信根外。这个问题需要本地文件系统被改变这一前提，不是已证实的匿名远程任意写。

建议：对完整导出目录及其既有父链做 canonical 和 reparse point 检查，确保属于精确任务目录的导出区域；创建目录后、写临时文件前、最终替换前再次确认。若要防范并发恶意路径替换，需进一步使用 Windows 文件句柄身份校验，单次 resolve 无法消除竞态。

验收：正常导出通过；exports junction、任务祖先 junction、创建后替换均安全失败；根外没有新文件或覆盖。预览、导出、打开目录和删除共用同一套小型路径规则，减少各自实现产生的差异。

**R03 · 任务规则应收回 TaskService**

HTTP 创建入口在 [api.py:614](../backend/api.py#L614) 调用 settings.apply_task_defaults，手动启动在 [第 627 行](../backend/api.py#L627) 检查账号 busy。AI 工具直接构造 CrawlerRequest 并调用 TaskService，没有经过这些规则。[工具入口](../backend/tool_registry.py#L285) [默认规则](../backend/settings.py#L457)

复现：全局设置为手动代理、existing browser、默认 42 条、默认开启评论。HTTP 入口得到上述配置；AI platform_search 得到 3 条、comments=false、managed browser、proxy=none。评论值在工具 schema 中有显式默认，这一点需要产品定义；代理和浏览器设置的差异则会让同一应用的两种采集入口表现不同。设置账号 busy 后，HTTP start 返回 ACCOUNT_BUSY，AI 工具仍返回 queued，随后任务可能因引擎占用变为 CRAWLER_START_FAILED。

建议：由 TaskService 在创建前统一解析“未提供字段”和最终配置，在启动/调度时统一处理账号与采集互斥。API 和 ToolRegistry 只翻译输入；代理、目录、平台能力等约束对所有入口一致。工具可覆盖哪些业务偏好应明确表达，未提供的参数保留 unset 语义。账号占用应按统一契约拒绝或等待，而不是先排队成功再变成通用启动错误。

验收：同一逻辑请求经 HTTP、AI、直接服务调用产生相同有效配置；手动代理不被静默降级为直连；账号操作与采集互斥；错误码能说明占用原因。

**R04 · 路径和行号不足以长期证明结果归属**

Result Center 以共享日文件的 start_record / record_count 表示任务范围。[读取实现](../backend/result_service.py#L279) 当前 [校验](../backend/result_service.py#L219) 主要检查文件存在和可信路径，没有检查原任务所引用的内容是否已被替换。

复现：任务 A 索引的某一行原为内容 A；在同一路径将文件替换为内容 B；读取任务 A 返回 B，状态仍为 available。归属校验在数据库层通过，却不能保证内容仍是原来采集所得。人工改写、外部程序覆盖或格式重写都可能触发。后续报告引用 taskId / datasetId 也无法补回这一证据缺口。

建议：短期给已归属范围增加内容指纹和文件身份，识别覆盖、截断和重排并标记 changed/unverifiable。共享文件正常追加时应允许读取原范围，不能仅比较整文件哈希或 mtime 就误判。长期优先让新任务写入各自目录；如果需要脱敏快照或不可变数据副本，由 ResultService 创建并管理，不由 AI 读取任意文件。该方案会改变当前共享文件契约，应先更新 SDD 与迁移规则。

验收：覆盖、重排、截断被检测；同日追加不影响旧任务；报告引用对应固定内容版本；遇到无法验证的历史数据时清楚显示限制。

**N09 实现（2026-10-05）**：按上述方向在 schema v11 交付版本化 Evidence——canonical SHA-256 指纹（非整文件 hash、非 mtime/size）、不可变 EvidenceVersion snapshot、幂等 capture、verified/changed/missing/unverifiable/parse_error/legacy_unverifiable 状态、跨引擎 provenance 全保留、legacy 数据诚实标记 unverifiable。Analysis SourceRef 增加 evidenceId/evidenceVersionId/integrityStatus 可选字段（N15 引用基础）。**首审整改（2026-10-05，R-N09-01…07）**：schema v12 将当前 source observation 拆入独立 `evidence_verifications` 表（EvidenceVersion 插入后永不 UPDATE）；统一历史读取契约——preview/search/pagination/export/Analysis 一律从 snapshot 投影、当前 source 只做完整性验证（changed/missing 时仍返回 snapshot A，绝不返回 mutation 后的 B）；dataset capture 改为单事务原子提交（任一 record 失败整体 rollback，无部分 verified rows）；统一 sanitizer 补齐 modelApiKey/X-API-Key/auth/sig/fragment/header 文本（敏感键按 normalized 全词 part 判断，绝不 substring "key"）；所有公开限制改为 UTF-8 bytes 并在遍历中实时消费预算（MAX_DEPTH 16/MAX_NODES 4096/MAX_LIST_ITEMS 1024/MAX_DICT_ITEMS 512，snapshot 16 KiB 硬验证，9000 emoji=36 KiB 不再被 fingerprint）；重复 platform ID 在 capture 层获得 `~dup:<absoluteOrdinal>` 确定性唯一身份（分页/restart/re-capture 稳定），Analysis 直接引用 Evidence identity；pre-fix 复现绑定 N08 frozen baseline `4cccd86`（detached worktree + assertions + provenance artifact），N09 E2E 补齐 truncate/missing 用例与 SQLite bytes sentinel 扫描。回归：`tests/test_evidence.py` + `tests/test_evidence_remediation.py` + `tests/test_contract.py` 新增长链测试（preview/search/export/analysis=snapshot、missing snapshot read、原子性 rollback×3、不可变 provenance、并发 capture、v10/v11→v12 迁移、emoji/deep/wide bounds、sentinel 0 hits）。详见 [Evidence](EVIDENCE.md) 与 [整改矩阵](N09_FIRST_REVIEW_REMEDIATION.md)。R04 = FIX_IMPLEMENTED_PENDING_REVIEW，等待 Codex 独立复审后才可 CLOSED。**二轮整改（2026-10-07，R-N09-01/02/03/04/06 + 新增 R-N09-08/09/10）**：统一三个底层合同——共享 JSONL logical-record contract（单一权威 parser `backend/jsonl_records.py`：logical ordinal 只对有效 dict record 递增、blank 不计、malformed 产生带 physical line 的 parse-failure；result count/range read/capture/verification/preview/pagination/search/export 全部共用，physical/logical 语义不再分裂）；Evidence-backed dataset authority contract（`dataset_status()` marker-first，failed re-capture 写 parse_error marker 后旧 verified rows 不掩盖、旧 snapshot 保留可读；summary 以 marker 里的 source size/mtime 做 cheap invalidation + targeted owned-range verification，不 stale verified、不整文件扫描、无 background watcher；Evidence-backed ordinal 缺 EvidenceVersion → 空 integrity record + dataset unverifiable，绝不回退 raw source）；bounded sanitizer/redaction contract（宽 dict `islice` 边迭代边预算，instrumented 250k-key 访问计数 == MAX_DICT_ITEMS；巨大 string 单次 encode；敏感 key 的 value 整体 redact——`auth=Bearer SECRET` → `auth=***`，sentinel 增加 `SECRET_BEARER_321` 全链 0 hits）。身份模型结构性隔离：logical identity = `platform:datasetType:<sha256(canonical JSON tuple)>`，evidenceId = `source:<digest>` / duplicate `source:<digest>#occ:<absoluteOrdinal>`，crafted 真实 ID 不可能与合成 duplicate 标记碰撞，cross-engine 同源同 identity、provenance 分离，duplicate detection 由 persistent rows seed。schema v13（evidence_datasets + source_size/source_mtime_ns，fresh/v10/v11/v12 → v13 迁移测试）。回归：pytest 557/4 skipped、frontend 86/86、cargo 5/5、n09_e2e 38/38 checks + sentinel 0 hits。详见 [二轮整改记录](N09_SECOND_REVIEW_REMEDIATION.md)。N09_REVIEW=PENDING_REVIEW、V2_7_PASS=NO、N09_STATUS=SECOND_REMEDIATION_COMPLETE_PENDING_INDEPENDENT_REVIEW。**N09-RF 架构重构（2026-10-07）**：第三次独立复审判定二轮整改仍 FAIL（旧 findings 未闭 + 新增 R-N09-11/12/13/14），根因是架构问题而非独立 edge case。N09-RF 不再 patch symptom：schema v14 增加不可逆 `result_files.evidence_mode` 分类权威（新文件默认 managed，capture 失败/Excel 也 managed + 诚实状态；存在 EvidenceVersion 行或 marker 的历史行保守回填 managed）与 `evidence_captures` Capture Manifest；ResultService 拆分为 ResultDiscovery / RecordReaderRegistry / EvidenceCapture / EvidenceRead / EvidenceVerification / LegacyResultReader（managed 读取绝不打开 raw source、repository 故障 fail closed 绝不退化 legacy、verification 绝不输出历史 payload）；JSONL capture 记录 immutable byte span（`physical_line`/`source_byte_start`/`source_byte_end`），verification 用 `seek(byteStart)` 精确 span 读取（append 不读 tail、重写→changed、截断→missing、span 无法 parse→parse_error，无 span 迁移行诚实 verification_required）；EvidenceIdentityService 四层分离（FULL ID 绝不 truncate-before-hash、OccurrenceIdentity=SHA256(source,captureId,ordinal)、`#occ:`/`~dup:` 字符串 suffix 删除、crafted ID 不可能碰撞）；SafeSerializer + StructuredRedactor 成为唯一安全投影边界（collections.abc Mapping/Sequence 识别、items() 实时迭代 + 1 次截断探测、AnalysisService `_compact` 删除）；DatabaseSchemaManager 唯一迁移权威（Repository 纯 CRUD、失败 user_version 不前进）。schema v14：fresh/v10/v11/v12/v13 全部迁移测试；tests/test_evidence_invariants.py 按 11 条架构不变量组织；scripts/n09_refactor_e2e.py 架构 E2E（artifact 含 architectureInvariants 汇总）。详见 [架构决策](N09_EVIDENCE_ARCHITECTURE_REFACTOR.md)。N09_IMPLEMENTATION=ARCHITECTURE_REFACTORED_PENDING_REVIEW、N09_STATUS=N09_RF_COMPLETE_PENDING_INDEPENDENT_REVIEW、R04=REFACTORED_PENDING_INDEPENDENT_REVIEW，等待独立复审，不得提前声明 PASS/CLOSED。

**N09-RF v15 superseding update (2026-10-09).** The preceding N09 history documents v11-v14 work only. The current remediation uses ResultFile/datasetId scope, quarantines ambiguous migration history, requires bounded content proof for `verified`, retains exact source IDs, protects secrets with fail-closed redaction, bounds serializer work, and has a shared frontend status contract. All findings are `FIX_IMPLEMENTED`; `N09_STATUS=N09_RF_REMEDIATED_PENDING_INDEPENDENT_REVIEW`, so it neither accepts R04 nor begins N10.

**R05 · 辅助快照故障会拖垮整个队列**

[TaskScheduler._save](../backend/task_service.py#L95) 依次更新 SQLite、写 task.json 和发布事件。若快照写入失败，_execute 的错误处理仍会再次调用 _save；第二次失败会逃逸到唯一 worker。外层循环没有隔离这类任务异常，且 [start()](../backend/task_service.py#L78) 仅检查 _worker 是否存在，没有检查它是否已经结束。

复现：让 STARTING 与 FAILED 阶段的快照写入都抛 OSError。worker 退出，第二个任务持续 queued，再调用 scheduler.start 也没有恢复。磁盘写入失败、目录权限变化等即可触发，不要求采集引擎本身出错。

建议：明确 SQLite 的状态权威；可再生成的 task.json 写失败应产生安全诊断，不应决定全局调度存亡。给 worker 增加任务级异常隔离、done 状态处理及诊断字段。恢复前先核对现有子进程状态，避免盲目重启 worker 导致重复采集；SQLite 自身不可写时进入明确的降级状态。

验收：注入快照失败、数据库失败和日志写失败，队列不静默停摆；诊断能区分原因；恢复不会重复启动已执行任务。

**R06 · 将“带来源报告”作为独立产物交付**

AnalysisService 对 SourceRef 的 task/dataset/record 成员关系以及已生成 AnalysisResult 做校验，这部分值得保留。不过，工具返回的 ReportResult 随后进入模型上下文，最终 [AgentRuntime](../backend/agent_runtime.py#L118) 将任意非空、无工具调用的模型文本当成 completed。API 和 [界面](../desktop/src/pages.tsx#L975) 只交付这个最终 text，没有独立的已校验报告对象。

另外，[sourceRecordIds 默认允许空列表](../backend/analysis_service.py#L103)，_source_ids 只检查重复和未知 ID。模拟分析中，一条没有任何引用的 observation 被正常接受，sources=0。因此，当前能保证“给出的引用来自允许范围”，不能保证“每条事实有证据”，更不能保证模型最终改写后的回答仍保留原引用。

建议：AgentResponse 增加受控产物清单，收集当前运行生成的 ReportResult 和来源元数据；界面直接展示该产物，最终模型回答作为说明。对于研究报告，事实观察要求引用或显式标为缺少证据，推断单独标示；普通问答保留无工具文本能力。运行状态区分回答完成、采集仍在进行、数据不足、报告已生成，避免一个 completed 覆盖所有业务含义。

验收：模型最终文本删除或伪造引用时，已校验报告仍完整显示；不能把未执行采集描述为已完成研究；任一报告来源都能回到具体数据版本和记录。ID 成员检查只证明引用存在，论断是否被正文支持仍需引用片段、规则检查或人工复核。

**R07 · 分页需要同时约束扫描量和主线程占用**

[result_service.py:229](../backend/result_service.py#L229) 即便只返回 1 条，也会继续扫描任务全部记录来计算 total；共享日文件中的历史前缀还会被反复解析。HTTP 的 [预览](../backend/api.py#L678) 和 [导出](../backend/api.py#L692) 在 async 路由内直接调用同步方法，Scheduler 的 begin/finish capture 也会同步扫描。

测量：本机一份约 7.49 MB、20,000 条的合成 JSONL，get_records(limit=1) 约耗时 0.900 秒；同事件循环设置的 10 ms 心跳实际也在约 0.900 秒后运行。这是单次定向测量，不是 P95 基准；它已说明扫描会阻塞健康检查、停止请求和其他控制操作。AI 的 query_results 和分析读取当前已经使用 to_thread，应保留这一改进。

建议先让 HTTP 读/导出及捕获中的耗时文件操作退出事件循环，控制工作线程数量，并检查 SQLite 连接和共享状态的线程安全。无过滤分页在取得所需范围后尽早停止，total 使用经过完整性校验的索引计数。需要搜索时再维护文件版本绑定的行偏移/轻量搜索索引，索引失效可以安全重建。Python 官方文档也明确指出，同步阻塞代码会延迟同一事件循环内的其他任务。[asyncio 说明](https://docs.python.org/3/library/asyncio-dev.html#running-blocking-code)

验收目标：在明确记录的机器上用 20k、100k 合成数据跑预览与导出，控制面健康/停止请求 P95 小于 200 ms；首页预览目标小于 300 ms；同时记录扫描条数、内存峰值和取消后的剩余工作。这里的阈值是建议目标，尚未达成或验证。

**R08 · 输出截断应是一种明确结果状态**

ModelAdapter 保存 finish_reason；[AgentRuntime](../backend/agent_runtime.py#L115) 没有判断它。Runtime 创建 ModelRequest 时还会使用 [默认 1,024 输出 token](../backend/model_adapter.py#L134)。

复现：fake provider 返回一段被截断的文字，finish_reason=length；运行结果为 completed，error_code=null。用户会把半份报告当成完整回答。

建议在 Adapter 边界归一化各供应商的正常结束、长度中断、拒绝/过滤等结束原因。Runtime 对截断返回 incomplete 或明确错误；纯文本续写可以受预算约束，已执行的采集工具不能随整轮自动重放。报告输出预算独立配置，并与结构化产物一起交付。

验收：length / max_tokens / MAX_TOKENS 等供应商结束原因产生一致业务结果；无重复采集；界面明确提示结果是否完整。

**R09 · AI 状态应至少跨页面保留**

[AiWorkspacePage](../desktop/src/pages.tsx#L870) 把 prompt、profile、runState 和 running ref 都放在页面组件中，[路由](../desktop/src/App.tsx#L72) 切换会卸载该组件。因此用户去任务列表检查采集、去账号页处理登录，再返回时，原需求和状态已丢；原 HTTP 调用即使完成，也没有可重新获取该结果的运行 ID。

后端存在全局 agent_run_lock，所以切页不会绕过同一进程内的并发限制。准确问题是运行不可追踪、结果不可恢复，以及结束后用户可能再次发起同一研究。

建议第一步把当前运行和 Promise 的管理提升到应用级内存状态，保留刷新丢失的现阶段限制；无需先建完整对话数据库。随后根据需求增加 runId、当前运行查询、阶段状态、关联 taskIds 和取消接口。取消要清楚区分停止 AI 推理与停止已排队采集。若增加持久化，只保存最小运行元数据和最终报告，并明确保留期，不存内部推理或凭据。

验收：运行中切到账号、任务、设置页再返回，输入和进度保持；完成结果可访问；后端重启或页面刷新造成的丢失有明确提示。

**R10 · 数据被裁剪和抽样时，报告必须继承这些事实**

[_compact](../backend/analysis_service.py#L449) 将每个字符串截到 1,200 字符，但没有记录哪些字段被截断。分析只取前 maxRecords 条，条数不足全量时会产生 warning；[报告生成](../backend/analysis_service.py#L376) 的 limitations 完全采用模型输出，不保证继承系统已知限制。

复现：3 条记录只分析 1 条，正文超过 1,200 字符；模型只收到前 1,200 字符。AnalysisResult 包含“limited to 1 of 3”，生成的合法 ReportResult 却可以 limitations=[]，Markdown 中也没有这条限制。另一个边界是 200 条记录与最多 8 个、每块 12,000 字符的限制并非独立可达；较长记录会更早触及总量上限。

建议由代码生成并强制附加 dataLimitations：总记录数、实际条数、抽样方法、内容截断字段/数量、解析错误、覆盖时间和重复记录情况。上限前主动缩小样本或分段，告知原因。首 N 条属于便利样本，报告不得自动扩展为整个平台人群趋势。确定性统计用程序计算，模型负责解释并注明推断。

验收：模型返回空 limitations 也保留系统限制；长文本尾部证据被省略时可见；相同数据和参数下样本可复现；数值可由独立脚本重算。

**R11 · AI 工具契约需要更小、更明确**

[query_results](../backend/tool_registry.py#L356) 同时返回 normalized 和 raw，而 normalized 又包含 raw_sanitized，同一正文可能重复三份。[_bounded](../backend/tool_registry.py#L458) 超过 50,000 字符后用截断占位对象替换整个返回值，外层 success 仍为 true。

复现：默认查询 20 条、每条 1,200 字符正文，返回 success=true，data 仅剩 truncated=true、maxChars=50000，没有一条记录。模型既付出了查询步骤，又拿不到可分析数据。

另有两项可直接修复的契约问题：[generate_report 输入](../backend/tool_registry.py#L113) 是任意 analysis object，服务却要求它与内存保存的完整 AnalysisResult 相等。模型需要重写整份分析、UUID、usage 和来源，增加 token 消耗与出错点。Registry 保留的 ANALYSIS_DATA_TOO_LARGE 等安全错误码，又在 [Runtime](../backend/agent_runtime.py#L153) 被映射成 TOOL_EXECUTION_FAILED；复现已确认模型看不到原错误码，难以通过减少条数恢复。

建议：query_results 默认返回精简 normalized，raw 按需读取；按序列化字节/字符预算返回尽可能多的完整记录，保留 taskId、datasetId、total、returned、nextOffset 和截断原因。generate_report 改用服务端生成的 analysisId，在当前运行的存储内查找；归属检查保留在服务端。将安全的分析/报告错误码加入共享枚举，并给静态恢复提示。

验收：20 条长正文场景仍得到可用分页；模型无需复制完整 AnalysisResult；未知/跨运行 analysisId 被拒绝；过大数据能被准确识别并安全缩小请求。

**R12 · 导出结果需要可直接找到**

[pages.tsx:1130](../desktop/src/pages.tsx#L1130) 导出后只 toast 文件名，忽略 API 返回的 path。页面上的“打开结果目录”打开的是原始采集目录；导出文件实际位于 task/exports。用户完成导出后不能通过紧邻操作找到产物。

建议保留一个导出结果区域，显示记录数、格式、时间和“打开导出目录/定位文件”。后端返回受控 exportId，后续打开操作据此查找，继续实施可信根校验；前端无需获得通用文件系统权限。导出期间显示进度并防重复点击，明确导出的是整个数据集还是搜索结果。

验收：用户从导出完成状态一步定位到刚生成的文件；原始目录与导出目录标签明确；打开范围受控。

**R13 · 开发与安装版应共享结果目录语义**

[engine.py](../backend/engine.py) 现在由 Gateway 在 dev/release 两种模式统一追加 --save_data_path；[SettingsService](../backend/settings.py) 更新的 resolver/result root 因此也是 crawler 的实际写入根。

N06 回归断言开发和打包 RuntimeSpec 都将配置的 product-owned result root 传给 CLI；真实平台采集仍不属于本阶段。

结论：R13 CLOSED — N06。两种模式的差异仅保留 launcher、资源复制和工作目录。

验收：开发/打包两种 RuntimeSpec 的 CLI argv 均包含配置的 output root；真实平台 = NOT_RUN。

**R14 · 新建任务增加提交保护**

[新建任务 submit](../desktop/src/pages.tsx#L120) 没有 in-flight guard；[提交按钮](../desktop/src/pages.tsx#L168) 没有 loading/disabled；后端每次创建新的 UUID。慢请求下连续点击可以产生多个任务。页面当前说明创建后等待手动启动，因此直接影响是重复任务，并非已经证明会立刻重复采集。

建议先加同步 ref guard 和 submitting 状态；需要支持网络重试时再增加一次提交一个键的后端幂等语义。验收使用延迟 API，双击/回车只创建一个任务，失败后可再次提交。

**R15 · 任务详情断线后需要持续可见的恢复状态**

[httpTaskApi.ts:189](../desktop/src/httpTaskApi.ts#L189) 的 attempt 随断线累加，连接成功时没有复位。默认 4 次重试用完后，onclose 直接返回，不再补快照，也不通知界面。任务详情主要依赖该订阅更新，可能长期保留旧状态。

建议健康连接恢复后重置退避；持续失败时显示 disconnected/stale，并低频获取任务快照。恢复时补日志或标明日志不连续，终态停止轮询。验收覆盖多次短断线、长断线、重连后终态以及恢复过程中离开页面。

R09、R12、R14、R15 是静态代码确认。本次已有前端测试全部通过，但新增行为复现命令被自动策略拒绝，没有执行，应在对应修复中补上这些交互测试。

**R16 · 流式脱敏需要处理片段边界**

[ModelAdapter._parse_stream_event](../backend/model_adapter.py#L393) 对每个 delta 单独替换精确 API Key。MockTransport 将 fake Key 分成两段 SSE，分别脱敏后再拼接仍包含完整 Key。

当前 AI Workspace 经 AgentRuntime 使用 complete，因此这不是已经证实发生在当前界面的泄漏。它是 Adapter 已有 stream 契约的缺陷，应在采用流式 UI 前解决。

建议以有界尾缓冲处理精确秘密匹配，至少保留可能形成秘密前缀的尾部，在安全时才输出；同时处理跨片段的 token/header 模式。验收遍历 Key 每个切分位置、逐字符流、结束刷新、取消，以及多个秘密重叠情况。

**信息可用性的下一步：让结果可以比较、复核和复用**

当前归一化主要是字段映射。[PlatformAdapter](../backend/platforms.py#L161) 保留原始时间和计数类型；[分析记录投影](../backend/analysis_service.py#L440) 还会丢弃评论已有的 contentId 和 parentId。模拟 XHS 评论确认：标准记录有帖子 ID、父评论 ID，分析输入不再包含这两项；来源 URL 为空，点赞“1.2万”仍是字符串。这不适合直接做跨平台数值比较或评论树分析。

建议将规范化契约逐步补到以下程度，每个字段允许 unknown，保留 raw 以便追溯。

| 信息 | 建议契约 | 用户价值 |
| --- | --- | --- |
| 记录身份 | platform + dataset type + platform record ID；缺失时用不冲突的稳定内部 ID | 去重、引用、重新定位 |
| 时间 | publishedAt、collectedAt、时区、时间精度；保留原始值 | 区分“最近采到”与“最近发布” |
| 指标 | 数值、原始文本、单位、缺失标记、采集时点 | 缺失不会被当成 0，不同单位可核对 |
| 关系 | contentId、parentId、creatorId、可公开访问的来源 URL | 帖子与评论可关联，报告能回到上下文 |
| 质量 | 解析错误、重复率、字段缺失率、截断率、数据版本 | 用户知道哪些结论站得住 |
| 研究范围 | 请求平台/关键词/时间范围，实际覆盖范围，执行不到的条件 | 防止把自然语言目标误认为已实现的筛选 |
| 报告证据 | 结论、观察/推断类型、引用片段、来源、限制、生成配置 | 可阅读、可复核、可导出 |

当前工具没有明确日期过滤/排序契约，而 UI 示例要求分析“最近”的讨论。应把“用户希望的时间范围”和“实际数据的时间范围”分别记录，不让模型自行宣称条件已满足。跨平台研究先支持选择多个已归属数据集，来源键必须包含 taskId/datasetId，不能只用 recordId 合并。

另有一个边缘但确定的 ID 问题：[_record_id](../backend/analysis_service.py#L422) 的 fallback 没有再次验证唯一性。记录一 ID 为 record-1、记录二 ID 为空且序号为 1，会产生两个 record-1；来源字典会覆盖其中一个。分页中 offset + len(records) 还会重复计算已读数量。修复时使用独立、稳定的内部身份命名空间和实际绝对位置；验收覆盖缺失、重复、与 fallback 同名以及分页情况。

**安全演进中还需要明确的数据范围**

已有本地 Bearer、Tauri CSP、受控工具、凭据存储和错误脱敏应继续保留。Custom Endpoint 支持本地服务是明确功能，不能仅凭可访问 localhost 就把它归为漏洞。工具白名单禁止任意 shell，但仍允许创建采集任务，因此提示注入也可能表现为调用允许的工具、扩大采集范围或浪费预算。

当前 [API run_agent](../backend/api.py#L522) 没有设置固定 system_instruction，顶层 Runtime 收到采集正文后仍可调用全部平台工具；AnalysisService 内部才明确把数据标为不可信。建议同时加入固定的数据/指令分界、每次运行的平台与记录预算、允许访问的 task/dataset 范围、任务总数和去重约束。只加 prompt 不构成完整防护。这个部分是设计风险与改进建议，本次没有用真实模型验证攻击成功率。

“本地优先”也应在 UI 解释为本地存储与本地任务执行：选择外部模型后，研究需求和被选择的脱敏记录仍会发送给该服务。凭据脱敏不等于个人信息匿名化；昵称、正文、账号标识可能保留。设置和运行入口应说明接收方与发送字段，并提供只发送精简字段的默认值。报告导出也应沿用这一数据范围定义。

ModelAdapter.complete 目前先完整读取响应体，解析发生在其局部 timeout 块外，[代码位置](../backend/model_adapter.py#L200)。建议增加响应体与单 SSE 事件的字节上限，将解析纳入整体预算；这属于资源边界风险，本次未进行真实远端压力攻击。

**架构调整范围**

建议保持现有进程和服务分层，先完成下列职责调整。没有必要为了本轮修复引入云后端、Redis、分布式队列或第二套采集任务系统。

| 边界 | 应负责的内容 | 需要移入或补齐的规则 |
| --- | --- | --- |
| HTTP / Desktop TaskApiClient | 传输、认证、错误呈现 | 保持薄层，业务规则下沉 |
| TaskService | 任务创建与状态 | 统一有效配置、账号互斥、入口一致性、可选幂等 |
| Scheduler / CrawlerGateway | 排队、单进程执行、停止、恢复 | worker 故障诊断、结果捕获异步化、两种运行模式参数一致 |
| ResultService | 数据归属、读取、导出、打开 | 文件所有权、固定数据身份、轻量索引、受控导出对象 |
| AnalysisService | 受限数据分析 | 样本与截断元数据、确定性统计、分析 ID 查找 |
| AgentRuntime / ToolRegistry | 模型与受控工具编排 | 每运行预算、稳定错误码、产物收集、完成语义 |
| Desktop AI state | 当前研究的用户状态 | 跨页面状态、关联任务、报告与导出入口 |

持久化研究/报告属于现有 SDD 的后续阶段，建议作为设计变更单独实施。第一步用应用级内存保存当前运行就能修复切页问题；确认需要跨重启恢复之后，再添加最小 run/report 元数据和报告文件。所有数据读取与文件操作仍通过 ResultService，不授予 Agent 任意文件或数据库能力。

**效率与工程维护的实施顺序**

先解决 R07 的扫描与事件循环阻塞，再评估更大规模索引。JSON 数组目前整文档解析是已知限制；没有测到相关瓶颈前，可以继续鼓励 JSONL，不急于增加解析依赖。单采集进程有助于隔离浏览器与平台资源，也有助于共享结果归属；在输出隔离和账号资源调度完成前，保持该约束。

模型连接当前每次调用新建 AsyncClient。一个完整研究会多次调用规划、分析、汇总和报告，完成载荷精简后可测量 TLS/建连占比，再让一个运行内复用 client 并明确关闭。HTTPX 的 Client 支持连接池复用，但收益大小需要本项目实测。[HTTPX 文档](https://www.python-httpx.org/advanced/clients/)

前端 pages.tsx 当前约 1,257 行，修改一个流程容易影响其他页面；按任务、结果、账号、设置、AI 工作区逐步拆文件，保留 TaskApiClient 单一边界。页面按路由懒加载，结合 bundle 分析减少首次加载；主包大小只是线索，还需测量桌面冷启动和首屏时间，不能直接等同于用户体验不佳。

模型 usage 已能归一化，Runtime 的结果却主要是步骤/工具次数。建议汇总调用次数、输入/输出 token、模型等待时间、工具等待时间、采集数量和读取条数，给用户可理解的消耗摘要。费用估算采用用户配置的价格或有日期的费率，不能把 token 次数伪装成准确费用。诊断只存安全元数据，不存完整 prompt、正文、凭据或内部推理。

**交付与文档治理**

现有 lock 文件、上游源哈希和打包 manifest 是有价值的基础。建议让同一 release manifest 关联产品源摘要、引擎源摘要、依赖锁摘要、版本、安装包哈希和本次测试结果。工作区 AI-7 修改尚未提交，发布时需要一个可重建的源状态及对应产物，不应仅凭 README 中的版本号认定一致。

本地仓库未发现已跟踪的 .github 工作流。若要多人协作或持续发布，增加 Windows CI 执行产品测试、前端构建、Rust 测试和只读上游 hash gate。真实平台用单独的显式验收流程，避免把有账号、有外网依赖的采集混入普通单元测试。

文档也需要收敛：主文档已写 schema v8，[RESULT_CENTER.md:13](../docs/RESULT_CENTER.md#L13) 仍写当前 v7；[SDD.md:266](../SDD.md#L266) 仍残留“没有 AI UI”，后文又说明 AI-6 已完成。阶段历史保留在验证记录，当前能力和限制集中在一处。HANDOFF 给出当前源基线、剩余验收和入口即可，减少阶段流水账掩盖当前结论。

安装包未签名与 AI-7 真实验收缺口是已记录限制。面向外部用户发布前应完成签名流程及安装/卸载/升级验证；签名是发布者身份与分发治理的一部分，不应许诺签名后所有 SmartScreen 提示都会消失。[Tauri Windows 签名文档](https://v2.tauri.app/distribute/sign/windows/) 上游用途与许可约束按仓库已有说明保留，商业化应另行确认授权；本报告没有形成法律合规结论。

**建议执行计划**

以下按一名熟悉项目的开发者估算，是用于排序的工作量区间，不是交付承诺。阶段可以按独立改动并行；每个改动采用对应最小回归，避免反复重跑全部安装流程。

| 阶段 | 交付 | 预计投入 | 完成门槛 |
| --- | --- | --- | --- |
| A：安全与采集可靠性 | R01、R02、R03、R05；R04 先加入内容变更检测；R13 修参数一致性 | 5–8 个工作日 | 自选目录原文件不被误删；导出不越界；AI 遵从代理；队列故障可见可恢复；历史内容变化被识别 |
| B：研究结果与使用闭环 | R06、R08、R09、R10、R11、R12；R14/R15 小修复 | 5–8 个工作日 | 结构化报告直接交付；采样限制必达；切页不丢当前运行；能定位导出；截断不算完成 |
| C：规模与可维护性 | R07 索引和异步边界；规范化、关系字段、诊断指标、前端拆分；R16 在流式接入前修复 | 4–7 个工作日 | 20k/100k 数据测量报告；控制面时延达标；数值可复核；关键异常行为有测试 |
| D：真实验收与发布 | 至少一个真实 provider、一个真实平台的完整 Agent 链；全新 Windows 安装 AI 验收；产物与源绑定 | 2–4 个工作日，另计平台/环境等待 | 保存真实验收证据；报告来源可逐条打开；签名与发布范围明确 |

第 A 阶段完成后即可开始真实小规模验证，后续每次涉及调用契约或报告行为的变化再做相应验收。真实链至少覆盖 platform_search → get_task_status → query_results → analyze_dataset → generate_report，并加入账号待登录、模型限流、正文过长、部分采集、来源变更和网络中断。

**建议新增的高价值回归**

| 类型 | 应验证的行为 |
| --- | --- |
| 文件安全 | 无任务清理保留用户文件；根内正常删除；junction 越界失败；文件重写/追加的归属区分 |
| 入口一致性 | HTTP 与 AI 最终配置一致；代理必达；账号 busy 一致；开发与打包输出位置一致 |
| 运行故障 | 快照/SQLite/日志失败；worker 状态可见；恢复不重复启动；停止请求不被大扫描长时间拖延 |
| AI 数据契约 | 长记录分页仍有可用内容；analysisId 报告生成；错误码可恢复；finish reason 正确；跨片段脱敏 |
| 报告可信度 | 无证据事实不伪装成有证据；采样与截断限制不可被模型删除；引用能定位到固定数据版本 |
| 用户流程 | 双击只创建一次；切页保留运行；断线恢复状态；导出后定位正确文件 |
| 真实性 | 连接测试通过后仍需验证 tool calling、工具结果续轮、分析 JSON、报告交付；支持范围细化到 provider/model 能力 |

完成这些改动后，用真实用户的一次完整流程验收：配置目录与代理 → 登录 → 提交研究 → 等待或处理登录 → 查看阶段和关联任务 → 阅读报告 → 打开证据 → 导出 → 再次找到报告。每一步都应有可见状态和明确下一步动作。

**审查操作记录**

自动审批策略拒绝了额外前端行为复现命令及安全复现临时目录的递归清理，拒绝信息仅为“blocked by policy”，没有更细理由。前端额外命令未执行、没有生成测试文件；安全复现已执行，junction 已移除且经只读检查确认无 ReparsePoint。临时目录 `mc-security-review-ply2oyqb` 留有 14 个子目录、两个 fake SQLite 文件和两份很小的合成 JSONL；未重试或绕过被拒绝的删除操作。这些残留不包含用户凭据或真实采集内容。


<a id="v2-plan"></a>
**需求增补 V2 · API 自动接入、多源加权研究、视频理解与可替换引擎**

增补日期：2026-09-13。依据本次用户的五项明确需求制定。以下是下一阶段的产品目标、实现方案和执行表。V2-0 已关闭 R01/R02/R03/R05；其余 V2 能力仍是目标，不写成已实现。原 R01–R16 的审查结论保留用于追溯。对于后续开发顺序，以本增补的 N00–N19 执行表为准，取代前文的初版 A–D 排期。

**V2 的产品定义与需求映射**

产品定位调整为“本地运行、通过 API 调用模型的多来源 AI 研究工具”。用户输入研究问题，系统选择已允许的平台与引擎，采集并解析文字和视频，识别重复、原始来源和相互矛盾的证据，自动调整采集分配与证据权重，最终交付可追溯的报告。

| 用户需求 | 确定的产品行为 | 实现中的关键约束 |
| --- | --- | --- |
| 模型调用只留 API，去掉难用配置 | 普通界面只需选择 API 服务、粘贴 Key、点击连接；模型名、Endpoint、协议和超时自动管理 | 协议内部仍需模型与服务地址；Key 不能被发送给多个未知服务商“试出来” |
| 不同平台/来源使用不同权重，模型自己调整 | 模型按研究问题、信息质量和独立性自动调整权重；用户不填写权重表 | 区分采集优先级、来源证据贡献、传播热度；权重不能替代事实核验 |
| 视频解析实际内容 | 对纳入研究的视频获取媒体，解析语音/字幕和画面，形成带时间戳的证据 | 不把标题、简介或只有音频的结果显示为已完成全部视频分析 |
| 去掉手动爬取，只留 AI | 删除手动新建采集表单，所有新采集由研究流程发起 | 任务监控、登录、停止、受控重试和历史数据继续保留 |
| 爬虫引擎可替换、可勾选 | 用户安装、更新、卸载并启用/禁用引擎；每次研究选择允许集合，系统按真实能力选择和切换 | 平台与引擎分别建模；多引擎重叠能力需要验收，至少两个独立真实引擎只是最低门槛 |
| 前端精简、容易上手 | 主导航为“研究 / 报告 / 设置”，复杂配置按需展开 | 隐藏实现参数，同时保留用户需要了解的范围、进度、缺失和费用上限 |

本次采用“服务商 + Key”的通用接入方式。若产品固定只支持一个默认服务商，界面可以进一步只留 Key；支持多个任意服务商时，一次服务商选择仍然必要。服务地区/工作空间等确有要求的内容，做成可理解的服务预设或连接向导，不要求用户拼 Endpoint。

**一、API 接入：用户配置服务，系统配置模型**

当前 [ModelProfileInput](../backend/model_settings.py#L61) 要求用户填写 model，并暴露 baseUrl；[ModelAdapter](../backend/model_adapter.py#L269) 已有官方服务地址预设，因此可以沿用现有凭据和协议边界，将技术配置从常规用户界面移走。

建议新连接流程为：选择服务卡片 → 粘贴 API Key → 连接并检测 → 显示“文本研究可用 / 视频研究可用 / 需要补充能力”。普通用户没有模型下拉框、Endpoint 输入框、温度或 token 参数。研究深度决定执行预算，模型路由由程序选择。

| 内部组件 | 具体职责 | 用户看到的内容 |
| --- | --- | --- |
| ProviderCatalog，内置并随版本更新 | 服务商、地区、固定域名、协议、模型候选、能力说明、验证版本 | 服务商品牌及必要的国内/国际服务预设 |
| ConnectionService，复用 ModelSettings/CredentialStore | 非秘密连接元数据、安全保存 Key、连接状态、故障解释 | 已连接、Key 无效、余额/配额不足、部分能力可用 |
| ModelRouter | 按规划、批量整理、语音、画面、报告等角色选择已验证模型 | “自动选择”，无需用户处理技术名称 |
| CapabilityProbe | 用小型内置样例检查文本、工具往返、结构化输出、视觉、音频/视频 | 能力状态，不把一次“OK”当成所有能力可用 |
| ModelAdapter / 供应商客户端 | 文本、多模态、文件上传、异步任务查询、取消、限额、脱敏 | 可理解的阶段进度与失败原因 |

模型列表接口只作为候选发现手段，不作为能力真相。例如 DeepSeek 官方模型列表返回模型标识等基础信息，并不构成视觉或音频能力证明。[官方模型列表](https://api-docs.deepseek.com/api/list-models/)

采用“内置已验证候选 + 可用模型交集 + 能力探测”策略。列表不可用时回退到已验证预设；禁止盲选名称最新的模型。每次研究固定路由版本，运行中不因更新目录悄悄切换模型；失效时在已授权连接内使用通过能力检查的候选，并记录实际版本与原因。

API Key 与服务商、地区/租户、允许的目的域名绑定；不根据 Key 前缀当作可靠身份，不向所有供应商广播测试，不把一个服务的 Key 转发到另一个服务。阿里文档明确服务地区会影响 API Key 与访问地址，部分配置还涉及工作空间，因此不能承诺所有账号都只有一个 Key 就能全自动接入。[阿里视觉 API 配置说明](https://www.alibabacloud.com/help/en/model-studio/vision)

旧 Model Profile 的迁移采用保留方式：已有凭据不导出、不写普通文件；旧 model/endpoint 保留为内部兼容记录。正常设置页不再提供编辑这些字段的表单。未进入内置目录的第三方兼容服务，后续通过受信服务配置包接入，导入时显示服务身份与发送目的地，不能自动信任配置中任意 URL。现有连接无法映射时清楚标为“旧版连接待适配”，不直接删除。

“全部通过 API”意味着所有模型推理走用户已连接的 API 服务；本地仍可执行采集、媒体解码、去重、统计和文件管理。不会引入训练、模型权重下载或强制中央代理。国内优先完成一家具有文本、视觉、语音能力的 API 服务闭环；保留其他文本服务和原生视频服务的适配路线。仅连接文本能力的账号不被错误显示为支持视频，系统会说明需要的服务能力。

**二、研究流程：从单次 Agent 请求升级为可恢复研究**

现在 [AnalysisService](../backend/analysis_service.py#L135) 只处理一个数据集、最多 200 条记录；Agent 是默认 300 秒的单次内存执行。扩大采集数量、加入视频和多轮补证后，需要保存研究进度，不能把所有步骤放进一个很长的 HTTP 请求或一份不断增长的上下文。

建议添加 ResearchService 管理一次研究的计划、预算、阶段、证据版本和报告。采集子任务继续使用既有 TaskService/Scheduler；研究记录关联 taskIds，不复制采集状态机，不直接管理 crawler PID。原 AgentRuntime 负责有界的规划/调整调用，批次执行由可恢复的业务流程推进。

```mermaid
flowchart TD
    U["用户：问题、范围、研究深度"] --> R["ResearchService：计划、预算、进度"]
    R --> A["受控 ToolRegistry / TaskService"]
    A --> E["EngineRegistry：已勾选且兼容的引擎"]
    E --> G["现有 Scheduler / CrawlerGateway"]
    G --> D["ResultService：归属、版本、统一记录"]
    D --> V["MediaService：媒体获取、音画处理"]
    D --> F["AnalysisService：去重、论断、矛盾、权重"]
    V --> F
    F --> R
    F --> P["受校验报告 + 引用片段 + 权重记录"]
    P --> L["本地报告库 / 阅读 / 导出"]
    R --> M["ModelRouter / ModelAdapter / 已连接 API"]
    V --> M
    F --> M
```

业务阶段建议为 planning、collecting、processing_media、analyzing、reporting，以及 waiting_login、budget_reached、completed、partial、failed、cancelled 等用户可见状态。阶段可以重复，例如发现反证后再采集一批；底层每个采集任务继续遵守原来的状态转换。

研究开始即返回 researchId。界面通过统一 TaskApiClient 查询进度或接收业务事件，切页、刷新和应用重启后都可以找到该研究。业务进度事件只包含阶段、计数、来源与安全错误，不要求暴露模型逐 token 输出、完整工具参数或内部推理。

中断后依据已完成批次、内容指纹和任务关联恢复；结果未知的外部调用先核实状态，不整轮重放。取消研究默认停止后续模型调用、取消其尚未开始的采集任务，并请求停止本研究正在运行的采集；成功证据保留，其他研究和历史任务不受影响。底层不支持某种取消时显示其实际状态。

**三、大量消息：先建立证据集合，再分层分析**

建议把规模做成“快览 / 标准 / 深入”三个简单档位，用户默认使用标准。下面仅为工程起始上限，用于实现与压测，不是平台能保证抓到的数量，也不是当前已经具备的能力。

| 档位 | 候选消息上限 | 视频解析上限示例 | 使用定位 |
| --- | --- | --- | --- |
| 快览 | 300 条 | 3 个视频，合计不超过 10 分钟 | 快速了解主要话题 |
| 标准 | 1,500 条 | 10 个视频，合计不超过 30 分钟 | 默认多来源研究 |
| 深入 | 5,000 条 | 30 个视频，合计不超过 90 分钟 | 更多来源、反证与跨平台比较 |

上限由时间、采集规则、API 配额、磁盘和用户费用预算共同约束，以先触及者为准。视频条数和总时长同时受限，不能用一个超长视频绕过预算。价格未知时不能显示精确费用保证，应显示已知调用/时长预算和费用估算缺口。自动调整权重不允许提高用户上限。

多平台拆分为多批现有采集任务，遵守各平台和引擎的实际数量边界；不会直接把现有工具的 maxItems=200 改成无限大。大量数据先进入 ResultService 的版本化记录和索引，然后执行：

1. 校验格式、来源、发布时间、抓取时间和解析完整性。
2. 内容指纹去重，保留每次采集观察和来源路径。
3. 识别转载链、共同原始来源、作者关系及事件；同一事件中的独立目击者仍可保留为不同证据组。
4. 对纳入本次语义分析的所有有效正文/媒体片段分批提取论断、观点、引用片段和矛盾关系。
5. 按原始证据组、事件和主题分层归并；重要反证及少数意见保留原始片段，最终合成可回查正文。
6. 模型依据证据缺口调整下一批采集来源，直到完成关键覆盖、边际信息收益低或达到预算。
7. 冻结本次证据集合和权重版本，生成结构化报告。

每份报告分别展示候选采集数、有效记录数、去重后记录数、独立证据组数、完成模型分析数、完成音画解析的视频数和引用数。若采集 5,000 条、只完成 700 条语义分析，报告应明确说分析了 700 条；元数据去重和简单过滤不能计为已完成模型分析。

缓存键至少包含内容版本、解析器版本、模型路由/提示模板版本和处理参数。新数据只重算受影响的论断和章节；相同媒体不重复上传解析。已确认完成的批次在重启后不重复执行。对上传或调用已被远端接受、但本地尚未收到结果的情况，保存请求键和供应商作业 ID 并先查询；供应商不支持幂等或状态查询时标记“结果未知、可能已计费”，不自动重放。先用 SQLite、现有文件存储与受限并发完成，达到实测瓶颈后再判断是否需要更复杂的检索组件。

**四、权重由模型自动调整，规则和证据可回查**

必须区分五个概念：平台是发布渠道，引擎是获取工具，消息来源是作者/机构/站点，事件是现实主题或事件，原始证据组代表同一条原始材料的传播链。一个视频转发到三个平台、被两个引擎采集，不能因此成为六份独立证据。

权重分成两个层次，均无需用户手调：

| 权重层次 | 模型调整依据 | 影响范围 |
| --- | --- | --- |
| 采集分配权重 | 研究问题、覆盖缺口、新增独立信息、反证收益、可获取性与获取成本 | 下一批选择哪些平台、来源类型、关键词和任务数量 |
| 论断证据权重 | 与具体论断的相关性、原始性、直接性、适时性、解析质量、来源可核验性 | 这条证据对某个结论的支持或反驳贡献 |
| 传播指标 | 点赞、评论、转发量、转载覆盖 | 仅用于描述传播/讨论强度，单独统计 |

平台和来源可以得到不同的权重，但初始值按问题与可观测材料生成，没有永久的“某平台天然更真实”排名。作者身份无法确认时标记未知；采集失败表示获取问题，不直接等于来源不可信。切换引擎可以改变解析质量评价，不应改变作者或机构本身的信誉。

采集调整可采用以下工程初始算法，数值在离线基准后再校准：

q_next = project(0.7 × q_previous + 0.3 × q_model, 已勾选范围、剩余预算、来源覆盖及单轮变更约束)

模型返回目标比例、待补证问题和证据 ID；程序平滑调整并执行约束。初始可保留约 20% 的剩余采集预算探索新来源和反证，避免全部预算不断流向已支持当前结论的平台。只有一个平台可用时应直接标明单平台覆盖，不能无限等待一个无法满足的多样性条件。

对每个论断 c，模型输出证据 e 的可解释特征分数与短理由，代码计算贡献。例如：

a(e,c) = platform_prior × source_prior × relevance × directness × freshness × extraction_quality

上述系数都是有范围、可缺失的排序特征，不是已经校准的概率。来源与平台先验也由模型按本次研究提出，缺乏可核验证据时以中性值并附未知标记；不因为模型“很自信”而提高信誉。

对同一原始证据组，采用最大可信贡献或其他保守的组内合并方式，禁止把复制数量直接相加。组间再按独立性和来源集中度约束归一化，支持与反驳分别累计。对未知独立性保守处理；对不同观点样本也要去重，避免把转载当作多位用户。

权重更新按证据变化分轮执行，保存提出值、实际值、调整前后、引用依据、模型/规则版本和原因码。程序检查非负、有限值、引用存在、范围合法、来源集中与预算约束；不是让程序替代模型判断，而是确保判断能被稳定执行和解释。保存简洁的可见决策依据，不保存内部推理链。

模型不得为了让最终结论更漂亮而回头无记录地改权重。新增强反证时允许降低证据充分性、修改结论或继续补采；报告显示未决矛盾。普通来源历史信誉的跨研究更新，应依赖可外部核验的结果和主题，不用模型自评、点赞或多个模型赞同作为“事实标签”。

加权结果称为证据贡献、证据平衡或排序分数。未经独立标注数据校准，不称为“事实为真的 92% 概率”。对用户观点分析同时展示原始样本分布和加权结果；便利采样不能直接外推为整个平台用户比例。

正式报告前做权重敏感性检查：小幅调整合理参数、移除最高权重来源，检查结论是否改变。敏感的结论标注“依赖特定来源/权重”，不掩盖不稳定性。

首版执行规则必须在 N00 冻结为 WeightPolicy v1，而不是实现时任选聚合方法。建议初值：平台先验限制在 0.8–1.2，仅表示平台与本研究问题的适配；来源先验限制在 0.5–1.5，仅表示有依据的来源质量。缺少依据时这两项为 1 并标记未知。其余特征在 0–1 内，未知默认 0.5 并显式记录；时间衰减不适用的历史事实设为 1 并标记不适用。特征含义互斥定义，禁止把同一“身份未知”信息在平台、来源和原始性上重复扣分。参数为待校准工程初值，不代表事实概率。

对每个论断，先按原始证据组取 A_g=max(a(e,c))；同组同时含支持与反驳时标为 mixed，不拆成两张独立票。所有正分证据组共用 Z=sum(A_g)，w_g=A_g/Z；支持、反驳和未决三类在同一分母下分别汇总，禁止各自归一化后都显示 100%。同时展示 Z、独立组数与最大来源占比，避免把一份弱证据归一化后伪装成强支持。Z=0 时无可归一化证据，返回 evidence_insufficient，不使用均匀权重伪造结论。

project 在实现中采用确定的约束投影：非负、总和为 1、未勾选渠道为 0、在可用渠道集合上限制单轮调整与集中度；渠道变化时先重新建立合法基线，再执行平滑。数值参数和可行性降级顺序一起写入版本：预算及未勾选范围永不放宽；探索比例、集中度和覆盖约束无法同时满足时按固定顺序降级并记录。来源高度集中触发补证与报告提示，不能为了凑比例给不存在的证据分配权重。


**五、视频必须形成音画证据链**

当前 [PlatformRegistry](../backend/platforms.py#L273) 的七个平台均设置 media=False；当前 ModelMessage.content 还是字符串。因此现状是有部分上游媒体获取代码，但桌面契约、模型请求、处理作业和报告证据链尚未接通，不能只新增“视频分析”按钮就算实现。

媒体管线建议为：平台记录 → 经引擎解析的媒体资产引用 → 下载/获取字幕 → 媒体指纹与格式校验 → 分段及抽帧 → 已连接 API 的语音/视觉/原生视频处理 → 时间轴归并 → 证据与论断 → 加权报告。

| 阶段 | 具体行为 | 必须记录 |
| --- | --- | --- |
| 获取 | 由当前引擎取得实际媒体、字幕、时长；处理失效地址；下载受控 | 原网页、媒体指纹、任务/尝试 ID、可获取状态 |
| 文本/音频 | 保留平台字幕出处；需要时调用 ASR，合并不同语音片段 | 转写文本、语言、起止时间、覆盖区间、缺失/质量标记 |
| 画面 | 场景切分、关键帧/时间采样，调用视觉/OCR；必要片段加密采样 | 帧时间、画面描述、屏幕文字、采样策略与覆盖 |
| 对齐 | 合并字幕、语音和画面，识别一致/矛盾与重复 | “说话者声称”与“画面可见”分别归类 |
| 引用 | 论断绑定媒体内容版本与时间段 | 可跳转到片段的 SourceRef / EvidenceSpan |

两条 API 路线都保留，按已配置服务的真实能力路由：

- 原生视频 API：在支持音画理解的服务上上传视频或传受支持的媒体引用。Gemini 官方文档支持视频文件、特定公开 YouTube URL 和时间戳相关理解；不能据此推断国内平台的任意帖子 URL 都能直接交给它读取。[Gemini 视频理解](https://ai.google.dev/gemini-api/docs/video-understanding)
- 语音 API + 视觉 API：本地 ffmpeg 解复用、切片和抽帧，模型推理仍全部走 API。阿里视觉文档中的视频理解不覆盖音轨，应配合 ASR；文件转写的上传/引用方式也需要按实际接口适配，不能把 Windows 文件路径交给远端服务当作可访问资源。[视觉说明](https://www.alibabacloud.com/help/en/model-studio/vision)、[语音转写说明](https://www.alibabacloud.com/help/en/model-studio/asr-model/)

优先选择支持直接上传或内联媒体的接入方式，避免为了转写要求用户再配置云存储。必要的供应商文件上传由连接内部管理，记录到期时间与删除结果；服务只支持公网 URL 且当前不能提供时应标注能力不足。媒体取流工具可以作为引擎的受控辅助，但一个视频下载器不能单独证明社交采集引擎已被替换。

纳入报告的视频用 metadata_only、audio_only、visual_only、audio_visual、partial、unavailable 等内部状态；界面翻译为明确的中文覆盖说明。静音视频按“无音轨/无语音”处理，并继续做画面分析；有声音但无法获取时是缺失，不能同样标为不适用。抽帧覆盖仅代表选中时间点，不宣称逐帧核验全片。

视频“完成”由代码根据本次媒体处理计划判定，不能仅凭 audio_visual 标签。分别保存每个模态是否适用、计划区间/帧集合、实际成功区间、采样方式和缺失原因；有两种模态的少量结果仍可为 partial。静音视频在音频标记不适用、画面计划完成时，可计为“适用模态处理完成”。界面分别显示处理计划完成数、音频覆盖和画面采样覆盖，避免一个完成数字混淆这些含义。

每个声明支持视频的平台都要按能力矩阵验收；“至少两个视频平台”的跨平台测试只是最低门槛，不能代替其余已声明能力的验证。未具备音画获取/处理能力的平台或具体记录必须显示缺口，不能用标题摘要补齐视频完成状态。

每个时间戳需在实际片段内；片段时间要换算成全片时间。模型生成的画面/人物/事件判断仍需保留证据和不确定性，不能把字幕说法自动当作视频证明的事实。获取失败的视频只保留元数据并从“已完成音画分析”计数中排除。

安全上，媒体 URL 来自已归属记录/可信引擎输出，获取组件校验协议、重定向、网络目的地、文件类型、字节数、时长和磁盘预算。API 连接规则与媒体下载规则分开；不把允许自定义 API 服务等同于允许媒体抓取任意内网地址。解码与下载使用固定程序和结构化参数，模型不得生成 shell。原始媒体缓存采用专属目录和可配置保留期，只有可证明归属的文件参与清理。

**六、可安装、可勾选、可替换的多引擎**

平台能力和引擎能力采用“engine × platform × operation × media_type”矩阵。用户勾选表示允许系统使用这些引擎，默认从兼容集合中选择一个执行，按需使用其他引擎补充不同来源；不会把所有勾选项无差别并行跑一遍。

现有 CrawlerEngine 已有 start/wait/stop 协议，可继续使用。[PlatformAdapter](../backend/platforms.py#L61) 中的命令、日志标志和原始格式映射逐步移入各引擎 adapter；公共平台注册表保留业务身份与统一字段语义。Gateway 继续是子进程边界，TaskService 继续是业务入口。

| 新契约 | 必需内容 |
| --- | --- |
| EngineDefinition | engineId、版本、安装状态、健康状态、可用操作、平台/媒体能力、输出/取消/续跑能力、账号要求 |
| EngineAdapter | 预检、生成运行规格、规范事件/错误、原始数据映射、媒体获取能力；不自行绕过 Scheduler |
| EngineSelection | 当前研究允许集合、默认偏好、实际选择、版本与理由，研究开始时固定快照 |
| TaskAttempt | taskId、attemptId、engineId/version、有效配置、账号资源引用、独立输出目录、终止原因 |
| NormalizedRecord | 公共业务身份、时间/数值/缺失语义、父评论/内容关系、URL、来源观察与内容版本 |

新输出使用 tasks/{taskId}/attempts/{attemptId} 管理，开发与安装版含义一致。跨引擎实体去重采用平台与内容身份，engineId 仅作为采集来源观察，不参与“这是两个不同消息”的判断。历史共享文件保持可读，加完整性验证，迁移过程不删除或批量移动用户旧数据。

账号和浏览器 profile 默认按 engineId/platform/accountId 隔离，不能假设不同引擎的登录态兼容。资源锁按实际占用的 profile 或浏览器连接标识获取，用户界面仍尽量只显示“该平台已登录/需要登录”。

候选实施顺序：

| 引擎 | 定位 | 当前确认程度 | 进入正式列表的要求 |
| --- | --- | --- | --- |
| MediaCrawlerAdapter | 包装当前七平台引擎 | 已有产品采集基线，媒体还需接通 | 原有能力不回退，独立输出与规范事件通过 |
| Crawl4AIAdapter，候选 | 补充普通网页、文章详情和浏览器页面抽取 | 官方提供浏览器控制、正文/结构化抽取；未在本项目验证社交平台能力 | 完成 Windows 打包与一项真实重叠能力验证，才能列为可替换引擎 |
| 官方 API / Feed adapter，后续扩展 | 机构消息、公告、RSS 等来源 | 本次没有选定具体服务或实现 | 明确能力范围和来源；仅互补时不声称可替代全部社交采集 |

Crawl4AI 官方文档说明了页面抓取、结构化内容抽取和浏览器/代理/会话配置能力；这是选择候选进行验证的依据，不证明它能接替现有七平台的所有登录、搜索或评论能力。[项目文档](https://docs.crawl4ai.com/)、[运行配置](https://docs.crawl4ai.com/core/browser-crawler-config/)

每个新增独立引擎都设短期选型验证关口：维护与打包可行、输出可隔离、可停止、至少一个与 MediaCrawler 或其他已安装引擎重叠的平台操作能真实执行并规范化。若候选只有互补能力，明确标注互补，继续选择可完成重叠验证的候选；不能用 fake engine、同一底层的重复包装，或彼此不相交的功能宣称完成替换验收。

自动切换只在已勾选且满足相同请求能力的引擎之间发生，默认最多一次受控切换。先确认原进程停止、部分结果归档，再建立新 attempt；去重后归并。登录失效、验证码、平台限制、用户停止不作为绕过限制而切换的理由。改动勾选默认只影响新研究；当前研究保存原选择快照，用户可通过停止操作终止它。

首版保持单采集进程。API 分析和媒体处理采用各自有限并发；达到账号/资源隔离和独立输出验收后，再根据实测扩大爬取并发。

**七、只留 AI 采集，同时保留必要控制**

删除的是面向用户的手动创建路径，包括 /new 页面、独立平台/关键词/数量表单、侧栏“新建任务”和相关启动偏好。所有新采集任务必须关联一个研究或明确的研究补采动作，任务平台/类型/目标由规划与能力验证生成。

保留 TaskService、平台请求校验、任务/结果查询、停止和诊断能力。旧的无研究归属手动创建 HTTP 路径在新 UI 迁移后停用或限制为内部兼容用途；不能只隐藏页面、仍把直接创建当作常规产品入口。ToolRegistry 通过研究上下文创建子任务，关联关系由服务端设置，模型不能通过任意 researchId 获得其他研究权限。

用户可以在自然语言问题中给定平台或帖子链接，也可以展开“来源范围”勾选平台与允许引擎。这属于研究范围选择，不恢复低层手动 crawler 表单。界面保留“停止研究”“处理登录”“继续未完成研究”“查看关联任务/证据”，避免 AI 黑箱执行。

原 R14 的手动创建重复提交问题随页面移除而收敛；新的“开始研究”仍须具备提交保护与后端幂等键。历史任务和结果在报告/资料详情中只读可访问，不能因前端精简而丢失。

**八、前端收敛为三个入口**

| 主导航 | 默认展示 | 按需展开 |
| --- | --- | --- |
| 研究 | 研究问题、标准深度、开始按钮、当前研究进度 | 时间/平台范围、允许引擎、预算摘要、登录操作、关联子任务 |
| 报告 | 报告标题、研究时间、覆盖范围、完成/部分状态、搜索 | 关键论断、原文证据、视频时间点、来源贡献、方法与限制、导出 |
| 设置 | API 服务连接、来源与引擎、存储与网络 | 账号登录、能力检测、数据清理预览、诊断和兼容连接说明 |

现有工作台统计收进研究页的小摘要；任务列表进入研究详情；结果中心成为证据抽屉；账号页收进设置并支持运行中的就地登录；AI 工作区成为默认首页。API Key 管理沿用安全凭据存储，默认不显示技术模型名和 Endpoint。

首次使用仅完成连接 API；可用引擎默认勾选，所需平台在第一次用到时提示登录。首页可输入：“研究最近一个月新能源汽车的用户反馈，覆盖视频和文字，区分真实问题与营销内容。”模型解析范围并显示一句可理解的执行摘要；信息足够时直接在既定预算内开始，缺少影响结果的关键信息时才提问。

运行页显示业务进度，例如“已获得 860 条消息，去重后 420 条；视频处理 6/10；正在核对相互矛盾的说法”。不再向普通用户展示“同步 Agent API”、PID、CLI 或数据库术语。失败时说明可行动原因，例如“一个平台需要登录”“视频音轨未解析”“达到本次预算，已保存部分报告”。

报告页默认阅读结构化产物，模型最终自由文本只作为说明。关键结论旁可打开引用片段；视频来源能定位到时间段。导出直接提供 Markdown 和可阅读的 PDF，并有定位文件操作；内容与屏幕报告使用同一个 ReportResult，不能导出时再由模型重写一份。对第三方网页链接只允许安全协议和受控打开，不扩大 WebView 权限。

建议可用性验收：让未参与开发的用户执行连接、发起研究、处理一次登录、找到引用、导出并定位文件。目标是完成常规连接时不需要解释模型 ID/Endpoint，至少 4/5 名试用者可以独立完成整条流程；这是拟定验收目标，尚未做用户测试。

**九、数据/API 契约与升级策略**

新增数据围绕实际功能逐项落地，不提前建立空框架。建议最小持久化实体如下：

| 实体 | 保存内容 | 不保存的内容 |
| --- | --- | --- |
| ResearchRun | 问题/范围、预算、计划/路由版本、允许引擎、状态、停止原因、关联任务 | 凭据、内部推理 |
| ResearchStep / AnalysisBatch | 批次输入版本、完成水位、attempt、模型 usage、安全错误 | 不复制 crawler 状态机，不保存原始供应商异常 |
| Evidence / EvidenceSpan | 固定内容版本、来源、事件/原始组、字符或时间段、模态、解析质量 | URL 中的令牌/临时访问签名 |
| ClaimEvidence / WeightVersion | 支持/反驳关系、权重特征、提出/实际值、可见依据、规则版本 | 用模型自评伪造的真实标签 |
| MediaAsset | 指纹、私有路径引用、时长、覆盖、处理状态、保留期 | 不把媒体二进制写入普通 JSON 或前端状态 |
| Report | 结构化报告、证据清单版本、系统限制、导出引用、生成元数据 | API Key、任意文件路径权限 |
| Connection / Engine settings | 非秘密连接、能力状态、引擎启用与版本 | 明文 Key 或跨引擎复制的登录态 |

普通界面隐藏模型名，不代表审计数据也删除实际模型版本。版本保留为内部可读元数据或方法详情，用于重现来源处理差异，避免运行期间服务升级后无法解释结果变化。

拟新增/调整的接口由现有 TaskApiClient 统一承接：

- 连接创建/凭据设置/能力检测，响应只包含非秘密信息；前端把多步保存包装成一次“连接”动作。
- GET /api/engines：已安装、已启用、健康状态及能力矩阵；更新勾选需验证有效集合。
- POST /api/research：question、depth、可选范围与引擎集合、幂等键；返回 researchId。
- GET /api/research/{id}：阶段、计数、关联任务、预算、部分结果与报告 ID；另提供受保护的业务事件。
- POST /api/research/{id}/cancel 与 /resume：只影响本研究拥有的工作，按已保存检查点执行。
- GET /api/reports/{id} 及其 evidence 查询：结构化产物、固定版本和受控片段。
- POST /api/reports/{id}/export：生成受控导出并返回 exportId；打开操作由该 ID 定位。

首次实现研究/证据表时从当前 schema v9 向前迁移。升级前备份；旧任务保留并标记 legacy，不制造不存在的研究关系。旧启动偏好和 /new 路由迁移到研究首页。新版本数据库不能直接交给旧程序写入；回退使用升级前的备份，并说明新版本运行期间产生的资料如何保留。

SDD 仍将无持久研究/报告、真实模型/平台验收和视频工作流列为当前边界；N04 的受限图像/音频基础已通过本地契约门禁，但不替代这些后续目标。进入相应阶段时更新 SDD/HANDOFF，不把方案提前写成已完成能力。

**十、具体执行表**

状态更新至 2026-10-09：N00-N06 已在源码中完成；N01/N02/N03 的相关结论已在 V2-R1 重新验收，N04 的本地契约门禁已关闭 R08/R16，N05 的持久性/API 本地验收已通过，N06 关闭 R13 的 dev/release output consistency。N07 的 catalog-only `yt-dlp` lifecycle/adapter 已从 GPL PyInstaller executable 迁移为精确 PyPI wheel + CPython Embedded runtime；历史 Gate F/Gate L、profile 和 secret-scan artifacts 保留为旧 runtime 溯源，不构成新 runtime 验收。2026-10-03 的新 Gate F/Gate L、最终 full regression、strict upstream verification 和 engineering redistribution review 已完成；N07 正式 COMPLETE。N08 已在 Settings 交付「引擎」管理页（catalog/安装/更新/卸载/启用禁用/健康/版本/能力、安全错误码与本地轮询）以及 Research `allowedEngineIds` 客户端契约，`/api/engine-catalog` 新增 `currentVersion`；首次独立审核 FAIL 后，N08 整改补齐 creation-time resolve/freeze、空/未知 ID 拒绝、最小 Research 创建/查询/历史快照和 Engine 异步保护。第二次独立复审已关闭 R-N08-01–09，N08_IMPLEMENTATION=COMPLETE、N08_REVIEW=PASS、N08_ACCEPTED=YES、V2_6_PASS=YES，Gates A–O PASS。R-N08-10 保留为 artifact provenance schema 的 P3、非阻塞债务。N09-RF v15 remediation is `FIX_IMPLEMENTED` and awaits independent re-review; it does not authorize N10. R09/R14 保持 OPEN，完整 N16 未提前实施。Commercial readiness 仍为 NO：MediaCrawler upstream commercial authorization、Windows code signing、SmartScreen/reputation 和最终 release acceptance 不由 N07 optional-engine engineering review 关闭。真实模型/平台 Agent E2E、视频和 clean-install 安装验收仍由后续阶段承担。估算单位为人日，按熟悉项目的开发者计，包含该项局部测试和文档；不包括真实平台等待、外部账号采购、额外新增平台以及候选引擎选型失败后的完整重做。涉及新功能的全量与真实验收在 N18/N19 单列。模块名称为拟实施位置；待执行行中的“拟新增”不表示文件已经创建。

| 编号 | 执行任务与交付物 | 主要改动位置 | 前置依赖 | 人日 | 验收标准 |
| --- | --- | --- | --- | --- | --- |
<a id="v2-execution-table"></a>
| N00 | DONE：冻结 V2 契约、能力矩阵和迁移范围；明确 API 连接、研究、证据、引擎身份 | SDD/HANDOFF、公共契约 | 无 | 1–2 | 五项需求均有接口、界面与验收映射；旧状态与新目标分开 |
| N01 | DONE — V2-R1 revalidated：修复应用所有权清理与导出越界；添加删除预览 | settings.py、result_service.py、安全测试 | N00 | 3–5 | 无任务时用户原文件保留；junction 越界失败；目录归属可证明，覆盖 R01/R02 |
| N02 | DONE — V2-R1 revalidated：统一任务默认设置/代理/账号互斥、提交幂等和 worker 恢复 | task_service.py、settings.py、account.py、api.py | N00、N01 | 3–4 | AI 和服务入口配置一致；故障不拖死队列；恢复不重复采集，覆盖 R03/R05 |
| N03 | DONE — V2-R1 revalidated：内置 API 服务目录与自动模型角色路由，沿用凭据存储并交付最小连接卡 | model_settings.py、model_adapter.py、model_catalog.py、model_router.py、Settings/TaskApiClient | N00 | 2–3 | 选服务+Key能运行文本研究；无模型名/Endpoint 必填；Key仅到绑定服务 |
| N04 | DONE：能力快照、受限 image/audio 请求、能力探测、结束原因/资源预算与 SSE 脱敏边界；本地契约门禁通过 | model_adapter.py、model_capabilities.py、capability_probe.py、model_settings.py、Settings/TaskApiClient、能力测试 | N03 | 2–3 | 文本、工具、结构化输出及内部 image/audio 能力分别验证；截断不算完成，覆盖 R08/R16 相关边界；不宣称视频工作流 |
| N05 | DONE：持久化 ResearchRun/attempt，异步研究 API、预算、取消与恢复 | research.py、task_repository.py、api.py、AgentRuntime、TaskService | N02、N03 | 3–5 | 即时返回researchId；重启恢复；只管理本研究子任务；不整轮重放 |
| N06 | DONE：Installable Multi-Engine Registry Foundation；引擎注册、安装状态、能力矩阵、MediaCrawlerAdapter、统一输出和安全账号引用 | engine.py、runtime.py、platforms.py、task/research repository、api.py | N02 | 3–4 | 多 fake engine 泛化；无隐藏 MediaCrawler fallback；dev/release 输出一致；启用状态、选择、Task/Research 版本快照，覆盖 R13 |
| N07 | COMPLETE：catalog-only yt-dlp wheel/runtime 安装、适配与受控切换已实现；2026-10-03 新 Gate F、installed-app Gate L、最终回归、strict upstream verification 和 engineering redistribution review 已通过，历史 executable Gate F/Gate L 不迁移为新证据；commercial release 仍为 NO | engine.py、runtime.py、task/result service、api.py、packaging | N06 | 4–7 | 至少两个独立真实引擎有一项重叠平台/操作通过；停止、部分结果、去重、exact artifact inventory、license/notices retention 和 redistribution engineering review 均已验证 |
| N08 | COMPLETE（N08_IMPLEMENTATION=COMPLETE，N08_REVIEW=PASS，N08_ACCEPTED=YES，V2_6_PASS=YES）：Engine 管理 + 创建时冻结 Research 允许集合 + 当前 AI Workspace 内最小持久创建/查询/历史快照区；N09 可被规划，但本次 closeout 未开始 N09 | research.py、api.py、pages.tsx、researchPane.tsx、task.ts、http/mock客户端、tests、scripts/n08_e2e.py、docs | N03、N04、N06 | 2–3 | R-N08-01…09 CLOSED，Gates A–O PASS，证据见 [验收记录](N08_REMEDIATION.md)；R-N08-10 为 artifact provenance schema 的非阻塞 P3；R09/R14 OPEN，不关闭完整 N16 |
| N09 | `N09_RF_REMEDIATED_PENDING_INDEPENDENT_REVIEW`：schema v15 makes `ResultFile.id` / datasetId the only Evidence instance namespace (`UNIQUE(dataset_id, record_ordinal)`), quarantines ambiguous v10-v14 migration history, never treats equal stat metadata as proof, preserves exact source IDs, and shares bounded redaction/serializer plus frontend evidence-status contracts. R04=`REFACTORED_PENDING_INDEPENDENT_REVIEW`; all findings are `FIX_IMPLEMENTED`, not independently accepted. See [architecture decision](N09_EVIDENCE_ARCHITECTURE_REFACTOR.md) and [Evidence](EVIDENCE.md). | result_service/result_discovery/record_readers/evidence_capture/evidence_read/evidence_verify/legacy_reader/evidence_identity/safe_serializer/redactor/schema_manager/result.py/evidence.py/evidence_repository.py、analysis_service.py、api.py、contract.py、task_repository.py、scripts/n09_e2e.py、scripts/n09_refactor_e2e.py、scripts/r04_repro_baseline.py | N02、N06 | 3–5 | 原文件替换可识别且历史内容恒定来自 snapshot；managed 永不回退 raw；同 task/type ResultFile 不串 data；迁移歧义 fail closed；独立复审前不进入 N10 |
| N10 | 多平台批次规划、去重/转载/独立组、全量处理计数和分层分析 | ResearchService、AnalysisService、ToolRegistry | N05、N09 | 3–5 | 突破单数据集200条限制；已采集与已分析分开统计；长记录不整页消失，覆盖 R11 |
| N11 | 接通平台媒体获取、字幕/音轨/抽帧、缓存与作业边界 | 引擎媒体能力、拟新增 media_service、打包资源 | N04、N06、N09 | 3–4 | 至少两个现有视频平台可取得测试媒体；每段可归属/停止；媒体缓存不越界 |
| N12 | API 语音+视觉闭环或已验证原生音画路径，时间轴证据 | ModelAdapter、MediaService、EvidenceSpan | N04、N11 | 4–6 | 语音、屏幕文字、画面证据与时间戳可回查；缺失覆盖不伪装完整 |
| N13 | 论断/矛盾抽取、来源与平台先验、证据加权和版本记录 | AnalysisService；拟新增 evidence_scoring | N09、N10 | 4–6 | 权重由模型提出并调整；代码可重算；同稿100次不变100份证据；反证能降级结论 |
| N14 | 自适应采集分配、探索/反证预算、收敛与停止原因 | ResearchService、Planner、ToolRegistry | N05、N10、N13 | 2–4 | 依据独立信息收益调整来源；不超用户预算；单渠道可用时安全降级 |
| N15 | 受校验加权报告、视频引用、系统限制、Markdown/PDF导出 | AnalysisService、ReportResult、ResultService、报告渲染 | N09、N12、N13、N14 | 3–4 | 报告直接交付结构化产物；空引用/伪造引用被阻止；采样限制必达，覆盖 R06/R10/R12 |
| N16 | 三导航、AI唯一创建入口、研究进度与报告证据阅读 | App.tsx、按页面拆分的组件、统一TaskApiClient | N05、N08、N15 | 3–4 | /new移除并迁移；切页/刷新不丢研究；停止、登录、引用和导出可找到，覆盖 R09/R14/R15 |
| N17 | 旧Profile/任务/结果/启动偏好迁移、取消恢复闭环、诊断 | repository迁移、DesktopRuntime、Settings、ResearchService | N05、N06、N16 | 2–3 | 升级保留旧数据和凭据；无孤儿进程；回退路径与新资料保留明确 |
| N18 | 性能、安全、权重和视频离线基准；前后端集成回归 | tests、合成数据、固定媒体样例、前端交互测试 | N07、N12、N14、N15、N16、N17 | 3–5 | 规模计数准确、控制面不阻塞、权重可复现、视频覆盖可核对，覆盖 R07 |
| N19 | 真实 API/平台/多引擎/视频 E2E、全新 Windows 安装与发布报告 | 测试脚本、packaging、installer、版本manifest、文档 | N18 | 3–5 | 至少一个真实API服务完成全链；至少两个独立真实引擎的重叠能力、视频引用、升级/安装验收留证（两引擎只是最低门槛） |

合计约 56–87 人日。单人全职约 11–18 周；两名能分工的开发者加兼职测试，考虑依赖和集成，建议按约 7–11 周规划。表中已将原审查必要修复并入，没有再额外叠加初版 A–D 的全部工期。对新增独立引擎、供应商文件 API 和 Windows 媒体打包的不确定性，在 N04/N07/N11 早期验证，必要时重新估算。

可并行关系：N03 与基础安全/任务修复并行；N05 与 N06 在 N02 后并行；N07/N08 与证据层并行；N12 的音画处理与 N13 的文本证据权重并行。N15 是报告集成节点，N18/N19 是完整验收，不用 mock 通过替代真实能力证明。

**十一、阶段交付与是否完成的判定**

| 里程碑 | 完成内容 | 用户实际得到什么 |
| --- | --- | --- |
| M1：简单连接与研究骨架 | N00–N06，按依赖完成 | 无技术模型配置；AI创建研究；基础安全修复；研究可保存和控制 |
| M2：多源文本研究与可选引擎 | N07–N10、N13/N14 的文本部分 | 真实引擎选择、多平台批次、去重、自动权重、可追踪研究；视频仍须按实际状态显示 |
| M3：完整视频与报告体验 | N11–N17 | 音画证据、时间戳引用、加权报告、三导航、只有AI创建、旧数据迁移 |
| M4：规模与安装验收 | N18–N19 | 有离线质量/性能指标与真实E2E证据，可按发布范围交付 |

只有 M4 完成，才将本次五项需求整体标为完成。M1/M2 是可验证的阶段版本，不把文字摘要当作视频理解，不把 fake adapter 当作独立引擎替换，也不把抓取总数当作实际分析数量。

**十二、最终验收清单**

N00 同时冻结两套样例和门槛。离线规模样例包含 5,000 条候选、至少 1,000 条去重后有效正文，覆盖至少四个平台标签、三类来源与预置反证；固定纳入的 1,000 条都必须进入语义处理流程，结构化抽取成功率目标不低于 95%，失败与未处理项明列并影响 partial 状态。不能临时缩小“纳入集合”来通过测试。另做真实多源样例：至少三个可用平台、200 条去重有效消息，以及至少两个视频平台的 10 个可获取视频、合计不少于 10 分钟；数据不足即记录未通过该完整门槛，不用合成记录补成真实验收。

独立人工标注集与调参集分开。初拟质量门槛：来源组识别 precision≥95% / recall≥90%，抽检事实论断的引用支持率≥90%，预置关键反证召回≥85%，视频引用全部在有效范围内且至少90%的抽检时间点误差≤2秒；去重幂等、伪造引用拒绝和系统限制继承要求100%。人工样本数、标注规则、时间戳容差及阈值在N00固定并记录依据；需要修改时先改版本和验收计划，再重新测试，不能看完结果后移动门槛。这些是建议目标，不是本项目已经达到的质量指标。


| 领域 | 硬性验收 |
| --- | --- |
| API易用性 | 在已支持的服务预设上，用户无需知道模型名、Endpoint或协议即可完成连接；不向未选择的服务发送Key；能力检测与真实调用一致 |
| AI唯一入口 | 用户不能从常规UI创建独立手工crawler任务；自然语言/范围选项能发起研究；停止、登录和恢复可用 |
| 引擎选择 | 未启用或不在本次研究允许集合内的引擎绝不运行；多引擎重叠能力成功（至少两个独立真实引擎的一项重叠能力只是最低门槛）；结果实体不因引擎不同被重复计数 |
| 视频 | 至少两个现有视频平台的真实样本通过；另有静音、音画矛盾、无字幕、无法取流、超长和中断样例；报告能定位对应时间段并说明覆盖 |
| 大量数据 | 5,000条候选的合成/固定语料研究链可运行；100k记录索引压测；采集/去重/分析/引用计数可核对；不能用改变上限绕过实际平台约束 |
| 自动权重 | 用户无需手配；同稿跨平台重复不放大独立支持；引擎切换不改变来源信誉；新反证可改变结论；权重与代码重算一致；预算不被模型提高 |
| 信息可信度 | 每项事实观察有可定位证据或明确不足标记；系统限制不可被模型删去；权重敏感结论可见；观点与事实区分 |
| 质量基准 | 建立独立人工标注的论断/来源组和媒体时间段样例，评估引用支持率、独立来源分组、反证召回与视频定位误差；不能仅由同一模型自评通过 |
| 可恢复性 | 切页、刷新、取消、重启及外部请求结果未知都有明确状态；已确认完成批次不重复；未知远端请求先核验、不能核验则待处理并提示可能计费；无孤儿进程；已完成证据不丢 |
| 性能与费用 | 压测预览/分析同时进行时健康及停止接口P95目标<200ms；记录机器与数据；按预算停止，费用估算缺项明确 |
| 前端 | 三个主导航；默认一处输入发起研究；报告→证据→视频片段→导出文件可找到；试用者完成流程的结果留档 |
| 交付 | 当前P1修复回归；产品源/引擎源/锁文件/安装包一一对应；全新Windows安装、升级和真实模型链验证，文档如实标记能力 |

实施优先顺序是：先统一安全与任务规则，同时验证 API 自动接入；再打通持久研究和引擎契约；以版本化证据承接多源文本与视频；最后交付自动加权报告、精简前端和真实安装验收。这一顺序让模型自动化建立在可核验的数据和可控制的执行能力上。
