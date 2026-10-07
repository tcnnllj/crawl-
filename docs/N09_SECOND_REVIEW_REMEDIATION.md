# N09 Second-Review Remediation（2026-10-07）

第二次独立复审（Codex）判定：`N09_REVIEW = FAIL`、`V2_7_PASS_SUPPORTED = NO`、`N09_ACCEPTED = NO`、`R04_CLOSURE_SUPPORTED = NO`、`COMMERCIAL_RELEASE_READY = NO`。旧 findings 5 项未闭（R-N09-01/02/03/04/06，其中 01/03 为 PARTIALLY_CLOSED）并新增 3 项（R-N09-08 P1、R-N09-09 P2、R-N09-10 P1）。R-N09-05（immutable vs verification 分离）与 R-N09-07（frozen baseline 复现）已 CLOSED，不再重新设计。

本轮不逐个 patch symptom，而是统一三个底层合同：

1. **JSONL logical-record contract** —— 一个共享、最小的 record iterator（`backend/jsonl_records.py`），所有 JSONL 消费路径共用；
2. **Evidence-backed dataset authority contract** —— EvidenceVersion = immutable historical fact；EvidenceVerification = per-version current observation；evidence_datasets marker = current authoritative dataset-level state。raw source 只用于 source verification，任何空白行/malformed line/ordinal gap/failed re-capture/stale summary 都不能让系统退回「直接读 raw source」；
3. **bounded sanitizer / secret-redaction contract** —— 遍历边迭代边预算（绝不先 materialize），敏感 key 的 value 整体 redact。

## Findings matrix

### R-N09-01（P1）No raw fallback —— FIX_IMPLEMENTED

- **root cause**：`_project_records` 对 Evidence-backed dataset 中缺少 EvidenceVersion 的 ordinal 直接投影 `source[ordinal]` 的 raw 内容（首轮只堵了 changed/missing，没堵 missing-row）。
- **fix**：Evidence-backed 的判定从「有没有 evidence rows」改为「有没有 authoritative dataset marker」；owned range 内每个 logical ordinal 必须由 EvidenceVersion 投影，缺失 → 空 integrity record（content null、raw `{}`、evidence null，不伪造 provenance），dataset marker 标记 `unverifiable`；0 行 parse_error dataset 的读取同样 fail closed。preview/search/pagination/export/Analysis 全覆盖。
- **tests**：`test_missing_evidence_row_fails_closed_never_raw_fallback`（删行后 API 不返回 raw B、search 搜不到 B、export 不含 B）、`test_failed_capture_dataset_reads_fail_closed_not_raw`。
- **evidence**：E2E check `missing_evidence_row_never_raw_fallback`。

### R-N09-02（P1）Spaced Bearer / structured secret redaction —— FIX_IMPLEMENTED

- **root cause**：`redact_text` 的 plain pair value class 只吃第一个 token，`auth=Bearer SECRET` 变成 `auth=*** SECRET` 泄漏 token。
- **fix**：新增 `_SENSITIVE_PLAIN_PAIR_PATTERN` 先做敏感 pass —— 敏感 key 的 value 整体（含空格的结构化 value，延伸到 `, & { [ " '` 或行尾）替换为 `***`；非敏感 pair 保持单 token 语义不受影响（monkey/keyboard/keyCount 全绿）。覆盖 `auth=Bearer SECRET`、`auth=Bearer%20SECRET`、`authorization=Basic BASE64`、`token=Token SECRET`、`sig=ABC DEF`、`Authorization: Bearer SECRET`、`X-API-Key: SECRET`、`Cookie: abc=SECRET`。nested/query/fragment 走既有整值路径。
- **tests**：`test_structured_secret_values_are_redacted_whole`（8 组参数化精确断言 `== ***`）、`test_bearer_sentinels_never_persist_anywhere`（SQLite bytes/API/export 全链 `SECRET_BEARER_321` 0 hits）、`test_non_sensitive_words_are_still_untouched`。
- **evidence**：E2E sentinel 集增加 `SECRET_BEARER_321`，artifact sentinel scan 0 hits。

### R-N09-03（P1）Truly bounded traversal —— FIX_IMPLEMENTED

- **root cause**：宽 dict 先 `list(item.items())[:N]` 全量 materialize（250k keys ≈ 16 MB transient）。
- **fix**：dict 分支用 `itertools.islice(item.items(), max_dict_items)` 边迭代边预算（source insertion order），最多访问 `MAX_DICT_ITEMS` 个条目；`_truncate_utf8` 单次完整 encode（encode → 有界 slice → decode）；list 保持有界 slice；最终 byte boundary 硬验证不变。
- **tests**：`test_wide_dict_iteration_is_truly_bounded`（CountingDict 250k keys，访问计数 == MAX_DICT_ITEMS 且结果恰好 512 项）、`test_wide_list_is_bounded`、`test_huge_string_does_not_build_multiple_full_copies`（tracemalloc peak < 1.5× input）。
- **evidence**：E2E check `wide_dict_iteration_bounded`。

### R-N09-04（P1）Malformed JSONL + dataset atomicity —— FIX_IMPLEMENTED

- **root cause**：physical line / logical count 语义分裂导致「valid A + malformed tail 只 capture A 仍可 verified」。
- **fix**：capture 走共享 iterator 的 task-owned span 语义 —— malformed non-blank 行在 `start <= v <= end`（含两端，tail 归属由 Result ownership diff 决定）→ 整个 dataset capture 失败：全部 EvidenceVersion insert + marker + summary ROLLBACK（0 行），独立事务写 parse_error marker（含损坏文件 size/mtime）；遍历少于 indexed record_count 也 fail closed。malformed 在 owned range 之外（更早 task 的 span）跳过，不扩大任务范围。不做 best-effort import。
- **tests**：`test_malformed_tail_rolls_back_whole_capture`、`test_malformed_between_valid_records_rolls_back_whole_capture`、`test_malformed_first_line_rolls_back_whole_capture`、`test_malformed_outside_owned_range_does_not_fail_this_task`。
- **evidence**：E2E check `malformed_tail_rolls_back_to_zero_versions`。

### R-N09-05 —— PRESERVED_CLOSED

EvidenceVersion immutable 与 EvidenceVerification 分离已经通过独立复审。本轮未改动该机制（仅新增 `current_source_locator` 的实际填充）。

### R-N09-06（P2）Duplicate identity collision —— FIX_IMPLEMENTED

- **root cause**：`~dup:<ordinal>` 后缀与 platform record ID 同一命名空间，真实 ID `dup~dup:3` 可与合成后缀碰撞；duplicate detection 依赖每 capture 的内存 registry，reset 后可能 mint 重复 identity。
- **fix**：base logical identity = `platform:datasetType:<sha256(["platform-record", platform, datasetType, platformRecordId])>`（canonical JSON tuple，长度定界，无字符串歧义）；evidenceId = `source:<digest>`，duplicate = `source:<digest>#occ:<absoluteOrdinal>`（结构性隔离，真实 ID 不可能落进 `#occ:` 段）；human-readable platformRecordId 保留为 metadata。duplicate detection 的 seen 集合由 persistent Evidence rows seed + 当前完整 logical traversal 构成；已有 ordinal 原样复用存储 identity（capture 时不可变），re-capture/restart/pagination deterministic。cross-engine：digest 不含 task/engine/dataset UUID，同真实 platform record 的 logical source identity 相同、provenance 分离。Analysis 引用 evidenceId（occurrence-unique）。
- **tests**：`test_crafted_duplicate_suffix_collision_is_impossible`、`test_duplicate_identity_stable_across_restart_and_recapture`、`test_recapture_seeds_duplicate_detection_from_persistent_rows`、`test_cross_engine_same_source_identity_unchanged`（另有既有套件迁移）。
- **evidence**：E2E checks `crafted_duplicate_ids_never_collide`、`duplicate_identities_unique_and_ordinal_stable`、`cross_engine_logical_identity_equal`。

### R-N09-07 —— PRESERVED_CLOSED

N08 baseline pre-fix reproduction 与 N09 E2E provenance 已经通过独立复审。本轮继续扩展 `scripts/n09_e2e.py`（38 checks），不改动 `scripts/r04_repro_baseline.py`。

### R-N09-08（P1）JSONL logical-record contract —— FIX_IMPLEMENTED

- **root cause**：Result 层按 logical records 计数，Evidence capture 按 physical lines 遍历（`enumerate`），A+blank+B 时 B 的 ordinal 错位且不在 capture range 内，随后 /records 对缺 Evidence 的 B 回退 raw source。
- **fix**：`backend/jsonl_records.py` 单一权威 parser：logical ordinal 只对有效 dict record 递增；blank line 不产生事件；malformed non-blank 产生带 physical line 的 parse-failure 事件。result count / range read / Evidence capture / verification / preview / pagination / search / export 全部共用（span 语义见 R-N09-04）。
- **tests**：`test_blank_jsonl_lines_keep_logical_ordinals_contiguous`、`test_blank_variants_leading_middle_trailing_and_crlf`、`test_parse_error_event_carries_physical_line_for_diagnostics`。
- **evidence**：E2E check `blank_jsonl_logical_ordinals_contiguous`、`blank_jsonl_both_records_evidence_backed`。

### R-N09-09（P2）Result summary 不能 stale verified —— FIX_IMPLEMENTED

- **root cause**：summary 直接读持久化 verification 聚合，source A→B 后不先读 records summary 仍是 verified。
- **fix**：`evidence_datasets` marker 记录 source size/mtime_ns（schema v13）；`evidence_dataset_summary` 返回前 stat：metadata 一致 → 复用 current state；不一致 → 对该 task-owned logical range 执行 targeted verification（range 末尾即停，不扫描共享日文件；malformed appended tail 不解析）→ 单事务持久化 observation（marker + metadata + verification updates + dataset_id 限定截断）→ 返回。missing 直接 missing 不扫描；metadata 不可得保守 unverifiable。append 经 targeted verification 保持 verified。无 background watcher。
- **tests**：`test_summary_detects_mutation_without_reading_records_first`、`test_summary_append_stays_verified_via_targeted_verification`、`test_summary_missing_file_is_missing_without_scan`、`test_summary_reuses_state_when_metadata_unchanged`（instrumented 第二次调用 0 次 source walk）、`test_summary_targeted_verification_never_parses_appended_tail`（追加 5000 行 malformed tail，summary 仍 verified）。
- **evidence**：E2E check `summary_not_stale_verified_after_mutation`。

### R-N09-10（P1）Failed re-capture 不能被旧 verified rows 掩盖 —— FIX_IMPLEMENTED

- **root cause**：`dataset_status()` 先聚合版本行状态，旧 verified rows 存在时 re-capture 的 parse_error marker 被无视。
- **fix**：`dataset_status()` 权威顺序 = 先读 authoritative dataset marker（status + version count）；无 marker 才防御性回退版本行聚合；无 marker 无行 = legacy_unverifiable。failed re-capture 绝不删除旧 immutable snapshots（历史仍可读），但 dataset current state 不假装 verified；source 恢复 original 后 targeted verification 可回到 verified。restart 后状态持久正确。
- **tests**：`test_failed_recapture_never_masked_by_old_verified_rows`（含 restart + API summary）、`test_corrupt_source_verification_marks_dataset_parse_error`、`test_source_restored_to_original_can_reverify_to_verified`、`test_dataset_status_is_marker_authoritative`。
- **evidence**：E2E checks `failed_recapture_dataset_not_verified`、`failed_recapture_old_snapshot_remains`。

## Schema

- previous: v12（evidence_versions + evidence_verifications + evidence_datasets）
- current: v13 —— `evidence_datasets` 增加 `source_size INTEGER`、`source_mtime_ns INTEGER`（cheap verification invalidation metadata；不证明 source verified，只判断是否需要重新 verification）
- migration paths：fresh → v13、v10 → v13、v11 → v13、v12 → v13 全部测试覆盖；不重写既有 migration；`SQLiteEvidenceRepository` 自身幂等 ALTER 回填
- new tables: 0

## Regression（2026-10-07）

- Python：pytest **557 passed / 4 skipped**
- compileall：backend/tests/scripts 全绿
- `uv lock --check`（根 + packaging）：绿
- `git diff --check`：绿
- Frontend：`npm test` **86/86**；`npm run build` 绿
- Rust：`cargo check` 绿；`cargo test` **5/5**
- N09 E2E：**38/38 checks**、`automatedPass=true`、sentinel scan（含 `SECRET_BEARER_321`）0 hits、schema v13

## Complexity gate

- NEW_DEPENDENCY_REVIEW: 0 新依赖
- CORE_INSTALL_SIZE_DELTA / OPTIONAL_INSTALL_SIZE_DELTA: 0
- NEW_RUNTIME_PROCESS_COUNT: 0
- NEW_PERSISTENT_TABLES: 0（evidence_datasets 仅加 2 列）
- NEW_PUBLIC_API_SURFACE: 0 新 endpoint（summary/records 行为修正）
- NEW_BACKGROUND_WORKERS: 0

## Self-check gates

- A N08 Frozen Baseline Preserved：未改 Engine lifecycle/selector/runtime/installer/Tauri lifecycle/Research allowlist/N08 UI
- B Evidence Repository：marker-first authority + 单事务 observation
- C Stable Identity：digest + `#occ:` 结构性隔离，deterministic across restart/re-capture/pagination
- D Immutable Version：version 行仍插入后永不 UPDATE
- E R04 Source Integrity：+ blank JSONL / malformed JSONL / failed recapture / no raw fallback / summary freshness
- F Append Safety：append 后旧 range verified；malformed tail 不解析
- G Task Isolation：span 语义不扩大失败范围；truncation 按 dataset_id 限定
- H Cross-engine Provenance：同源同 identity、provenance 分离
- I Normalized Time / J Metrics / K Relations / L Legacy Honesty / M Result Center Compatibility：未改动
- N Security / Bounds / Migration：Bearer spaced secret 整体 redact；真 bounded iteration（instrumented 计数）；v13 迁移
- O Tests / Documentation Truth：删 `or True` 断言；无 `assert True`/字段存在式断言；URL sanitizer 断言真实

## Final status

```text
N09_IMPLEMENTATION: REMEDIATED
N09_REVIEW: PENDING_REVIEW
V2_7_PASS: NO
N09_STATUS: SECOND_REMEDIATION_COMPLETE_PENDING_INDEPENDENT_REVIEW
R04: FIX_IMPLEMENTED_PENDING_REVIEW
COMMERCIAL_RELEASE_READY: NO
NEXT_ALLOWED_WORK: N09 independent re-review
```

Review debt：R01/R02/R03/R05/R08/R13/R16 CLOSED；R04 FIX_IMPLEMENTED_PENDING_REVIEW；R06/R07/R09-R12/R14/R15 OPEN；R-N08-10 OPEN / P3 / NON-BLOCKING。
