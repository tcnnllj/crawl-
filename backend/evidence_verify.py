"""EvidenceVerificationService: current source -> observation ONLY (N09-RF).

The only component that reads the current raw source of a managed dataset,
and it does so STRICTLY as a verification source: it recomputes fingerprints
and produces CurrentSourceObservation updates.  It never outputs historical
payload - historical content always comes from EvidenceReadService.

JSONL verification is byte-span based: for every owned EvidenceVersion with
an immutable byte span the service seeks to ``source_byte_start`` and reads
exactly the captured span, parses, sanitizes (SafeSerializer), fingerprints
and compares.  Cost scales with owned evidence count/span sizes, never with
the whole shared daily file:

- legal append -> original spans unchanged -> verified, no tail scan;
- whole-file rewrite -> span content mismatch -> changed;
- truncation -> span unavailable -> missing;
- span no longer parses -> parse_error.

Rows without spans (migrated v13 JSONL rows) honestly report
``verification_required`` whenever verification is attempted: matching
source metadata never supplies the missing content proof.  Non-JSONL
formats keep the conservative targeted re-read (fingerprint comparison over
the owned range) - the capability difference is explicit.  Excel is
metadata-only -> unverifiable.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .evidence import (
    EvidenceIntegrityStatus,
    content_fingerprint,
    sanitize_record,
)
from .evidence_repository import ManagedDataset, SQLiteEvidenceRepository, worst_integrity_status
from .jsonl_records import MAX_VERIFICATION_SPAN_BYTES
from .record_readers import (
    FORMAT_EXCEL,
    FORMAT_JSONL,
    LOCATOR_MISSING,
    LOCATOR_OK,
    LOCATOR_PARSE_ERROR,
    RecordReaderRegistry,
)
from .result import ResultFile, ResultFileMissingError


@dataclass(frozen=True)
class VerificationOutcome:
    """One verification observation batch (NOT historical payload)."""

    status: str
    changes: list[tuple[str, str, str | None]] = field(default_factory=list)
    source_size: int | None = None
    source_mtime_ns: int | None = None
    bounded: bool = True
    source_state: str = "ok"  # ok / missing / unreadable


class EvidenceVerificationService:
    def __init__(
        self, evidence_repository: SQLiteEvidenceRepository, registry: RecordReaderRegistry
    ):
        self.evidence_repository = evidence_repository
        self.registry = registry

    # ------------------------------------------------------ source observation

    @staticmethod
    def stat_source(path: Path) -> tuple[str, int | None, int | None]:
        """(state, size, mtime_ns): ok / missing / unreadable."""
        try:
            stat = path.stat()
            return "ok", stat.st_size, stat.st_mtime_ns
        except FileNotFoundError:
            return "missing", None, None
        except OSError:
            return "unreadable", None, None

    @staticmethod
    def metadata_matches(marker: dict | None, size: int | None, mtime_ns: int | None) -> bool:
        """Compare observation metadata for diagnostics only.

        Metadata is a freshness hint; no managed read or summary may use a
        match to skip bounded content verification.  This small helper is
        retained for callers that need to describe an observation, not to
        establish integrity.
        """
        if marker is None:
            return False
        stored_size = marker.get("source_size")
        stored_mtime = marker.get("source_mtime_ns")
        return stored_size is not None and stored_mtime is not None and (
            stored_size == size and stored_mtime == mtime_ns
        )

    # ------------------------------------------------------------ verification

    def verify(
        self, file: ResultFile, path: Path, dataset: ManagedDataset
    ) -> VerificationOutcome:
        """Verify ONLY the task-owned rows of one managed dataset.

        Never parses beyond the owned range; JSONL rows with byte spans are
        verified by exact-span reads (see module docstring).
        """
        source_state, size, mtime_ns = self.stat_source(path)
        start = file.start_record
        end = file.start_record + file.record_count
        owned = [
            row for row in dataset.versions.values()
            if row.dataset_id == file.id and start <= row.record_ordinal < end
        ]
        if source_state == "missing":
            changes = [
                (row.evidence_version_id, EvidenceIntegrityStatus.MISSING.value, None)
                for row in owned
            ]
            return VerificationOutcome(
                EvidenceIntegrityStatus.MISSING.value, changes, None, None,
                bounded=True, source_state="missing",
            )
        if source_state == "unreadable":
            return VerificationOutcome(
                EvidenceIntegrityStatus.UNVERIFIABLE.value, [], size, mtime_ns,
                bounded=True, source_state="unreadable",
            )
        file_format = self.registry.format_of(path)
        if file_format == FORMAT_JSONL:
            return self._verify_jsonl(file, path, owned, size, mtime_ns)
        if file_format == FORMAT_EXCEL:
            return VerificationOutcome(
                EvidenceIntegrityStatus.UNVERIFIABLE.value, [], size, mtime_ns, bounded=True,
            )
        return self._verify_conservative(file, path, dataset, owned, size, mtime_ns)

    def _verify_jsonl(
        self,
        file: ResultFile,
        path: Path,
        owned: list[Any],
        size: int | None,
        mtime_ns: int | None,
    ) -> VerificationOutcome:
        changes: list[tuple[str, str, str | None]] = []
        observed: list[str] = []
        bounded = True
        for row in owned:
            if row.content_hash is None:
                # An incomplete capture has no comparison proof. Reading its
                # potentially oversized source span cannot improve integrity.
                status = EvidenceIntegrityStatus.UNVERIFIABLE.value
                observed.append(status)
                changes.append((row.evidence_version_id, status, None))
                continue
            if (row.source_byte_start is None or type(row.source_byte_end) is not int
                    or row.source_byte_end - row.source_byte_start > MAX_VERIFICATION_SPAN_BYTES):
                # Migrated v13 row without byte-span provenance: the stored
                # observation cannot be re-established without a file scan.
                status = EvidenceIntegrityStatus.VERIFICATION_REQUIRED.value
                observed.append(status)
                changes.append((row.evidence_version_id, status, None))
                continue
            read = self.registry.read_locator(path, row.source_byte_start, row.source_byte_end)
            if read.outcome == LOCATOR_MISSING:
                status = EvidenceIntegrityStatus.MISSING.value
            elif read.outcome == LOCATOR_PARSE_ERROR:
                status = EvidenceIntegrityStatus.PARSE_ERROR.value
            else:
                status = self._fingerprint_status(row, read.record or {})
            observed.append(status)
            changes.append((row.evidence_version_id, status, None))
        return VerificationOutcome(
            worst_integrity_status(observed) or EvidenceIntegrityStatus.UNVERIFIABLE.value,
            changes, size, mtime_ns, bounded=bounded,
        )

    def _verify_conservative(
        self,
        file: ResultFile,
        path: Path,
        dataset: ManagedDataset,
        owned: list[Any],
        size: int | None,
        mtime_ns: int | None,
    ) -> VerificationOutcome:
        """Non-JSONL conservative verification: re-read the OWNED range and
        compare fingerprints (capability difference is explicit - these
        formats are per-dataset files, not shared daily files)."""
        try:
            source: dict[int, dict[str, Any]] = {}
            end = file.start_record + file.record_count
            for index, raw in enumerate(self.registry.records(path)):
                if index < file.start_record:
                    continue
                if index >= end:
                    break
                source[index] = raw
        except Exception:
            return VerificationOutcome(
                EvidenceIntegrityStatus.PARSE_ERROR.value, [], size, mtime_ns, bounded=True,
                source_state="unreadable",
            )
        changes: list[tuple[str, str, str | None]] = []
        observed: list[str] = []
        for row in owned:
            if row.record_ordinal not in source:
                status = EvidenceIntegrityStatus.MISSING.value
            else:
                status = self._fingerprint_status(row, source[row.record_ordinal])
            observed.append(status)
            changes.append((row.evidence_version_id, status, None))
        return VerificationOutcome(
            worst_integrity_status(observed) or EvidenceIntegrityStatus.UNVERIFIABLE.value,
            changes, size, mtime_ns, bounded=True,
        )

    @staticmethod
    def _fingerprint_status(row: Any, raw: dict[str, Any]) -> str:
        """Fingerprint one current record and compare against the immutable hash."""
        if row.content_hash is None:
            return EvidenceIntegrityStatus.UNVERIFIABLE.value
        bounded = sanitize_record(raw)
        fingerprint = None if bounded.truncated else content_fingerprint(bounded.value)
        if fingerprint is None:
            return EvidenceIntegrityStatus.UNVERIFIABLE.value
        if fingerprint == row.content_hash:
            return EvidenceIntegrityStatus.VERIFIED.value
        return EvidenceIntegrityStatus.CHANGED.value

    # ------------------------------------------------------------ persistence

    def persist(
        self,
        file: ResultFile,
        path: Path,
        dataset: ManagedDataset,
        outcome: VerificationOutcome,
    ) -> None:
        """Persist ONE authoritative dataset observation (marker + per-version
        updates + source metadata) in a single transaction."""
        self.evidence_repository.observe_dataset(
            file.id, task_id=file.task_id, dataset_type=file.dataset_type,
            status=outcome.status,
            source_locator=str(file.path),
            source_size=outcome.source_size,
            source_mtime_ns=outcome.source_mtime_ns,
            updates=outcome.changes,
        )
