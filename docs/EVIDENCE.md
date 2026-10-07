# Versioned Evidence（N09）

Evidence 是版本化、可复核、可引用的产品证据层，位于 Result Center 与 Analysis/Report 之间。它不是 Result Center 的重命名：ResultService 仍负责 task/dataset 归属、发现、预览/导出兼容和原始结果访问边界；`SQLiteEvidenceRepository` 只负责不可变 Evidence snapshot、稳定身份、版本、provenance、来源完整性和规范化证据元数据。数据流保持 `Task → Engine/Platform → Result Center → Evidence → Analysis → Report`。AI / Model / ToolRegistry 不获得任意 filesystem、SQLite、result path 或 evidence file path 能力，未来只能通过产品服务层使用 Evidence ID。

## 统一历史读取契约（N09 最重要 contract）

对于 Evidence-backed dataset（存在 authoritative dataset marker）：

- **历史内容权威来源 = 不可变 EvidenceVersion snapshot**。Result Center 的 preview/search/pagination/export 与 Analysis 输入全部从 snapshot 生成；
- **当前 raw source 只用于完整性验证**：重新计算 fingerprint 并把当前 observation（verified/changed/missing/unverifiable）写入 `evidence_verifications`，绝不能成为 changed/missing 记录的历史内容来源；
- 即使 source 当前仍一致，内容也统一来自 snapshot —— 不存在 verified 走 raw source、changed 走 snapshot 的两套读取语义；同一个 EvidenceVersion 任何时间读取内容恒定；
- source 被替换：返回 snapshot A + `integrityStatus=changed`（不是 B + changed）；source 缺失/截断：snapshot A 仍可读 + `integrityStatus=missing`；export 导出 snapshot，绝不导出 mutation 后的 B；search 只搜索 snapshot 内容；
- **No raw fallback invariant**：Evidence-backed dataset 中任何 expected logical record 都必须有 EvidenceVersion。预期 ordinal 缺少 EvidenceVersion（人为删除、损坏）是 evidence inconsistency：该记录 fail closed —— 投影一条空 integrity record（content 为 null、raw 为 `{}`、无伪造 provenance），整个 dataset 标记 `unverifiable`，**绝不把 current raw B 填进去当历史**。raw source record 永远不能直接成为 historical output；
- 旧任务（legacy_unverifiable）没有 marker 也没有 snapshot，继续走旧 Result Center compatibility path，且必须显式 `legacy_unverifiable`，绝不冒充 verified。

## JSONL logical-record contract（单一权威 parser）

所有消费 JSONL 结果文件的路径 —— discovery 计数、task-owned range 读取、Evidence capture、Evidence verification、preview/pagination/search/export —— 共用 `backend/jsonl_records.py` 的 `iter_jsonl_records`，不存在第二套 parser：

- **blank line**（纯空白，LF 或 CRLF）：不是 logical record，不产生事件、不占 ordinal；blank 永远不会制造 ordinal gap；
- **logical ordinal**：只对实际解析成功的 JSON object（业务 record）递增；解析成功但不是 object 的行不是业务 record，跳过且不占 ordinal（与历史 Result Center 计数一致）；
- **malformed non-blank line**：产生 parse-failure 事件并携带 1-based physical line（仅供诊断），不静默忽略、不占 ordinal；
- **physical line**：只用于诊断；归属、capture、verification 全部使用 logical ordinal。

Task-owned span 语义（`ResultService._span_walk`）：owned records 为 `[start, end)`。malformed 行在 logical position `v` 时：

- **capture**：`start <= v <= end`（含两端）→ 整个 dataset capture 失败（parse_error、0 行）。含上界意味着「A + malformed tail」这类 discovery 把 malformed 行归属给本 task 的文件，必须 fail closed；`v < start` 属于更早 task 的 span，跳过 —— 不扩大本 task 的失败范围；
- **reads/verification**：`start <= v < end` → 源不可读（dataset parse_error / 记录 unverifiable）；`v >= end` 的 appended tail（包括 malformed tail）根本不解析 —— 有界遍历，不为 summary 或读取扫描整个共享日文件。

## EvidenceVersion 不可变 vs EvidenceVerification 当前观察

两行分离（schema v12）：

- `evidence_versions` = capture 时的事实，**插入后永不 UPDATE**：evidenceVersionId、evidenceId、logical identity、snapshot_json、content_hash、taskId、capture 时 datasetId、datasetType、recordOrdinal、platform、engineId/engineVersion、operation、capturedAt、capture 时 integrity（verified/unverifiable）、createdAt。历史 provenance（含 `provenance().datasetId`）永远是 capture 时值；Result discovery 后来产生的新 dataset locator 只写入 verification，绝不「刷新寻址」改历史行。
- `evidence_verifications` = 可变的当前 source observation：integrity_status（current）、last_verified_at、current_source_locator（最近一次观察使用的 source 文件 locator，diagnostics）、current_dataset_locator、verification_error。API 对外使用 currentIntegrityStatus（`integrityStatus` 字段读 verification）。

## Dataset state authority（marker-first）

**三层状态层次**：

- `EvidenceVersion` = immutable historical fact；
- `EvidenceVerification` = 每条 version 的当前 source observation；
- `evidence_datasets` marker = **当前 authoritative dataset-level state**（status、当前 dataset locator、source size/mtime_ns、captured/updated 时间）。

`dataset_status()` 权威顺序：**先读 marker**。marker 存在 → 返回 marker.status + version count；「有多少 verified EvidenceVersion rows」永远不能反推 dataset state —— 首次 capture verified 后 source 坏掉、re-capture 失败写入 parse_error marker 时，旧 verified rows 仍在（历史 snapshot 必须保留），但 dataset status 是 parse_error，不是 verified。只有 marker 不存在（防御性异常）时才由版本行聚合最坏状态；无 marker 无行 = legacy_unverifiable。

状态语义：成功 capture → `verified`；source 改变（targeted verification）→ `changed`；source 解析失败 → `parse_error`；source missing → `missing`；source 恢复成 original → 可重新 `verified`。Evidence snapshot 永不变。N09 不保存完整 mutation history。

**Failed re-capture semantics**：re-capture 失败绝不删除旧 immutable snapshots —— 旧 EvidenceVersion 仍可读，但 dataset current state 不假装 verified。

## R04 复现（pre-fix，绑定 frozen baseline）

2026-10-05 首审整改后用 `scripts/r04_repro_baseline.py` 对 **N08 frozen baseline `4cccd86`** 复现：脚本在临时 detached git worktree 检出基线 commit（不改动用户主 working tree），在该 worktree 内 import 旧 backend 并以真实 assertions（非 print-only）证实旧失败模式；artifact（`data/n09-r04-repro/<timestamp>/artifact.json`，gitignored）携带 baselineCommit/command/platform/startedAt/finishedAt/checks/reproductionConfirmed。早期实现前的手工脚本记录保留在 `data/n09-r04-repro/r04_repro.py`（gitignored）：

| 场景 | 操作 | 旧实现行为 | failure |
| --- | --- | --- | --- |
| A 覆盖 | Task A 索引 record A，同一路径替换为 record B | Task A 读到 B，状态仍 `available` | 证实 |
| B 重排 | 原 A,B,C 改为 B,A,C，Task 引用原 range | Task 静默读到 B,A,C | 证实 |
| C 截断 | 原 A,B,C 截为 A | 读 total=1、状态 `available`，B/C 静默消失 | 证实 |
| D 追加 | 原 A,B 追加为 A,B,C,D | 旧 range 仍正确读 A,B（合法行为，N09 保留） | 基线正确 |

N09 的回归测试（`tests/test_evidence.py`）在实现前先行编写，先失败后修复。

## Evidence identity

**Base logical source identity**：`platform + dataset type + platform record ID`，经无歧义编码后使用：

- platform record ID 存在时，identity key 先做 canonical JSON tuple（`["platform-record", platform, datasetType, platformRecordId]`，length-delimited，字符串歧义不可能碰撞）再做 SHA-256，得到定长 opaque digest。logical identity = `platform:datasetType:<sha256 digest>`；evidenceId = `source:<digest>`；
- **duplicate occurrence**：同一 dataset 内同一 platform record 再次出现时，evidenceId = `source:<digest>#occ:<absoluteOrdinal>`。`#occ:` 段与 digest/平台 ID 命名空间**结构性隔离** —— 真实 platform record ID 即使恰好形如 `dup~dup:3`，也只会落在自己的 digest 后面，**不可能**与合成 duplicate 标记碰撞（首审的 `~dup:<ordinal>` 后缀与平台 ID 同命名空间，crafted 真实 ID 可碰撞，已废弃）；
- 没有 platform record ID 时使用内部命名空间 `internal:<taskId>:<datasetType>:<absoluteRecordOrdinal>`，与 platform 空间前缀分离，且 ordinal 天然 occurrence-unique；真实 platform ID 即使是 `internal:xxx` 也仍处于 `platform:dataset:<digest>` 空间；
- human-readable `platformRecordId` 作为 metadata 保留在 version 行与 snapshot 中（bound 256 B）；digest 只用于 identity，不替代可读字段；
- **cross-engine**：digest 输入不含 task/engine/dataset UUID —— 不同 Engine 采到相同真实 platform record 时 logical source identity 相同；EvidenceVersion/provenance 当然各自独立保留，绝不按 recordId 合并或覆盖；
- **duplicate detection 的 authority**：基于当前完整 logical dataset traversal + persistent Evidence rows 的 digest 集合（capture 开始时从已有行 seed），绝不依赖之前函数调用的内存状态。registry reset 后 re-capture 不会 mint 重复 identity；已有 ordinal 的 identity 是 capture 时不可变事实，re-capture **原样复用**，绝不重新编号。同一 source dataset re-capture 的 identity mapping deterministic（分页/restart/re-capture 一致）；
- Analysis 直接引用 Evidence evidenceId 作为 SourceRef recordId（capture 已保证 occurrence-unique），不再依赖临时 collision repair；legacy 记录仍用旧 fallback（`internal:<taskId>:<datasetId>:<position>` + 确定性 `~n` 兜底）。

## EvidenceVersion 与 snapshot

每次产品正式 capture 的 record 拥有一个不可变 EvidenceVersion（行即版本，见「幂等 capture」）。它回答：这是什么记录、来自哪个平台/任务/dataset/engine、engine version、采集时间、发布时点（含精度）、当时实际保存了什么、内容 hash、来源文件后来有没有变化。

Snapshot 是 capture 时生成的安全、规范化、有界 JSON，字段包括：`schemaVersion`、`logicalIdentity`、`evidenceId`、`platform`、`datasetType`、`platformRecordId`、`taskId`、`datasetId`、`recordOrdinal`、`engineId`、`engineVersion`、`operation`、`capturedAt`、`publishedAt`、`publishedAtRaw`、`timezone`、`timePrecision`、`title`、`content`、`contentTruncated`、`author`、`metrics`、`relations`、`contentHash`，以及（当整体序列化不超限且 sanitize 未截断时）`rawSanitized`。Snapshot 先经过 bounded sanitizer（Cookie、Authorization、API Key、auth/sig/signature、modelApiKey、proxy 密码、签名 query/fragment、header 文本、browser state 一律不会进入持久化 snapshot）；来源 URL 经过 `redact_url`（含 fragment 逐 key redact，无法安全解析时保守删除 fragment）。超限时丢弃 rawSanitized 并置 `snapshotTruncated=true`，绝不 OOM。

所有公开限制按 **UTF-8 bytes** 执行，绝不按字符数：单条 record canonical 序列化上限 `MAX_EVIDENCE_RECORD_BYTES` = 32 KiB、snapshot 序列化上限 `MAX_EVIDENCE_SNAPSHOT_BYTES` = 16 KiB、content = 8 KiB、title = 1 KiB、author = 512 B、platformRecordId = 256 B、sourceUrl = 2 KiB、metric raw = 256 B、relation id = 256 B。bounded sanitizer（`sanitize_recursive_bounded`）在遍历过程中实时消费预算：MAX_DEPTH=16、MAX_NODES=4096、MAX_LIST_ITEMS=1024、MAX_DICT_ITEMS=512、MAX_STRING_BYTES=32 KiB、MAX_TOTAL_BYTES=32 KiB；超限立即停止（迭代式遍历，1000 层嵌套不会 RecursionError），命中任何 budget 的 record 不得 fingerprint、以 unverifiable 捕获。绝不先 `json.dumps(巨大对象)` 再判断大小；最终 `len(snapshot_json.encode("utf-8")) <= MAX_EVIDENCE_SNAPSHOT_BYTES` 是硬验证。

**Truly bounded traversal（二次整改）**：宽 dict 遍历用 `itertools.islice` 边迭代边消费预算，**绝不** `list(value.items())[:N]` 先 materialize 全部 entries —— 250k keys 的 dict 只访问 `MAX_DICT_ITEMS` 个条目（instrumented mapping 测试计数证明）。宽 list 同样只取前 `MAX_LIST_ITEMS`。巨大 string 只做一次完整 UTF-8 encode（encode 一次 → 有界 slice → decode 一次），byte boundary 依然精确（slice 按字节切，decode 丢弃被切断的 code point）。bounded capture 沿 source insertion order（Python JSON parser 本身保持 object order），不在 250k keys 上做全量 sorted。

Evidence capture 只由 ResultService / EvidenceRepository 受信边界完成；AI 不得自行复制原文件。

## Provenance 与跨引擎

每个版本行保留 taskId、datasetId、datasetType、record ordinal（source 文件绝对序号）、engineId、engineVersion、operation、capturedAt。MediaCrawler 与可选 Engine 采到逻辑上相同 platform content 时，logical identity 相同但两行 provenance 全部保留（N09 不做近似去重；N10 的 MinHash/LSH、repost group 基于这些 provenance，不能回头找已被丢掉的来源）。

## Source integrity（R04）

Capture 时对每条 record 的 sanitized canonical 序列化（`json.dumps(sort_keys, separators=(",",":"))`）计算 SHA-256 content fingerprint，作为来源完整性主依据。不比较 whole-file SHA（合法 append 会改变整文件 hash）、不依赖 mtime/size 证明内容 —— mtime/size 只作为 **cheap invalidation metadata**（见下），绝不能证明「source verified」。

验证时重新读取同一 ordinal / range、重新规范化、重新 hash 并比较，可检测：内容覆盖、记录修改、记录重排、截断、缺失、无法解析。文件尾部正常 append 不影响旧 range。

- 读取路径（preview/search/export/analysis 共用的 `get_records`）在流式遍历时就地逐条验证：历史投影来自 snapshot，当前 source 仅用于重算 fingerprint；遍历结束后把 **一个 authoritative dataset observation**（marker + 每条 version 的 verification 更新 + 按 dataset_id 限定的截断检测）单事务写回。截断检测只作用于**同一 ResultFile** 的版本行（dataset_id 限定）——同 dataset type 的其他文件行绝不误标 missing。持久化失败绝不破坏 Result Center 读取。
- 源文件整体缺失时，`ResultService._verify` 写 marker=missing 并把该文件的版本验证标记 `missing`，Result Center 仍报告 MISSING；已 capture 的 evidence 仍按 snapshot 可读（integrity=missing）。
- dataset 级状态聚合以 **marker 为准**（见「Dataset state authority」）。

**Summary freshness（二次整改，R-N09-09）**：`GET /api/results`、`GET /api/tasks/{id}/results` 的 dataset summary 不允许 stale verified。capture/verification 在 marker 记录 source 的 cheap metadata（size、mtime_ns）；summary 返回前 stat 一次：

- metadata 与上次观察一致 → 复用当前 verification state（一次 stat，不读文件）；
- metadata 不一致 → 对该 task-owned logical range 执行 **targeted verification**（只解析 owned records，碰到 range 末尾即停止，不扫描整个共享日文件；malformed appended tail 根本不解析）→ 持久化 observation 后返回；
- 文件 missing → 直接 `missing`，无需任何扫描；metadata 不可得 → 保守 `unverifiable`；
- append 只改变 size/mtime，targeted verification 后旧 range 仍 verified。不引入 background watcher。

## Integrity states

`verified` / `changed` / `missing` / `unverifiable` / `parse_error` / `legacy_unverifiable`。不存在只有 available/unavailable 的两态：文件存在不等于 Evidence 仍可信。

- `changed`：源在该任务归属 ordinal 上的内容已与 capture 指纹不符（覆盖、修改、重排）。
- `missing`：源文件或其 record 范围已不存在（截断、删除）。
- `unverifiable`：本 build 无法为该内容建立指纹（Excel workbook 无读取运行时；单条 record 超过 `MAX_EVIDENCE_RECORD_BYTES`；evidence inconsistency）。
- `parse_error`：capture/verification 时源无法解析（task-owned span 内 malformed JSONL 行、JSON 文档级错误）。
- `legacy_unverifiable`：N09 之前的 Result Center 数据。启动后不扫描旧文件并宣称「现在 hash 一样所以过去一直没改」；无法证明采集后未被替换的数据必须诚实标记。

## Append 与 source mutation 语义

- 合法 append：旧 task range 的指纹不变，保持 `verified`；append 出的新 records 属于下一次 capture 的新 range。
- source mutation：已有 EvidenceVersion 保持 immutable（snapshot、指纹、provenance、capture 时 datasetId 都不变），当前 observation 改为 `changed`；读取路径不会把 mutation 后的新 raw record 当作历史 Task 的原始内容静默展示——投影永远来自 snapshot。
- 重复 capture 同一 task/dataset/record：指纹相同 → 无新行（verification 刷新为 verified、current locator 更新，历史行不动）；指纹不同 → 不创建新版本，当前 observation 改 `changed`。改变后的内容不能被洗成「Task A 的新合法原始版本」。
- 失败的 re-capture：旧 snapshot 永不删除；marker 写 parse_error/unverifiable，dataset 不假装 verified。

## Dataset-atomic 幂等 capture

**一个 dataset capture = 一个 authoritative transaction**：所有 EvidenceVersion insert（或已有 ordinal 的 verification 更新）+ dataset marker（含 source metadata）在同一 `BEGIN IMMEDIATE` 事务内提交；任何 record 出错 → 整个 capture ROLLBACK，不允许部分 verified EvidenceVersion rows。这不是 best-effort import，是 historical Evidence capture，**fail closed**：

- task-owned span 内 malformed non-blank JSONL 行 → 整个 dataset parse_error（0 行）；「尽可能 capture 正确行」不允许发生；
- A + blank + B + MALFORMED + C → 0 行；A + MALFORMED（tail 归属本 task）→ 0 行；malformed 首行 → 0 行；
- malformed 在 owned range 之外（更早 task 的 span）→ 本 task 不受影响（按 Result ownership contract，不扩大范围）；
- 遍历得到的记录数少于 indexed record_count（并发截断/损坏）→ fail closed；
- 失败后可在独立事务写 parse_error/unverifiable 失败 marker（含损坏文件的 size/mtime metadata，summary 可复用 marker 而不必反复扫描坏文件），且 Result Center 本身不受影响。

`UNIQUE(task_id, dataset_type, record_ordinal)` 保证重复 index 同一 task/dataset/record 不产生重复 EvidenceVersion；UNIQUE + 单事务是并发 capture 的最后保护（两个线程同时 capture 同一 dataset：无 duplicate versions、无 partial marker、结果 verified）。Result discovery / archival 重复运行安全。跨 task 的相同 ordinal（共享日文件的两个 task）各有独立行。

## Time / Metrics / Relations

- 时间区分 `publishedAt`（源时间，可解析时保存 normalized + raw + timezone（已知时）+ precision）与 `capturedAt`（采集时点）。precision 只允许 second/minute/day/unknown，不假装比 source 更高精度。无法解析 → `publishedAt=null`、保留 `publishedAtRaw`。采集时间绝不冒充发布时间。epoch 秒/毫秒、ISO（带/不带 offset）、`YYYY-MM-DD[ HH:MM[:SS]]` 保守解析；`"3天前"` 等相对表达保留 raw、precision=unknown。
- 每条指标允许表达 `name`、`value`（可靠解析时）、`raw`（原值永远保留）、`unit`、`missing`、`observedAt`。`"1.2万"` 解析为 12000 且 raw 保留；`"一万多"` 等无法可靠解析时 `value=null`、raw 保留。missing 是显式条目，绝不与 0 混淆。
- 关系保留 `contentId`、`parentId`、`creatorId`（候选键 user_id/author_id/creator_id 等）与脱敏后的公开 `sourceUrl`；未知允许 null，不虚构。comments 不再在 Evidence projection 中丢失 parent/content 关系。

## Security / bounds

- 所有 snapshot 内容经过统一递归 sanitizer（`contract.py`，所有调用者获益）；禁止持久化 Cookie、Authorization/X-API-Key 等 header 文本、API Key（apiKey/api_key/api-key/modelApiKey/x-api-key 等）、auth/sig/signature/accessToken/refreshToken/proxyPassword、签名 secret query/fragment（`#access_token=…` 逐 key redact，无法安全解析时保守删除 fragment）、proxy credential、browser profile path、provider raw error、hidden reasoning。敏感键判断基于 normalized 全词 part，绝不 substring "key"（monkey/keyboard/keyCount 不受影响）。
- **Structured secret values（二次整改，R-N09-02）**：敏感 key 的 value 必须**整体**替换为 `***` —— `auth=Bearer SECRET` → `auth=***`，绝不只替换 `Bearer` 保留 token。覆盖 `authorization=Basic BASE64`、`token=Token SECRET`、`sig=ABC DEF`、header 文本 `Authorization: Bearer SECRET`、`X-API-Key: SECRET`、`Cookie: abc=SECRET` 与 URL-encoded 变体（`auth=Bearer%20SECRET`）。敏感 query/fragment key 的 value 同样整体 redact。plain 文本中敏感 value 延伸到下一个结构性分隔符（`, & { [ " '` 或行尾）；宁可过度 redact 绝不泄漏。
- 来源 URL 经 `redact_url`。Evidence 内容属于 untrusted collected data。
- 边界：见上「Snapshot」节的 UTF-8 byte 表；所有 budget 在遍历过程中实时消费，超限 record 以 unverifiable 捕获（不生成部分内容 hash 冒充 verified）。测试覆盖 emoji byte overflow（9000 emoji = 36 KiB）、1000 层嵌套（无 RecursionError）、250k 键宽 dict（instrumented 访问计数 = MAX_DICT_ITEMS）、宽 list、巨型 metric raw/URL/relations、巨大 string 单副本（tracemalloc peak 断言）、以及最终 snapshot bytes 硬断言。
- Sentinel 扫描：SQLite bytes/rows、Result API JSON、export 输出、E2E artifact 全链路扫描 `SECRET_API_KEY_123` / `SECRET_ACCESS_TOKEN_456` / `SECRET_SIG_789` / `SECRET_BEARER_321`，要求 0 hits。
- 删除语义：EvidenceRepository 只能删除产品确实拥有的 metadata/snapshot 行；不会因为 Evidence 引用某原始文件而扩大文件删除权限。data clear 显式删除 evidence 行并继续遵守 R01/R02 的 ownership/reparse 契约。

## Migration / legacy

Schema v10 → v11 增加 `evidence_versions` 与 `evidence_datasets`；v11 → v12（N09 首审整改）增加 `evidence_verifications`（每 version 一条当前 source observation）并把已有 v11 行的最后已知状态/locator 幂等回填为初始 verification；v12 → v13（N09 二次整改）为 `evidence_datasets` 增加 `source_size` / `source_mtime_ns`（cheap verification invalidation metadata；历史 marker 行保留，新列 NULL）—— forward only，`evidence_versions` 历史行自回填起冻结、不再 UPDATE。不新增表。保留所有已有 tasks/research/settings/engines/results 行。不重写用户原始结果文件，不为历史 task 编造 collectedAt、engine provenance、content fingerprint 或 Evidence version。N09 之前的 dataset 诚实报告 `legacy_unverifiable`。fresh DB → v13、v10 → v13、v11 → v13、v12 → v13 均有迁移测试；`SQLiteEvidenceRepository` 自身也做幂等 ALTER 回填。

## API surface

不新增 `/api/evidence/*` CRUD、不新增 endpoint。复用现有 Result Center projection：

- `GET /api/results`、`GET /api/tasks/{id}/results` 的 dataset 增加 `evidenceStatus`、`evidenceVersions`；summary 返回前做 cheap metadata invalidation（见「Summary freshness」），不允许 stale verified；
- `GET /api/tasks/{id}/results/{dataset}/records` 的每条 item 增加 `evidence`（evidenceId/evidenceVersionId/integrityStatus/logicalIdentity/provenance），legacy 为 null；Evidence-backed dataset 中缺失 EvidenceVersion 的 ordinal 返回空 integrity record（content null、raw `{}`），绝不返回 raw 内容；
- `AnalysisResult.sources[].evidenceId/evidenceVersionId/integrityStatus` 为 N15 Report 提供稳定引用基础（可选字段，legacy 记录为 null）。

没有 Evidence write API、arbitrary upload、client-specified file path 或 model-created Evidence。`query_results` 工具返回同样携带 evidence 引用。桌面 Result Center 行为不变；前端类型为 additive optional 字段。

## 已知边界

R07 性能仍 OPEN：get_records 仍按既有行为扫描全文件计算 total，逐条指纹验证与其同阶；未借此重写 Result Center I/O。R-N08-10 仍 OPEN（P3、非阻塞）：本阶段只保证 N09 E2E artifact schema 自带 provenance 字段，不修改、也不声称关闭 N08 artifact schema 债务。N09 不包含 N10 去重、N11 媒体、N12 OCR/ASR、N13 论断抽取、N15 报告重设计；没有空 EvidenceSpan/Claim/MediaEvidence/ReportCitation 或 future-only 表。
