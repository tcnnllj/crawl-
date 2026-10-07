"""Single migration authority for the authoritative application database (N09-RF).

Every CREATE TABLE / ALTER TABLE / backfill / ``PRAGMA user_version`` on the
application database happens HERE, nowhere else.  Repositories are pure CRUD:
they call the idempotent :func:`migrate` at construction (or the application
startup calls it first) and never execute DDL themselves.

The whole migration chain runs in ONE ``BEGIN IMMEDIATE`` transaction: any
failure rolls back every statement including every ``PRAGMA user_version``
advance, so a failed migration can never leave the database half-migrated
and the version marker never moves forward on failure.

Schema history:

- v1..v10: tasks / results / accounts / settings / storage roots / research
  (ported verbatim from the pre-refactor ``SQLiteTaskRepository`` chain).
- v11: N09 versioned Evidence tables (``evidence_versions``,
  ``evidence_datasets``).
- v12: split mutable ``evidence_verifications`` from immutable versions.
- v13: cheap verification-invalidation metadata on the dataset marker
  (``source_size`` / ``source_mtime_ns``).
- v14: N09-RF managed/legacy classification authority
  (``result_files.evidence_mode``), the Capture Manifest
  (``evidence_captures``) and immutable JSONL byte-span provenance columns
  on ``evidence_versions``.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA_VERSION = 14

EVIDENCE_TABLE_DDL = (
    """CREATE TABLE IF NOT EXISTS evidence_versions (
        evidence_version_id TEXT PRIMARY KEY,
        evidence_id TEXT NOT NULL,
        schema_version INTEGER NOT NULL,
        platform TEXT NOT NULL,
        dataset_type TEXT NOT NULL,
        platform_record_id TEXT,
        logical_identity TEXT NOT NULL,
        task_id TEXT NOT NULL REFERENCES crawler_tasks(id) ON DELETE CASCADE,
        dataset_id TEXT NOT NULL,
        record_ordinal INTEGER NOT NULL,
        engine_id TEXT,
        engine_version TEXT,
        operation TEXT,
        captured_at TEXT NOT NULL,
        content_hash TEXT,
        integrity_status TEXT NOT NULL,
        snapshot_json TEXT,
        created_at TEXT NOT NULL,
        UNIQUE(task_id, dataset_type, record_ordinal)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_evidence_versions_identity ON evidence_versions(logical_identity)",
    """CREATE INDEX IF NOT EXISTS idx_evidence_versions_task_dataset
       ON evidence_versions(task_id, dataset_type, record_ordinal)""",
    "CREATE INDEX IF NOT EXISTS idx_evidence_versions_dataset_id ON evidence_versions(dataset_id)",
    """CREATE TABLE IF NOT EXISTS evidence_datasets (
        task_id TEXT NOT NULL REFERENCES crawler_tasks(id) ON DELETE CASCADE,
        dataset_type TEXT NOT NULL,
        dataset_id TEXT NOT NULL,
        status TEXT NOT NULL,
        captured_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        source_size INTEGER,
        source_mtime_ns INTEGER,
        PRIMARY KEY (task_id, dataset_type)
    )""",
)

EVIDENCE_VERIFICATION_DDL = (
    """CREATE TABLE IF NOT EXISTS evidence_verifications (
        evidence_version_id TEXT PRIMARY KEY
            REFERENCES evidence_versions(evidence_version_id) ON DELETE CASCADE,
        integrity_status TEXT NOT NULL,
        last_verified_at TEXT NOT NULL,
        current_source_locator TEXT,
        current_dataset_locator TEXT,
        verification_error TEXT
    )""",
    """CREATE INDEX IF NOT EXISTS idx_evidence_verifications_status
       ON evidence_verifications(integrity_status)""",
)

# v13 additive columns for cheap verification invalidation: the source file's
# size and mtime at the LAST capture/verification.  They never prove the
# source is verified - they only decide whether a re-verification is needed.
DATASET_METADATA_DDL = (
    "ALTER TABLE evidence_datasets ADD COLUMN source_size INTEGER",
    "ALTER TABLE evidence_datasets ADD COLUMN source_mtime_ns INTEGER",
)

# v14: Capture Manifest.  Proves a ResultFile has entered the managed
# Evidence contract and what the capture completed at the time.  It is NOT
# the historical payload (EvidenceVersion is) and NOT the managed/legacy
# classification authority (result_files.evidence_mode is).
CAPTURE_MANIFEST_DDL = (
    """CREATE TABLE IF NOT EXISTS evidence_captures (
        capture_id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES crawler_tasks(id) ON DELETE CASCADE,
        dataset_id TEXT NOT NULL,
        dataset_type TEXT NOT NULL,
        capture_status TEXT NOT NULL,
        record_count INTEGER NOT NULL DEFAULT 0,
        captured_at TEXT NOT NULL,
        source_locator TEXT,
        source_format TEXT,
        source_size INTEGER,
        source_mtime_ns INTEGER,
        schema_version INTEGER NOT NULL,
        UNIQUE(task_id, dataset_type)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_evidence_captures_task ON evidence_captures(task_id)",
)

# v14: immutable capture provenance on EvidenceVersion rows (byte-span
# source locator for JSONL).  Capture-time facts only; never UPDATEd.
EVIDENCE_VERSION_LOCATOR_COLUMNS = (
    ("physical_line", "ALTER TABLE evidence_versions ADD COLUMN physical_line INTEGER"),
    ("source_byte_start", "ALTER TABLE evidence_versions ADD COLUMN source_byte_start INTEGER"),
    ("source_byte_end", "ALTER TABLE evidence_versions ADD COLUMN source_byte_end INTEGER"),
)

# v14 conservative backfill: a ResultFile whose (task, dataset_type) has
# historical EvidenceVersion rows or a dataset marker is SAFELY PROVEN
# managed (the dataset entered the N09 contract) even when the marker was
# later lost.  Everything else stays legacy - classification is never
# inferred from the CURRENT source or marker state.
BACKFILL_EVIDENCE_MODE = (
    """UPDATE result_files SET evidence_mode = 'managed'
       WHERE EXISTS (
           SELECT 1 FROM evidence_versions v
           WHERE v.task_id = result_files.task_id
             AND v.dataset_type = result_files.dataset_type
       )
       OR EXISTS (
           SELECT 1 FROM evidence_datasets d
           WHERE d.task_id = result_files.task_id
             AND d.dataset_type = result_files.dataset_type
       )"""
)


def _backfill_verifications(connection: sqlite3.Connection) -> None:
    """Idempotent v11 -> v12 backfill: one verification per existing version."""
    connection.execute(
        """INSERT OR IGNORE INTO evidence_verifications (
            evidence_version_id, integrity_status, last_verified_at,
            current_dataset_locator
        ) SELECT evidence_version_id, integrity_status, created_at, dataset_id
           FROM evidence_versions"""
    )


def migrate(path: Path | str) -> None:
    """Bring the database at ``path`` to the current schema version.

    Idempotent: already-migrated databases are a no-op.  A database at a
    NEWER version raises (fail closed, never downgrade).
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    try:
        _migrate(connection)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        # Explicit close: on Windows a failed migration must not leave the
        # file handle behind for the caller's cleanup.
        connection.close()


def _migrate(connection: sqlite3.Connection) -> None:
    # Migration steps address columns by NAME (the v6 root inference walks
    # crawler_tasks/result_files rows), so the connection needs row objects
    # even when the caller opened a plain sqlite3 connection.
    connection.row_factory = sqlite3.Row
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise RuntimeError(f"unsupported database schema version: {version}")
    if version == SCHEMA_VERSION:
        return
    connection.execute("BEGIN IMMEDIATE")
    if version < 1:
        connection.execute("""CREATE TABLE IF NOT EXISTS crawler_tasks (
            id TEXT PRIMARY KEY,
            platform TEXT NOT NULL,
            crawler_type TEXT NOT NULL,
            input TEXT NOT NULL,
            configuration_json TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            updated_at TEXT NOT NULL,
            output_directory TEXT NOT NULL,
            run_id TEXT,
            pid INTEGER,
            exit_code INTEGER,
            error_code TEXT,
            error_message TEXT
        )""")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_crawler_tasks_status ON crawler_tasks(status)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_crawler_tasks_created_at ON crawler_tasks(created_at)")
        connection.execute("PRAGMA user_version = 1")
    if version < 2:
        connection.execute("""CREATE TABLE IF NOT EXISTS task_results (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL UNIQUE REFERENCES crawler_tasks(id) ON DELETE CASCADE,
            platform TEXT NOT NULL,
            crawler_type TEXT NOT NULL,
            task_status TEXT NOT NULL,
            status TEXT NOT NULL,
            discovered_at TEXT NOT NULL,
            error_message TEXT
        )""")
        connection.execute("""CREATE TABLE IF NOT EXISTS result_files (
            id TEXT PRIMARY KEY,
            result_id TEXT NOT NULL REFERENCES task_results(id) ON DELETE CASCADE,
            task_id TEXT NOT NULL REFERENCES crawler_tasks(id) ON DELETE CASCADE,
            dataset_type TEXT NOT NULL,
            format TEXT NOT NULL,
            path TEXT NOT NULL,
            size INTEGER NOT NULL,
            modified_at TEXT NOT NULL,
            start_record INTEGER NOT NULL DEFAULT 0,
            record_count INTEGER NOT NULL DEFAULT 0,
            parse_errors INTEGER NOT NULL DEFAULT 0
        )""")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_task_results_status ON task_results(status)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_result_files_task_id ON result_files(task_id)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_result_files_dataset ON result_files(dataset_type)")
        connection.execute("PRAGMA user_version = 2")
    if version < 3:
        connection.execute("""CREATE TABLE IF NOT EXISTS account_sessions (
            platform TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            last_verified_at TEXT,
            updated_at TEXT NOT NULL,
            error_code TEXT,
            error_message TEXT
        )""")
        connection.execute("PRAGMA user_version = 3")
    if version < 4:
        connection.execute("""CREATE TABLE IF NOT EXISTS application_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            language TEXT NOT NULL,
            theme TEXT NOT NULL,
            start_behavior TEXT NOT NULL,
            browser_mode TEXT NOT NULL,
            data_directory TEXT NOT NULL,
            proxy_mode TEXT NOT NULL,
            proxy_url TEXT NOT NULL,
            default_max_items INTEGER NOT NULL,
            comments_default INTEGER NOT NULL CHECK (comments_default IN (0, 1)),
            debug_log_level TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
        connection.execute("PRAGMA user_version = 4")
    if version < 5:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(application_settings)")
        }
        if "results_directory" not in columns:
            connection.execute("ALTER TABLE application_settings ADD COLUMN results_directory TEXT")
        connection.execute("PRAGMA user_version = 5")
    if version < 6:
        connection.execute("""CREATE TABLE IF NOT EXISTS storage_roots (
            kind TEXT NOT NULL CHECK (kind IN ('data', 'results')),
            path TEXT NOT NULL,
            trusted INTEGER NOT NULL DEFAULT 0 CHECK (trusted IN (0, 1)),
            PRIMARY KEY (kind, path)
        )""")
        for row in connection.execute(
            "SELECT id, output_directory FROM crawler_tasks"
        ).fetchall():
            try:
                output = Path(row["output_directory"]).resolve()
            except (OSError, TypeError, ValueError):
                continue
            if output.name == row["id"] and output.parent.name == "tasks":
                connection.execute(
                    "INSERT OR IGNORE INTO storage_roots (kind, path, trusted) VALUES ('data', ?, 0)",
                    (str(output.parent.parent),),
                )
        for row in connection.execute(
            "SELECT format, path FROM result_files"
        ).fetchall():
            try:
                result = Path(row["path"]).resolve()
            except (OSError, TypeError, ValueError):
                continue
            root = None
            if row["format"] == "excel":
                root = result.parent.parent
            elif result.parent.name == row["format"]:
                root = result.parent.parent.parent
            if root is not None:
                connection.execute(
                    "INSERT OR IGNORE INTO storage_roots (kind, path, trusted) VALUES ('results', ?, 0)",
                    (str(root),),
                )
        connection.execute("PRAGMA user_version = 6")
    if version < 7:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(storage_roots)")
        }
        if "trusted" not in columns:
            connection.execute(
                "ALTER TABLE storage_roots ADD COLUMN trusted INTEGER NOT NULL DEFAULT 0"
            )
        connection.execute("PRAGMA user_version = 7")
    if version < 8:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(application_settings)")
        }
        if "default_model_profile_id" not in columns:
            connection.execute(
                "ALTER TABLE application_settings ADD COLUMN default_model_profile_id TEXT"
            )
        connection.execute("""CREATE TABLE IF NOT EXISTS model_profiles (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            provider TEXT NOT NULL CHECK (provider IN (
                'openai', 'qwen', 'deepseek', 'claude', 'gemini', 'custom'
            )),
            model TEXT NOT NULL,
            base_url TEXT,
            timeout_seconds REAL NOT NULL,
            enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
            credential_ref TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_model_profiles_enabled ON model_profiles(enabled)"
        )
        connection.execute("PRAGMA user_version = 8")
    if version < 9:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(storage_roots)")
        }
        if "owner_id" not in columns:
            connection.execute("ALTER TABLE storage_roots ADD COLUMN owner_id TEXT")
        # V2-0 markers could be written into directories the application did not create.
        # Without a previously bound root ID those rows are historical, never deletion authority.
        connection.execute(
            "UPDATE storage_roots SET trusted=0 WHERE owner_id IS NULL"
        )
        connection.execute("PRAGMA user_version = 9")
    if version < 10:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(crawler_tasks)")
        }
        if "research_id" not in columns:
            connection.execute("ALTER TABLE crawler_tasks ADD COLUMN research_id TEXT")
        if "operation_fingerprint" not in columns:
            connection.execute("ALTER TABLE crawler_tasks ADD COLUMN operation_fingerprint TEXT")
        connection.execute("""CREATE TABLE IF NOT EXISTS research_runs (
            id TEXT PRIMARY KEY,
            question TEXT NOT NULL,
            depth TEXT NOT NULL,
            state TEXT NOT NULL,
            phase TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            deadline_at TEXT,
            connection_id TEXT,
            budget_json TEXT NOT NULL,
            usage_json TEXT NOT NULL,
            current_attempt INTEGER NOT NULL DEFAULT 0,
            stop_reason TEXT,
            error_code TEXT,
            resumable INTEGER NOT NULL DEFAULT 0 CHECK (resumable IN (0, 1)),
            idempotency_key TEXT NOT NULL UNIQUE,
            request_fingerprint TEXT NOT NULL,
            result_text TEXT,
            provider TEXT,
            actual_model TEXT,
            catalog_version TEXT,
            route_role TEXT
        )""")
        connection.execute("""CREATE TABLE IF NOT EXISTS research_attempts (
            id TEXT PRIMARY KEY,
            research_id TEXT NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
            ordinal INTEGER NOT NULL,
            status TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            provider TEXT,
            actual_model TEXT,
            catalog_version TEXT,
            route_role TEXT,
            checkpoint_fingerprint TEXT NOT NULL,
            model_calls INTEGER NOT NULL DEFAULT 0,
            tool_calls INTEGER NOT NULL DEFAULT 0,
            collection_tasks INTEGER NOT NULL DEFAULT 0,
            completion_watermark TEXT,
            error_code TEXT,
            outcome_unknown INTEGER NOT NULL DEFAULT 0 CHECK (outcome_unknown IN (0, 1)),
            UNIQUE(research_id, ordinal)
        )""")
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_research_runs_created_at ON research_runs(created_at DESC)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_research_runs_state ON research_runs(state)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_research_attempts_research_id ON research_attempts(research_id, ordinal)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_crawler_tasks_research_id ON crawler_tasks(research_id)"
        )
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_crawler_tasks_research_operation "
            "ON crawler_tasks(research_id, operation_fingerprint) "
            "WHERE research_id IS NOT NULL AND operation_fingerprint IS NOT NULL"
        )
        connection.execute("PRAGMA user_version = 10")
    if version < 11:
        # N09 versioned Evidence: immutable per-record capture rows and
        # per-dataset capture markers. Existing tasks/results/research/
        # settings/engines rows are preserved; historical result data is
        # never retroactively marked verified.
        for statement in EVIDENCE_TABLE_DDL:
            connection.execute(statement)
        connection.execute("PRAGMA user_version = 11")
    if version < 12:
        # N09 remediation: split the MUTABLE current source observation
        # (evidence_verifications) from the IMMUTABLE captured version
        # row. Existing v11 rows keep their version data frozen; their
        # last-known status/dataset locator become the initial
        # verification state.
        for statement in EVIDENCE_VERIFICATION_DDL:
            connection.execute(statement)
        _backfill_verifications(connection)
        connection.execute("PRAGMA user_version = 12")
    if version < 13:
        # N09 second remediation: the authoritative dataset marker records
        # the source file's cheap metadata (size, mtime_ns) at the last
        # capture/verification so result summaries can detect "the source
        # may have changed" with a stat() instead of re-scanning the file.
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(evidence_datasets)")
        }
        for index, name in enumerate(("source_size", "source_mtime_ns")):
            if name not in columns:
                connection.execute(DATASET_METADATA_DDL[index])
        connection.execute("PRAGMA user_version = 13")
    if version < 14:
        # N09-RF: irreversible managed/legacy classification authority on
        # result_files, the Capture Manifest table, and immutable JSONL
        # byte-span provenance columns on evidence_versions.  A synthetic
        # pre-v2 database without result_files (migration tests) skips the
        # classification column - there is nothing to classify.
        result_tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='result_files'"
            )
        }
        if result_tables:
            result_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(result_files)")
            }
            if "evidence_mode" not in result_columns:
                connection.execute(
                    "ALTER TABLE result_files ADD COLUMN evidence_mode TEXT NOT NULL DEFAULT 'legacy'"
                )
        for statement in CAPTURE_MANIFEST_DDL:
            connection.execute(statement)
        version_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(evidence_versions)")
        }
        for name, statement in EVIDENCE_VERSION_LOCATOR_COLUMNS:
            if name not in version_columns:
                connection.execute(statement)
        if result_tables:
            connection.execute(BACKFILL_EVIDENCE_MODE)
        connection.execute("PRAGMA user_version = 14")
    # N06 provenance is additive and isolated so legacy positional
    # inserts against crawler_tasks remain valid.  The research-table
    # column checks are defensive: a synthetic legacy database without
    # research tables must still migrate.
    connection.execute("""CREATE TABLE IF NOT EXISTS task_engine_provenance (
        task_id TEXT PRIMARY KEY REFERENCES crawler_tasks(id) ON DELETE CASCADE,
        engine_id TEXT,
        engine_version TEXT,
        engine_selection_reason TEXT
    )""")
    table_names = {
        row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    if "research_runs" in table_names:
        research_columns = {row[1] for row in connection.execute("PRAGMA table_info(research_runs)")}
        if "allowed_engine_ids_json" not in research_columns:
            connection.execute("ALTER TABLE research_runs ADD COLUMN allowed_engine_ids_json TEXT")
    if "research_attempts" in table_names:
        attempt_columns = {row[1] for row in connection.execute("PRAGMA table_info(research_attempts)")}
        for name in ("engine_id", "engine_version"):
            if name not in attempt_columns:
                connection.execute(f"ALTER TABLE research_attempts ADD COLUMN {name} TEXT")
    connection.execute("PRAGMA user_version = 14")
    connection.commit()


class SchemaMigrationError(RuntimeError):
    """The schema chain could not be applied; user_version did not advance."""
