# N09-RF Evidence Architecture Refactor（架构决策记录）

当前状态（RF-FINAL 整改只记录为 `FIX_IMPLEMENTED_PENDING_INDEPENDENT_REVIEW`，仍待独立复审）：

```text
N09_IMPLEMENTATION=REMEDIATED_PENDING_REVIEW
N09_REVIEW=PENDING_REVIEW
V2_7_PASS=NO
N09_STATUS=N09_RF_FINAL_REMEDIATION_PENDING_INDEPENDENT_REVIEW
R04=REFACTORED_PENDING_INDEPENDENT_REVIEW
COMMERCIAL_RELEASE_READY=NO
NEXT_ALLOWED_WORK=N09-RF independent review
```

本文是 N09 第三轮（架构级）整改的 authority model。前两轮（`4a74837` 第一次整改、`674fef8` 第二次整改）的文档见 [N09_FIRST_REVIEW_REMEDIATION.md](N09_FIRST_REVIEW_REMEDIATION.md) 与 [N09_SECOND_REVIEW_REMEDIATION.md](N09_SECOND_REVIEW_REMEDIATION.md)。本轮不逐个 patch finding，而是消除共同根因（详见根因章节），并把下列架构不变量变成代码事实：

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
EVIDENCE_NAMESPACE_IS_RESULTFILE_SCOPED
TASK_TYPE_IS_NOT_DATASET_IDENTITY
AMBIGUOUS_MIGRATION_FAILS_CLOSED
VERIFIED_REQUIRES_CONTENT_VERIFICATION
IDENTITY_PRESERVES_EXACT_SOURCE_ID
FRONTEND_STATUS_CONTRACT_MATCHES_BACKEND
```

## 1. ResultFile classification and namespace（schema v15）

`result_files` 的不可逆模式字段 `evidence_mode` 取值：

- `legacy`：此 ResultFile 从创建时就是 pre-N09 legacy，没有 N09 managed Evidence contract。
- `managed`：此 ResultFile 的历史读取必须永远通过 Evidence。

**`evidence_mode` 是 managed/legacy 的唯一权威。** 禁止再由 `evidence_datasets` marker 是否存在、当前 source 是否存在、或任何运行时 repository 状态推断分类。legacy 只能表示「创建时就是 pre-Evidence」，永远不能由运行时异常推导出来。

**`ResultFile.id`（API 的 `datasetId`）是唯一 Evidence instance namespace。** `evidence_versions.dataset_id`、`evidence_datasets.dataset_id` 和 `evidence_captures.dataset_id` 都必须引用该精确 ID；`task_id + dataset_type` 只能用于筛选、索引、provenance 和候选归属，绝不能当作 dataset singleton key。同一 task 的两个同 type ResultFile、或同 task 的 native/engine-output `contents`，即使 logical ordinal 都为 0，也必须拥有彼此隔离的 Evidence namespace。

新 ResultFile（N09+）默认 `managed`，即使 capture unsupported（Excel）、parse failure、capture failure —— 一律 `managed` + 相应 integrity 状态，不是 legacy。`managed → legacy` 的翻转在任何路径都不存在（LEGACY_CLASSIFICATION_IS_IRREVERSIBLE）。

## 2. Managed Evidence lifecycle

1. ResultDiscoveryService 发现 task 新产生的结果文件、计算 task-owned source range、创建 ResultFile metadata（`evidence_mode=managed`，与 `task_results`/`result_files` 同一事务写入）。
2. EvidenceCaptureService 读取 task-owned span（RecordReaderRegistry，JSONL 记录 byte span），以 `ResultFile.id` 为 datasetId 构建 EvidenceVersion snapshots + Capture Manifest，单事务提交（dataset atomic）。成功/失败都保持 managed；失败 = `managed + capture_failed / parse_error / unverifiable`。同一 ResultFile re-capture 若发现 changed 或不可 fingerprint 的既有 ordinal，marker 采用最差 current observation，绝不写回 optimistic `verified`。
3. 此后所有历史读取（preview / pagination / search / export / Analysis view）只允许 EvidenceReadService 的 snapshot projection。
4. EvidenceVerificationService 只把 current source 当作 verification source，产出 CurrentSourceObservation，绝不输出 historical payload。

## 3. Legacy lifecycle

只处理 `evidence_mode == legacy` 的 ResultFile，由 LegacyResultReader 读取（原 Result Center 兼容路径：直接读 source、sanitize、normalize、search）。legacy 数据集永远以 `legacy_unverifiable` 呈现，绝不声明 verified。N09+ 新任务禁止创建 legacy ResultFile。

## 4. Evidence snapshot authority

`evidence_versions` 行是历史内容权威（immutable，插入后永不 UPDATE）：snapshot_json、content_hash、provenance、capture 时的 integrity_status、以及本轮新增的 immutable source locator（`physical_line`、`source_byte_start`、`source_byte_end`）都是 capture-time fact。任何 verification / re-capture / restart / 元数据故障都不能改变 snapshot bytes（HISTORICAL_PAYLOAD_IS_IMMUTABLE、VERIFICATION_NEVER_CHANGES_HISTORY）。`evidence_verifications` 行是 mutable 的 current source observation，两者物理分离。

## 5. Source verification

Verification = 「current source → observation」，与历史读取彻底解耦：

- JSONL managed：按捕获的 byte span 定位（`seek(source_byte_start)`、读取精确 span、parse、canonical normalize、hash、compare）。只有这个有界内容比较能产生 `verified`；合法 append 不改变原 span 时该比较仍可 verified，且无需从文件头扫描（SOURCE_APPEND_DOES_NOT_REQUIRE_TAIL_SCAN）。整体重写 → hash mismatch → changed；截断 → span 不完整 → missing；span 无法 parse → parse_error。verification 成本与 owned Evidence 数量/span 成正比，不与整个共享日文件大小成正比。
- 非 JSONL：保持保守 targeted verification（重新读取 owned range 做 fingerprint 比较），能力差异在文档与状态中明确。
- 没有可用 bounded content verification 的迁移行：返回 `verification_required`（诚实降级），不伪造 verified、不做无界扫描。

## 6. Dataset state（summary contract）

GET /results 不是隐式大规模文件 verifier。状态全集：

```text
verified / changed / missing / parse_error / unverifiable / verification_required / legacy_unverifiable
```

- source stat（size + mtime_ns）只可作为 freshness hint / invalidation signal；**相等绝不能证明 `verified`**。任何将状态呈现为 `verified` 的 managed summary 都必须已有或执行有界的 content verification。
- 有 byte span → bounded verify owned spans（同步，成本可控）；metadata 改变会触发这个路径，但 metadata 未变也不能单独升级/维持为 verified。
- 无法保证 bounded content verification（无 byte span、非 JSONL 且无法保守重读）→ `verification_required` 或 `unverifiable`，绝不依据 stat 直接宣称 verified 或 changed，绝不扫描整个文件。
- 无 background watcher / worker / queue（N09 不需要）。

`evidence_datasets` marker 是 dataset state / capture manifest 的一部分（current authoritative dataset-level state），不是 managed/legacy 分类权威。

## 7. Source locator model

两类对象严格分离：

- **CapturedSourceLocator（immutable）**：`format`、安全 `source_locator`、`physical_line`、`byte_start`、`byte_end`、`logical_ordinal`。捕获时写入 EvidenceVersion provenance，永不改变。
- **CurrentSourceObservation（mutable）**：`integrity_status`、`last_verified_at`、`current_source_locator`、`current_dataset_locator`、`verification_error`。只存在 `evidence_verifications`。

historical locator 与 current locator 不再混用同一个概念/字段。

RF-FINAL 的 `LocatorPersistencePolicy` 对三个 durable 字段统一执行安全准入：正常值为 `locator-v1/<opaque-parent-digest>/<safe-leaf>`，只在已经受信的候选目录内解析并复用 path-safety；digest 不是目录读取权限。credential-like filename 变为不可解析的 blocked locator，返回 `EVIDENCE_LOCATOR_UNSAFE`，外部原文件保持不动，重启也不能回退 raw 或泄漏原路径。SchemaManager 幂等转换旧字段，schema 仍为 v15。

## 8. Identity（EvidenceIdentityService）

四层彻底分离：

| 层 | 定义 | 规则 |
| --- | --- | --- |
| FULL platformRecordId | identity input | 绝不先 truncate、trim、strip 或 Unicode-normalize 后再 hash。`"A"`、`" A"`、`"A "`、`"\tA\n"` 是不同的 exact source IDs；≤ 64 KiB 直接进入 canonical hash，超过时流式 hash 原始 bytes（sha256 分块），只截 display。 |
| displayPlatformRecordId | 展示 | 可 sanitize / truncate（256 B UTF-8）。 |
| SourceIdentity | `SHA256(canonical_json(["platform-record", platform, datasetType, fullPlatformRecordId]))` | 同真实 platform record 跨 Engine/Task 相同；不包含 task/engine/dataset UUID。 |
| OccurrenceIdentity | `SHA256(canonical_json(["occurrence", sourceDigest \| internalNamespace, captureId, absoluteOrdinal]))` | 每次 capture 独立；同一 capture 内 duplicates：SourceIdentity 相同、OccurrenceIdentity 不同。 |

- 合成 identity 全部是固定长度 digest（`occ:<hex>`），不再有 `#occ:`/`~dup:` 字符串 suffix 魔法；真实 ID 里包含 `#occ:`、`~dup:`、`internal:`、`:`、`/`、emoji、Unicode 都不可能碰撞。
- 不同完整 ID（256 相同前缀 + A/B、1000+ 字节 ID、Unicode ID、leading/trailing whitespace ID、crafted suffix ID）SourceIdentity 必不同（DISTINCT_SOURCE_IDS_NEVER_COLLIDE）。
- missing ID 走专用 internal namespace；其 digest 包含 `ResultFile` captureId 与 ordinal（`internal:<task>:<datasetType>:<digest>`），所以同 task/type 的无 ID 文件不会共享 occurrence。
- re-capture / restart deterministic：已捕获 ordinal 复用存储 identity；新 ordinal 由 (source identity, captureId=dataset_id, absolute ordinal) 派生，dataset_id 持久在 result_files，天然跨重启稳定。
- EvidenceVersionId 仍为 `evidencev_<uuid4hex>`（每次 capture 独立，唯一）。

RF-FINAL 将 UTF-8 编码真正改为增量处理：每块最多 4096 字符，一次遍历累计完整字节长度和 SHA-256；≤64 KiB 与超限原 canonical domain 的 digest 保持兼容。仅 display 路径先取 257 字符前缀，再脱敏并限制为 256 UTF-8 bytes。

## 9. Safe serialization（SafeSerializer + StructuredRedactor）

所有 untrusted data 的递归 sanitization / bounded projection / text redaction / URL redaction 只有一个实现：

- **SafeSerializer**（`backend/safe_serializer.py`）：输入任意 untrusted value + policy，输出 `SafeProjection(value, truncated, redaction_count, visited_nodes, utf8_bytes)`。识别 `collections.abc.Mapping` / `collections.abc.Sequence`（排除 `str`/`bytes`/`bytearray`/`memoryview`）；Mapping 和 Sequence 都只做 `limit + 1` 次 iterator probe（第 `+1` 次仅判断截断），禁止 `list()`、`sorted`、`dict()` 复制再 slice。巨大 string 只处理预算内 UTF-8 prefix，不能为输出上限而先对完整输入编码/复制。budget 在遍历中实时消费，边界约束的是实际访问工作量（BOUND_IS_ON_WORK_PERFORMED）。
- **StructuredRedactor**（`backend/redactor.py`）：分策略 —— (A) dict/structured object 按敏感 key 整值替换；(B) URL urlsplit + query parse + fragment parse 逐 key 替换；(C) header-like text 逐行整值替换；(D) generic free text 只作为 best-effort 二级防御，采用 token/pair 扫描器（identifier + `=`/`:` + value），value 延伸到结构性 delimiter（`}` `]` `)` `>` `;` `,` `&` 换行 行尾），敏感 key 的 value 整体 redact。不再无限扩张单个巨型 regex。
- Evidence snapshot sanitizer、AnalysisService 的 `_record`/`_compact`（删除第二套递归 policy）、Result/export 不安全投影、diagnostic 投影全部复用 SafeSerializer。AnalysisService 直接接收 EvidenceReadService 产出的 safe/bounded projection，不再自己 compact。

RF-FINAL 补入精确语义键 `my_token`，不影响 authorizationStatus/signatureCount/tokenCount/keyCount/monkey/keyboard；SSE 按全值跨切点脱敏。可选引擎持久化只使用一次显式有界投影（depth 16、nodes 4096、Mapping 512、Sequence 1024、单字符串和 metadata 各 32 KiB、最终 record 64 KiB）；超限写入前安全拒绝并沿用 `ENGINE_OUTPUT_ERROR`。不保留无界 compatibility sanitizer 作为该持久化入口。

## 10. Migration authority（DatabaseSchemaManager，schema v15）

`backend/schema_manager.py` 是唯一执行 CREATE TABLE / ALTER TABLE / backfill / `PRAGMA user_version` 的组件。SQLiteTaskRepository 与 SQLiteEvidenceRepository 变为纯 CRUD（构造时只调用幂等的 `DatabaseSchemaManager.migrate()`，不持有 DDL）。应用启动先 `migrate()` 再构造 repositories。schema v15 迁移原子（单事务，失败 user_version 不前进），不破坏既有 Settings / Research / Engine / Result / Task schema。

v15 重建 Evidence namespace：

- `evidence_versions` 的 instance key 是 `UNIQUE(dataset_id, record_ordinal)`；`evidence_datasets.dataset_id` 是主键；`evidence_captures.dataset_id` 是唯一键。`task_id` / `dataset_type` 保留为 provenance、查询与过滤字段，不能再把多份 ResultFile 合并成一个 dataset。
- v10–v14 的历史 Evidence row 只在其 legacy dataset id 精确命名同 task/type 的 ResultFile，或同 task/type 只有唯一候选 ResultFile 时，才绑定到该 `ResultFile.id`。`legacy_dataset_id` 保留原始历史值以供审计。
- 有多个候选 ResultFile 而无法证明归属时，历史 versions/markers/captures 留在不可查询的 quarantine namespace，不能任意绑定给 live ResultFile；每个候选 ResultFile 都标为 `evidence_mode=managed`、`evidenceStatus=unverifiable`、`evidenceErrorCode=EVIDENCE_MIGRATION_AMBIGUOUS`。这保留隔离的历史，不回退 raw/legacy，也不假装已验证。
- fresh 和既有 schema 的 forward migration 均由同一迁移权威处理；本文不把迁移或回归执行结果作为验收声明。

RF-FINAL 迁移 harness 从固定历史 commit 的 `git show` 执行真实 v10–v14 migration source，保留每个 source SHA-256、版本与命令。代表性数据覆盖 Tasks/Results/Research/Settings/Engine 及当时存在的 Evidence/observation/capture；exact/unique 正确绑定，ambiguous/orphan quarantine，注入 v15 rebuild 后失败验证 rollback、版本不前进、retry 和二次启动幂等。可独立运行 `uv run python scripts/n09_refactor_e2e.py --migration-only`。

locator 安全修复提交后必须完成 WAL truncate checkpoint，防止旧页保留明文。pinned reader 阻止 cleanup 时安全拒绝 startup，释放后可 retry；此状态可能已有 committed repair，不能称为 migration rollback。真正事务故障的原子回滚与它分别验证。

## 11. Fail-closed rules

Evidence metadata 缺失/损坏、repository exception、marker lookup failure、verification failure —— 任何情况下 managed dataset 都不能退化为 legacy raw read：

```text
managed + metadata corruption = managed + corrupt / unavailable / unverifiable
（绝不等价于 legacy）
```

- mode dispatch 只有一个开关：`result_files.evidence_mode`。`legacy` → LegacyResultReader；`managed` → EvidenceReadService；其他（含 NULL 损坏）→ fail closed（`EVIDENCE_METADATA_MISSING`）。
- managed repository 读失败 → 安全错误 `EVIDENCE_UNAVAILABLE`（不泄漏内部 exception），绝不读 raw source 代替。
- managed marker 缺失但 snapshot 仍存在 → 继续安全读取 snapshot（历史内容权威是 snapshot，不是 marker），状态标 `unverifiable`/metadata-missing；snapshot 也不可读 → fail closed。
- `validate_capture_manifest()` 在 managed records 与 summary 共用，校验 task/dataset/type/status/schema/capture ID/count/ordinals/version 与 snapshot provenance；矛盾为 `EVIDENCE_METADATA_CORRUPT + unverifiable`。只有已证明归属的历史内容可继续投影，错误关联的 ordinal fail closed。failed manifest 不因保留旧 snapshot 而 verified。
- v15 迁移归属歧义 → candidate ResultFile 是 `managed + unverifiable + EVIDENCE_MIGRATION_AMBIGUOUS`；quarantine history 不参与 live dataset projection。
- 缺失 EvidenceVersion 的 owned ordinal → 空 integrity record（content null、raw `{}`、无伪造 provenance），dataset 标 `unverifiable` —— 保持 R-N09-01 已实现的 fail-closed 行为。
- 禁止模式：`marker exists?`、`try Evidence except → legacy`、`evidence rows empty → legacy`、`repo exception → legacy`。

Manifest consistency 与当前 source hash 分别检查元数据矛盾和当前内容完整性；均不提供对任意数据库写入者协调重写全部表的密码学防篡改保证。

## 12. Compatibility strategy

- 真正 pre-N09 legacy Result Center 继续工作（LegacyResultReader 保持原读取语义：source 直读 + sanitize + normalize + search + export）。
- 不新增 endpoint；`GET /api/results`、`GET /api/tasks/{id}/results`、`GET .../records`、export 保持，projection contract 改为 mode dispatch。dataset 与 record-page 都返回 `evidenceStatus` / `evidenceErrorCode`；dataset 另返回 `evidenceMode` / `evidenceVersions`。状态枚举为 `verified`、`changed`、`missing`、`parse_error`、`unverifiable`、`verification_required`、`legacy_unverifiable`。Desktop 将未知的未来 status 或 mode 当作可见的“未知/需验证” warning，绝不映射为绿色 verified；只有已知 status、已知 mode 且 `evidenceErrorCode` 为 null 才启用导出。已知 verification warning 仍可从 immutable snapshot 导出；任何 metadata/store error（包括 `EVIDENCE_UNAVAILABLE`）均保守禁用导出。
- N07 / N08 冻结：RF-FINAL 只最小修改 Engine metadata persistence 安全边界；Engine lifecycle、EngineSelector 语义、yt-dlp install/runtime、Tauri installer、Research allowedEngineIds、Engine Settings UI、Research Engine picker 未修改。是否重跑真实 Gate F/L 与当前回归范围分别记录在 [最终整改报告](N09_RF_FINAL_BLOCKER_REMEDIATION.md)，不能将本地 metadata E2E 当成 installed-app 或真实平台 Gate。
- 不进入 N10+ 范围；不新增依赖 / 进程 / background worker / 新 endpoint；删除 marker 推断、Evidence repo error → legacy fallback、Analysis `_compact`、truncate-before-hash、多份 JSONL ownership parser、重复 sanitizer 等错误兼容路径。
