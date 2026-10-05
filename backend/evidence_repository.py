"""SQLite persistence for versioned Evidence (N09).

Lives on the same authoritative application database as tasks/results.
Capture is idempotent per (task, dataset type, record ordinal):

- same fingerprint again -> no new row (the existing immutable version stays);
- different fingerprint at the same (task, dataset, ordinal) -> the existing
  version keeps its snapshot and its status moves to changed; a mutated source
  can never be laundered into a "new original version" of the same task range.

Cross-task / cross-engine captures of the same logical platform record each
keep their own row and provenance; nothing is merged by record ID here.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .evidence import EvidenceIntegrityStatus, EvidenceVersion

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
        PRIMARY KEY (task_id, dataset_type)
    )""",
)


def _now() -> str:
    return datetime.now().astimezone().isoformat()


class SQLiteEvidenceRepository:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as connection:
            for statement in EVIDENCE_TABLE_DDL:
                connection.execute(statement)

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @staticmethod
    def _row_to_version(row: sqlite3.Row) -> EvidenceVersion:
        return EvidenceVersion(
            evidence_version_id=row["evidence_version_id"],
            evidence_id=row["evidence_id"],
            schema_version=row["schema_version"],
            platform=row["platform"],
            dataset_type=row["dataset_type"],
            platform_record_id=row["platform_record_id"],
            logical_identity=row["logical_identity"],
            task_id=row["task_id"],
            dataset_id=row["dataset_id"],
            record_ordinal=row["record_ordinal"],
            engine_id=row["engine_id"],
            engine_version=row["engine_version"],
            operation=row["operation"],
            captured_at=datetime.fromisoformat(row["captured_at"]),
            content_hash=row["content_hash"],
            integrity_status=row["integrity_status"],
            snapshot_json=row["snapshot_json"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def capture_version(self, version: EvidenceVersion) -> str:
        """Idempotent capture. Returns "created", "unchanged" or "changed"."""
        with self._lock, self._connect() as connection:
            existing = connection.execute(
                """SELECT * FROM evidence_versions
                   WHERE task_id=? AND dataset_type=? AND record_ordinal=?""",
                (version.task_id, version.dataset_type, version.record_ordinal),
            ).fetchone()
            if existing is None:
                connection.execute(
                    """INSERT INTO evidence_versions (
                        evidence_version_id, evidence_id, schema_version, platform,
                        dataset_type, platform_record_id, logical_identity, task_id,
                        dataset_id, record_ordinal, engine_id, engine_version, operation,
                        captured_at, content_hash, integrity_status, snapshot_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        version.evidence_version_id, version.evidence_id, version.schema_version,
                        version.platform, version.dataset_type, version.platform_record_id,
                        version.logical_identity, version.task_id, version.dataset_id,
                        version.record_ordinal, version.engine_id, version.engine_version,
                        version.operation, version.captured_at.isoformat(), version.content_hash,
                        version.integrity_status, version.snapshot_json, version.created_at.isoformat(),
                    ),
                )
                return "created"
            previous = self._row_to_version(existing)
            if previous.content_hash == version.content_hash:
                # Addressing refresh only: the Result Center dataset ID is a
                # regenerated UUID; the immutable version itself is untouched.
                if previous.dataset_id != version.dataset_id:
                    connection.execute(
                        "UPDATE evidence_versions SET dataset_id=? WHERE evidence_version_id=?",
                        (version.dataset_id, previous.evidence_version_id),
                    )
                return "unchanged"
            # The source at this task-owned ordinal no longer matches what was
            # captured. Keep the immutable snapshot; surface the mutation.
            connection.execute(
                """UPDATE evidence_versions
                   SET integrity_status=?, dataset_id=? WHERE evidence_version_id=?""",
                (EvidenceIntegrityStatus.CHANGED.value, version.dataset_id, previous.evidence_version_id),
            )
            return "changed"

    def update_status(self, evidence_version_id: str, status: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE evidence_versions SET integrity_status=? WHERE evidence_version_id=?",
                (status, evidence_version_id),
            )

    def update_statuses(self, updates: Iterable[tuple[str, str]]) -> None:
        values = list(updates)
        if not values:
            return
        with self._lock, self._connect() as connection:
            connection.executemany(
                "UPDATE evidence_versions SET integrity_status=? WHERE evidence_version_id=?",
                [(status, evidence_version_id) for evidence_version_id, status in values],
            )

    def get(self, evidence_version_id: str) -> EvidenceVersion | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM evidence_versions WHERE evidence_version_id=?",
                (evidence_version_id,),
            ).fetchone()
            return self._row_to_version(row) if row else None

    def get_for_ordinal(
        self, task_id: str, dataset_id: str, dataset_type: str, ordinal: int
    ) -> EvidenceVersion | None:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT * FROM evidence_versions
                   WHERE task_id=? AND dataset_type=? AND record_ordinal=?
                   ORDER BY CASE WHEN dataset_id=? THEN 0 ELSE 1 END
                   LIMIT 1""",
                (task_id, dataset_type, ordinal, dataset_id),
            ).fetchone()
            return self._row_to_version(row) if row else None

    def list_for_dataset(self, task_id: str, dataset_type: str) -> list[EvidenceVersion]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT * FROM evidence_versions
                   WHERE task_id=? AND dataset_type=? ORDER BY record_ordinal""",
                (task_id, dataset_type),
            ).fetchall()
            return [self._row_to_version(row) for row in rows]

    def count_for_dataset(self, task_id: str, dataset_type: str) -> int:
        with self._connect() as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM evidence_versions WHERE task_id=? AND dataset_type=?",
                (task_id, dataset_type),
            ).fetchone()[0]

    def dataset_status(self, task_id: str, dataset_type: str) -> tuple[str, int]:
        """Worst integrity status across a dataset's versions plus its version count.

        No rows and no capture marker means the dataset predates N09 and is
        honestly reported as legacy_unverifiable, never verified.
        """
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT integrity_status, COUNT(*) AS count FROM evidence_versions
                   WHERE task_id=? AND dataset_type=? GROUP BY integrity_status""",
                (task_id, dataset_type),
            ).fetchall()
        if rows:
            statuses = [row["integrity_status"] for row in rows]
            count = sum(row["count"] for row in rows)
            worst = max(statuses, key=lambda status: _STATUS_RANK[status])
            return worst, count
        marker = self.get_dataset_marker(task_id, dataset_type)
        if marker is not None:
            return marker["status"], 0
        return EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value, 0

    def upsert_dataset_marker(
        self, task_id: str, dataset_type: str, dataset_id: str, status: str, captured_at: str
    ) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO evidence_datasets
                   (task_id, dataset_type, dataset_id, status, captured_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(task_id, dataset_type) DO UPDATE SET
                     dataset_id=excluded.dataset_id, status=excluded.status,
                     captured_at=excluded.captured_at, updated_at=excluded.updated_at""",
                (task_id, dataset_type, dataset_id, status, captured_at, _now()),
            )

    def update_dataset_status(self, task_id: str, dataset_type: str, status: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE evidence_datasets SET status=?, updated_at=? WHERE task_id=? AND dataset_type=?",
                (status, _now(), task_id, dataset_type),
            )

    def get_dataset_marker(self, task_id: str, dataset_type: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM evidence_datasets WHERE task_id=? AND dataset_type=?",
                (task_id, dataset_type),
            ).fetchone()
            return dict(row) if row else None

    def mark_status_above(
        self, task_id: str, dataset_type: str, last_ordinal: int, status: str
    ) -> None:
        """Mark versions beyond the source's current last ordinal (truncation)."""
        with self._lock, self._connect() as connection:
            connection.execute(
                """UPDATE evidence_versions SET integrity_status=?
                   WHERE task_id=? AND dataset_type=? AND record_ordinal>?
                     AND integrity_status != ?""",
                (status, task_id, dataset_type, last_ordinal, status),
            )

    def delete_for_tasks(self, task_ids: Iterable[str]) -> None:
        values = list(task_ids)
        if not values:
            return
        placeholders = ",".join("?" for _ in values)
        with self._lock, self._connect() as connection:
            connection.execute(
                f"DELETE FROM evidence_versions WHERE task_id IN ({placeholders})", values
            )
            connection.execute(
                f"DELETE FROM evidence_datasets WHERE task_id IN ({placeholders})", values
            )

    def delete_all(self) -> None:
        """Only product-owned metadata rows; never any source result file."""
        with self._lock, self._connect() as connection:
            connection.execute("DELETE FROM evidence_versions")
            connection.execute("DELETE FROM evidence_datasets")


_STATUS_RANK = {
    EvidenceIntegrityStatus.VERIFIED.value: 0,
    EvidenceIntegrityStatus.UNVERIFIABLE.value: 1,
    EvidenceIntegrityStatus.CHANGED.value: 2,
    EvidenceIntegrityStatus.PARSE_ERROR.value: 3,
    EvidenceIntegrityStatus.MISSING.value: 4,
    EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value: 1,
}


def snapshot_to_json(snapshot: dict) -> str:
    return json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
