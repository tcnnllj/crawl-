"""EvidenceCaptureService: the ONLY managed-dataset capture path (N09-RF).

Builds EvidenceVersion snapshots + Capture Manifest for one managed
ResultFile and commits them dataset-atomically.  Failure semantics are
explicit and never demote the dataset to legacy:

- capture success: versions + marker + manifest(capture_status=created) +
  ``result_files.evidence_mode='managed'`` in ONE transaction;
- capture failure (parse failure inside the owned span, normalization
  exception, snapshot budget overflow, owned range shorter than indexed,
  database failure): the whole capture rolls back and a FAILED capture is
  committed in its own transaction (marker with the failure state +
  manifest(capture_status=failed)); the ResultFile STAYS managed
  (managed + capture_failed / parse_error / unverifiable - never legacy,
  never "no Evidence yet so read raw").

Identity assignment is deterministic and never depends on a previous call's
in-memory state: an already-captured ordinal REUSES its stored identity
(immutable capture-time fact); new ordinals derive their OccurrenceIdentity
from (SourceIdentity digest, captureId=dataset_id, absolute ordinal) - no
seen-registry, stable across restart and re-capture.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator
from uuid import uuid4

from .evidence import (
    MAX_EVIDENCE_SNAPSHOT_BYTES,
    SCHEMA_VERSION,
    EvidenceIntegrityStatus,
    EvidenceVersion,
    build_evidence_snapshot,
    content_fingerprint,
    sanitize_record,
)
from .evidence_repository import SQLiteEvidenceRepository, snapshot_to_json
from .jsonl_records import KIND_PARSE_ERROR, iter_jsonl_records
from .record_readers import FORMAT_EXCEL, FORMAT_JSONL, LocatedRecord, RecordReaderRegistry
from .result import ResultFile, ResultParseError
from .task import CrawlerTask, utc_now


class EvidenceCaptureService:
    def __init__(self, evidence_repository: SQLiteEvidenceRepository, registry: RecordReaderRegistry):
        self.evidence_repository = evidence_repository
        self.registry = registry

    def capture(
        self, task: CrawlerTask, files: list[ResultFile], resolve_path: Callable[[ResultFile], Path]
    ) -> None:
        """Capture immutable evidence for the task-owned ranges just indexed.

        One dataset capture is ONE authoritative transaction; a per-file
        failure persists a safe failed-capture record and never breaks the
        Result Center result.
        """
        captured_at = utc_now()
        for file in files:
            path: Path | None = None
            try:
                if file.format == FORMAT_EXCEL:
                    # Excel is metadata-only in this build: managed +
                    # unverifiable, never legacy.
                    self._commit_failed(task, file, None, EvidenceIntegrityStatus.UNVERIFIABLE.value, captured_at)
                    continue
                path = resolve_path(file)
                self._capture_file(task, file, path, captured_at)
            except ResultParseError:
                self._commit_failed(task, file, path, EvidenceIntegrityStatus.PARSE_ERROR.value, captured_at)
            except Exception:
                self._commit_failed(task, file, path, EvidenceIntegrityStatus.UNVERIFIABLE.value, captured_at)

    def _commit_failed(
        self,
        task: CrawlerTask,
        file: ResultFile,
        resolved_path: Path | None,
        status: str,
        captured_at: datetime,
    ) -> None:
        """Failed-capture record: ResultFile stays managed with an honest state."""
        try:
            size = mtime_ns = None
            if resolved_path is not None:
                try:
                    stat = resolved_path.stat()
                    size, mtime_ns = stat.st_size, stat.st_mtime_ns
                except OSError:
                    pass
            self.evidence_repository.commit_failed_capture(
                file.id, task_id=task.id, dataset_type=file.dataset_type,
                status=status, captured_at=captured_at,
                source_locator=str(file.path),
                source_format=file.format,
                source_size=size,
                source_mtime_ns=mtime_ns,
            )
        except Exception:
            pass

    def _capture_file(
        self, task: CrawlerTask, file: ResultFile, path: Path, captured_at: datetime
    ) -> None:
        """Build all versions for one dataset, then capture them atomically.

        Any record-level failure aborts the WHOLE dataset capture before
        anything is written: no partial verified EvidenceVersion rows can
        exist, and "capture as many good lines as possible" is never
        allowed to produce a verified claim.
        """
        from .platforms import get_platform_adapter

        adapter = get_platform_adapter(task.platform)
        existing_rows: dict[int, EvidenceVersion] = {
            row.record_ordinal: row
            for row in self.evidence_repository.list_versions(file.id)
        }
        versions: list[EvidenceVersion] = []
        captured = 0
        for ordinal, located in self._capture_records(file, path):
            captured += 1
            existing = existing_rows.get(ordinal)
            # Existing ordinals reuse their stored identity (immutable);
            # new ordinals derive theirs inside build_evidence_snapshot from
            # (source digest, captureId, absolute ordinal).
            identity = (
                (existing.logical_identity, existing.evidence_id, existing.platform_record_id)
                if existing is not None else None
            )
            # Identity must receive the exact adapter-normalized source id
            # before SafeSerializer/redaction projects the record.  It is only
            # used by build_evidence_snapshot's identity path, never stored raw.
            source_record_id = adapter.normalize_result(file.dataset_type, located.record).get("id")
            sanitized = sanitize_record(located.record)
            fingerprint = None if sanitized.truncated else content_fingerprint(sanitized.value)
            snapshot = build_evidence_snapshot(
                adapter, file.dataset_type, sanitized.value,
                task_id=task.id, dataset_id=file.id, ordinal=ordinal,
                engine_id=task.engine_id, engine_version=task.engine_version,
                operation=task.crawler_type, captured_at=captured_at,
                content_hash=fingerprint,
                existing_identity=identity,
                raw_truncated=sanitized.truncated,
                capture_id=file.id,
                source_record_id=source_record_id,
            )
            snapshot_json = snapshot_to_json(snapshot)
            if len(snapshot_json.encode("utf-8")) > MAX_EVIDENCE_SNAPSHOT_BYTES:
                # Hard byte-boundary guard; build_evidence_snapshot already
                # guarantees this, this check protects against regressions.
                raise ValueError("evidence snapshot exceeds the serialized byte budget")
            is_jsonl = file.format == FORMAT_JSONL
            versions.append(EvidenceVersion(
                evidence_version_id=f"evidencev_{uuid4().hex}",
                evidence_id=snapshot["evidenceId"],
                schema_version=SCHEMA_VERSION,
                platform=task.platform,
                dataset_type=file.dataset_type,
                platform_record_id=snapshot["platformRecordId"],
                logical_identity=snapshot["logicalIdentity"],
                task_id=task.id,
                dataset_id=file.id,
                record_ordinal=ordinal,
                engine_id=task.engine_id,
                engine_version=task.engine_version,
                operation=task.crawler_type,
                captured_at=captured_at,
                content_hash=fingerprint,
                integrity_status=(
                    EvidenceIntegrityStatus.VERIFIED.value
                    if fingerprint else EvidenceIntegrityStatus.UNVERIFIABLE.value
                ),
                snapshot_json=snapshot_json,
                created_at=captured_at,
                physical_line=located.physical_line if is_jsonl else None,
                source_byte_start=located.byte_start if is_jsonl else None,
                source_byte_end=located.byte_end if is_jsonl else None,
            ))
        if captured < file.record_count:
            # The indexed range promised record_count records; the file no
            # longer delivers them (concurrent truncation/corruption). This
            # applies to every physical format: JSONL has logical ordinals,
            # while JSON/CSV readers enumerate their owned range. Best-effort
            # capture of survivors would silently claim less history than the
            # Result Center indexed, so fail closed before any row commits.
            raise ResultParseError(
                f"task-owned source range is shorter than indexed: {captured} < {file.record_count}"
            )
        dataset_status = (
            EvidenceIntegrityStatus.VERIFIED.value
            if versions and all(version.content_hash is not None for version in versions)
            else EvidenceIntegrityStatus.UNVERIFIABLE.value
        )
        size = mtime_ns = None
        try:
            stat = path.stat()
            size, mtime_ns = stat.st_size, stat.st_mtime_ns
        except OSError:
            pass
        self.evidence_repository.commit_capture(
            file.id, task_id=task.id, dataset_type=file.dataset_type,
            status=dataset_status, captured_at=captured_at, versions=versions,
            source_locator=str(file.path), source_format=file.format,
            source_size=size, source_mtime_ns=mtime_ns,
        )

    def _capture_records(self, file: ResultFile, path: Path) -> Iterator[tuple[int, LocatedRecord]]:
        """Task-owned records with absolute LOGICAL ordinals + byte-span locators.

        A malformed JSONL line inside the task-owned span (inclusive of both
        span boundaries) aborts the capture (whole dataset parse_error).
        """
        if self.registry.format_of(path) == FORMAT_JSONL:
            yield from self._span_walk(file, path)
            return
        end = file.start_record + file.record_count
        for index, raw in enumerate(self.registry.records(path)):
            if index < file.start_record:
                continue
            if index >= end:
                break
            yield index, LocatedRecord(
                logical_ordinal=index, physical_line=None,
                byte_start=None, byte_end=None, record=raw,
            )

    def _span_walk(self, file: ResultFile, path: Path) -> Iterator[tuple[int, LocatedRecord]]:
        """Walk one task-owned span of a JSONL file through the shared
        logical-record contract with byte spans.

        A malformed non-blank line at logical position v fails the capture
        when ``start <= v <= end`` (inclusive of both boundaries: the range
        of owned records is ``[start, end)`` and a malformed line right after
        the last owned record - a fresh ``A + MALFORMED`` tail attributed to
        this task by the Result ownership diff - still fails the whole
        capture).  A malformed line strictly before the span belongs to an
        earlier task's records and is skipped, so another task's corruption
        never expands this task's failure scope.
        """
        start = file.start_record
        end = file.start_record + file.record_count
        for event in iter_jsonl_records(path):
            if event.kind == KIND_PARSE_ERROR:
                if start <= event.ordinal <= end:
                    raise ResultParseError(
                        f"task-owned JSONL line {event.physical_line} is malformed"
                    )
                continue
            if event.ordinal >= end:
                break
            if event.ordinal < start:
                continue
            yield event.ordinal, LocatedRecord(
                logical_ordinal=event.ordinal,
                physical_line=event.physical_line,
                byte_start=event.byte_start,
                byte_end=event.byte_end,
                record=event.record,
            )
