"""EvidenceReadService: the ONLY historical read for managed datasets (N09-RF).

Every projection a managed ResultFile serves - preview, pagination, search,
export, Analysis input - is produced here from EvidenceVersion snapshots.
This service NEVER opens the raw source file (verification is
EvidenceVerificationService's job and never feeds history) and NEVER falls
back to raw content:

- an owned ordinal WITHOUT an EvidenceVersion row projects an empty
  integrity record (content null, raw {}, no fabricated provenance) and the
  dataset state degrades to unverifiable - fail closed, never raw B;
- a corrupt snapshot JSON projects the empty integrity record as well;
- a repository failure raises EvidenceUnavailable - the caller fails closed
  (safe error surfaced by the API), it never degrades to the legacy read.

The dataset-level state surfaced here is a READ-ONLY view (marker-first,
worst-observation fallback): persistence belongs to the capture and
verification services.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator

from .evidence import (
    EvidenceIntegrityStatus,
    EvidenceReference,
    EvidenceUnavailable,
    EvidenceVersion,
    snapshot_projection,
)
from .evidence_repository import CaptureManifestValidation, SQLiteEvidenceRepository, validate_capture_manifest, worst_integrity_status
from .result import ResultFile


@dataclass(frozen=True)
class ManagedRead:
    """One managed dataset historical read."""

    records: list[tuple[int, dict[str, Any], dict[str, Any], EvidenceReference | None]]
    total: int
    status: str
    # None when metadata is complete; a safe error code when the dataset
    # state could not be fully established (never a raw fallback).
    error_code: str | None = None
    # True when an owned ordinal had NO EvidenceVersion row (or a corrupt
    # snapshot): the dataset state must degrade to unverifiable, persisted
    # by the orchestrating facade (this service never writes).
    structural_issue: bool = False


class EvidenceReadService:
    def __init__(self, evidence_repository: SQLiteEvidenceRepository):
        self.evidence_repository = evidence_repository

    def read(
        self,
        file: ResultFile,
        adapter: Any,
        wanted: str = "",
        dataset: Any | None = None,
        *,
        version_ids: set[str] | None = None,
        validation: CaptureManifestValidation | None = None,
    ) -> ManagedRead:
        """Historical projection of one managed dataset (never raw).

        ``dataset`` may be supplied by a caller that already loaded (and
        possibly observation-refreshed) the state; otherwise it is loaded
        here.  A repository failure raises EvidenceUnavailable - fail
        closed, never the legacy raw read.

        Selection limits projection, never full dataset validation. A supplied
        validation must belong to this exact dataset, without an intervening reload.
        """
        if dataset is None:
            try:
                dataset = self.evidence_repository.get_managed_dataset(file.id)
            except Exception as exc:
                # Fail closed: a broken evidence repository must never make a
                # managed dataset degrade to the legacy raw read.
                raise EvidenceUnavailable("managed evidence repository is unavailable") from exc
        records: list[tuple[int, dict[str, Any], dict[str, Any], EvidenceReference | None]] = []
        validation = validation or validate_capture_manifest(file, dataset)
        observed: list[str] = []
        structural_issue = False
        start = file.start_record
        end = file.start_record + file.record_count
        if validation.error_code == "EVIDENCE_METADATA_CORRUPT":
            # A corrupt count is not permission to allocate millions of
            # placeholders; retain proved history plus a bounded gap record.
            end = min(end, start + len(dataset.versions) + 1)
        wanted_text = wanted.casefold().strip()
        for ordinal in range(start, end):
            row = dataset.versions.get(ordinal)
            selected = version_ids is None or (row is not None and row.evidence_version_id in version_ids)
            if row is None or ordinal in validation.unsafe_ordinals:
                # Fail closed: no raw-source fallback for a managed dataset
                # with a missing capture row.
                structural_issue = True
                observed.append(EvidenceIntegrityStatus.UNVERIFIABLE.value)
                if not selected:
                    continue
                normalized = self._empty_projection(file, adapter)
                if wanted_text and not self._matches(normalized, wanted_text):
                    continue
                records.append((ordinal, normalized, {}, None))
                continue
            if not selected and ordinal not in validation.projection_required_ordinals:
                continue
            snapshot = row.snapshot()
            if not isinstance(snapshot, dict) or not snapshot:
                # Corrupt snapshot JSON: fail closed, never raw content.
                structural_issue = True
                observed.append(EvidenceIntegrityStatus.UNVERIFIABLE.value)
                if not selected:
                    continue
                normalized = self._empty_projection(file, adapter)
                if wanted_text and not self._matches(normalized, wanted_text):
                    continue
                records.append((ordinal, normalized, {}, None))
                continue
            try:
                normalized, raw = snapshot_projection(adapter, file.dataset_type, snapshot)
            except Exception:
                # A syntactically valid but structurally malformed snapshot
                # is still corrupted evidence. It must project no current
                # raw content and must not leave a verified response behind.
                structural_issue = True
                observed.append(EvidenceIntegrityStatus.UNVERIFIABLE.value)
                if not selected:
                    continue
                normalized = self._empty_projection(file, adapter)
                if wanted_text and not self._matches(normalized, wanted_text):
                    continue
                records.append((ordinal, normalized, {}, None))
                continue
            if not selected:
                continue
            current = dataset.verifications.get(row.evidence_version_id)
            status = current.integrity_status if current else row.integrity_status
            if validation.force_unverifiable and status == EvidenceIntegrityStatus.VERIFIED.value:
                status = EvidenceIntegrityStatus.UNVERIFIABLE.value
            observed.append(status)
            evidence = EvidenceReference(
                evidence_id=row.evidence_id,
                evidence_version_id=row.evidence_version_id,
                integrity_status=status,
                logical_identity=row.logical_identity,
                provenance=row.provenance(),
            )
            if wanted_text and not self._matches(normalized, wanted_text):
                continue
            records.append((ordinal, normalized, raw, evidence))
        status, error_code = self._dataset_state(dataset, observed, structural_issue)
        if validation.error_code:
            status, error_code = EvidenceIntegrityStatus.UNVERIFIABLE.value, validation.error_code
        elif validation.force_unverifiable and status == EvidenceIntegrityStatus.VERIFIED.value:
            status = EvidenceIntegrityStatus.UNVERIFIABLE.value
        return ManagedRead(
            records=records, total=len(records), status=status,
            error_code=error_code, structural_issue=structural_issue,
        )

    @staticmethod
    def _dataset_state(
        dataset: Any, observed: list[str], structural_issue: bool = False
    ) -> tuple[str, str | None]:
        """Marker-first read-only dataset state; metadata gaps surface honestly."""
        if dataset.marker is not None:
            marker_status = dataset.marker["status"]
            marker_error = dataset.marker.get("error_code")
            if marker_error is not None:
                return marker_status, marker_error
            if structural_issue or dataset.manifest is None:
                # The marker normally answers dataset status, but cannot
                # override a missing/corrupt owned snapshot or manifest. Keep
                # a stronger non-verified state such as missing/parse_error;
                # only an optimistic verified marker is downgraded here.
                if marker_status == EvidenceIntegrityStatus.VERIFIED.value:
                    marker_status = EvidenceIntegrityStatus.UNVERIFIABLE.value
                return marker_status, "EVIDENCE_METADATA_MISSING"
            return marker_status, None
        if dataset.versions:
            worst = worst_integrity_status(observed) or EvidenceIntegrityStatus.UNVERIFIABLE.value
            if worst == EvidenceIntegrityStatus.VERIFIED.value:
                worst = EvidenceIntegrityStatus.UNVERIFIABLE.value
            return worst, "EVIDENCE_METADATA_MISSING"
        if dataset.manifest is not None:
            # A marker is required even for a failed capture; without it the
            # dataset metadata is corrupt rather than a normal empty result.
            return EvidenceIntegrityStatus.UNVERIFIABLE.value, "EVIDENCE_METADATA_MISSING"
        return EvidenceIntegrityStatus.UNVERIFIABLE.value, "EVIDENCE_METADATA_MISSING"

    @staticmethod
    def _empty_projection(file: ResultFile, adapter: Any) -> dict[str, Any]:
        """Safe empty integrity record for a managed ordinal whose
        EvidenceVersion is missing/corrupt: the raw current source is NEVER
        projected as historical content."""
        return {
            "id": None,
            "platform": adapter.definition.id,
            "dataset": file.dataset_type,
            "title": None,
            "content": None,
            "author": None,
            "timestamp": None,
            "metrics": {},
            "source_url": None,
            "raw_sanitized": {},
        }

    @staticmethod
    def _matches(normalized: dict[str, Any], wanted: str) -> bool:
        return wanted in " ".join(
            str(normalized.get(key, "")) for key in ("title", "content", "author")
        ).casefold()
