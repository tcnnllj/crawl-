# N09-RF Evidence Architecture Refactor（架构决策记录）

状态：`N09_IMPLEMENTATION = ARCHITECTURE_REFACTORED_PENDING_REVIEW`（未经独立复审通过前，不声明 N09 PASS / R04 CLOSED / V2_7_PASS YES）。

本文是 N09 第三轮（架构级）整改的 authority model。前两轮（`4a74837` 第一次整改、`674fef8` 第二次整改）的文档见 [N09_FIRST_REVIEW_REMEDIATION.md](N09_FIRST_REVIEW_REMEDIATION.md) 与 [N09_SECOND_REVIEW_REMEDIATION.md](N09_SECOND_REVIEW_REMEDIATION.md)。本轮不逐个 patch finding，而是消除共同根因（详见根因章节），并把下列 10 条架构不变量变成代码事实：

```text
MANAGED_EVIDENCE_NEVER_RETURNS_RAW_SOURCE
EVIDENCE_METADATA_FAILURE_FAILS_CLOSED
HISTORICAL_PAYLOAD_IS_IMMUTABLE
LEGACY_CLASSIFICATION_IS_IRREVERSIBLE
VERIFICATION_NEVER_CHANGES_HISTORY
SUMMARY_NEVER_CLAIMS_FALSE_VERIFIED
SOURCE_APPEND_DOES_NOT_REQUIRE_TAIL_SCAN
DISTINCT_SOURCE_IDS_NEVER_COLLIDE
ALL_UNTRUSTED_PROJECTIONS_USE_ONE_SAFE_SERIALIZER
BOUND_IS_ON_WORK_PERFORMED_NOT_ONLY_OUTPUT_SIZE
```

## 1. ResultFile classification（schema v14）

`result_files` 新增不可逆模式字段 `evidence_mode TEXT NOT NULL DEFAULT 'legacy'`，取值：

- `legacy`：此 ResultFile 从创建时就是 pre-N09 legacy，没有 N09 managed Evidence contract。
- `managed`：此 ResultFile 的历史读取必须永远通过 Evidence。

**`evidence_mode` 是 managed/legacy 的唯一权威。** 禁止再由 `evidence_datasets` marker 是否存在、当前 source 是否存在、或任何运行时 repository 状态推断分类。managed 只能由「创建时进入 N09 contract」或「v14 迁移时被历史 Evidence rows 安全证明」产生；legacy 只能表示「创建时就是 pre-Evidence」，永远不能由运行时异常推导出来。

新 ResultFile（N09+）默认 `managed`，即使 capture unsupported（Excel）、parse failure、capture failure —— 一律 `managed` + 相应 integrity 状态，不是 legacy。`managed → legacy` 的翻转在任何路径都不存在（LEGACY_CLASSIFICATION_IS_IRREVERSIBLE）。

## 2. Managed Evidence lifecycle

1. ResultDiscoveryService 发现 task 新产生的结果文件、计算 task-owned source range、创建 ResultFile metadata（`evidence_mode=managed`，与 `task_results`/`result_files` 同一事务写入）。
2. EvidenceCaptureService 读取 task-owned span（RecordReaderRegistry，JSONL 记录 byte span），构建 EvidenceVersion snapshots + Capture Manifest，单事务提交（dataset atomic）。成功/失败都保持 managed；失败 = `managed + capture_failed / parse_error / unverifiable`。
3. 此后所有历史读取（preview / pagination / search / export / Analysis view）只允许 EvidenceReadService 的 snapshot projection。
4. EvidenceVerificationService 只把 current source 当作 verification source，产出 CurrentSourceObservation，绝不输出 historical payload。

## 3. Legacy lifecycle

只处理 `evidence_mode == legacy` 的 ResultFile，由 LegacyResultReader 读取（原 Result Center 兼容路径：直接读 source、sanitize、normalize、search）。legacy 数据集永远以 `legacy_unverifiable` 呈现，绝不声明 verified。N09+ 新任务禁止创建 legacy ResultFile。

## 4. Evidence snapshot authority

`evidence_versions` 行是历史内容权威（immutable，插入后永不 UPDATE）：snapshot_json、content_hash、provenance、capture 时的 integrity_status、以及本轮新增的 immutable source locator（`physical_line`、`source_byte_start`、`source_byte_end`）都是 capture-time fact。任何 verification / re-capture / restart / 元数据故障都不能改变 snapshot bytes（HISTORICAL_PAYLOAD_IS_IMMUTABLE、VERIFICATION_NEVER_CHANGES_HISTORY）。`evidence_verifications` 行是 mutable 的 current source observation，两者物理分离。

## 5. Source verification

Verification = 「current source → observation」，与历史读取彻底解耦：

- JSONL managed：优先按捕获的 byte span 定位（`seek(source_byte_start)`、读取精确 span、parse、canonical normalize、hash、compare）。合法 append 不改变原 span → verified，无需从文件头扫描（SOURCE_APPEND_DOES_NOT_REQUIRE_TAIL_SCAN）。整体重写 → hash mismatch → changed；截断 → span 不完整 → missing；span 无法 parse → parse_error。verification 成本与 owned Evidence 数量/span 成正比，不与整个共享日文件大小成正比。
- 非 JSONL：保持保守 targeted verification（重新读取 owned range 做 fingerprint 比较），能力差异在文档与状态中明确。
- 迁移自 v13 的 JSONL 行没有 byte span：stat 变化时返回 `verification_required`（诚实降级），不伪造 verified、不做无界扫描。

## 6. Dataset state（summary contract）

GET /results 不是隐式大规模文件 verifier。状态全集：

```text
verified / changed / missing / parse_error / unverifiable / verification_required / legacy_unverifiable
```

- source stat（size + mtime_ns）与最近 observation 一致 → 返回当前 verification state（一次 stat，不扫描）。
- stat 变化 + 有 byte span → bounded verify owned spans（同步，成本可控）。
- stat 变化 + 无法保证 bounded（无 byte span、非 JSONL 但可保守重读）→ 保守重读或 `verification_required`，绝不直接宣称 changed，绝不扫描整个文件。
- 无 background watcher / worker / queue（N09 不需要）。

`evidence_datasets` marker 是 dataset state / capture manifest 的一部分（current authoritative dataset-level state），不是 managed/legacy 分类权威。

## 7. Source locator model

两类对象严格分离：

- **CapturedSourceLocator（immutable）**：`format`、`source_locator`（相对路径）、`physical_line`、`byte_start`、`byte_end`、`logical_ordinal`。捕获时写入 EvidenceVersion provenance，永不改变。
- **CurrentSourceObservation（mutable）**：`integrity_status`、`last_verified_at`、`current_source_locator`、`current_dataset_locator`、`verification_error`。只存在 `evidence_verifications`。

historical locator 与 current locator 不再混用同一个概念/字段。

## 8. Identity（EvidenceIdentityService）

四层彻底分离：

| 层 | 定义 | 规则 |
| --- | --- | --- |
| FULL platformRecordId | identity input | 绝不先 truncate 再 hash。≤ 64 KiB 直接进入 canonical hash；超过时流式 hash 原始 bytes（sha256 分块），只截 display。 |
| displayPlatformRecordId | 展示 | 可 sanitize / truncate（256 B UTF-8）。 |
| SourceIdentity | `SHA256(canonical_json(["platform-record", platform, datasetType, fullPlatformRecordId]))` | 同真实 platform record 跨 Engine/Task 相同；不包含 task/engine/dataset UUID。 |
| OccurrenceIdentity | `SHA256(canonical_json(["occurrence", sourceDigest \| internalNamespace, captureId, absoluteOrdinal]))` | 每次 capture 独立；同一 capture 内 duplicates：SourceIdentity 相同、OccurrenceIdentity 不同。 |

- 合成 identity 全部是固定长度 digest（`occ:<hex>`），不再有 `#occ:`/`~dup:` 字符串 suffix 魔法；真实 ID 里包含 `#occ:`、`~dup:`、`internal:`、`:`、`/`、emoji、Unicode 都不可能碰撞。
- 不同完整 ID（256 相同前缀 + A/B、1000+ 字节 ID、Unicode ID、crafted suffix ID）SourceIdentity 必不同（DISTINCT_SOURCE_IDS_NEVER_COLLIDE）。
- missing ID 走专用 internal namespace（`internal:<task>:<datasetType>:<ordinal>`），occurrence digest 由 internal 元组派生。
- re-capture / restart deterministic：已捕获 ordinal 复用存储 identity；新 ordinal 由 (source identity, captureId=dataset_id, absolute ordinal) 派生，dataset_id 持久在 result_files，天然跨重启稳定。
- EvidenceVersionId 仍为 `evidencev_<uuid4hex>`（每次 capture 独立，唯一）。

## 9. Safe serialization（SafeSerializer + StructuredRedactor）

所有 untrusted data 的递归 sanitization / bounded projection / text redaction / URL redaction 只有一个实现：

- **SafeSerializer**（`backend/safe_serializer.py`）：输入任意 untrusted value + policy，输出 `SafeProjection(value, truncated, redaction_count, visited_nodes, utf8_bytes)`。识别 `collections.abc.Mapping` / `collections.abc.Sequence`（排除 `str`/`bytes`/`bytearray`/`memoryview`）；Mapping 直接迭代 `items()` iterator 只访问预算数量（禁止 `list(mapping.items())`、`sorted`、`dict()` 复制再 slice）；Sequence 同理。budget 在遍历中实时消费（BOUND_IS_ON_WORK_PERFORMED）。
- **StructuredRedactor**（`backend/redactor.py`）：分策略 —— (A) dict/structured object 按敏感 key 整值替换；(B) URL urlsplit + query parse + fragment parse 逐 key 替换；(C) header-like text 逐行整值替换；(D) generic free text 只作为 best-effort 二级防御，采用 token/pair 扫描器（identifier + `=`/`:` + value），value 延伸到结构性 delimiter（`}` `]` `)` `>` `;` `,` `&` 换行 行尾），敏感 key 的 value 整体 redact。不再无限扩张单个巨型 regex。
- Evidence snapshot sanitizer、AnalysisService 的 `_record`/`_compact`（删除第二套递归 policy）、Result/export 不安全投影、diagnostic 投影全部复用 SafeSerializer。AnalysisService 直接接收 EvidenceReadService 产出的 safe/bounded projection，不再自己 compact。

## 10. Migration authority（DatabaseSchemaManager）

`backend/schema_manager.py` 是唯一执行 CREATE TABLE / ALTER TABLE / backfill / `PRAGMA user_version` 的组件。SQLiteTaskRepository 与 SQLiteEvidenceRepository 变为纯 CRUD（构造时只调用幂等的 `DatabaseSchemaManager.migrate()`，不持有 DDL）。应用启动先 `migrate()` 再构造 repositories。schema v14 迁移原子（单事务，失败 user_version 不前进），不破坏既有 Settings / Research / Engine / Result / Task schema。

v14 内容：

- `result_files.evidence_mode`（见 §1）+ 保守 backfill：存在对应 `evidence_versions` 行或 `evidence_datasets` marker 的 ResultFile → `managed`（已存在 Evidence snapshot 的 dataset 绝不错降 raw）；其余 → `legacy`。
- 新表 `evidence_captures`（Capture Manifest）：`capture_id`、`task_id`、`dataset_id`、`dataset_type`、`capture_status`（created/failed）、`record_count`、`captured_at`、`source_locator`、`source_format`、`source_size`、`source_mtime_ns`、`schema_version`。它证明「该 ResultFile 已进入 managed Evidence 模式以及当时完成了什么 capture」；它不是 historical payload（EvidenceVersion 仍是 historical payload authority），也不是 managed/legacy 分类权威（分类权威是 `result_files.evidence_mode`）。
- `evidence_versions` 增加 immutable 列：`physical_line INTEGER`、`source_byte_start INTEGER`、`source_byte_end INTEGER`。
- migration paths：fresh → v14、v10 → v14、v11 → v14、v12 → v14、v13 → v14 全部测试。

## 11. Fail-closed rules

Evidence metadata 缺失/损坏、repository exception、marker lookup failure、verification failure —— 任何情况下 managed dataset 都不能退化为 legacy raw read：

```text
managed + metadata corruption = managed + corrupt / unavailable / unverifiable
（绝不等价于 legacy）
```

- mode dispatch 只有一个开关：`result_files.evidence_mode`。`legacy` → LegacyResultReader；`managed` → EvidenceReadService；其他（含 NULL 损坏）→ fail closed（`EVIDENCE_METADATA_MISSING`）。
- managed repository 读失败 → 安全错误 `EVIDENCE_UNAVAILABLE`（不泄漏内部 exception），绝不读 raw source 代替。
- managed marker 缺失但 snapshot 仍存在 → 继续安全读取 snapshot（历史内容权威是 snapshot，不是 marker），状态标 `unverifiable`/metadata-missing；snapshot 也不可读 → fail closed。
- 缺失 EvidenceVersion 的 owned ordinal → 空 integrity record（content null、raw `{}`、无伪造 provenance），dataset 标 `unverifiable` —— 保持 R-N09-01 已实现的 fail-closed 行为。
- 禁止模式：`marker exists?`、`try Evidence except → legacy`、`evidence rows empty → legacy`、`repo exception → legacy`。

## 12. Compatibility strategy

- 真正 pre-N09 legacy Result Center 继续工作（LegacyResultReader 保持原读取语义：source 直读 + sanitize + normalize + search + export）。
- 不新增 endpoint；`GET /api/results`、`GET /api/tasks/{id}/results`、`GET .../records`、export 保持，projection contract 改为 mode dispatch。managed corruption 在 API 中以 `evidenceStatus` + `errorCode`（或安全状态）显式呈现，绝不静默 raw fallback。
- N07 / N08 冻结：不改 Engine lifecycle、EngineSelector 语义、yt-dlp install/runtime、Tauri installer、Research allowedEngineIds、Engine Settings UI、Research Engine picker。
- 不进入 N10+ 范围；不新增依赖 / 进程 / background worker / 新 endpoint；删除 marker 推断、Evidence repo error → legacy fallback、Analysis `_compact`、truncate-before-hash、多份 JSONL ownership parser、重复 sanitizer 等错误兼容路径。
