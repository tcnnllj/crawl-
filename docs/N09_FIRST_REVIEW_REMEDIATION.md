# N09 First Review Remediation — Finding Closure Matrix

First independent Codex review verdict: `N09_REVIEW=FAIL`, `R04_CLOSURE_SUPPORTED=NO`.
Baseline: N08 frozen `4cccd86`; N09 original `ff4cb29`. Remediation continues from `ff4cb29`.

CC status vocabulary: only `FIX_IMPLEMENTED` / `NOT_FIXED` may be written here.
Final `CLOSED` is decided exclusively by the Codex re-review.

| Finding | P | Root cause | Planned fix | Changed files | Tests | CC |
| --- | --- | --- | --- | --- | --- | --- |
| R-N09-01 | P1 | `get_records`/export read current raw source as content; snapshot only consulted for fingerprint/status | Unified historical-read contract: for evidence-backed datasets, preview/search/pagination/export/Analysis project from EvidenceVersion snapshot; current source is read only to compute fingerprint and update current verification state (`changed`/`missing`); missing source still serves snapshots | backend/result_service.py, backend/evidence.py, backend/analysis_service.py, scripts/n09_e2e.py, docs | preview/search/export/analysis = A after mutate B; missing snapshot read; E2E per-case content+integrity+dataset status | FIX_IMPLEMENTED |
| R-N09-02 | P1 | Shared sanitizer misses `modelApiKey`, `x-api-key`, `auth`, `sig`, bare `key`, URL fragments (`#access_token=…`), header-like text | Extend `contract.py`: normalized-key suffix rules (no substring matching of "key" — monkey/keyboard/keyCount stay clean), URL fragment query-style redaction else conservative drop, extended header pattern | backend/contract.py, tests/test_contract.py, tests/test_evidence.py, scripts/n09_e2e.py | sentinel scan of SQLite bytes/API JSON/export = 0 hits; nested dict/list; header plain string | FIX_IMPLEMENTED |
| R-N09-03 | P1 | Limits are character counts compared after full serialization; no depth/node/item budgets | Bounded iterative sanitizer (MAX_DEPTH/MAX_NODES/MAX_LIST_ITEMS/MAX_DICT_ITEMS/MAX_STRING_BYTES/MAX_TOTAL_BYTES) consuming budget while walking; all public limits switch to UTF-8 bytes; hard assert `len(snapshot.encode("utf-8")) <= 16 KiB` | backend/contract.py, backend/evidence.py, backend/result_service.py, tests/test_evidence.py | emoji byte overflow; deep 1000-level object without RecursionError; wide dict/list; huge metric/URL/relations; hard snapshot bytes assert | FIX_IMPLEMENTED |
| R-N09-04 | P1 | Per-record `insert(); commit()`; marker written separately; partial verified rows can survive and `dataset_status()` then returns verified | Repository unit of work: one `BEGIN IMMEDIATE` transaction covers all version inserts + dataset marker; any failure → ROLLBACK, then optional independent failure marker; malformed JSONL in task range → whole dataset parse_error with zero versions | backend/evidence_repository.py, backend/result_service.py, tests/test_evidence.py | normalize failure → 0 rows + not verified; malformed JSONL → 0 rows + parse_error; mid-batch DB failure → rollback all; dataset_status matches marker/rows | FIX_IMPLEMENTED |
| R-N09-05 | P2 | `evidence_versions.dataset_id` and `integrity_status` are UPDATEd; `provenance()` reads mutable dataset_id | Split captured immutable version vs current verification: new `evidence_verifications` table (mutable: lastVerifiedAt, current status, current source/dataset locators, error); `evidence_versions` never updated after insert; schema v11 → v12 forward migration with backfill | backend/evidence_repository.py, backend/evidence.py, backend/task_repository.py, backend/result_service.py, tests | provenance.datasetId stays capture-time after locator change; integrity updates never mutate snapshot/hash/provenance; v10→v12 and v11→v12 migrations | FIX_IMPLEMENTED |
| R-N09-06 | P2 | Duplicate platform IDs share one logical identity; Analysis repairs collisions with temporary `~n` | Capture-time deterministic unique identity: first `platform:type:id`, later duplicates `platform:type:id~dup:<absoluteOrdinal>` (per-capture registry, ordinal-order stable across pagination/restart/re-capture); Analysis uses evidence identity directly | backend/evidence.py, backend/result_service.py, backend/analysis_service.py, tests | duplicate IDs at ordinals 3/10; pagination/restart/re-capture identity equality; all duplicates unique | FIX_IMPLEMENTED |
| R-N09-07 | P2 | Pre-fix repro not bound to `4cccd86`; N09 E2E lacks truncate/missing cases | `scripts/r04_repro_baseline.py` runs against a detached `git worktree` at `4cccd86` with assertions on old failure modes and a provenance artifact; extend `scripts/n09_e2e.py` with replacement/reorder/truncate/missing/append checks (integrity + snapshot + projection + dataset status) and sentinel scans | scripts/r04_repro_baseline.py, scripts/n09_e2e.py, docs/EVIDENCE.md | baseline artifact with baselineCommit/checks/reproductionConfirmed; E2E truncate/missing cases | FIX_IMPLEMENTED |

## Integration evidence（2026-10-05）

- Full Python regression: `uv run pytest -q` → **521 passed, 4 skipped**（含 31 项新 remediation 测试 + 10 项 sanitizer 测试）。
- Focused regression（evidence/result/analysis/API/tool/contract）: **202 passed**。
- `scripts/n09_e2e.py` → **28/28 checks, automatedPass=true**，含 replacement/reorder/truncate/missing/append 全链检查（integrity + snapshot 内容 + Result 投影内容 + dataset status）、重复身份、SQLite bytes sentinel 扫描（0 hits）与 schema v12。
- `scripts/r04_repro_baseline.py`（detached worktree @ 4cccd86）→ **8/8 checks, reproductionConfirmed=true**：replacement 读 B / 仍 available、reorder 静默、truncate 静默丢失 / 仍 available、append 合法基线。
- Schema 迁移：fresh DB → v12、v10 → v12、v11 → v12（verification 幂等回填）均有测试。
- 并发：双线程 capture 同一 dataset → 无 duplicate versions、无 partial marker、最终 verified。
- `compileall` / 根与 packaging `uv lock --check` / `git diff --check` → GREEN。
- Frontend build GREEN；Rust `cargo check` GREEN、`cargo test` 5/5。Frontend `npm test`：3 个失败为 **N09 原始 commit（ff4cb29）已存在的时序/超时类 flaky 失败**（stash 隔离验证 baseline 同样失败：2 failed | 84 passed；单独运行 App.test 仅 settings 超时 1 项，与本次 backend/tests/scripts/docs 改动无关——本次未修改 desktop/src）。
- Security 自查：sentinel `SECRET_API_KEY_123` / `SECRET_ACCESS_TOKEN_456` / `SECRET_SIG_789` 在 SQLite bytes/rows、Result API JSON、export 输出、E2E artifact 中全部 0 hits。
- Bounds 自查：ASCII < 32 KiB verified / > 32 KiB unverifiable；emoji < 32 KiB verified / 9000 emoji（36 KiB）unverifiable；1000 层嵌套无 RecursionError；5 万键 dict/list 提前停止；巨型 metric raw/URL/relations 有界；全部 snapshot `len(utf-8) <= 16 KiB` 硬断言。

## Complexity gate

| 项 | 值 |
| --- | --- |
| NEW_DEPENDENCY_REVIEW | 0（无新依赖） |
| CORE_INSTALL_SIZE_DELTA | 0 |
| OPTIONAL_INSTALL_SIZE_DELTA | 0 |
| NEW_RUNTIME_PROCESS_COUNT | 0 |
| NEW_PERSISTENT_TABLES | 1（`evidence_verifications`——immutable version / mutable verification 分层所必需，否则只能继续 UPDATE 不可变行） |
| NEW_PUBLIC_API_SURFACE | 0（无新 endpoint；`integrityStatus` 语义改为 current verification） |
| NEW_BACKGROUND_WORKERS | 0 |
