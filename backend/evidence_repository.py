"""SQLite persistence for versioned Evidence (N09).

Lives on the same authoritative application database as tasks/results.

Two deliberately separated row kinds:

- ``evidence_versions`` is the IMMUTABLE captured fact: one row per
  (task, dataset type, record ordinal), inserted once and never UPDATEd.
  snapshot_json, content_hash, dataset_id and all provenance columns keep
  their capture-time values forever.
- ``evidence_verifications`` is the MUTABLE current observation about the
  source behind each version: current integrity status, last verified time,
  current source/dataset locators and the last verification error.  Updating
  a verification never touches the version row.

Capture is idempotent per (task, dataset type, record ordinal) and
DATASET-ATOMIC: one unit of work (single BEGIN IMMEDIATE transaction) inserts
or updates all version rows plus the dataset marker; any failure rolls the
whole capture back, so partially captured "verified" datasets cannot exist.
On a rolled-back capture the caller may persist a failure marker in its own
separate transaction.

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

from .evidence import EvidenceIntegrityStatus, EvidenceVerification, EvidenceVersion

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


def backfill_verifications(connection: sqlite3.Connection) -> None:
    """Idempotent v11 -> v12 backfill: one verification per existing version.

    The v11 row's integrity_status was the latest known observation and its
    dataset_id the latest locator; both become the initial verification state
    while the version row itself stays frozen from here on.
    """
    connection.execute(
        """INSERT OR IGNORE INTO evidence_verifications (
            evidence_version_id, integrity_status, last_verified_at,
            current_dataset_locator
        ) SELECT evidence_version_id, integrity_status, created_at, dataset_id
           FROM evidence_versions"""
    )


def _now() -> str:
    return datetime.now().astimezone().isoformat()


class SQLiteEvidenceRepository:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as connection:
            for statement in (*EVIDENCE_TABLE_DDL, *EVIDENCE_VERIFICATION_DDL):
                connection.execute(statement)
            backfill_verifications(connection)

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

    @staticmethod
    def _row_to_verification(row: sqlite3.Row) -> EvidenceVerification:
        return EvidenceVerification(
            evidence_version_id=row["evidence_version_id"],
            integrity_status=row["integrity_status"],
            last_verified_at=datetime.fromisoformat(row["last_verified_at"]),
            current_source_locator=row["current_source_locator"],
            current_dataset_locator=row["current_dataset_locator"],
            verification_error=row["verification_error"],
        )

    def capture_dataset(
        self,
        task_id: str,
        dataset_type: str,
        dataset_id: str,
        status: str,
        captured_at: datetime,
        versions: Iterable[EvidenceVersion],
    ) -> str:
        """One authoritative transaction for a whole dataset capture.

        All version inserts (or verification updates for already-captured
        ordinals) and the dataset marker commit together; any error rolls the
        entire capture back so partial verified EvidenceVersion rows cannot
        exist.  Returns "created", "unchanged" or "changed" for diagnostics.

        Idempotency: same fingerprint again -> no new row (the immutable
        version stays and its verification is refreshed); a different
        fingerprint at the same (task, dataset, ordinal) -> the existing
        version keeps its snapshot and its CURRENT verification moves to
        changed; a mutated source can never be laundered into a "new original
        version" of the same task range.  UNIQUE(task_id, dataset_type,
        record_ordinal) remains the database-level last protection.
        """
        values = list(versions)
        captured_iso = captured_at.isoformat()
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                created = False
                changed = False
                for version in values:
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
                        connection.execute(
                            """INSERT INTO evidence_verifications (
                                evidence_version_id, integrity_status, last_verified_at,
                                current_dataset_locator
                            ) VALUES (?, ?, ?, ?)""",
                            (version.evidence_version_id, version.integrity_status,
                             captured_iso, version.dataset_id),
                        )
                        created = True
                        continue
                    previous = self._row_to_version(existing)
                    if version.content_hash is None or previous.content_hash is None:
                        # No two comparable fingerprints exist (either capture
                        # could not fingerprint the record): the current
                        # observation honestly stays unverifiable.
                        observation = EvidenceIntegrityStatus.UNVERIFIABLE.value
                    elif previous.content_hash == version.content_hash:
                        # Same captured content again: refresh the current
                        # observation; the immutable version row is untouched.
                        observation = EvidenceIntegrityStatus.VERIFIED.value
                    else:
                        # Different content: keep the immutable snapshot;
                        # surface the mutation in the current observation.
                        observation = EvidenceIntegrityStatus.CHANGED.value
                        changed = True
                    connection.execute(
                        """UPDATE evidence_verifications SET
                             integrity_status=?, last_verified_at=?,
                             current_dataset_locator=?, verification_error=NULL
                           WHERE evidence_version_id=?""",
                        (observation, captured_iso, version.dataset_id,
                         previous.evidence_version_id),
                    )
                connection.execute(
                    """INSERT INTO evidence_datasets
                       (task_id, dataset_type, dataset_id, status, captured_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(task_id, dataset_type) DO UPDATE SET
                         dataset_id=excluded.dataset_id, status=excluded.status,
                         captured_at=excluded.captured_at, updated_at=excluded.updated_at""",
                    (task_id, dataset_type, dataset_id, status, captured_iso, _now()),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()
        if changed:
            return "changed"
        return "created" if created else "unchanged"

    def update_verifications(
        self, updates: Iterable[tuple[str, str, str | None]]
    ) -> None:
        """Batch-refresh current verification observations.

        Each update is (evidence_version_id, new status, error or None);
        integrity verification must never mutate the captured version row.
        """
        values = list(updates)
        if not values:
            return
        verified_at = _now()
        with self._lock, self._connect() as connection:
            connection.executemany(
                """UPDATE evidence_verifications SET
                     integrity_status=?, last_verified_at=?, verification_error=?
                   WHERE evidence_version_id=?""",
                [(status, verified_at, error, evidence_version_id)
                 for evidence_version_id, status, error in values],
            )

    def mark_status_above(
        self, task_id: str, dataset_type: str, last_ordinal: int, status: str
    ) -> None:
        """Mark versions beyond the source's current last ordinal (truncation)."""
        with self._lock, self._connect() as connection:
            connection.execute(
                """UPDATE evidence_verifications SET integrity_status=?, last_verified_at=?
                   WHERE evidence_version_id IN (
                       SELECT evidence_version_id FROM evidence_versions
                       WHERE task_id=? AND dataset_type=? AND record_ordinal>?
                   ) AND integrity_status != ?""",
                (status, _now(), task_id, dataset_type, last_ordinal, status),
            )

    def get(self, evidence_version_id: str) -> EvidenceVersion | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM evidence_versions WHERE evidence_version_id=?",
                (evidence_version_id,),
            ).fetchone()
            return self._row_to_version(row) if row else None

    def get_verification(self, evidence_version_id: str) -> EvidenceVerification | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM evidence_verifications WHERE evidence_version_id=?",
                (evidence_version_id,),
            ).fetchone()
            return self._row_to_verification(row) if row else None

    def list_for_dataset(self, task_id: str, dataset_type: str) -> list[EvidenceVersion]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT * FROM evidence_versions
                   WHERE task_id=? AND dataset_type=? ORDER BY record_ordinal""",
                (task_id, dataset_type),
            ).fetchall()
            return [self._row_to_version(row) for row in rows]

    def verifications_for_dataset(
        self, task_id: str, dataset_type: str
    ) -> dict[str, EvidenceVerification]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT r.* FROM evidence_verifications r
                   JOIN evidence_versions v ON v.evidence_version_id = r.evidence_version_id
                   WHERE v.task_id=? AND v.dataset_type=?""",
                (task_id, dataset_type),
            ).fetchall()
            return {row["evidence_version_id"]: self._row_to_verification(row) for row in rows}

    def count_for_dataset(self, task_id: str, dataset_type: str) -> int:
        with self._connect() as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM evidence_versions WHERE task_id=? AND dataset_type=?",
                (task_id, dataset_type),
            ).fetchone()[0]

    def dataset_status(self, task_id: str, dataset_type: str) -> tuple[str, int]:
        """Worst CURRENT verification status across a dataset's versions plus count.

        Falls back to a capture-time integrity status for a version whose
        verification row is missing (defensive; capture writes both in one
        transaction).  No rows and no capture marker means the dataset
        predates N09 and is honestly reported as legacy_unverifiable, never
        verified.
        """
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT COALESCE(r.integrity_status, v.integrity_status) AS status,
                          COUNT(*) AS count
                   FROM evidence_versions v
                   LEFT JOIN evidence_verifications r
                     ON r.evidence_version_id = v.evidence_version_id
                   WHERE v.task_id=? AND v.dataset_type=?
                   GROUP BY COALESCE(r.integrity_status, v.integrity_status)""",
                (task_id, dataset_type),
            ).fetchall()
        if rows:
            statuses = [row["status"] for row in rows]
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
    EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value: 1,
    EvidenceIntegrityStatus.CHANGED.value: 2,
    EvidenceIntegrityStatus.PARSE_ERROR.value: 3,
    EvidenceIntegrityStatus.MISSING.value: 4,
}


def snapshot_to_json(snapshot: dict) -> str:
    return json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
