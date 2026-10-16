from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from .result import ResultDiscoveryError, ResultFile, ResultNotFoundError, ResultStatus, TaskResult
from .locator_policy import LocatorPersistencePolicy


class SQLiteResultRepository:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def save(self, result: TaskResult) -> None:
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            # Preserve the irreversible evidence_mode of rows that already
            # exist (LEGACY_CLASSIFICATION_IS_IRREVERSIBLE): a re-save must
            # never flip a managed row back to legacy just because the
            # in-memory object defaulted differently.
            existing = {
                row["id"]: row
                for row in connection.execute(
                    "SELECT * FROM result_files WHERE task_id=?",
                    (result.task_id,),
                ).fetchall()
            }
            incoming = {file.id: file for file in result.files}
            if len(incoming) != len(result.files) or any(
                file.task_id != result.task_id or file.result_id != result.id for file in result.files
            ):
                raise ResultDiscoveryError("ResultFile ownership does not match its result")
            bound_ids = {row[0] for row in connection.execute(
                "SELECT dataset_id FROM research_evidence_bindings WHERE task_id=?", (result.task_id,)
            )}
            for dataset_id in bound_ids:
                old, file = existing.get(dataset_id), incoming.get(dataset_id)
                if old is None or file is None or any((
                    old["result_id"] != result.id, old["dataset_type"] != file.dataset_type,
                    old["format"] != file.format, old["path"] != LocatorPersistencePolicy.persist(file.path),
                    old["size"] != file.size, old["modified_at"] != file.modified_at.isoformat(),
                    old["start_record"] != file.start_record, old["record_count"] != file.record_count,
                    old["parse_errors"] != file.parse_errors,
                )):
                    raise ResultDiscoveryError("A research-bound ResultFile cannot be replaced")
            connection.executemany(
                "DELETE FROM result_files WHERE id=?", [(value,) for value in existing.keys() - incoming.keys()]
            )
            connection.execute(
                """INSERT INTO task_results
                   (id, task_id, platform, crawler_type, task_status, status, discovered_at, error_message)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(task_id) DO UPDATE SET
                     id=excluded.id, platform=excluded.platform, crawler_type=excluded.crawler_type,
                     task_status=excluded.task_status, status=excluded.status,
                     discovered_at=excluded.discovered_at, error_message=excluded.error_message""",
                (
                    result.id,
                    result.task_id,
                    result.platform,
                    result.crawler_type,
                    result.task_status,
                    result.status.value,
                    result.discovered_at.isoformat(),
                    result.error_message,
                ),
            )
            saved = connection.executemany(
                """INSERT INTO result_files
                   (id, result_id, task_id, dataset_type, format, path, size, modified_at,
                    start_record, record_count, parse_errors, evidence_mode)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     dataset_type=excluded.dataset_type, format=excluded.format, path=excluded.path,
                     size=excluded.size, modified_at=excluded.modified_at, start_record=excluded.start_record,
                     record_count=excluded.record_count, parse_errors=excluded.parse_errors
                   WHERE result_files.task_id=excluded.task_id AND result_files.result_id=excluded.result_id""",
                [
                    (
                        file.id,
                        result.id,
                        result.task_id,
                        file.dataset_type,
                        file.format,
                        LocatorPersistencePolicy.persist(file.path),
                        file.size,
                        file.modified_at.isoformat(),
                        file.start_record,
                        file.record_count,
                        file.parse_errors,
                        existing[file.id]["evidence_mode"] if file.id in existing else file.evidence_mode,
                    )
                    for file in result.files
                ],
            )
            if saved.rowcount != len(result.files):
                raise ResultDiscoveryError("ResultFile identity belongs to another result")

    def set_evidence_mode(self, dataset_id: str, mode: str) -> None:
        """Only legacy -> managed flips are legal (never the reverse)."""
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT evidence_mode FROM result_files WHERE id=?", (dataset_id,)
            ).fetchone()
            if row is None:
                return
            if row["evidence_mode"] == "managed" and mode != "managed":
                raise RuntimeError("evidence_mode is irreversible: managed cannot become legacy")
            connection.execute(
                "UPDATE result_files SET evidence_mode=? WHERE id=?", (mode, dataset_id)
            )

    def _files(self, connection, task_id: str) -> list[ResultFile]:
        return [
            ResultFile(
                row["id"], row["result_id"], row["task_id"], row["dataset_type"], row["format"],
                Path(row["path"]), row["size"], datetime.fromisoformat(row["modified_at"]),
                row["start_record"], row["record_count"], row["parse_errors"],
                row["evidence_mode"] if "evidence_mode" in row.keys() else "legacy",
            )
            for row in connection.execute(
                "SELECT * FROM result_files WHERE task_id=? ORDER BY dataset_type, path", (task_id,)
            ).fetchall()
        ]

    def _result(self, connection, row: sqlite3.Row) -> TaskResult:
        return TaskResult(
            row["id"], row["task_id"], row["platform"], row["crawler_type"], row["task_status"],
            ResultStatus(row["status"]), datetime.fromisoformat(row["discovered_at"]),
            row["error_message"], self._files(connection, row["task_id"]),
        )

    def get_for_task(self, task_id: str) -> TaskResult:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM task_results WHERE task_id=?", (task_id,)).fetchone()
            if not row:
                raise ResultNotFoundError(task_id)
            return self._result(connection, row)

    def list_all(self) -> list[TaskResult]:
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM task_results ORDER BY discovered_at DESC, rowid DESC").fetchall()
            return [self._result(connection, row) for row in rows]

    def get_file(self, task_id: str, dataset_id: str) -> ResultFile:
        result = self.get_for_task(task_id)
        for file in result.files:
            if file.id == dataset_id:
                return file
        raise ResultNotFoundError(dataset_id)

    def mark_missing(self, task_id: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE task_results SET status=? WHERE task_id=?", (ResultStatus.MISSING.value, task_id)
            )
