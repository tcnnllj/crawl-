"""SQLite persistence for versioned Evidence (N09 / N09-RF).

Lives on the same authoritative application database as tasks/results.
Schema/DDL authority lives in ``backend/schema_manager.py``; THIS repository
is pure CRUD and never executes DDL.

Deliberately separated row kinds:

- ``evidence_versions`` is the IMMUTABLE captured fact: one row per
  (task, dataset type, record ordinal), inserted once and never UPDATEd.
  snapshot_json, content_hash, dataset_id, provenance columns AND the
  immutable byte-span locator columns (physical_line / source_byte_start /
  source_byte_end) keep their capture-time values forever.
- ``evidence_verifications`` is the MUTABLE current observation about the
  source behind each version (CurrentSourceObservation).
- ``evidence_captures`` is the Capture Manifest: proves a ResultFile entered
  the managed Evidence contract and records what the capture completed.  It
  is NOT the historical payload and NOT the managed/legacy classification
  authority (``result_files.evidence_mode`` is).
- ``evidence_datasets`` is the current authoritative dataset-level state
  (marker), including the cheap source metadata used for verification
  invalidation.

Capture is idempotent per (task, dataset type, record ordinal) and
DATASET-ATOMIC: one unit of work (single BEGIN IMMEDIATE transaction)
commits all version rows + the dataset marker + the capture manifest + the
``result_files.evidence_mode = 'managed'`` flip; any failure rolls the whole
capture back.  The mode flip only ever moves legacy -> managed
(LEGACY_CLASSIFICATION_IS_IRREVERSIBLE); a failed capture commits a
``capture_status = 'failed'`` manifest in its own transaction - the
ResultFile stays managed, never legacy.

Cross-task / cross-engine captures of the same logical platform record each
keep their own row and provenance; nothing is merged by record ID here.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .evidence import CurrentSourceObservation, EvidenceIntegrityStatus, EvidenceVersion
from .schema_manager import migrate

CAPTURE_CREATED = "created"
CAPTURE_FAILED = "failed"


def _now() -> str:
    return datetime.now().astimezone().isoformat()


@dataclass(frozen=True)
class ManagedDataset:
    """One managed dataset's full state: manifest + marker + versions + observations.

    The manifest may be missing on legacy rows migrated before v14; the
    historical authority is still the version rows.
    """

    manifest: dict | None
    marker: dict | None
    versions: dict[int, EvidenceVersion]  # by record_ordinal
    verifications: dict[str, CurrentSourceObservation]  # by evidence_version_id


class SQLiteEvidenceRepository:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # Single schema authority (idempotent; no DDL lives in this class).
        migrate(self.path)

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
            physical_line=row["physical_line"] if "physical_line" in row.keys() else None,
            source_byte_start=row["source_byte_start"] if "source_byte_start" in row.keys() else None,
            source_byte_end=row["source_byte_end"] if "source_byte_end" in row.keys() else None,
        )

    @staticmethod
    def _row_to_verification(row: sqlite3.Row) -> CurrentSourceObservation:
        return CurrentSourceObservation(
            evidence_version_id=row["evidence_version_id"],
            integrity_status=row["integrity_status"],
            last_verified_at=datetime.fromisoformat(row["last_verified_at"]),
            current_source_locator=row["current_source_locator"],
            current_dataset_locator=row["current_dataset_locator"],
            verification_error=row["verification_error"],
        )

    # ------------------------------------------------------------ capture

    def commit_capture(
        self,
        task_id: str,
        dataset_type: str,
        dataset_id: str,
        status: str,
        captured_at: datetime,
        versions: Iterable[EvidenceVersion],
        *,
        source_locator: str | None = None,
        source_format: str | None = None,
        source_size: int | None = None,
        source_mtime_ns: int | None = None,
        capture_id: str | None = None,
    ) -> str:
        """One authoritative transaction for a whole dataset capture.

        All version inserts (or verification updates for already-captured
        ordinals), the dataset marker, the Capture Manifest AND the
        ``result_files.evidence_mode = 'managed'`` flip commit together; any
        error rolls the entire capture back so partial verified
        EvidenceVersion rows cannot exist.  Returns "created", "unchanged"
        or "changed" for diagnostics.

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
                                captured_at, content_hash, integrity_status, snapshot_json, created_at,
                                physical_line, source_byte_start, source_byte_end
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                version.evidence_version_id, version.evidence_id, version.schema_version,
                                version.platform, version.dataset_type, version.platform_record_id,
                                version.logical_identity, version.task_id, version.dataset_id,
                                version.record_ordinal, version.engine_id, version.engine_version,
                                version.operation, version.captured_at.isoformat(), version.content_hash,
                                version.integrity_status, version.snapshot_json, version.created_at.isoformat(),
                                version.physical_line, version.source_byte_start, version.source_byte_end,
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
                self._upsert_marker(
                    connection, task_id, dataset_type, dataset_id, status,
                    captured_iso, captured_iso, source_size, source_mtime_ns,
                )
                self._upsert_manifest(
                    connection, task_id, dataset_type, dataset_id, CAPTURE_CREATED,
                    len(values), captured_iso, source_locator, source_format,
                    source_size, source_mtime_ns, capture_id,
                )
                # Irreversible classification flip: capture proves the
                # dataset entered the managed contract.  The UPDATE is
                # scoped to the exact result file being captured.
                connection.execute(
                    "UPDATE result_files SET evidence_mode='managed' WHERE id=?",
                    (dataset_id,),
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

    def commit_failed_capture(
        self,
        task_id: str,
        dataset_type: str,
        dataset_id: str,
        status: str,
        captured_at: datetime,
        *,
        source_locator: str | None = None,
        source_format: str | None = None,
        source_size: int | None = None,
        source_mtime_ns: int | None = None,
        capture_id: str | None = None,
    ) -> None:
        """Persist a failed capture in ONE transaction.

        The ResultFile STAYS managed (capture failure can never demote it to
        legacy): the marker carries the failure state and the manifest
        records ``capture_status='failed'``.  Old immutable snapshots (if
        any) remain readable history - the dataset state just never pretends
        to be verified.
        """
        captured_iso = captured_at.isoformat()
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                self._upsert_marker(
                    connection, task_id, dataset_type, dataset_id, status,
                    captured_iso, captured_iso, source_size, source_mtime_ns,
                )
                self._upsert_manifest(
                    connection, task_id, dataset_type, dataset_id, CAPTURE_FAILED,
                    0, captured_iso, source_locator, source_format,
                    source_size, source_mtime_ns, capture_id,
                )
                connection.execute(
                    "UPDATE result_files SET evidence_mode='managed' WHERE id=?",
                    (dataset_id,),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    @staticmethod
    def _upsert_marker(
        connection, task_id, dataset_type, dataset_id, status,
        captured_at, updated_at, source_size, source_mtime_ns,
    ) -> None:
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
            (task_id, dataset_type, dataset_id, status, captured_at, updated_at,
             source_size, source_mtime_ns),
        )

    @staticmethod
    def _upsert_manifest(
        connection, task_id, dataset_type, dataset_id, capture_status,
        record_count, captured_at, source_locator, source_format,
        source_size, source_mtime_ns, capture_id,
    ) -> None:
        connection.execute(
            """INSERT INTO evidence_captures
               (capture_id, task_id, dataset_id, dataset_type, capture_status,
                record_count, captured_at, source_locator, source_format,
                source_size, source_mtime_ns, schema_version)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(task_id, dataset_type) DO UPDATE SET
                 dataset_id=excluded.dataset_id, capture_status=excluded.capture_status,
                 record_count=excluded.record_count, captured_at=excluded.captured_at,
                 source_locator=excluded.source_locator, source_format=excluded.source_format,
                 source_size=excluded.source_size,
                 source_mtime_ns=excluded.source_mtime_ns""",
            (capture_id or f"capture_{task_id}_{dataset_type}", task_id, dataset_id,
             dataset_type, capture_status, record_count, captured_at, source_locator,
             source_format, source_size, source_mtime_ns, 1),
        )

    # -------------------------------------------------------- observations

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

    # -------------------------------------------------------------- reads

    def get(self, evidence_version_id: str) -> EvidenceVersion | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM evidence_versions WHERE evidence_version_id=?",
                (evidence_version_id,),
            ).fetchone()
            return self._row_to_version(row) if row else None

    def get_verification(self, evidence_version_id: str) -> CurrentSourceObservation | None:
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
    ) -> dict[str, CurrentSourceObservation]:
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

    def get_capture_manifest(self, task_id: str, dataset_type: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM evidence_captures WHERE task_id=? AND dataset_type=?",
                (task_id, dataset_type),
            ).fetchone()
            return dict(row) if row else None

    def get_managed_dataset(self, task_id: str, dataset_type: str) -> ManagedDataset:
        """Full managed dataset state in one consistent read.

        The managed/legacy POLICY is decided by ``result_files.evidence_mode``
        (the classification authority) - this method serves state for a
        dataset already classified managed.  Repository failures propagate to
        the caller, which fails closed (never raw fallback).
        """
        versions = {
            row.record_ordinal: row for row in self.list_for_dataset(task_id, dataset_type)
        }
        verifications = self.verifications_for_dataset(task_id, dataset_type)
        marker = self.get_dataset_marker(task_id, dataset_type)
        manifest = self.get_capture_manifest(task_id, dataset_type)
        return ManagedDataset(manifest, marker, versions, verifications)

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

    def get_dataset_marker(self, task_id: str, dataset_type: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM evidence_datasets WHERE task_id=? AND dataset_type=?",
                (task_id, dataset_type),
            ).fetchone()
            return dict(row) if row else None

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
        """Direct dataset-marker write (state, not classification)."""
        with self._lock, self._connect() as connection:
            self._upsert_marker(
                connection, task_id, dataset_type, dataset_id, status,
                captured_at, _now(), source_size, source_mtime_ns,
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
            connection.execute(
                f"DELETE FROM evidence_captures WHERE task_id IN ({placeholders})", values
            )

    def delete_all(self) -> None:
        """Only product-owned metadata rows; never any source result file."""
        with self._lock, self._connect() as connection:
            connection.execute("DELETE FROM evidence_versions")
            connection.execute("DELETE FROM evidence_datasets")
            connection.execute("DELETE FROM evidence_captures")


_STATUS_RANK = {
    EvidenceIntegrityStatus.VERIFIED.value: 0,
    EvidenceIntegrityStatus.UNVERIFIABLE.value: 1,
    EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value: 1,
    EvidenceIntegrityStatus.VERIFICATION_REQUIRED.value: 2,
    EvidenceIntegrityStatus.CHANGED.value: 3,
    EvidenceIntegrityStatus.PARSE_ERROR.value: 4,
    EvidenceIntegrityStatus.MISSING.value: 5,
}


def worst_integrity_status(statuses: Iterable[str]) -> str | None:
    """Worst (most severe) status among the given observations."""
    values = list(statuses)
    if not values:
        return None
    return max(values, key=lambda status: _STATUS_RANK[status])


def snapshot_to_json(snapshot: dict) -> str:
    return json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
