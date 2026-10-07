# Result Center

Result Center indexes each crawler run's output without moving or rewriting upstream files. SQLite owns task/result attribution; matched result files remain the record authority. Settings selects an owned `MediaCrawlerDesktop` result root; production defaults to AppLocalData. Legacy indexed roots remain readable. N06 routes development and packaged MediaCrawler execution through the same configured result root, and new tasks freeze engine identity/version; R13 is closed by that invariant. N07 adds one adapter-neutral external-engine contract without changing MediaCrawler's global output model.

## Attribution

`TaskScheduler` asks `ResultService` for a snapshot immediately before starting the CLI and another after the task becomes terminal. JSONL, JSON, and CSV snapshots include the valid record count as well as size and nanosecond mtime. A result file stores `start_record` and `record_count`, so two same-day tasks may safely reference disjoint ranges in the same upstream file. New Excel workbooks are indexed as metadata.

Only files matching the task platform, crawler type, and requested format are candidates. Unchanged pre-existing files and ambiguous historical Phase 7 files are not backfilled. For an external engine, the only accepted additional candidate is the exact product-owned
`<task-directory>/engine-output/records.jsonl`; it is indexed as `contents` and
cannot point at a global result root or arbitrary sibling. Completed tasks remain completed if discovery fails; failed or cancelled tasks with new records are marked as partial results.

## Storage

Result Center was introduced in SQLite schema v2; the current product schema is v13 (v13 adds source size/mtime metadata on the evidence dataset marker for cheap verification invalidation). Its result tables are:

- `task_results`: one summary per task, including task/result status and discovery error;
- `result_files`: indexed file, dataset type, format, metadata, record range, and parse-error count.

N09 adds the versioned Evidence layer on the same database (`evidence_versions`,
`evidence_datasets`, `evidence_verifications`); attribution, dataset indexing
and open-folder behavior are unchanged, while preview/search/export for
Evidence-backed datasets now project from immutable snapshots (the current
source only verifies integrity). See [Evidence](EVIDENCE.md).

Exports are new sanitized files under `<effective-data-root>/tasks/<task-id>/exports/`; export does not modify raw crawler files. Creation validates the raw task root, `exports`, temporary file and final target at directory creation/write/replace boundaries, including Windows reparse/junction checks. The same boundary protects task snapshots/logs, result-folder opening and controlled deletion. Root ownership and the remaining non-handle-based TOCTOU window are documented in [SDD](../SDD.md).

## Formats

- JSONL: streamed line by line; malformed lines are skipped and counted.
- CSV: Python standard-library `csv`, UTF-8 BOM accepted, streamed by row; exported cells beginning with spreadsheet formula prefixes are escaped with a leading apostrophe.
- JSON: an upstream list or object; parsing requires loading the JSON document.
- Excel: file/workbook metadata only. Preview is explicitly unavailable because the product has no Excel runtime dependency.

Preview defaults to 50 records and the API caps a page at 200. Search is a case-insensitive contains match across normalized title, content, and author fields. XHS content and comments receive small normalized projections while the sanitized raw record remains available in the record drawer.

## API and Desktop

Authenticated result endpoints are listed in [API Control Plane](API_CONTROL_PLANE.md).

The Desktop Result Center provides task summaries, content/comment tabs, server-side pagination/search, a normalized/raw drawer, JSON/JSONL/CSV export, and a Windows folder action. Task detail links to the matching result. Missing files and discovery/parse/export errors use stable result error codes.

For the in-memory Agent loop, the allowlisted `get_task_status` tool can wait for a task through `TaskService` and reveal only sanitized dataset metadata (`datasetId`, type, format, record count). `query_results` and `analyze_dataset` still enforce the same task/dataset ownership through `ResultService`; the status tool never returns paths, raw records, or another task's data.

## Security and limits

Dataset IDs are repository lookups, never paths. Folder opening accepts only indexed directories below trusted result roots; exports accept only a repository-known task directory below a registered data root's `tasks` directory. Controlled paths first reject raw-root/ancestor/target reparse points, then verify canonical containment and revalidate mutation boundaries. Preview and export recursively redact exact credential fields, separated sign/signature suffixes, URL tokens and proxy credentials without treating ordinary words such as `design` or `assignment` as secrets.

Data clearing requires application ownership, not just path trust. User-selected storage parents get a freshly created, registered `MediaCrawlerDesktop` child root with `.mediacrawler-owner.json` and matching root ID; existing same-name, legacy or unowned platform-like directories are preserved and counted in the clear plan instead of recursively deleted. Marker and registration are revalidated immediately before recursive deletion.

The scheduler prevents concurrent crawler tasks, and N09 adds per-record canonical fingerprints plus immutable Evidence snapshots: preview/search/export reads verify the fingerprint inline against the current source and always project historical content from the immutable snapshot, so a replaced, reordered or truncated source is surfaced as `changed` / `missing` (with snapshot content) instead of being served silently as the historical task's content. Legal appends leave the old task range `verified`. Pre-N09 datasets report `legacy_unverifiable` and are never presented as verified historical evidence. R04 = FIX_IMPLEMENTED_PENDING_REVIEW (independent review pending); see [Evidence](EVIDENCE.md). All JSONL consumers share ONE logical-record contract: blank lines are not records and never create ordinal gaps; malformed non-blank lines surface as parse failures with their physical line for diagnostics; task-owned spans are defined over logical ordinals, and a malformed line inside the owned span fails the whole dataset capture (0 evidence rows, `parse_error`) - capture is never best-effort. The dataset marker is the authoritative dataset-level state: a failed re-capture writes `parse_error` and can never be masked by older verified rows (those snapshots stay readable but the dataset is honestly not verified). Dataset summaries are never stale-verified: the marker records the source's size/mtime and the summary re-verifies only the task-owned logical range when that metadata changes (missing files report `missing` with no scan; the walk stops at the last owned record, so appended tails are never parsed). There is no file watcher or historical import; JSON preview remains document-sized.

## Real Desktop smoke — 2026-08-23

Two Tauri-owned Backend runs used XHS Search with comments, visible managed browser mode, and three requested contents each. Both completed with exit code 0. Each result contained 3 contents and 30 comments. The same daily files were used, while SQLite ranges were non-overlapping: contents `5..7` then `8..10`; comments `0..29` then `30..59`.

The real Tauri WebView then entered Result Center, displayed the content/comment tabs, rendered exactly three content rows, opened a sanitized raw-record drawer, and completed a UI export. Pagination, JSON/JSONL/CSV export, folder opening, SQLite v2 restart recovery, managed browser cleanup, and normal Desktop shutdown also passed. The seven unrelated Chrome/Edge PIDs were unchanged. No upstream source, dependency, test, or documentation file changed; only normal real-run output/profile state was written.
