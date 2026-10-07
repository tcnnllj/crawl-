from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Protocol

from .schema_manager import SCHEMA_VERSION, migrate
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
    # Public schema marker; the single migration authority lives in
    # backend/schema_manager.py (repositories never execute DDL).
    SCHEMA_VERSION = SCHEMA_VERSION

    def __init__(self, path: Path | None = None):
        self.path = Path(path or Path(__file__).resolve().parents[1] / "data" / "app.db")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        migrate(self.path)

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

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
