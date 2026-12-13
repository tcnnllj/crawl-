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
- v13: source-observation metadata on the dataset marker
  (``source_size`` / ``source_mtime_ns``); it is a freshness hint, never
  verification proof.
- v14: N09-RF managed/legacy classification authority
  (``result_files.evidence_mode``), the Capture Manifest
  (``evidence_captures``) and immutable JSONL byte-span provenance columns
  on ``evidence_versions``.
- v15: ResultFile-scoped Evidence namespace (versions, capture manifests and
  dataset state), with conservative quarantine of ambiguous v11--v14 rows.
- v16: Persistent explicit/legacy ResearchRun mode, subordinate plans, exact
  evidence bindings, single-call model ledger and immutable reports.
"""
from __future__ import annotations

import hashlib
import sqlite3
import threading
from pathlib import Path

from .locator_policy import LocatorPersistencePolicy

SCHEMA_VERSION = 16

# Explicit research is an execution mode of the existing root. These are
# subordinate assets; historical evidence is referenced, never copied here.
RESEARCH_KERNEL_DDL = (
    """CREATE TABLE IF NOT EXISTS research_plans (
        id TEXT PRIMARY KEY,
        research_id TEXT NOT NULL UNIQUE REFERENCES research_runs(id) ON DELETE CASCADE,
        model_run_id TEXT NOT NULL UNIQUE REFERENCES model_runs(id) ON DELETE RESTRICT,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS research_evidence_bindings (
        research_id TEXT NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
        evidence_version_id TEXT NOT NULL UNIQUE
            REFERENCES evidence_versions(evidence_version_id) ON DELETE RESTRICT,
        task_id TEXT NOT NULL REFERENCES crawler_tasks(id) ON DELETE RESTRICT,
        dataset_id TEXT NOT NULL REFERENCES result_files(id) ON DELETE RESTRICT,
        bound_at TEXT NOT NULL,
        PRIMARY KEY (research_id, evidence_version_id)
    )""",
    """CREATE TABLE IF NOT EXISTS model_runs (
        id TEXT PRIMARY KEY,
        research_id TEXT NOT NULL REFERENCES research_runs(id) ON DELETE CASCADE,
        purpose TEXT NOT NULL CHECK (purpose IN ('planning', 'analysis')),
        status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed', 'interrupted')),
        idempotency_key TEXT NOT NULL,
        request_fingerprint TEXT NOT NULL,
        manifest_json TEXT NOT NULL,
        manifest_finalized INTEGER NOT NULL DEFAULT 0 CHECK (manifest_finalized IN (0, 1)),
        manifest_hash TEXT NOT NULL,
        bound_version_ids_json TEXT NOT NULL,
        route_json TEXT NOT NULL,
        usage_json TEXT NOT NULL DEFAULT '{}',
        result_id TEXT,
        error_code TEXT,
        created_at TEXT NOT NULL,
        finished_at TEXT,
        UNIQUE (research_id, purpose, idempotency_key)
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_model_runs_active ON model_runs(research_id) WHERE status='running'",
    "CREATE INDEX IF NOT EXISTS idx_model_runs_research ON model_runs(research_id, created_at)",
    """CREATE TABLE IF NOT EXISTS research_reports (
        id TEXT PRIMARY KEY,
        research_id TEXT NOT NULL UNIQUE REFERENCES research_runs(id) ON DELETE CASCADE,
        model_run_id TEXT NOT NULL UNIQUE REFERENCES model_runs(id) ON DELETE RESTRICT,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
)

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

# v13 additive source-observation columns: the source file's size and mtime
# at the LAST capture/verification.  They never prove the source is verified
# and managed paths must still perform bounded content verification.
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

# v15 rebuild targets.  v11--v14 used (task_id, dataset_type) as a
# singleton namespace despite ResultFile.id already being the immutable
# dataset-instance identity.  These definitions deliberately live separately
# from the historical v11/v14 DDL above: an older database must be rebuilt,
# not merely given another index.
V15_EVIDENCE_VERSIONS_DDL = """CREATE TABLE evidence_versions_v15 (
    evidence_version_id TEXT PRIMARY KEY,
    evidence_id TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    platform TEXT NOT NULL,
    dataset_type TEXT NOT NULL,
    platform_record_id TEXT,
    logical_identity TEXT NOT NULL,
    task_id TEXT NOT NULL REFERENCES crawler_tasks(id) ON DELETE CASCADE,
    dataset_id TEXT NOT NULL,
    legacy_dataset_id TEXT,
    record_ordinal INTEGER NOT NULL,
    engine_id TEXT,
    engine_version TEXT,
    operation TEXT,
    captured_at TEXT NOT NULL,
    content_hash TEXT,
    integrity_status TEXT NOT NULL,
    snapshot_json TEXT,
    created_at TEXT NOT NULL,
    physical_line INTEGER,
    source_byte_start INTEGER,
    source_byte_end INTEGER,
    UNIQUE(dataset_id, record_ordinal)
)"""

V15_EVIDENCE_DATASETS_DDL = """CREATE TABLE evidence_datasets_v15 (
    dataset_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES crawler_tasks(id) ON DELETE CASCADE,
    dataset_type TEXT NOT NULL,
    legacy_dataset_id TEXT,
    status TEXT NOT NULL,
    error_code TEXT,
    captured_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    source_size INTEGER,
    source_mtime_ns INTEGER
)"""

V15_EVIDENCE_CAPTURES_DDL = """CREATE TABLE evidence_captures_v15 (
    capture_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES crawler_tasks(id) ON DELETE CASCADE,
    dataset_id TEXT NOT NULL UNIQUE,
    dataset_type TEXT NOT NULL,
    legacy_dataset_id TEXT,
    capture_status TEXT NOT NULL,
    record_count INTEGER NOT NULL DEFAULT 0,
    captured_at TEXT NOT NULL,
    source_locator TEXT,
    source_format TEXT,
    source_size INTEGER,
    source_mtime_ns INTEGER,
    schema_version INTEGER NOT NULL
)"""

V15_EVIDENCE_VERIFICATIONS_DDL = """CREATE TABLE evidence_verifications_v15 (
    evidence_version_id TEXT PRIMARY KEY
        REFERENCES evidence_versions_v15(evidence_version_id) ON DELETE CASCADE,
    integrity_status TEXT NOT NULL,
    last_verified_at TEXT NOT NULL,
    current_source_locator TEXT,
    current_dataset_locator TEXT,
    verification_error TEXT
)"""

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


def _has_table(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _table_rows(connection: sqlite3.Connection, name: str) -> list[dict]:
    if not _has_table(connection, name):
        return []
    return [dict(row) for row in connection.execute(f"SELECT * FROM {name}").fetchall()]


def _legacy_value(row: dict, name: str, default=None):
    return row[name] if name in row else default


def _quarantine_dataset_id(kind: str, task_id: str, dataset_type: str, legacy_dataset_id: str) -> str:
    """A stable, non-ResultFile scope for unassignable historical Evidence.

    The old dataset id is retained separately in ``legacy_dataset_id``.  The
    hash prevents an untrusted historical identifier from becoming a live
    ResultFile id or making an unbounded primary key while keeping retries
    deterministic.
    """
    digest = hashlib.sha256(
        "\x1f".join((kind, task_id, dataset_type, legacy_dataset_id)).encode("utf-8")
    ).hexdigest()
    return f"migration_ambiguous:{kind}:{digest}"


def _rebuild_evidence_namespace_v15(connection: sqlite3.Connection) -> None:
    """Rebuild v11--v14 Evidence tables with ResultFile-scoped ownership.

    A legacy row is assigned only when its stored dataset id names a current
    ResultFile of the same task/type, or when there is exactly one candidate
    ResultFile.  Every unassignable row (including one whose old task/type no
    longer has a live ResultFile) stays in an unreachable quarantine
    namespace; the original id is retained and every affected live ResultFile
    becomes managed + fail-closed instead of falling back to raw legacy reads.
    """
    versions = _table_rows(connection, "evidence_versions")
    markers = _table_rows(connection, "evidence_datasets")
    captures = _table_rows(connection, "evidence_captures")
    verifications = _table_rows(connection, "evidence_verifications")

    candidates: dict[tuple[str, str], list[str]] = {}
    if _has_table(connection, "result_files"):
        for row in connection.execute(
            "SELECT id, task_id, dataset_type FROM result_files"
        ).fetchall():
            candidates.setdefault((row["task_id"], row["dataset_type"]), []).append(row["id"])

    def group_of(row: dict) -> tuple[str, str]:
        return str(row["task_id"]), str(row["dataset_type"])

    def resolved_scope(row: dict) -> str | None:
        group = group_of(row)
        possible = candidates.get(group, [])
        legacy_id = str(row["dataset_id"])
        if legacy_id in possible:
            return legacy_id
        return possible[0] if len(possible) == 1 else None

    # A group with one or more unassignable historical artifacts cannot safely
    # expose a current managed state for any same-type candidate ResultFile.
    ambiguous_groups = {
        group_of(row)
        for row in [*versions, *markers, *captures]
        if len(candidates.get(group_of(row), [])) > 1 and resolved_scope(row) is None
    }

    def scoped_id(kind: str, row: dict) -> str:
        group = group_of(row)
        legacy_id = str(row["dataset_id"])
        resolved = resolved_scope(row)
        if resolved is not None:
            return resolved
        if not candidates.get(group):
            # Even a currently orphaned legacy id must not remain live: it
            # can equal a ResultFile.id from another task/type (or one added
            # later).  Keep the historical id separately, but make every
            # unassignable artifact unreachable from ResultFile-scoped reads.
            return _quarantine_dataset_id(kind, *group, legacy_id)
        return _quarantine_dataset_id(kind, *group, legacy_id)

    # Temp names are migration-private.  A failed BEGIN IMMEDIATE rolls these
    # back; the defensive drops only clear a stale private temp table.
    for name in (
        "evidence_verifications_v15", "evidence_captures_v15",
        "evidence_datasets_v15", "evidence_versions_v15",
    ):
        connection.execute(f"DROP TABLE IF EXISTS {name}")
    connection.execute(V15_EVIDENCE_VERSIONS_DDL)
    connection.execute(V15_EVIDENCE_DATASETS_DDL)
    connection.execute(V15_EVIDENCE_CAPTURES_DDL)
    connection.execute(V15_EVIDENCE_VERIFICATIONS_DDL)

    copied_version_ids: set[str] = set()
    used_version_keys: set[tuple[str, int]] = set()
    for row in versions:
        legacy_id = str(row["dataset_id"])
        dataset_id = scoped_id("version", row)
        key = (dataset_id, row["record_ordinal"])
        if key in used_version_keys:
            # A malformed historical DB may have reused a non-ResultFile
            # legacy id across groups.  Quarantine rather than losing either
            # immutable snapshot or choosing an arbitrary ResultFile.
            dataset_id = _quarantine_dataset_id(
                "version", str(row["task_id"]), str(row["dataset_type"]),
                f"{legacy_id}:{row['evidence_version_id']}",
            )
            key = (dataset_id, row["record_ordinal"])
        used_version_keys.add(key)
        copied_version_ids.add(row["evidence_version_id"])
        connection.execute(
            """INSERT INTO evidence_versions_v15 (
                evidence_version_id, evidence_id, schema_version, platform,
                dataset_type, platform_record_id, logical_identity, task_id,
                dataset_id, legacy_dataset_id, record_ordinal, engine_id,
                engine_version, operation, captured_at, content_hash,
                integrity_status, snapshot_json, created_at, physical_line,
                source_byte_start, source_byte_end
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                row["evidence_version_id"], row["evidence_id"], row["schema_version"],
                row["platform"], row["dataset_type"], row["platform_record_id"],
                row["logical_identity"], row["task_id"], dataset_id, legacy_id,
                row["record_ordinal"], row["engine_id"], row["engine_version"],
                row["operation"], row["captured_at"], row["content_hash"],
                row["integrity_status"], row["snapshot_json"], row["created_at"],
                _legacy_value(row, "physical_line"),
                _legacy_value(row, "source_byte_start"),
                _legacy_value(row, "source_byte_end"),
            ),
        )

    for row in verifications:
        # A valid legacy schema has one observation per captured version.  An
        # orphan cannot satisfy the new FK; snapshots remain preserved above.
        if row["evidence_version_id"] not in copied_version_ids:
            continue
        connection.execute(
            """INSERT INTO evidence_verifications_v15 (
                evidence_version_id, integrity_status, last_verified_at,
                current_source_locator, current_dataset_locator, verification_error
            ) VALUES (?, ?, ?, ?, ?, ?)""",
            (
                row["evidence_version_id"], row["integrity_status"], row["last_verified_at"],
                row["current_source_locator"], row["current_dataset_locator"],
                row["verification_error"],
            ),
        )

    used_marker_ids: set[str] = set()
    for row in markers:
        legacy_id = str(row["dataset_id"])
        dataset_id = scoped_id("marker", row)
        if dataset_id in used_marker_ids:
            dataset_id = _quarantine_dataset_id(
                "marker", str(row["task_id"]), str(row["dataset_type"]), legacy_id,
            )
        used_marker_ids.add(dataset_id)
        connection.execute(
            """INSERT INTO evidence_datasets_v15 (
                dataset_id, task_id, dataset_type, legacy_dataset_id, status,
                error_code, captured_at, updated_at, source_size, source_mtime_ns
            ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)""",
            (
                dataset_id, row["task_id"], row["dataset_type"], legacy_id,
                row["status"], row["captured_at"], row["updated_at"],
                _legacy_value(row, "source_size"), _legacy_value(row, "source_mtime_ns"),
            ),
        )

    used_capture_ids: set[str] = set()
    for row in captures:
        legacy_id = str(row["dataset_id"])
        dataset_id = scoped_id("capture", row)
        if dataset_id in used_capture_ids:
            dataset_id = _quarantine_dataset_id(
                "capture", str(row["task_id"]), str(row["dataset_type"]), legacy_id,
            )
        used_capture_ids.add(dataset_id)
        connection.execute(
            """INSERT INTO evidence_captures_v15 (
                capture_id, task_id, dataset_id, dataset_type, legacy_dataset_id,
                capture_status, record_count, captured_at, source_locator,
                source_format, source_size, source_mtime_ns, schema_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                row["capture_id"], row["task_id"], dataset_id, row["dataset_type"],
                legacy_id, row["capture_status"], row["record_count"],
                row["captured_at"], row["source_locator"], row["source_format"],
                row["source_size"], row["source_mtime_ns"], row["schema_version"],
            ),
        )

    timestamps: dict[tuple[str, str], str] = {}
    for row in [*markers, *captures, *versions]:
        group = group_of(row)
        timestamps.setdefault(
            group,
            str(_legacy_value(row, "updated_at") or _legacy_value(row, "captured_at")
                or _legacy_value(row, "created_at") or "1970-01-01T00:00:00+00:00"),
        )
    for group in ambiguous_groups:
        task_id, dataset_type = group
        timestamp = timestamps.get(group, "1970-01-01T00:00:00+00:00")
        for dataset_id in candidates[group]:
            connection.execute(
                """INSERT INTO evidence_datasets_v15 (
                    dataset_id, task_id, dataset_type, legacy_dataset_id, status,
                    error_code, captured_at, updated_at, source_size, source_mtime_ns
                ) VALUES (?, ?, ?, NULL, 'unverifiable',
                          'EVIDENCE_MIGRATION_AMBIGUOUS', ?, ?, NULL, NULL)
                ON CONFLICT(dataset_id) DO UPDATE SET
                    status=excluded.status, error_code=excluded.error_code,
                    captured_at=excluded.captured_at, updated_at=excluded.updated_at,
                    source_size=NULL, source_mtime_ns=NULL""",
                (dataset_id, task_id, dataset_type, timestamp, timestamp),
            )

    # Every candidate touched by historical Evidence remains managed.  In an
    # ambiguous group that means an honest error state, never a legacy/raw
    # downgrade.
    affected_groups = {
        group_of(row) for row in [*versions, *markers, *captures]
        if candidates.get(group_of(row))
    }
    if _has_table(connection, "result_files"):
        for task_id, dataset_type in affected_groups:
            connection.execute(
                "UPDATE result_files SET evidence_mode='managed' WHERE task_id=? AND dataset_type=?",
                (task_id, dataset_type),
            )

    for name in ("evidence_verifications", "evidence_captures", "evidence_datasets", "evidence_versions"):
        if _has_table(connection, name):
            connection.execute(f"DROP TABLE {name}")
    connection.execute("ALTER TABLE evidence_versions_v15 RENAME TO evidence_versions")
    connection.execute("ALTER TABLE evidence_datasets_v15 RENAME TO evidence_datasets")
    connection.execute("ALTER TABLE evidence_captures_v15 RENAME TO evidence_captures")
    connection.execute("ALTER TABLE evidence_verifications_v15 RENAME TO evidence_verifications")
    connection.execute("CREATE INDEX idx_evidence_versions_identity ON evidence_versions(logical_identity)")
    connection.execute("CREATE INDEX idx_evidence_versions_dataset_ordinal ON evidence_versions(dataset_id, record_ordinal)")
    connection.execute("CREATE INDEX idx_evidence_versions_task ON evidence_versions(task_id)")
    connection.execute("CREATE INDEX idx_evidence_versions_dataset_type ON evidence_versions(dataset_type)")
    connection.execute("CREATE INDEX idx_evidence_datasets_task ON evidence_datasets(task_id)")
    connection.execute("CREATE INDEX idx_evidence_datasets_dataset_type ON evidence_datasets(dataset_type)")
    connection.execute("CREATE INDEX idx_evidence_captures_task ON evidence_captures(task_id)")
    connection.execute("CREATE INDEX idx_evidence_captures_dataset_type ON evidence_captures(dataset_type)")
    connection.execute("CREATE INDEX idx_evidence_verifications_status ON evidence_verifications(integrity_status)")


def _protect_persisted_locators(connection: sqlite3.Connection) -> None:
    """Idempotent v15 security repair, including already-upgraded databases.

    Secure deletion removes replaced locator bytes from SQLite cells. Schema
    version stays v15: no table/column is added by this representation repair.
    """
    for table, column in (("result_files", "path"), ("evidence_captures", "source_locator"),
                          ("evidence_verifications", "current_source_locator")):
        if not _has_table(connection, table):
            continue
        for row in connection.execute(f"SELECT rowid, {column} FROM {table}").fetchall():
            previous = row[column]
            safe = LocatorPersistencePolicy.persist(previous)
            if safe != previous:
                connection.execute(f"UPDATE {table} SET {column}=? WHERE rowid=?", (safe, row["rowid"]))


def migrate(path: Path | str) -> None:
    """Bring the database at ``path`` to the current schema version.

    Idempotent: already-migrated databases receive locator security repair. A database at a
    NEWER version raises (fail closed, never downgrade).
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    try:
        connection.execute("PRAGMA secure_delete=ON")
        _migrate(connection)
        connection.commit()
        # A WAL from an older writer can retain replaced locator pages.
        checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if checkpoint and checkpoint[0]:
            # The repair is committed, but an old reader still pins secret
            # pages. Refuse startup until it closes and a retry can truncate.
            raise RuntimeError("Database locator cleanup is waiting for another reader; close it and retry.")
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
        connection.execute("BEGIN IMMEDIATE")
        _protect_persisted_locators(connection)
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
        # source observation metadata (size, mtime_ns) at the last
        # capture/verification.  It is retained as a diagnostic freshness
        # hint; it must never replace bounded content verification.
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
    if version < 15:
        # R-N09-15: the old (task_id, dataset_type) uniqueness assumptions
        # cannot be repaired with an index.  Rebuild the Evidence namespace so
        # every concrete operation is scoped by immutable ResultFile.id.
        _rebuild_evidence_namespace_v15(connection)
        connection.execute("PRAGMA user_version = 15")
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
    if version < 16 and "research_runs" in table_names:
        if "mode" not in research_columns:
            connection.execute(
                "ALTER TABLE research_runs ADD COLUMN mode TEXT NOT NULL DEFAULT 'legacy' "
                "CHECK (mode IN ('legacy', 'explicit'))"
            )
        for statement in RESEARCH_KERNEL_DDL:
            connection.execute(statement)
    _protect_persisted_locators(connection)
    connection.execute("PRAGMA user_version = 16")
    connection.commit()


class SchemaMigrationError(RuntimeError):
    """The schema chain could not be applied; user_version did not advance."""
