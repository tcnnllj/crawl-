# Result Center

Result Center indexes each crawler run's output without moving or rewriting upstream files. SQLite owns task/result attribution; matched result files remain the record authority. Settings selects an owned `MediaCrawlerDesktop` result root; production defaults to AppLocalData. Legacy indexed roots remain readable. N06 routes development and packaged MediaCrawler execution through the same configured result root, and new tasks freeze engine identity/version; R13 is closed by that invariant. N07 adds one adapter-neutral external-engine contract without changing MediaCrawler's global output model.

## Attribution

`TaskScheduler` asks `ResultService` for a snapshot immediately before starting the CLI and another after the task becomes terminal. JSONL, JSON, and CSV snapshots include the valid record count as well as size and nanosecond mtime. A result file stores `start_record` and `record_count`, so two same-day tasks may safely reference disjoint ranges in the same upstream file. New Excel workbooks are indexed as metadata.

Only files matching the task platform, crawler type, and requested format are candidates. Unchanged pre-existing files and ambiguous historical Phase 7 files are not backfilled. For an external engine, the only accepted additional candidate is the exact product-owned
`<task-directory>/engine-output/records.jsonl`; it is indexed as `contents` and
cannot point at a global result root or arbitrary sibling. Completed tasks remain completed if discovery fails; failed or cancelled tasks with new records are marked as partial results.

## Storage

Result Center was introduced in SQLite schema v2; the current product schema is v15 (v13 added source size/mtime metadata as a freshness hint, v14 added the irreversible managed/legacy classification authority, and v15 rebuilt Evidence ownership around ResultFile). Its result tables are:

- `task_results`: one summary per task, including task/result status and discovery error;
- `result_files`: indexed file, dataset type, format, metadata, record range, parse-error count, and `evidence_mode` (legacy/managed - the classification authority). Its immutable `id` is the sole Evidence instance namespace and is exposed by Result APIs as `datasetId`.

N09-RF restructures the Evidence layer on the same database (`evidence_versions` with immutable byte-span locators, `evidence_datasets`, `evidence_verifications`, `evidence_captures` manifest) and splits ResultService into explicit components (see [Evidence](EVIDENCE.md)). In v15 all three Evidence instance tables are keyed by that exact `ResultFile.id` / `datasetId`; `task_id` and `dataset_type` are provenance/filter columns only, never a singleton dataset namespace. Attribution, dataset indexing and open-folder behavior are unchanged. The single mode dispatch reads `result_files.evidence_mode`: `legacy` → LegacyResultReader (pre-N09 source reads, never verified history); `managed` → EvidenceReadService (preview/search/export always project from immutable snapshots; the current source only verifies integrity through EvidenceVerificationService); a corrupt mode value fails closed - there is no marker-based inference and no runtime fallback from managed to raw legacy reads.

When a v10–v14 row cannot be assigned to one of multiple same-task/type ResultFiles without guessing, v15 preserves its immutable history in a quarantine namespace. Every live candidate ResultFile remains `managed`, is displayed as `unverifiable`, and receives `EVIDENCE_MIGRATION_AMBIGUOUS`; it cannot be silently linked to a sibling dataset or exposed through a raw legacy fallback.

Exports are new sanitized files under `<effective-data-root>/tasks/<task-id>/exports/`; export does not modify raw crawler files. Creation validates the raw task root, `exports`, temporary file and final target at directory creation/write/replace boundaries, including Windows reparse/junction checks. The same boundary protects task snapshots/logs, result-folder opening and controlled deletion. Root ownership and the remaining non-handle-based TOCTOU window are documented in [SDD](../SDD.md).

## Formats

- JSONL: streamed line by line; malformed lines are skipped and counted.
- CSV: Python standard-library `csv`, UTF-8 BOM accepted, streamed by row; exported cells beginning with spreadsheet formula prefixes are escaped with a leading apostrophe.
- JSON: an upstream list or object; parsing requires loading the JSON document.
- Excel: file/workbook metadata only. Preview is explicitly unavailable because the product has no Excel runtime dependency.

Preview defaults to 50 records and the API caps a page at 200. Search is a case-insensitive contains match across normalized title, content, and author fields. XHS content and comments receive small normalized projections while the sanitized raw record remains available in the record drawer.

## API and Desktop

Authenticated result endpoints are listed in [API Control Plane](API_CONTROL_PLANE.md).

The Desktop Result Center provides task summaries, content/comment tabs, server-side pagination/search, a normalized/raw drawer, JSON/JSONL/CSV export, and a Windows folder action. Task detail links to the matching result. Dataset summaries carry `evidenceMode`, `evidenceStatus`, `evidenceVersions`, and `evidenceErrorCode`; record pages carry `evidenceStatus` and `evidenceErrorCode`. The known status contract is `verified`, `changed`, `missing`, `parse_error`, `unverifiable`, `verification_required`, and `legacy_unverifiable`. A future/unknown status or mode is rendered as a visible needs-verification warning, never a green verified state. Export is enabled only for known mode/status with no evidence metadata error; missing files and discovery/parse/export errors use stable result error codes.

For the in-memory Agent loop, the allowlisted `get_task_status` tool can wait for a task through `TaskService` and reveal only sanitized dataset metadata (`datasetId`, type, format, record count). `query_results` and `analyze_dataset` still enforce the same task/dataset ownership through `ResultService`; the status tool never returns paths, raw records, or another task's data.

## Security and limits

Dataset IDs are repository lookups, never paths. Folder opening accepts only indexed directories below trusted result roots; exports accept only a repository-known task directory below a registered data root's `tasks` directory. Controlled paths first reject raw-root/ancestor/target reparse points, then verify canonical containment and revalidate mutation boundaries. Preview and export recursively redact exact credential fields, separated sign/signature suffixes, URL tokens and proxy credentials without treating ordinary words such as `design` or `assignment` as secrets.

Data clearing requires application ownership, not just path trust. User-selected storage parents get a freshly created, registered `MediaCrawlerDesktop` child root with `.mediacrawler-owner.json` and matching root ID; existing same-name, legacy or unowned platform-like directories are preserved and counted in the clear plan instead of recursively deleted. Marker and registration are revalidated immediately before recursive deletion.

The scheduler prevents concurrent crawler tasks, and N09 adds per-record canonical fingerprints plus immutable Evidence snapshots; N09-RF turns the invariants into structural guarantees: preview/search/export for managed datasets always project historical content from the immutable snapshot (the current source only feeds EvidenceVerificationService), so a replaced, reordered or truncated source is surfaced as `changed` / `missing` (with snapshot content) instead of being served silently as the historical task's content. Managed metadata loss (marker/manifest/verifications deleted, repository faults) never demotes a dataset to a raw legacy read - it stays managed with an honest degraded state or fails closed with a safe error. JSONL byte-span verification reads only the captured spans (`seek(byteStart)` + exact span), so an appended tail of any size is never parsed. Pre-N09 datasets report `legacy_unverifiable` and are never presented as verified historical evidence. R04=REFACTORED_PENDING_INDEPENDENT_REVIEW; see [Evidence](EVIDENCE.md). All JSONL consumers share ONE logical-record contract: blank lines are not records and never create ordinal gaps; malformed non-blank lines surface as parse failures with their physical line for diagnostics; task-owned spans are defined over logical ordinals, and a malformed line inside the owned span fails the whole dataset capture (0 evidence rows, `parse_error`) - capture is never best-effort. The dataset marker is the authoritative dataset-level state: a re-capture takes its worst current observation, so changed/unverifiable or failed input cannot be masked by older verified rows (those snapshots stay readable but the dataset is honestly not verified). Source size/mtime is only a freshness/invalidation hint: stat equality never proves verified. A `verified` summary requires bounded content verification of the owned span/range; unavailable bounded verification yields `verification_required` or `unverifiable`, and missing files report `missing` with no scan. There is no file watcher, background worker or historical import; JSON preview remains document-sized.

## Real Desktop smoke — 2026-08-23

Two Tauri-owned Backend runs used XHS Search with comments, visible managed browser mode, and three requested contents each. Both completed with exit code 0. Each result contained 3 contents and 30 comments. The same daily files were used, while SQLite ranges were non-overlapping: contents `5..7` then `8..10`; comments `0..29` then `30..59`.

The real Tauri WebView then entered Result Center, displayed the content/comment tabs, rendered exactly three content rows, opened a sanitized raw-record drawer, and completed a UI export. Pagination, JSON/JSONL/CSV export, folder opening, SQLite v2 restart recovery, managed browser cleanup, and normal Desktop shutdown also passed. The seven unrelated Chrome/Edge PIDs were unchanged. No upstream source, dependency, test, or documentation file changed; only normal real-run output/profile state was written.
