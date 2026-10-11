# Versioned Evidence（N09 / N09-RF）

Evidence 是版本化、可复核、可引用的产品证据层，位于 Result Center 与 Analysis/Report 之间。N09-RF 把它从「ResultService 内的 Evidence 逻辑」重构为明确的服务边界与不可违反的架构不变量；完整 authority model 见 [N09_EVIDENCE_ARCHITECTURE_REFACTOR.md](N09_EVIDENCE_ARCHITECTURE_REFACTOR.md)。数据流保持 `Task → Engine/Platform → Result Center → Evidence → Analysis → Report`。AI / Model / ToolRegistry 不获得任意 filesystem、SQLite、result path 或 evidence file path 能力，未来只能通过产品服务层使用 Evidence ID。

## 组件边界（N09-RF）

| 组件 | 职责 |
| --- | --- |
| `ResultDiscoveryService`（`backend/result_discovery.py`） | 发现 task 新结果文件、计算 task-owned source range、创建 ResultFile metadata（新文件一律 `evidence_mode=managed`） |
| `RecordReaderRegistry`（`backend/record_readers.py`） | 唯一物理格式读取层（JSONL/JSON/CSV/Excel）；JSONL 记录 byte span |
| `EvidenceCaptureService`（`backend/evidence_capture.py`） | 唯一 managed capture 路径：构建 EvidenceVersion + Capture Manifest，dataset-atomic 提交 |
| `EvidenceReadService`（`backend/evidence_read.py`） | 唯一历史读取：preview/pagination/search/export/Analysis 全部来自 snapshot，绝不打开 raw source |
| `EvidenceVerificationService`（`backend/evidence_verify.py`） | 唯一 verification：current source → observation，绝不输出历史 payload |
| `LegacyResultReader`（`backend/legacy_reader.py`） | 只处理 `evidence_mode == legacy` 的 pre-N09 数据 |
| `EvidenceIdentityService`（`backend/evidence_identity.py`） | 四层身份：FULL ID / display ID / SourceIdentity / OccurrenceIdentity |
| `SafeSerializer`（`backend/safe_serializer.py`）+ `StructuredRedactor`（`backend/redactor.py`） | 唯一安全投影边界 + 分策略 secret redaction |
| `DatabaseSchemaManager`（`backend/schema_manager.py`） | 唯一 DDL/migration authority（schema v15） |
| `ResultService`（`backend/result_service.py`） | facade：lookup + mode dispatch + 编排 |

## Managed / Legacy 分类（不可逆）

`result_files.evidence_mode` 是**唯一分类权威**：`legacy` = 创建时就是 pre-N09；`managed` = 历史读取必须永远经过 Evidence。分类绝不从 `evidence_datasets` marker、当前 source 或运行时 repository 状态推断；`managed → legacy` 翻转在任何路径都不存在。新（N09+）ResultFile 默认 managed —— 即使 capture unsupported（Excel）、parse failure、capture failure，一律 `managed + 相应 integrity 状态`，绝不 legacy。

schema v15 的 instance namespace 是 `ResultFile.id`，也就是 Result API 的 `datasetId`。`evidence_versions`、`evidence_datasets` 和 `evidence_captures` 均以该精确 datasetId 归属；`task_id` / `dataset_type` 只保留为 provenance、筛选和索引，不能把同 task/type 的多个 ResultFile 合成一个 Evidence dataset。

## 统一历史读取契约（最重要 contract）

对于 `managed` dataset：

- **历史内容权威 = 不可变 EvidenceVersion snapshot**；preview/search/pagination/export 与 Analysis 输入全部由 EvidenceReadService 从 snapshot 投影；
- **当前 raw source 只用于完整性验证**（EvidenceVerificationService），绝不能成为历史内容来源；
- source 替换 → snapshot A + `changed`；缺失/截断 → snapshot A + `missing`；export/search 只碰 snapshot；
- **No raw fallback invariant**：owned ordinal 缺 EvidenceVersion 或 snapshot JSON 损坏 → fail closed 空 integrity record（content null、raw `{}`、无伪造 provenance），dataset 状态降为 `unverifiable` 并持久化；repository 异常 → `EvidenceUnavailable` 安全错误；marker/manifest 丢失 → snapshot 仍可读、状态诚实降级 —— 任何情况下 managed 都不退化为 legacy raw read；
- mode dispatch 只有一个开关：`evidence_mode`。`legacy` → LegacyResultReader；`managed` → EvidenceReadService；其他（NULL/损坏）→ fail closed（`EVIDENCE_METADATA_MISSING`）。

## JSONL logical-record contract（单一权威 parser + byte span）

所有 JSONL 路径共用 `backend/jsonl_records.py`：

- blank line 不产生事件、不占 ordinal；logical ordinal 只对解析成功的 JSON object 递增；malformed non-blank 行产生带 1-based physical line 的 parse-failure 事件；
- **byte span（N09-RF）**：每个事件携带 `byte_start`/`byte_end`（内容字节的 0-based 偏移，BOM 与 CR/LF 除外）。capture 时作为 immutable provenance 写入 `evidence_versions`（`physical_line`/`source_byte_start`/`source_byte_end` 列）；verification 时 `seek(byte_start)` + 精确 span 读取 + parse + fingerprint 比较 —— 合法 append 不读 tail、整文件重写 → hash mismatch → changed、截断 → span 不完整 → missing、span 无法 parse → parse_error。verification 成本与 owned Evidence 数量/span 成正比，不与共享日文件大小成正比。

Task-owned span 语义：capture 时 `start <= v <= end`（含两端）的 malformed 行 → 整个 dataset capture 失败；`v < start` 属于更早 task，跳过。非 JSONL 格式无 locator：保持保守 targeted verification，能力差异显式声明。没有可用 bounded content verification 的迁移行诚实返回 `verification_required`，不伪造 verified、不做无界扫描。

RF-FINAL 的 JSONL span verifier 在读取前检查 `MAX_VERIFICATION_SPAN_BYTES=1 MiB`；损坏或超大 locator不能要求任意大的 read/分配，合法但超限的历史 snapshot 只保守展示为不可验证。manifest/range 检查只遍历实际已有 versions，不构建与损坏 declared record_count 等长的集合；损坏范围最多投影实际 rows 数量加一条空缺记录。

## EvidenceVersion 不可变 vs CurrentSourceObservation

- `evidence_versions` = capture 时事实，**插入后永不 UPDATE**：snapshot_json、content_hash、provenance、capture 时 integrity、capture 时 datasetId、以及 immutable byte-span locator 列。verification/re-capture/restart/元数据故障都不能改变 snapshot bytes。
- `evidence_verifications` = 可变的 `CurrentSourceObservation`（integrity_status、last_verified_at、current locators、verification_error）。API 的 `integrityStatus` 读 observation。

## Dataset state authority（marker-first）

`evidence_datasets` marker = 当前 authoritative dataset-level state（不是分类权威），并且以 `dataset_id = ResultFile.id` 精确定位。`dataset_status()` 只可对该 ResultFile 查询 marker/versions；缺失 marker 不能把 managed dataset 推断成 legacy。`evidence_captures`（Capture Manifest）记录 capture 完成情况（capture_status=created/failed、record_count、source locator/format/metadata、schema version）—— 它不是 historical payload，也不是分类权威。re-capture 的 marker 必须采用本次所有 current observations 中最差的状态：changed/unverifiable 或 failed 都绝不能被 optimistic `verified` 掩盖；旧 immutable snapshots 仍不删除。

`validate_capture_manifest()` 是 managed records 与 summary 共用的一致性边界：校验 ResultFile/task/type、正式 capture status/schema、capture ID、record count、完整 owned ordinal range、version 唯一性及 snapshot provenance。冲突返回 `unverifiable + EVIDENCE_METADATA_CORRUPT`；能证明归属的 immutable snapshot 可保守展示，但不能称为 verified；无法证明归属的 ordinal 不投影历史内容。failed capture manifest 可以保留旧历史，不能重新声明 verified。该检查检测元数据损坏/矛盾；当前 source fingerprint 检查内容完整性；两者都不是任意数据库写入者全量重写所有表时的密码学防篡改保护。

存在完整 `rawSanitized` 时，必须与 immutable `content_hash` 一致；单独篡改 snapshot 正文同样返回 corrupt/空投影。缺少 hash 的合法截断 snapshot 不能显示 verified；损坏或过深 JSON 在校验边界安全拒绝。

## Locator 持久化与重新定位

`LocatorPersistencePolicy` 统一保护 `result_files.path`、`evidence_captures.source_locator` 和 `evidence_verifications.current_source_locator`。正常 locator 只保存 `locator-v1/<opaque-parent-digest>/<safe-leaf>`，不保存原始绝对目录；parent digest 只用于匹配已经受信的候选目录，不授予目录读取权。重启后解析仍经过原有 containment/reparse/path-safety 检查，Windows、Unicode 和正常相对路径保持可定位。

credential-like filename 保存不可解析的 `locator-v1/blocked/<digest>`，API 返回 `EVIDENCE_LOCATOR_UNSAFE`，managed 状态为 unverifiable；产品不改名、不删除外部源文件，也不把脱敏后的残缺路径送给 reader。不能在安全 owned directory 中定位时 fail closed。SchemaManager 对既有 v15 三个 locator 字段同样执行幂等安全转换；这不新增表或 schema version。源文件本身和受信存储根配置不是这三个索引字段的安全替代存储。

准入复用 credential lexer，并覆盖 crawl 前缀的敏感 suffix、`key[]`、单引号 key。旧 locator 修复使用 secure-delete 和 WAL truncate；旧读事务阻塞清理时，拒绝启动并返回无机密错误，释放 reader 后重试，不把已提交修复错误描述为事务回滚。

## Summary freshness

`GET /api/results` 不是隐式大规模文件 verifier：

- size/mtime_ns 只是 freshness hint：**stat 相等从不证明 `verified`**；任何显示为 verified 的 managed dataset 都需要有界内容验证的结果；
- JSONL byte span → bounded span verification（同步，成本与 owned records 成正比）；metadata 不一致会触发它，但 metadata 相等也不能代替它；
- 无可用 byte span（迁移行）→ `verification_required`；非 JSONL → 保守 owned-range 重读；Excel → unverifiable；
- 文件 missing → `missing`（无扫描）；metadata 不可得 → 保守 `unverifiable`；
- 无 background watcher / worker / queue。

状态全集：`verified` / `changed` / `missing` / `parse_error` / `unverifiable` / `verification_required` / `legacy_unverifiable`。

## Evidence identity（EvidenceIdentityService）

四层分离：

| 层 | 定义 |
| --- | --- |
| FULL platformRecordId | identity input：**绝不先 truncate、trim、strip 或 normalize 再 hash**。`"A"`、`" A"`、`"A "`、`"\tA\n"` 是不同 exact source IDs；≤ 64 KiB 直接进 canonical hash；超过则流式 hash 原始 bytes，只截 display |
| displayPlatformRecordId | 可 sanitize/truncate（256 B），只用于展示与 snapshot metadata |
| SourceIdentity | `SHA256(canonical_json(["platform-record", platform, datasetType, fullId]))`；同真实 record 跨 Engine/Task 相同 |
| OccurrenceIdentity | `SHA256(canonical_json(["occurrence", sourceDigest 或 internalNamespace, captureId, absoluteOrdinal]))`；evidenceId = `occ:<hex>` |

- 合成 identity 全部是 opaque digest：`#occ:`/`~dup:` 字符串 suffix 魔法已删除，真实 ID 含 `#occ:`、`~dup:`、`internal:`、`:`、`/`、emoji、leading/trailing whitespace 都不可能碰撞（DISTINCT_SOURCE_IDS_NEVER_COLLIDE）；
- 同一 capture 内 duplicates：SourceIdentity 相同、OccurrenceIdentity 不同（由 absolute ordinal 结构性区分，无需内存 registry）；
- re-capture/restart deterministic：已有 ordinal 原样复用存储 identity；新 ordinal 由 (source, captureId=dataset_id, ordinal) 派生，dataset_id 持久在 result_files；
- 无 platform record ID → internal namespace 的 digest 仍包含 `ResultFile` captureId 与 ordinal（`internal:<task>:<datasetType>:<digest>`），因此同 task/type 的两个无 ID 文件也不会碰撞；
- Analysis 引用 evidenceId 作为 SourceRef recordId；legacy 记录用旧 fallback。

超长 identity 使用增量 UTF-8 encoder，每次读取最多 4096 字符，同时累计完整字节长度并更新 SHA-256；不先全量 encode，也不 strip/normalize/truncate identity input。≤64 KiB 保留原 canonical tuple，超限保留 `platform-record-hashed` tuple；ASCII/中文/emoji 阈值前后的历史 digest 不变。display ID 只对最多 257 字符的前缀脱敏，再按 256 UTF-8 bytes 截断。

## SafeSerializer / StructuredRedactor（唯一安全投影边界）

所有 untrusted data 的递归 sanitization / bounded projection / redaction 只有一套实现：

- **SafeSerializer**：识别 `collections.abc.Mapping`/`Sequence`（排除 str/bytes/bytearray/memoryview）—— custom Mapping 与 dict 同等受控；Mapping/Sequence 只做上限加一次截断探测，绝不 `list(mapping.items())`、绝不 `len()` 任意 Mapping、绝不 materialize 后再 slice。巨大 string 只处理预算内 UTF-8 prefix，不先为截断而编码或复制完整值；depth/nodes/bytes 实时消费（BOUND_IS_ON_WORK_PERFORMED）。`max_total_bytes` 按紧凑 JSON wire bytes 预留，包含引号、控制字符/反斜杠转义和容器分隔符，不能靠原始 UTF-8 字节数越界。
- **StructuredRedactor** 分策略：(A) 结构化对象按敏感 key 整值替换；(B) URL urlsplit + query/fragment 逐 key；(C) header 文本逐行整值；(D) free text 只作 best-effort 二级防御，token/pair 扫描器（identifier + `=`/`:` + value 延伸到 `} ] ) > ; , &` 换行/行尾），支持 `auth=Bearer SECRET}` 等结构性分隔符变体、`auth="Bearer SECRET"` 整引号 token，以及保留反斜杠转义的 serialized diagnostic JSON 敏感 pair。不再无限扩张巨型 regex。
- AnalysisService 不再有自己的 `_compact`/递归 policy：直接接收 EvidenceReadService/LegacyResultReader 产出的投影并经 SafeSerializer 投影后进入模型。

所有公开限制按 UTF-8 bytes：record 32 KiB、snapshot 16 KiB、content 8 KiB、title 1 KiB、author 512 B、display ID 256 B、URL 2 KiB、metric raw 256 B、relation 256 B；budget 遍历中实时消费，超限 record 以 unverifiable 捕获，最终 snapshot bytes 硬验证。

敏感 key 按完整语义名分类：`my_token` 与 token/auth_token/access_token/api_key/authorization 等整值脱敏；authorizationStatus、signatureCount、tokenCount、keyCount、monkey、keyboard 保留。ModelAdapter SSE 的每个切点与逐字符流都经过同一 classifier，不只移除 Bearer 前缀。

外部引擎 `_write_output` 不再用无界 `sanitize_recursive()` 持久化 metadata。显式 policy 为 depth 16、nodes 4096、Mapping 512、Sequence 1024、单字符串和 metadata JSON 各 32 KiB；Mapping/Sequence 最多 budget + 1 次访问，最终 engine record 至多 64 KiB。投影 `truncated=True` 时在写文件前拒绝，沿用 `ENGINE_OUTPUT_ERROR`，不把部分 metadata 捕获为完整 verified Evidence。普通完整 metadata 仍经 Result Center capture。此变更只触及 metadata 安全持久化，未修改 lifecycle/Selector/runtime。

## Dataset-atomic 幂等 capture

一个 ResultFile dataset capture = 一个 authoritative transaction：所有 version insert（或已有 ordinal 的 verification 更新）+ marker + Capture Manifest + `result_files.evidence_mode='managed'` 翻转在**同一 `BEGIN IMMEDIATE`** 提交；任何 record 出错 → 整个 ROLLBACK（0 部分 verified 行），失败 marker/manifest 独立事务写 `capture_status=failed`，ResultFile 保持 managed。`UNIQUE(dataset_id, record_ordinal)` + 单事务是并发 capture 的最后保护；`task_id` / `dataset_type` 从不参与 instance uniqueness。指纹相同 → 无新行（verification 刷新）；指纹不同 → 不建新版本、observation 和 dataset marker 都改为 `changed`；任一不可 fingerprint 的同 ordinal 观察则至少为 `unverifiable`。

## Migration / legacy（schema v15，DatabaseSchemaManager 唯一权威）

- v15 重建三个 Evidence instance tables：`evidence_versions` 使用 `UNIQUE(dataset_id, record_ordinal)`，`evidence_datasets` 使用 `dataset_id` 主键，`evidence_captures` 使用 `dataset_id` 唯一键；全都以 `ResultFile.id` / `datasetId` 为唯一 instance namespace。
- v10–v14 row 仅在其 legacy dataset id 精确指向同 task/type ResultFile，或同 task/type 只有唯一候选时，才可绑定到那个 ResultFile。不能证明时，immutable versions/markers/captures 留在 quarantine namespace，原始历史 id 作为 `legacy_dataset_id` 保留。
- 一个 task/type 有多个 ResultFile 而历史归属歧义时，每个 candidate ResultFile 一律 `managed + unverifiable + EVIDENCE_MIGRATION_AMBIGUOUS`；不能选择任意 candidate、不能把 quarantined history 投影为 live data、不能回退 raw/legacy。
- `DatabaseSchemaManager.migrate()` 是唯一执行 CREATE/ALTER/backfill/`PRAGMA user_version` 的组件；Repository 纯 CRUD；应用启动先 migrate 再构造 repositories。migration 单事务原子，失败 user_version 不前进。
- forward only：不重写 historical snapshot、不为历史 task 编造 provenance/hash/version；真正 pre-N09 dataset 诚实 `legacy_unverifiable`。本状态记录不以任何 regression 执行结果作为验收结论。

历史迁移验证从固定 v10–v14 commit 的 `git show` 加载并执行真实 migration source，包含旧版实际数据结构与代表性 Task/Result/Research/Settings/Engine/Evidence 行，不以现代 DDL 加旧 PRAGMA 冒充。`scripts/n09_refactor_e2e.py --migration-only` 输出 commit、source hash/command、前后 row counts、exact/unique/ambiguous/orphan 归属、immutable history、rollback 和二次启动幂等证据；v10 当时没有 Evidence 表，不补造历史 Evidence。

既有 locator 的安全转换采用 SQLite secure_delete 并要求 WAL truncate checkpoint 完成。若旧 reader 钉住 WAL，修复事务可能已提交而 cleanup 仍未完成：此时安全拒绝 startup，reader 释放后重试。它与真正 migration failure 的 rollback 是不同状态，不能在 WAL cleanup 未完成时宣称旧明文已从文件字节移除。

## API surface

不新增 endpoint。`GET /api/results`、`GET /api/tasks/{id}/results` 的 dataset 增加 `evidenceStatus`/`evidenceVersions`/`evidenceMode`/`evidenceErrorCode`；`GET .../records` 的 page 增加 `evidenceStatus`/`evidenceErrorCode`。状态契约固定为 `verified`、`changed`、`missing`、`parse_error`、`unverifiable`、`verification_required`、`legacy_unverifiable`；`EVIDENCE_UNAVAILABLE`、`EVIDENCE_METADATA_MISSING`、`EVIDENCE_METADATA_CORRUPT`、`EVIDENCE_LOCATOR_UNSAFE` 与 `EVIDENCE_MIGRATION_AMBIGUOUS` 是安全 error code。Desktop 必须将未知 status 或 mode 呈现为显式的需验证 warning，而非 verified/绿色；只有已知 status、已知 mode 且 `evidenceErrorCode` 为 null 才启用 export。已知 verification warning 仍可导出 immutable snapshot，任意 metadata/store error 均保守禁用。`AnalysisResult.sources[].evidenceId/evidenceVersionId/integrityStatus` 为 N15 Report 提供稳定引用基础。

## Remediation state

本轮 RF-FINAL-01–07 记录为 `FIX_IMPLEMENTED_PENDING_INDEPENDENT_REVIEW`，详见 [最终阻断项整改报告](N09_RF_FINAL_BLOCKER_REMEDIATION.md)，不构成独立复审通过。当前交付状态为 `N09_IMPLEMENTATION=REMEDIATED_PENDING_REVIEW`、`N09_REVIEW=PENDING_REVIEW`、`V2_7_PASS=NO`、`N09_STATUS=N09_RF_FINAL_REMEDIATION_PENDING_INDEPENDENT_REVIEW`、`R04=REFACTORED_PENDING_INDEPENDENT_REVIEW`、`COMMERCIAL_RELEASE_READY=NO`；唯一允许的下一步是 `NEXT_ALLOWED_WORK=N09-RF independent review`。

## 已知边界

R07 性能仍 OPEN：N09-RF 的 byte-span verification 让 verification 不再随共享日文件大小增长，但 Result Center 的 preview total 计数等既有 I/O 仍待 N18 正式关闭 performance debt；不得声称关闭 R07。R-N08-10 仍 OPEN（P3、非阻塞）。N09-RF 不包含 N10 去重、N11 媒体、N12 OCR/ASR、N13 论断抽取、N15 报告重设计、N16 UI；没有 background watcher/worker/queue、无新依赖、无新 endpoint。
