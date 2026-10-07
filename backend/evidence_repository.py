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
        source_size INTEGER,
        source_mtime_ns INTEGER,
        PRIMARY KEY (task_id, dataset_type)
    )""",
)

# v13 additive columns for cheap verification invalidation: the source file's
# size and mtime at the LAST capture/verification.  They never prove the
# source is verified - they only decide whether a re-verification is needed.
DATASET_METADATA_DDL = (
    "ALTER TABLE evidence_datasets ADD COLUMN source_size INTEGER",
    "ALTER TABLE evidence_datasets ADD COLUMN source_mtime_ns INTEGER",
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
            # Idempotent v13 backfill: the dataset marker may predate the
            # source-metadata columns (the main migration chain in
            # task_repository does the same; this keeps the repository
            # self-sufficient for databases opened outside that chain).
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(evidence_datasets)")
            }
            if "source_size" not in columns:
                connection.execute(DATASET_METADATA_DDL[0])
            if "source_mtime_ns" not in columns:
                connection.execute(DATASET_METADATA_DDL[1])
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
        *,
        source_locator: str | None = None,
        source_size: int | None = None,
        source_mtime_ns: int | None = None,
    ) -> str:
        """One authoritative transaction for a whole dataset capture.

        All version inserts (or verification updates for already-captured
        ordinals) and the dataset marker commit together; any error rolls the
        entire capture back so partial verified EvidenceVersion rows cannot
        exist.  Returns "created", "unchanged" or "changed" for diagnostics.
        The marker also records the source file's cheap metadata
        (locator/size/mtime) for later verification invalidation.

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
                                current_source_locator, current_dataset_locator
                            ) VALUES (?, ?, ?, ?, ?)""",
                            (version.evidence_version_id, version.integrity_status,
                             captured_iso, source_locator, version.dataset_id),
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
                             current_source_locator=?, current_dataset_locator=?,
                             verification_error=NULL
                           WHERE evidence_version_id=?""",
                        (observation, captured_iso, source_locator, version.dataset_id,
                         previous.evidence_version_id),
                    )
                connection.execute(
                    """INSERT INTO evidence_datasets
                       (task_id, dataset_type, dataset_id, status, captured_at, updated_at,
                        source_size, source_mtime_ns)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(task_id, dataset_type) DO UPDATE SET
                         dataset_id=excluded.dataset_id, status=excluded.status,
                         captured_at=excluded.captured_at, updated_at=excluded.updated_at,
                         source_size=excluded.source_size,
                         source_mtime_ns=excluded.source_mtime_ns""",
                    (task_id, dataset_type, dataset_id, status, captured_iso, _now(),
                     source_size, source_mtime_ns),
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

    def observe_dataset(
        self,
        task_id: str,
        dataset_type: str,
        dataset_id: str,
        status: str,
        *,
        source_locator: str | None = None,
        source_size: int | None = None,
        source_mtime_ns: int | None = None,
        updates: Iterable[tuple[str, str, str | None]] = (),
        truncate_after: tuple[str, int] | None = None,
    ) -> None:
        """One authoritative transaction for a dataset observation.

        A capture OR a targeted verification persists exactly one dataset
        observation: the authoritative dataset marker (status, current
        dataset locator, source metadata) plus the per-version current
        observations.  ``updates`` is a batch of
        (evidence_version_id, new status, error or None).  ``truncate_after``
        scopes truncation detection to ONE result file: only versions whose
        immutable dataset_id equals the given file id AND whose ordinal lies
        beyond the source's current last ordinal move to missing, so rows of
        other files of the same dataset type are never falsely truncated.
        """
        values = list(updates)
        verified_at = _now()
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                if values:
                    connection.executemany(
                        """UPDATE evidence_verifications SET
                             integrity_status=?, last_verified_at=?,
                             current_source_locator=?, verification_error=NULL
                           WHERE evidence_version_id=?""",
                        [(status, verified_at, source_locator, evidence_version_id)
                         for evidence_version_id, status, _error in values],
                    )
                if truncate_after is not None:
                    file_id, last_ordinal = truncate_after
                    connection.execute(
                        """UPDATE evidence_verifications SET
                             integrity_status=?, last_verified_at=?,
                             current_source_locator=?, verification_error=NULL
                           WHERE evidence_version_id IN (
                               SELECT evidence_version_id FROM evidence_versions
                               WHERE task_id=? AND dataset_type=? AND dataset_id=?
                                 AND record_ordinal>?
                           ) AND integrity_status != ?""",
                        (EvidenceIntegrityStatus.MISSING.value, verified_at,
                         source_locator, task_id, dataset_type, file_id,
                         last_ordinal, EvidenceIntegrityStatus.MISSING.value),
                    )
                # The marker only follows the dataset it is observing: a stale
                # read of an older result file must not rewind the marker
                # away from the latest capture's dataset id.
                marker = connection.execute(
                    "SELECT dataset_id FROM evidence_datasets WHERE task_id=? AND dataset_type=?",
                    (task_id, dataset_type),
                ).fetchone()
                if marker is None or marker["dataset_id"] == dataset_id:
                    connection.execute(
                        """INSERT INTO evidence_datasets
                           (task_id, dataset_type, dataset_id, status, captured_at, updated_at,
                            source_size, source_mtime_ns)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(task_id, dataset_type) DO UPDATE SET
                             dataset_id=excluded.dataset_id, status=excluded.status,
                             updated_at=excluded.updated_at,
                             source_size=excluded.source_size,
                             source_mtime_ns=excluded.source_mtime_ns""",
                        (task_id, dataset_type, dataset_id, status, verified_at, verified_at,
                         source_size, source_mtime_ns),
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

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
        """Authoritative dataset-level state plus immutable version count.

        The dataset MARKER is the authority: EvidenceVersion rows are
        immutable historical facts, and "how many verified rows exist" can
        never override the latest capture/verification outcome (a failed
        re-capture writes a parse_error marker while the old verified rows
        stay - the dataset is parse_error, not verified).  Only when no
        marker exists at all (a defensive anomaly, since capture writes
        marker and rows in one transaction) does the worst per-version
        observation answer; no marker and no rows means the dataset predates
        N09 and is honestly reported as legacy_unverifiable, never verified.
        """
        with self._connect() as connection:
            marker = connection.execute(
                "SELECT status FROM evidence_datasets WHERE task_id=? AND dataset_type=?",
                (task_id, dataset_type),
            ).fetchone()
            count = connection.execute(
                "SELECT COUNT(*) FROM evidence_versions WHERE task_id=? AND dataset_type=?",
                (task_id, dataset_type),
            ).fetchone()[0]
            if marker is not None:
                return marker["status"], count
            rows = connection.execute(
                """SELECT COALESCE(r.integrity_status, v.integrity_status) AS status
                   FROM evidence_versions v
                   LEFT JOIN evidence_verifications r
                     ON r.evidence_version_id = v.evidence_version_id
                   WHERE v.task_id=? AND v.dataset_type=?""",
                (task_id, dataset_type),
            ).fetchall()
        if rows:
            worst = max((row["status"] for row in rows), key=lambda status: _STATUS_RANK[status])
            return worst, count
        return EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value, 0

    def upsert_dataset_marker(
        self,
        task_id: str,
        dataset_type: str,
        dataset_id: str,
        status: str,
        captured_at: str,
        *,
        source_size: int | None = None,
        source_mtime_ns: int | None = None,
    ) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO evidence_datasets
                   (task_id, dataset_type, dataset_id, status, captured_at, updated_at,
                    source_size, source_mtime_ns)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(task_id, dataset_type) DO UPDATE SET
                     dataset_id=excluded.dataset_id, status=excluded.status,
                     captured_at=excluded.captured_at, updated_at=excluded.updated_at,
                     source_size=excluded.source_size,
                     source_mtime_ns=excluded.source_mtime_ns""",
                (task_id, dataset_type, dataset_id, status, captured_at, _now(),
                 source_size, source_mtime_ns),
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


def worst_integrity_status(statuses: Iterable[str]) -> str | None:
    """Worst (most severe) status among the given observations."""
    values = list(statuses)
    if not values:
        return None
    return max(values, key=lambda status: _STATUS_RANK[status])


def snapshot_to_json(snapshot: dict) -> str:
    return json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
