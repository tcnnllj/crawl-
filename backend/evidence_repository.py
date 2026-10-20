"""SQLite persistence for versioned Evidence (N09 / N09-RF).

Lives on the same authoritative application database as tasks/results.
Schema/DDL authority lives in ``backend/schema_manager.py``; THIS repository
is pure CRUD and never executes DDL.

Deliberately separated row kinds:

- ``evidence_versions`` is the IMMUTABLE captured fact: one row per
  (ResultFile dataset_id, record ordinal), inserted once and never UPDATEd.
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
  (marker), including source-observation metadata that is a freshness hint,
  never verification proof.

Capture is idempotent per (ResultFile dataset_id, record ordinal) and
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

from .evidence import SCHEMA_VERSION, CurrentSourceObservation, EvidenceIntegrityStatus, EvidenceVersion, content_fingerprint
from .locator_policy import LocatorPersistencePolicy
from .jsonl_records import MAX_VERIFICATION_SPAN_BYTES
from .result import ResultFile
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
    version_rows: tuple[EvidenceVersion, ...] = ()


@dataclass(frozen=True)
class CaptureManifestValidation:
    error_code: str | None = None
    unsafe_ordinals: frozenset[int] = frozenset()
    force_unverifiable: bool = False
    projection_required_ordinals: frozenset[int] = frozenset()


def validate_capture_manifest(file: ResultFile, dataset: ManagedDataset) -> CaptureManifestValidation:
    """One consistency boundary for every managed projection and summary.

    Detects contradictory metadata, not a coordinated rewrite by a database
    writer. Migrated snapshots retain their original dataset namespace.
    """
    rows = dataset.version_rows or tuple(dataset.versions.values())
    manifest, marker = dataset.manifest, dataset.marker
    start, end = file.start_record, file.start_record + file.record_count
    unsafe: set[int] = set()
    projection_required: set[int] = set()
    corrupt = False
    oversized_span = False
    incomplete_hash = False
    seen: set[int] = set()
    statuses = {status.value for status in EvidenceIntegrityStatus}
    for row in rows:
        ordinal = row.record_ordinal
        owned = (row.dataset_id == file.id and row.task_id == file.task_id
                 and row.dataset_type == file.dataset_type
                 and type(ordinal) is int and start <= ordinal < end)
        if ordinal in seen:
            owned = False
        seen.add(ordinal)
        # Check before parsing: corrupt SQLite content must not allocate an
        # unbounded JSON tree. Historical v11 had a 16k-character budget.
        try:
            snapshot = row.snapshot() if row.snapshot_json and len(row.snapshot_json) <= 65536 else None
        except (TypeError, ValueError, RecursionError):
            snapshot = None
        # Fallback snapshots need the reader's structural check even when unselected.
        if isinstance(snapshot, dict) and not isinstance(snapshot.get("rawSanitized"), dict):
            projection_required.add(ordinal)
        incomplete_hash = incomplete_hash or row.content_hash is None
        expected_dataset = row.legacy_dataset_id or file.id
        expected = {
            "schemaVersion": SCHEMA_VERSION, "taskId": row.task_id,
            "datasetId": expected_dataset, "datasetType": row.dataset_type,
            "recordOrdinal": ordinal, "logicalIdentity": row.logical_identity,
            "platform": row.platform, "platformRecordId": row.platform_record_id, "engineId": row.engine_id,
            "engineVersion": row.engine_version, "operation": row.operation,
            "capturedAt": row.captured_at.isoformat(), "contentHash": row.content_hash,
        }
        provenance_ok = isinstance(snapshot, dict) and all(snapshot.get(key) == value for key, value in expected.items())
        if provenance_ok and (row.legacy_dataset_id is None or "evidenceId" in snapshot):
            provenance_ok = snapshot.get("evidenceId") == row.evidence_id
        if provenance_ok and "rawSanitized" in snapshot:
            raw = snapshot["rawSanitized"]
            try:
                provenance_ok = (isinstance(raw, dict) and row.content_hash is not None
                                 and content_fingerprint(raw) == row.content_hash)
            except (TypeError, ValueError, RecursionError):
                provenance_ok = False
        if not owned or row.schema_version != SCHEMA_VERSION or not provenance_ok:
            unsafe.add(ordinal)
            corrupt = True
        if row.source_byte_start is not None or row.source_byte_end is not None:
            if (type(row.source_byte_start) is not int or type(row.source_byte_end) is not int
                    or row.source_byte_start < 0 or row.source_byte_end <= row.source_byte_start
                    or type(row.physical_line) is not int or row.physical_line < 1):
                unsafe.add(ordinal)
                corrupt = True
            elif row.source_byte_end - row.source_byte_start > MAX_VERIFICATION_SPAN_BYTES:
                oversized_span = True
        observation = dataset.verifications.get(row.evidence_version_id)
        if (row.integrity_status not in statuses or (observation and (
                observation.integrity_status not in statuses
                or observation.evidence_version_id != row.evidence_version_id))):
            corrupt = True
    if marker is not None and (
            marker.get("dataset_id") != file.id or marker.get("task_id") != file.task_id
            or marker.get("dataset_type") != file.dataset_type or marker.get("status") not in statuses):
        corrupt = True
    ambiguous = marker and marker.get("error_code") == "EVIDENCE_MIGRATION_AMBIGUOUS"
    if manifest is not None:
        native = manifest.get("legacy_dataset_id") is None
        if (manifest.get("dataset_id") != file.id or manifest.get("task_id") != file.task_id
                or manifest.get("dataset_type") != file.dataset_type
                or manifest.get("capture_status") not in {CAPTURE_CREATED, CAPTURE_FAILED}
                or manifest.get("schema_version") != SCHEMA_VERSION
                or type(manifest.get("record_count")) is not int or manifest["record_count"] < 0
                or not isinstance(manifest.get("capture_id"), str) or not manifest["capture_id"]
                or (native and manifest["capture_id"] != f"capture_{file.id}")):
            corrupt = True
        if native and manifest.get("source_format") != file.format:
            corrupt = True
        if manifest.get("capture_status") == CAPTURE_CREATED:
            if manifest.get("record_count") != file.record_count or len(rows) != file.record_count or len(seen) != file.record_count:
                corrupt = True
        elif manifest.get("capture_status") == CAPTURE_FAILED:
            if manifest.get("record_count") != 0 or (rows and (len(rows) != file.record_count or len(seen) != file.record_count)):
                corrupt = True
    elif rows and (len(rows) != file.record_count or len(seen) != file.record_count):
        corrupt = True
    required = frozenset(projection_required)
    if corrupt:
        return CaptureManifestValidation("EVIDENCE_METADATA_CORRUPT", frozenset(unsafe), True, required)
    if LocatorPersistencePolicy.blocked(file.path):
        return CaptureManifestValidation("EVIDENCE_LOCATOR_UNSAFE", frozenset(unsafe), True, required)
    if ambiguous:
        return CaptureManifestValidation("EVIDENCE_MIGRATION_AMBIGUOUS", frozenset(unsafe), True, required)
    if manifest is None or marker is None:
        return CaptureManifestValidation("EVIDENCE_METADATA_MISSING", frozenset(unsafe), True, required)
    return CaptureManifestValidation(
        force_unverifiable=incomplete_hash or oversized_span or manifest["capture_status"] == CAPTURE_FAILED,
        projection_required_ordinals=required,
    )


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
    def _require_result_file_scope(
        connection: sqlite3.Connection,
        *,
        dataset_id: str,
        task_id: str,
        dataset_type: str,
    ) -> None:
        """Reject ghost live Evidence state before a repository write.

        The v15 migration can retain historical quarantine rows directly,
        while every capture/observation made through this repository must
        name one concrete ResultFile with matching provenance.
        """
        row = connection.execute(
            """SELECT 1 FROM result_files
               WHERE id=? AND task_id=? AND dataset_type=?""",
            (dataset_id, task_id, dataset_type),
        ).fetchone()
        if row is None:
            raise ValueError("evidence dataset_id must identify the matching ResultFile")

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
            legacy_dataset_id=row["legacy_dataset_id"] if "legacy_dataset_id" in row.keys() else None,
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
        dataset_id: str,
        *,
        task_id: str,
        dataset_type: str,
        status: str,
        captured_at: datetime,
        versions: Iterable[EvidenceVersion],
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
        fingerprint at the same (ResultFile, ordinal) -> the existing
        version keeps its snapshot and its CURRENT verification moves to
        changed; a mutated source can never be laundered into a "new original
        version" of the same task range.  UNIQUE(dataset_id, record_ordinal)
        remains the database-level last protection.
        """
        source_locator = LocatorPersistencePolicy.persist(source_locator)
        values = list(versions)
        if any(
            version.dataset_id != dataset_id
            or version.task_id != task_id
            or version.dataset_type != dataset_type
            for version in values
        ):
            raise ValueError("capture versions must belong to the requested ResultFile")
        captured_iso = captured_at.isoformat()
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                self._require_result_file_scope(
                    connection, dataset_id=dataset_id, task_id=task_id,
                    dataset_type=dataset_type,
                )
                created = False
                changed = False
                observed_statuses = [status]
                for version in values:
                    existing = connection.execute(
                        """SELECT * FROM evidence_versions
                           WHERE dataset_id=? AND record_ordinal=?""",
                        (dataset_id, version.record_ordinal),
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
                    observed_statuses.append(observation)
                    connection.execute(
                        """UPDATE evidence_verifications SET
                             integrity_status=?, last_verified_at=?,
                             current_source_locator=?, current_dataset_locator=?,
                             verification_error=NULL
                           WHERE evidence_version_id=?""",
                        (observation, captured_iso, source_locator, version.dataset_id,
                         previous.evidence_version_id),
                    )
                marker_status = worst_integrity_status(observed_statuses) or status
                self._upsert_marker(
                    connection, dataset_id=dataset_id, task_id=task_id,
                    dataset_type=dataset_type, status=marker_status,
                    captured_at=captured_iso, updated_at=captured_iso,
                    source_size=source_size, source_mtime_ns=source_mtime_ns,
                )
                self._upsert_manifest(
                    connection, dataset_id=dataset_id, task_id=task_id,
                    dataset_type=dataset_type, capture_status=CAPTURE_CREATED,
                    record_count=len(values), captured_at=captured_iso,
                    source_locator=source_locator, source_format=source_format,
                    source_size=source_size, source_mtime_ns=source_mtime_ns,
                    capture_id=capture_id,
                )
                # Irreversible classification flip: capture proves the
                # dataset entered the managed contract.  The UPDATE is
                # scoped to the exact result file being captured.
                connection.execute(
                    "UPDATE result_files SET evidence_mode='managed' WHERE id=? AND task_id=?",
                    (dataset_id, task_id),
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
        dataset_id: str,
        *,
        task_id: str,
        dataset_type: str,
        status: str,
        captured_at: datetime,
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
        source_locator = LocatorPersistencePolicy.persist(source_locator)
        captured_iso = captured_at.isoformat()
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                self._require_result_file_scope(
                    connection, dataset_id=dataset_id, task_id=task_id,
                    dataset_type=dataset_type,
                )
                self._upsert_marker(
                    connection, dataset_id=dataset_id, task_id=task_id,
                    dataset_type=dataset_type, status=status,
                    captured_at=captured_iso, updated_at=captured_iso,
                    source_size=source_size, source_mtime_ns=source_mtime_ns,
                    preserve_migration_ambiguity=True,
                    error_code="EVIDENCE_LOCATOR_UNSAFE" if source_locator and LocatorPersistencePolicy.blocked(source_locator) else None,
                )
                self._upsert_manifest(
                    connection, dataset_id=dataset_id, task_id=task_id,
                    dataset_type=dataset_type, capture_status=CAPTURE_FAILED,
                    record_count=0, captured_at=captured_iso,
                    source_locator=source_locator, source_format=source_format,
                    source_size=source_size, source_mtime_ns=source_mtime_ns,
                    capture_id=capture_id,
                )
                connection.execute(
                    "UPDATE result_files SET evidence_mode='managed' WHERE id=? AND task_id=?",
                    (dataset_id, task_id),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    @staticmethod
    def _upsert_marker(
        connection, *, dataset_id, task_id, dataset_type, status,
        captured_at, updated_at, source_size, source_mtime_ns,
        error_code: str | None = None,
        preserve_migration_ambiguity: bool = False,
    ) -> None:
        connection.execute(
            """INSERT INTO evidence_datasets
               (dataset_id, task_id, dataset_type, status, error_code, captured_at, updated_at,
                source_size, source_mtime_ns)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(dataset_id) DO UPDATE SET
                  task_id=excluded.task_id, dataset_type=excluded.dataset_type,
                  status=CASE
                    WHEN ? AND evidence_datasets.error_code='EVIDENCE_MIGRATION_AMBIGUOUS'
                      THEN evidence_datasets.status
                    ELSE excluded.status
                  END,
                  error_code=CASE
                    WHEN ? AND evidence_datasets.error_code='EVIDENCE_MIGRATION_AMBIGUOUS'
                      THEN evidence_datasets.error_code
                    ELSE excluded.error_code
                  END,
                  captured_at=excluded.captured_at, updated_at=excluded.updated_at,
                 source_size=excluded.source_size,
                 source_mtime_ns=excluded.source_mtime_ns""",
            (dataset_id, task_id, dataset_type, status, error_code, captured_at, updated_at,
             source_size, source_mtime_ns,
             preserve_migration_ambiguity, preserve_migration_ambiguity),
        )

    @staticmethod
    def _upsert_manifest(
        connection, *, dataset_id, task_id, dataset_type, capture_status,
        record_count, captured_at, source_locator, source_format,
        source_size, source_mtime_ns, capture_id,
    ) -> None:
        connection.execute(
            """INSERT INTO evidence_captures
               (capture_id, task_id, dataset_id, dataset_type, capture_status,
                record_count, captured_at, source_locator, source_format,
                source_size, source_mtime_ns, schema_version)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dataset_id) DO UPDATE SET
                  task_id=excluded.task_id, dataset_type=excluded.dataset_type,
                  capture_status=excluded.capture_status,
                 record_count=excluded.record_count, captured_at=excluded.captured_at,
                 source_locator=excluded.source_locator, source_format=excluded.source_format,
                 source_size=excluded.source_size,
                 source_mtime_ns=excluded.source_mtime_ns""",
            (capture_id or f"capture_{dataset_id}", task_id, dataset_id,
             dataset_type, capture_status, record_count, captured_at, source_locator,
             source_format, source_size, source_mtime_ns, 1),
        )

    # -------------------------------------------------------- observations

    def observe_dataset(
        self,
        dataset_id: str,
        *,
        task_id: str,
        dataset_type: str,
        status: str,
        source_locator: str | None = None,
        source_size: int | None = None,
        source_mtime_ns: int | None = None,
        updates: Iterable[tuple[str, str, str | None]] = (),
        truncate_after: int | None = None,
    ) -> None:
        """One authoritative transaction for a dataset observation.

        A capture OR a targeted verification persists exactly one dataset
        observation: the authoritative ResultFile marker (status, current
        dataset locator, source metadata) plus the per-version current
        observations.  ``updates`` is a batch of
        (evidence_version_id, new status, error or None).  ``truncate_after``
        is the current file's last ordinal; only rows under this exact
        dataset_id move to missing.
        """
        source_locator = LocatorPersistencePolicy.persist(source_locator)
        values = list(updates)
        verified_at = _now()
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                self._require_result_file_scope(
                    connection, dataset_id=dataset_id, task_id=task_id,
                    dataset_type=dataset_type,
                )
                if values:
                    connection.executemany(
                        """UPDATE evidence_verifications SET
                             integrity_status=?, last_verified_at=?,
                             current_source_locator=?, verification_error=NULL
                           WHERE evidence_version_id=?
                             AND evidence_version_id IN (
                               SELECT evidence_version_id FROM evidence_versions
                                WHERE dataset_id=?
                             )""",
                        [(status, verified_at, source_locator, evidence_version_id, dataset_id)
                         for evidence_version_id, status, _error in values],
                    )
                if truncate_after is not None:
                    last_ordinal = truncate_after
                    connection.execute(
                        """UPDATE evidence_verifications SET
                             integrity_status=?, last_verified_at=?,
                             current_source_locator=?, verification_error=NULL
                           WHERE evidence_version_id IN (
                               SELECT evidence_version_id FROM evidence_versions
                                WHERE dataset_id=?
                                 AND record_ordinal>?
                           ) AND integrity_status != ?""",
                        (EvidenceIntegrityStatus.MISSING.value, verified_at,
                          source_locator, dataset_id,
                         last_ordinal, EvidenceIntegrityStatus.MISSING.value),
                    )
                # Verification cannot erase a migration ambiguity marker or
                # turn its live ResultFile scope into a verified one.  Only
                # a successful fresh capture can replace this quarantined
                # historical state and clear its error_code.
                connection.execute(
                    """INSERT INTO evidence_datasets
                       (dataset_id, task_id, dataset_type, status, error_code,
                        captured_at, updated_at, source_size, source_mtime_ns)
                       VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?)
                       ON CONFLICT(dataset_id) DO UPDATE SET
                         task_id=excluded.task_id, dataset_type=excluded.dataset_type,
                         status=CASE
                           WHEN evidence_datasets.error_code='EVIDENCE_MIGRATION_AMBIGUOUS'
                             THEN 'unverifiable'
                           ELSE excluded.status
                         END,
                         updated_at=excluded.updated_at,
                         source_size=excluded.source_size,
                         source_mtime_ns=excluded.source_mtime_ns""",
                    (dataset_id, task_id, dataset_type, status, verified_at, verified_at,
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

    def list_versions(self, dataset_id: str) -> list[EvidenceVersion]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT * FROM evidence_versions
                   WHERE dataset_id=? ORDER BY record_ordinal""",
                (dataset_id,),
            ).fetchall()
            return [self._row_to_version(row) for row in rows]

    def verifications_for_dataset(
        self, dataset_id: str
    ) -> dict[str, CurrentSourceObservation]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT r.* FROM evidence_verifications r
                   JOIN evidence_versions v ON v.evidence_version_id = r.evidence_version_id
                    WHERE v.dataset_id=?""",
                (dataset_id,),
            ).fetchall()
            return {row["evidence_version_id"]: self._row_to_verification(row) for row in rows}

    def count_versions(self, dataset_id: str) -> int:
        with self._connect() as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM evidence_versions WHERE dataset_id=?",
                (dataset_id,),
            ).fetchone()[0]

    def get_capture_manifest(self, dataset_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM evidence_captures WHERE dataset_id=?",
                (dataset_id,),
            ).fetchone()
            return dict(row) if row else None

    def get_managed_dataset(self, dataset_id: str) -> ManagedDataset:
        """Full managed dataset state in one consistent read.

        The managed/legacy POLICY is decided by ``result_files.evidence_mode``
        (the classification authority) - this method serves state for a
        dataset already classified managed.  Repository failures propagate to
        the caller, which fails closed (never raw fallback).
        """
        connection = self._connect()
        try:
            connection.execute("BEGIN")
            return self.load_managed_dataset(connection, dataset_id)
        finally:
            connection.close()

    @staticmethod
    def load_managed_dataset(connection: sqlite3.Connection, dataset_id: str) -> ManagedDataset:
        """Load full state using the caller's active transaction and Row factory.

        Transaction ownership stays with the caller, including rollback on error.
        """
        rows = tuple(SQLiteEvidenceRepository._row_to_version(row) for row in connection.execute(
            "SELECT * FROM evidence_versions WHERE dataset_id=? ORDER BY record_ordinal", (dataset_id,)
        ))
        verifications = {row["evidence_version_id"]: SQLiteEvidenceRepository._row_to_verification(row)
            for row in connection.execute(
                """SELECT r.* FROM evidence_verifications r JOIN evidence_versions v
                   ON r.evidence_version_id=v.evidence_version_id WHERE v.dataset_id=?""", (dataset_id,)
            )}
        marker_row = connection.execute("SELECT * FROM evidence_datasets WHERE dataset_id=?", (dataset_id,)).fetchone()
        # A moved native dataset_id is still identifiable by its product
        # capture ID; load it solely to reject the contradiction.
        manifests = connection.execute(
            "SELECT * FROM evidence_captures WHERE dataset_id=? OR capture_id=?",
            (dataset_id, f"capture_{dataset_id}"),
        ).fetchall()
        manifest = dict(manifests[0]) if manifests else None
        if len(manifests) > 1:
            manifest["capture_status"] = "conflicting-manifests"
        return ManagedDataset(manifest, dict(marker_row) if marker_row else None,
                              {row.record_ordinal: row for row in rows}, verifications, rows)

    def dataset_status(self, dataset_id: str) -> tuple[str, int]:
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
                "SELECT status FROM evidence_datasets WHERE dataset_id=?",
                (dataset_id,),
            ).fetchone()
            count = connection.execute(
                "SELECT COUNT(*) FROM evidence_versions WHERE dataset_id=?",
                (dataset_id,),
            ).fetchone()[0]
            if marker is not None:
                return marker["status"], count
            rows = connection.execute(
                """SELECT COALESCE(r.integrity_status, v.integrity_status) AS status
                   FROM evidence_versions v
                   LEFT JOIN evidence_verifications r
                     ON r.evidence_version_id = v.evidence_version_id
                    WHERE v.dataset_id=?""",
                (dataset_id,),
            ).fetchall()
        if rows:
            worst = max((row["status"] for row in rows), key=lambda status: _STATUS_RANK[status])
            return worst, count
        return EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value, 0

    def get_dataset_marker(self, dataset_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM evidence_datasets WHERE dataset_id=?",
                (dataset_id,),
            ).fetchone()
            return dict(row) if row else None

    def upsert_dataset_marker(
        self,
        dataset_id: str,
        *,
        task_id: str,
        dataset_type: str,
        status: str,
        captured_at: str,
        source_size: int | None = None,
        source_mtime_ns: int | None = None,
    ) -> None:
        """Direct dataset-marker write (state, not classification)."""
        with self._lock, self._connect() as connection:
            self._require_result_file_scope(
                connection, dataset_id=dataset_id, task_id=task_id,
                dataset_type=dataset_type,
            )
            self._upsert_marker(
                connection, dataset_id=dataset_id, task_id=task_id,
                dataset_type=dataset_type, status=status,
                captured_at=captured_at, updated_at=_now(),
                source_size=source_size, source_mtime_ns=source_mtime_ns,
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
