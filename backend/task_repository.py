from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Protocol

from .task import ACTIVE_STATUSES, CrawlerTask, TaskStatus


class TaskNotFoundError(KeyError):
    pass


class TaskRepository(Protocol):
    def create(self, task: CrawlerTask) -> None: ...
    def update(self, task: CrawlerTask) -> None: ...
    def get(self, task_id: str) -> CrawlerTask: ...
    def list_all(self) -> list[CrawlerTask]: ...
    def list_by_status(self, *statuses: TaskStatus) -> list[CrawlerTask]: ...
    def get_active_tasks(self) -> list[CrawlerTask]: ...
    def get_pending_tasks(self) -> list[CrawlerTask]: ...
    def oldest_queued(self) -> CrawlerTask | None: ...
    def list_by_research_id(self, research_id: str) -> list[CrawlerTask]: ...


class SQLiteTaskRepository:
    # Keep the public schema marker stable; the additive N06 columns are
    # backfilled idempotently below so existing clients seeing version 10 keep working.
    SCHEMA_VERSION = 13

    def __init__(self, path: Path | None = None):
        self.path = Path(path or Path(__file__).resolve().parents[1] / "data" / "app.db")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._initialize()

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > self.SCHEMA_VERSION:
                raise RuntimeError(f"unsupported database schema version: {version}")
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
                from .evidence_repository import EVIDENCE_TABLE_DDL
                for statement in EVIDENCE_TABLE_DDL:
                    connection.execute(statement)
                connection.execute("PRAGMA user_version = 11")
            if version < 12:
                # N09 remediation: split the MUTABLE current source observation
                # (evidence_verifications) from the IMMUTABLE captured version
                # row. Existing v11 rows keep their version data frozen; their
                # last-known status/dataset locator become the initial
                # verification state.
                from .evidence_repository import EVIDENCE_VERIFICATION_DDL, backfill_verifications
                for statement in EVIDENCE_VERIFICATION_DDL:
                    connection.execute(statement)
                backfill_verifications(connection)
                connection.execute("PRAGMA user_version = 12")
            if version < 13:
                # N09 second remediation: the authoritative dataset marker
                # records the source file's cheap metadata (size, mtime_ns)
                # at the last capture/verification so result summaries can
                # detect "the source may have changed" with a stat() instead
                # of re-scanning the file. Metadata never proves the source
                # is verified - it only decides whether re-verification is
                # needed.
                from .evidence_repository import DATASET_METADATA_DDL
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(evidence_datasets)")
                }
                for index, name in enumerate(("source_size", "source_mtime_ns")):
                    if name not in columns:
                        connection.execute(DATASET_METADATA_DDL[index])
                connection.execute("PRAGMA user_version = 13")
            # N06 provenance is additive and isolated so legacy positional
            # inserts against crawler_tasks remain valid.
            if version <= self.SCHEMA_VERSION:
                connection.execute("""CREATE TABLE IF NOT EXISTS task_engine_provenance (
                    task_id TEXT PRIMARY KEY REFERENCES crawler_tasks(id) ON DELETE CASCADE,
                    engine_id TEXT,
                    engine_version TEXT,
                    engine_selection_reason TEXT
                )""")
                research_columns = {row[1] for row in connection.execute("PRAGMA table_info(research_runs)")}
                if "allowed_engine_ids_json" not in research_columns:
                    connection.execute("ALTER TABLE research_runs ADD COLUMN allowed_engine_ids_json TEXT")
                attempt_columns = {row[1] for row in connection.execute("PRAGMA table_info(research_attempts)")}
                for name in ("engine_id", "engine_version"):
                    if name not in attempt_columns:
                        connection.execute(f"ALTER TABLE research_attempts ADD COLUMN {name} TEXT")

    @staticmethod
    def _values(task: CrawlerTask) -> tuple:
        return (
            task.id,
            task.platform,
            task.crawler_type,
            task.input,
            json.dumps(task.configuration, ensure_ascii=False, sort_keys=True),
            task.status.value,
            task.created_at.isoformat(),
            task.started_at.isoformat() if task.started_at else None,
            task.finished_at.isoformat() if task.finished_at else None,
            task.updated_at.isoformat(),
            str(task.output_directory),
            task.run_id,
            task.pid,
            task.exit_code,
            task.error_code,
            task.error_message,
            task.research_id,
            task.operation_fingerprint,
        )

    def create(self, task: CrawlerTask) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO crawler_tasks (
                    id, platform, crawler_type, input, configuration_json, status, created_at,
                    started_at, finished_at, updated_at, output_directory, run_id, pid, exit_code,
                    error_code, error_message, research_id, operation_fingerprint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                self._values(task),
            )
            self._save_engine_metadata(connection, task)

    def update(self, task: CrawlerTask) -> None:
        with self._lock, self._connect() as connection:
            existing = connection.execute(
                "SELECT t.research_id, t.operation_fingerprint, p.engine_id, p.engine_version "
                "FROM crawler_tasks t LEFT JOIN task_engine_provenance p ON p.task_id=t.id "
                "WHERE t.id=?", (task.id,)
            ).fetchone()
            if existing is None:
                raise TaskNotFoundError(task.id)
            if (
                existing["research_id"] != task.research_id
                or existing["operation_fingerprint"] != task.operation_fingerprint
                or (existing["engine_id"] is not None and existing["engine_id"] != task.engine_id)
                or (
                    existing["engine_version"] is not None
                    and existing["engine_version"] != task.engine_version
                )
            ):
                raise RuntimeError("research task ownership is immutable")
            cursor = connection.execute(
                """UPDATE crawler_tasks SET
                    platform=?, crawler_type=?, input=?, configuration_json=?, status=?, created_at=?,
                    started_at=?, finished_at=?, updated_at=?, output_directory=?, run_id=?, pid=?,
                    exit_code=?, error_code=?, error_message=?, research_id=?, operation_fingerprint=? WHERE id=?""",
                self._values(task)[1:] + (task.id,),
            )
            if cursor.rowcount != 1:
                raise TaskNotFoundError(task.id)
            self._save_engine_metadata(connection, task)

    @staticmethod
    def _save_engine_metadata(connection, task: CrawlerTask) -> None:
        if task.engine_id is None and task.engine_version is None and task.engine_selection_reason is None:
            return
        connection.execute(
            """INSERT INTO task_engine_provenance
               (task_id, engine_id, engine_version, engine_selection_reason)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(task_id) DO UPDATE SET
                 engine_id=excluded.engine_id, engine_version=excluded.engine_version,
                 engine_selection_reason=excluded.engine_selection_reason""",
            (task.id, task.engine_id, task.engine_version, task.engine_selection_reason),
        )

    @staticmethod
    def _task(row: sqlite3.Row) -> CrawlerTask:
        return CrawlerTask(
            id=row["id"],
            platform=row["platform"],
            crawler_type=row["crawler_type"],
            input=row["input"],
            configuration=json.loads(row["configuration_json"]),
            status=TaskStatus(row["status"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            output_directory=Path(row["output_directory"]),
            started_at=datetime.fromisoformat(row["started_at"]) if row["started_at"] else None,
            finished_at=datetime.fromisoformat(row["finished_at"]) if row["finished_at"] else None,
            run_id=row["run_id"],
            pid=row["pid"],
            exit_code=row["exit_code"],
            error_code=row["error_code"],
            error_message=row["error_message"],
            research_id=row["research_id"],
            operation_fingerprint=row["operation_fingerprint"],
            engine_id=row["engine_id"] if "engine_id" in row.keys() else None,
            engine_version=row["engine_version"] if "engine_version" in row.keys() else None,
            engine_selection_reason=row["engine_selection_reason"]
            if "engine_selection_reason" in row.keys() else None,
        )

    def _query(self, sql: str, parameters: tuple = ()) -> list[CrawlerTask]:
        with self._connect() as connection:
            query = sql.replace(
                "SELECT * FROM crawler_tasks",
                "SELECT t.*, p.engine_id, p.engine_version, p.engine_selection_reason "
                "FROM crawler_tasks t LEFT JOIN task_engine_provenance p ON p.task_id=t.id",
            )
            query = query.replace("ORDER BY created_at, rowid", "ORDER BY t.created_at, t.rowid")
            return [self._task(row) for row in connection.execute(query, parameters).fetchall()]

    def get(self, task_id: str) -> CrawlerTask:
        tasks = self._query("SELECT * FROM crawler_tasks WHERE id=?", (task_id,))
        if not tasks:
            raise TaskNotFoundError(task_id)
        return tasks[0]

    def list_all(self) -> list[CrawlerTask]:
        return self._query("SELECT * FROM crawler_tasks ORDER BY created_at, rowid")

    def list_by_status(self, *statuses: TaskStatus) -> list[CrawlerTask]:
        if not statuses:
            return []
        placeholders = ",".join("?" for _ in statuses)
        return self._query(
            f"SELECT * FROM crawler_tasks WHERE status IN ({placeholders}) ORDER BY created_at, rowid",
            tuple(status.value for status in statuses),
        )

    def get_active_tasks(self) -> list[CrawlerTask]:
        return self.list_by_status(*ACTIVE_STATUSES)

    def get_pending_tasks(self) -> list[CrawlerTask]:
        return self.list_by_status(TaskStatus.PENDING, TaskStatus.QUEUED)

    def oldest_queued(self) -> CrawlerTask | None:
        tasks = self._query(
            "SELECT * FROM crawler_tasks WHERE status=? ORDER BY created_at, rowid LIMIT 1",
            (TaskStatus.QUEUED.value,),
        )
        return tasks[0] if tasks else None

    def list_by_research_id(self, research_id: str) -> list[CrawlerTask]:
        return self._query(
            "SELECT * FROM crawler_tasks WHERE research_id=? ORDER BY created_at, rowid",
            (research_id,),
        )

    def get_research_operation(
        self, research_id: str, operation_fingerprint: str
    ) -> CrawlerTask | None:
        tasks = self._query(
            "SELECT * FROM crawler_tasks WHERE research_id=? AND operation_fingerprint=?",
            (research_id, operation_fingerprint),
        )
        return tasks[0] if tasks else None

    def create_or_get_research_task(
        self, task: CrawlerTask, max_collection_tasks: int, require_research_running: bool = False,
    ) -> tuple[CrawlerTask, bool]:
        """Atomically deduplicate a Research collection operation before it reaches the scheduler."""
        if not task.research_id or not task.operation_fingerprint:
            raise ValueError("research task requires ownership and an operation fingerprint")
        with self._lock, self._connect() as connection:
            existing = connection.execute(
                "SELECT t.*, p.engine_id, p.engine_version, p.engine_selection_reason "
                "FROM crawler_tasks t LEFT JOIN task_engine_provenance p ON p.task_id=t.id "
                "WHERE t.research_id=? AND t.operation_fingerprint=?",
                (task.research_id, task.operation_fingerprint),
            ).fetchone()
            if existing is not None:
                return self._task(existing), False
            if require_research_running:
                parent = connection.execute(
                    "SELECT state FROM research_runs WHERE id=?", (task.research_id,)
                ).fetchone()
                if parent is None or parent["state"] != "running":
                    raise RuntimeError("RESEARCH_NOT_RUNNING")
            count = connection.execute(
                "SELECT COUNT(*) FROM crawler_tasks WHERE research_id=?", (task.research_id,)
            ).fetchone()[0]
            if count >= max_collection_tasks:
                raise RuntimeError("RESEARCH_COLLECTION_BUDGET_REACHED")
            connection.execute(
                """INSERT INTO crawler_tasks (
                    id, platform, crawler_type, input, configuration_json, status, created_at,
                    started_at, finished_at, updated_at, output_directory, run_id, pid, exit_code,
                    error_code, error_message, research_id, operation_fingerprint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                self._values(task),
            )
            self._save_engine_metadata(connection, task)
        return task, True
