"""ResultService facade (N09-RF).

The Result Center's API-facing orchestration.  All heavy responsibilities
moved to dedicated components; this class only does lookup, mode dispatch
and API-friendly orchestration:

- ResultDiscoveryService: result-file discovery + ownership + ResultFile
  metadata.
- RecordReaderRegistry: the ONE physical format reading layer.
- EvidenceCaptureService: managed ResultFile -> EvidenceVersion snapshots.
- EvidenceReadService: the ONLY historical read for managed datasets.
- EvidenceVerificationService: current source -> observation only.
- LegacyResultReader: pre-N09 legacy reads only.
- EvidenceRepository / SchemaManager: persistence + schema authority.

Mode dispatch is the single invariant switch:

    legacy  -> LegacyResultReader
    managed -> EvidenceReadService
    else    -> fail closed (EvidenceMetadataMissing)

There is NO marker-inference, NO "try Evidence except -> legacy" and NO
"repository exception -> legacy raw read": a managed dataset with broken
metadata stays managed + corrupt/unavailable/unverifiable, never legacy.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from uuid import uuid4

from .evidence import (
    CurrentSourceObservation,
    EvidenceIntegrityStatus,
    EvidenceMetadataCorrupt,
    EvidenceMetadataMissing,
    EvidenceReference,
    EvidenceUnavailable,
)
from .evidence_capture import EvidenceCaptureService
from .evidence_read import EvidenceReadService, ManagedRead
from .evidence_repository import (
    ManagedDataset,
    SQLiteEvidenceRepository,
    validate_capture_manifest,
)
from .evidence_verify import EvidenceVerificationService, VerificationOutcome
from .legacy_reader import LegacyResultReader
from .locator_policy import LocatorPersistencePolicy
from .redactor import redact_text
from .safe_serializer import project
from .path_safety import (
    PathSafetyError,
    assert_contained_without_reparse,
    ensure_directory,
    ensure_file_target,
)
from .platforms import get_platform_adapter
from .record_readers import RecordReaderRegistry
from .result import (
    EVIDENCE_MODE_LEGACY,
    EVIDENCE_MODE_MANAGED,
    ResultDiscoveryError,
    ResultExportError,
    ResultFile,
    ResultFileMissingError,
    ResultParseError,
    ResultRecord,
    ResultStatus,
    TaskResult,
)
from .result_discovery import FileState, ResultDiscoveryService
from .result_repository import SQLiteResultRepository
from .task import CrawlerTask, TaskStatus, utc_now
from .task_repository import TaskRepository


class ResultService:
    SUPPORTED_FORMATS = {"jsonl", "json", "csv", "excel"}

    def __init__(
        self,
        repository: SQLiteResultRepository,
        task_repository: TaskRepository,
        engine_root: Path,
        data_root: Path,
        folder_opener: Callable[[Path], None] | None = None,
        result_root: Path | None = None,
        evidence_repository: SQLiteEvidenceRepository | None = None,
    ):
        self.repository = repository
        self.task_repository = task_repository
        self.engine_root = Path(os.path.abspath(engine_root))
        self.registry = RecordReaderRegistry()
        self.discovery = ResultDiscoveryService(
            self.registry, result_root or self.engine_root / "data", data_root
        )
        self.evidence_repository = evidence_repository or SQLiteEvidenceRepository(
            getattr(task_repository, "path", Path(self.data_root) / "app.db")
        )
        self.capture_service = EvidenceCaptureService(self.evidence_repository, self.registry)
        self.read_service = EvidenceReadService(self.evidence_repository)
        self.verification_service = EvidenceVerificationService(self.evidence_repository, self.registry)
        self.legacy_reader = LegacyResultReader(self.registry)
        self._captures: dict[str, dict[Path, FileState] | Exception] = {}
        self._folder_opener = folder_opener or self._default_folder_opener

    @property
    def data_root(self) -> Path:
        return self.discovery.data_root

    @data_root.setter
    def data_root(self, path: Path) -> None:
        self.discovery.add_data_root(path)

    @property
    def result_root(self) -> Path:
        return self.discovery.result_root

    @result_root.setter
    def result_root(self, path: Path) -> None:
        self.discovery.result_root = Path(os.path.abspath(path))
        self.discovery.add_result_root(path)

    @property
    def data_roots(self) -> set[Path]:
        return self.discovery.data_roots

    @data_roots.setter
    def data_roots(self, paths: set[Path]) -> None:
        self.discovery.data_roots = {Path(os.path.abspath(path)) for path in paths}

    @property
    def result_roots(self) -> set[Path]:
        return self.discovery.result_roots

    @result_roots.setter
    def result_roots(self, paths: set[Path]) -> None:
        self.discovery.result_roots = {Path(os.path.abspath(path)) for path in paths}

    def add_data_root(self, path: Path) -> None:
        self.discovery.add_data_root(path)

    def add_result_root(self, path: Path) -> None:
        self.discovery.add_result_root(path)

    # ------------------------------------------------------------ discovery

    def begin_capture(self, task: CrawlerTask) -> None:
        try:
            self._captures[task.id] = self.discovery.snapshot(task)
        except Exception as exc:
            self._captures[task.id] = exc

    def finish_capture(self, task: CrawlerTask) -> TaskResult:
        before = self._captures.pop(task.id, ResultDiscoveryError("start snapshot is missing"))
        try:
            if isinstance(before, Exception):
                raise before
            after = self.discovery.snapshot(task)
            result_id = f"result_{uuid4().hex}"
            files: list[ResultFile] = []
            for path, state in after.items():
                previous = before.get(path)
                if previous and (previous.size, previous.modified_ns) == (state.size, state.modified_ns):
                    continue
                start = previous.record_count if previous else 0
                count = max(0, state.record_count - start)
                parse_errors = max(0, state.parse_errors - (previous.parse_errors if previous else 0))
                if path.suffix.lower() != ".xlsx" and count == 0 and parse_errors == 0:
                    continue
                files.append(
                    ResultFile(
                        id=f"dataset_{uuid4().hex}",
                        result_id=result_id,
                        task_id=task.id,
                        dataset_type=state.dataset_type,
                        format=self.discovery.format_of(path),
                        path=path,
                        size=state.size,
                        modified_at=datetime.fromtimestamp(path.stat().st_mtime, timezone.utc),
                        start_record=start,
                        record_count=count,
                        parse_errors=parse_errors,
                        # N09+ ResultFiles are managed from creation - even
                        # capture failure / unsupported formats stay managed.
                        evidence_mode=EVIDENCE_MODE_MANAGED,
                    )
                )
            status = ResultStatus.EMPTY
            if files:
                status = ResultStatus.AVAILABLE if task.status == TaskStatus.COMPLETED else ResultStatus.PARTIAL
            result = TaskResult(
                result_id, task.id, task.platform, task.crawler_type, task.status.value, status, utc_now(), files=files
            )
            self.repository.save(result)
            try:
                self.capture_service.capture(task, files, self._indexed_path)
            except Exception:
                # Evidence failure must never degrade the Result Center result.
                pass
            return result
        except Exception as exc:
            result = TaskResult(
                f"result_{uuid4().hex}", task.id, task.platform, task.crawler_type,
                task.status.value, ResultStatus.DISCOVERY_FAILED, utc_now(), redact_text(str(exc)),
            )
            self.repository.save(result)
            return result

    # ---------------------------------------------------------------- reads

    def list_results(self) -> list[TaskResult]:
        return [self._verify(result) for result in self.repository.list_all()]

    def get_task_result(self, task_id: str) -> TaskResult:
        self.task_repository.get(task_id)
        return self._verify(self.repository.get_for_task(task_id))

    def _verify(self, result: TaskResult) -> TaskResult:
        missing_files: list[ResultFile] = []
        for file in result.files:
            try:
                valid = self._indexed_path(file).is_file()
            except ResultFileMissingError:
                valid = False
            if not valid:
                missing_files.append(file)
        if missing_files:
            self.repository.mark_missing(result.task_id)
            result.status = ResultStatus.MISSING
            for file in missing_files:
                if file.evidence_mode != EVIDENCE_MODE_MANAGED:
                    # Legacy files never touch the Evidence layer (no marker
                    # writes that would fake a managed classification).
                    continue
                if LocatorPersistencePolicy.blocked(file.path):
                    continue
                try:
                    # Authoritative dataset observation: marker missing,
                    # every version of THIS result file missing (dataset_id
                    # scoped), no source metadata to record.
                    self.evidence_repository.observe_dataset(
                        file.id, task_id=result.task_id, dataset_type=file.dataset_type,
                        status=EvidenceIntegrityStatus.MISSING.value,
                        source_locator=str(file.path),
                        truncate_after=-1,
                    )
                except Exception:
                    pass
        return result

    def get_records(
        self, task_id: str, dataset_id: str, offset: int = 0, limit: int = 50, query: str = ""
    ) -> tuple[list[ResultRecord], int]:
        """Unified historical read with ONE mode dispatch (never raw fallback
        for managed datasets)."""
        records, total, _, _ = self.get_records_page(task_id, dataset_id, offset, limit, query)
        return records, total

    def get_records_page(
        self, task_id: str, dataset_id: str, offset: int = 0, limit: int = 50, query: str = "",
        *, version_ids: set[str] | None = None,
    ) -> tuple[list[ResultRecord], int, str | None, str | None]:
        """Historical read + explicit evidence status/errorCode for the API.

        Managed corruption is surfaced honestly (evidenceStatus + errorCode),
        never as a silent raw fallback.
        """
        file = self.repository.get_file(task_id, dataset_id)
        task = self.task_repository.get(task_id)
        adapter = get_platform_adapter(task.platform)
        wanted = query.casefold().strip()
        records: list[ResultRecord] = []
        total = 0
        status: str | None = None
        error_code: str | None = None
        if file.evidence_mode == EVIDENCE_MODE_LEGACY:
            status = EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value
            for _, normalized, raw, evidence in self._dispatch(task, file, adapter, wanted):
                if offset <= total < offset + limit:
                    records.append(ResultRecord(normalized, raw, evidence))
                total += 1
            return records, total, status, error_code
        if file.evidence_mode != EVIDENCE_MODE_MANAGED:
            raise EvidenceMetadataMissing(
                f"result file {file.id} has no valid evidence_mode classification"
            )
        read = self._managed_read(task, file, adapter, wanted, version_ids=version_ids)
        status = read.status
        error_code = read.error_code
        for _, normalized, raw, evidence in read.records:
            if offset <= total < offset + limit:
                records.append(ResultRecord(normalized, raw, evidence))
            total += 1
        return records, total, status, error_code

    def _dispatch(
        self,
        task: CrawlerTask,
        file: ResultFile,
        adapter: Any,
        wanted: str = "",
    ) -> Iterator[tuple[int, dict[str, Any], dict[str, Any], EvidenceReference | None]]:
        """THE mode dispatch: evidence_mode is the single authority."""
        if file.evidence_mode == EVIDENCE_MODE_LEGACY:
            path = self._indexed_path(file)
            for ordinal, normalized, raw, _ in self.legacy_reader.projections(path, file, adapter):
                if wanted and not self._matches(normalized, wanted):
                    continue
                yield ordinal, normalized, raw, None
            return
        if file.evidence_mode == EVIDENCE_MODE_MANAGED:
            read = self._managed_read(task, file, adapter, wanted)
            for ordinal, normalized, raw, evidence in read.records:
                yield ordinal, normalized, raw, evidence
            return
        # Fail closed: a corrupt/unknown mode can never silently fall back
        # to the raw source.
        raise EvidenceMetadataMissing(
            f"result file {file.id} has no valid evidence_mode classification"
        )

    def _managed_read(
        self,
        task: CrawlerTask,
        file: ResultFile,
        adapter: Any,
        wanted: str = "",
        *, version_ids: set[str] | None = None,
    ) -> ManagedRead:
        """Managed read: refresh current observations (bounded), then project
        history from EvidenceReadService ONLY."""
        dataset = self._load_managed(file)
        validation = validate_capture_manifest(file, dataset)
        if not dataset.versions and validation.error_code not in {
            "EVIDENCE_METADATA_CORRUPT", "EVIDENCE_LOCATOR_UNSAFE",
            "EVIDENCE_MIGRATION_AMBIGUOUS",
        }:
            # With no history, preserve the existing ownership and unsupported
            # format errors; a metadata failure cannot admit an outside path.
            self._indexed_path(file)
            if file.format == "excel":
                raise ResultParseError("Excel preview is unavailable in this build")
        if validation.error_code or validation.force_unverifiable:
            # Damaged metadata must not be refreshed into optimistic verified
            # observations. Historical projection proves each row separately.
            read = self.read_service.read(file, adapter, wanted, dataset=dataset,
                                          version_ids=version_ids, validation=validation)
            if validation.error_code == "EVIDENCE_METADATA_CORRUPT":
                try:
                    self.evidence_repository.observe_dataset(
                        file.id, task_id=file.task_id, dataset_type=file.dataset_type,
                        status=EvidenceIntegrityStatus.UNVERIFIABLE.value,
                        source_locator=str(file.path),
                    )
                except Exception:
                    pass
            return read
        path: Path | None
        try:
            path = self._indexed_path(file)
        except ResultFileMissingError:
            path = None
        dataset = self._refresh_observations(file, path, dataset)
        read = self.read_service.read(
            file, adapter, wanted, dataset=dataset, version_ids=version_ids
        )
        if read.structural_issue:
            # A managed dataset with a missing/corrupt capture row must
            # degrade its PERSISTED state to unverifiable (best-effort: the
            # read itself already failed closed in memory).
            try:
                state, size, mtime_ns = self.verification_service.stat_source(path) if path else ("missing", None, None)
                if state != "missing":
                    self.evidence_repository.observe_dataset(
                        file.id, task_id=file.task_id, dataset_type=file.dataset_type,
                        status=EvidenceIntegrityStatus.UNVERIFIABLE.value,
                        source_locator=str(file.path),
                        source_size=size, source_mtime_ns=mtime_ns,
                    )
            except Exception:
                pass
        return read

    def _load_managed(self, file: ResultFile) -> ManagedDataset:
        """Fail closed: repository failure surfaces EvidenceUnavailable, never raw."""
        try:
            return self.evidence_repository.get_managed_dataset(file.id)
        except EvidenceUnavailable:
            raise
        except Exception as exc:
            raise EvidenceUnavailable("managed evidence repository is unavailable") from exc

    def _refresh_observations(
        self, file: ResultFile, path: Path | None, dataset: ManagedDataset
    ) -> ManagedDataset:
        """Bounded current-source observation refresh before a managed read.

        Source metadata is only a freshness hint, never verification proof.
        Every managed read therefore performs BOUNDED content verification
        (byte spans for JSONL - never a tail scan).  All persistence here is
        best-effort: the read itself always proceeds with snapshot content
        and honest in-memory statuses.
        """
        if path is None:
            try:
                self.evidence_repository.observe_dataset(
                    file.id, task_id=file.task_id, dataset_type=file.dataset_type,
                    status=EvidenceIntegrityStatus.MISSING.value,
                    source_locator=str(file.path),
                    truncate_after=-1,
                )
                return self._load_managed(file)
            except Exception:
                return self._override_statuses(dataset, file, EvidenceIntegrityStatus.MISSING.value)
        state, size, mtime_ns = self.verification_service.stat_source(path)
        if state == "missing":
            try:
                self.evidence_repository.observe_dataset(
                    file.id, task_id=file.task_id, dataset_type=file.dataset_type,
                    status=EvidenceIntegrityStatus.MISSING.value,
                    source_locator=str(file.path),
                    truncate_after=-1,
                )
                return self._load_managed(file)
            except Exception:
                return self._override_statuses(dataset, file, EvidenceIntegrityStatus.MISSING.value)
        if state == "unreadable":
            return self._override_statuses(dataset, file, EvidenceIntegrityStatus.UNVERIFIABLE.value)
        try:
            outcome = self.verification_service.verify(file, path, dataset)
        except Exception:
            # Verification itself failed: the stored state can no longer be
            # trusted as current - degrade honestly, never claim verified.
            return self._override_statuses(
                dataset, file, EvidenceIntegrityStatus.VERIFICATION_REQUIRED.value
            )
        try:
            self.verification_service.persist(file, path, dataset, outcome)
            return self._load_managed(file)
        except Exception:
            # Keep known observations in memory, but require verification again
            # when this observation batch could not be durably refreshed.
            return self._apply_outcome(dataset, file, outcome)

    @staticmethod
    def _override_statuses(dataset: ManagedDataset, file: ResultFile, status: str) -> ManagedDataset:
        """In-memory observation override for the task-owned rows only.

        ``EvidenceReadService`` uses the marker as the dataset-level status
        authority.  When the persistence path itself is unavailable, leaving
        an old ``verified`` marker in place would make the API claim verified
        despite these in-memory rows being downgraded.  Mirror the temporary
        observation into a copied marker so this request remains fail-closed.
        A migration-ambiguity marker is deliberately stronger: only a fresh
        capture may replace its error state.
        """
        start = file.start_record
        end = file.start_record + file.record_count
        verifications = dict(dataset.verifications)
        for ordinal in range(start, end):
            row = dataset.versions.get(ordinal)
            if row is None or row.dataset_id != file.id:
                continue
            existing = dataset.verifications.get(row.evidence_version_id)
            verifications[row.evidence_version_id] = CurrentSourceObservation(
                evidence_version_id=row.evidence_version_id,
                integrity_status=status,
                last_verified_at=existing.last_verified_at if existing else utc_now(),
            )
        return ManagedDataset(
            dataset.manifest,
            ResultService._marker_with_observation_status(dataset.marker, status),
            dataset.versions,
            verifications,
            dataset.version_rows,
        )

    @staticmethod
    def _apply_outcome(
        dataset: ManagedDataset, file: ResultFile, outcome: VerificationOutcome
    ) -> ManagedDataset:
        changes = {version_id: (status, error) for version_id, status, error in outcome.changes}
        verifications = dict(dataset.verifications)
        required = EvidenceIntegrityStatus.VERIFICATION_REQUIRED.value
        observed_at = utc_now()
        start = file.start_record
        end = file.start_record + file.record_count
        for ordinal in range(start, end):
            row = dataset.versions.get(ordinal)
            if row is None or row.dataset_id != file.id:
                continue
            status, error = changes.get(row.evidence_version_id, (required, None))
            if status == EvidenceIntegrityStatus.VERIFIED.value:
                status = required
            verifications[row.evidence_version_id] = CurrentSourceObservation(
                evidence_version_id=row.evidence_version_id,
                integrity_status=status,
                last_verified_at=observed_at,
                verification_error=error,
            )
        return ManagedDataset(
            dataset.manifest,
            ResultService._marker_with_observation_status(dataset.marker, required),
            dataset.versions,
            verifications,
            dataset.version_rows,
        )

    @staticmethod
    def _marker_with_observation_status(marker: dict | None, status: str) -> dict | None:
        """Return a request-local marker that cannot overstate integrity."""
        if marker is None:
            return None
        if marker.get("error_code") == "EVIDENCE_MIGRATION_AMBIGUOUS":
            return dict(marker)
        return {**marker, "status": status, "error_code": None}

    @staticmethod
    def _matches(normalized: dict[str, Any], wanted: str) -> bool:
        return wanted in " ".join(
            str(normalized.get(key, "")) for key in ("title", "content", "author")
        ).casefold()

    # ---------------------------------------------------------------- summary

    def evidence_dataset_summary(self, task_id: str, file: ResultFile) -> tuple[str, int]:
        """Dataset-level integrity status plus version count for API projection.

        Managed datasets: a summary is never stale-verified.  Source metadata
        is only a freshness hint, so every managed summary runs BOUNDED
        content verification - byte spans for JSONL (never a scan of the
        whole shared daily file), conservative owned-range re-read for
        JSON/CSV, verification_required when no bounded verification is
        possible.  A missing file reports missing without any scan;
        unavailable metadata degrades conservatively.  Legacy datasets are
        honestly legacy_unverifiable.
        """
        if file.evidence_mode == EVIDENCE_MODE_LEGACY:
            return EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value, 0
        if file.evidence_mode != EVIDENCE_MODE_MANAGED:
            raise EvidenceMetadataMissing(
                f"result file {file.id} has no valid evidence_mode classification"
            )
        try:
            count = self.evidence_repository.count_versions(file.id)
            dataset = self._load_managed(file)
        except EvidenceUnavailable:
            raise
        except Exception as exc:
            raise EvidenceUnavailable("managed evidence repository is unavailable") from exc
        marker = dataset.marker
        validation = validate_capture_manifest(file, dataset)
        if validation.error_code == "EVIDENCE_METADATA_CORRUPT":
            try:
                self.evidence_repository.observe_dataset(
                    file.id, task_id=task_id, dataset_type=file.dataset_type,
                    status=EvidenceIntegrityStatus.UNVERIFIABLE.value,
                    source_locator=str(file.path),
                )
            except Exception:
                pass
            raise EvidenceMetadataCorrupt("managed capture metadata is inconsistent")
        if validation.error_code == "EVIDENCE_LOCATOR_UNSAFE":
            return EvidenceIntegrityStatus.UNVERIFIABLE.value, count
        # Quarantined migration history is a specific, stronger state than a
        # missing live manifest. It remains visible until a successful fresh
        # capture creates a concrete ResultFile-scoped replacement.
        if marker and marker.get("error_code") == "EVIDENCE_MIGRATION_AMBIGUOUS":
            return marker["status"], count
        if validation.error_code:
            raise EvidenceMetadataMissing("managed evidence marker or capture manifest is missing")
        if validation.force_unverifiable:
            status = marker["status"]
            return (status if status != EvidenceIntegrityStatus.VERIFIED.value else EvidenceIntegrityStatus.UNVERIFIABLE.value), count
        owned = dataset.versions
        try:
            path = self._indexed_path(file)
        except ResultFileMissingError:
            path = None
        if path is None:
            try:
                self.evidence_repository.observe_dataset(
                    file.id, task_id=task_id, dataset_type=file.dataset_type,
                    status=EvidenceIntegrityStatus.MISSING.value,
                    source_locator=str(file.path),
                    truncate_after=-1,
                )
            except Exception:
                pass
            return EvidenceIntegrityStatus.MISSING.value, count
        state, size, mtime_ns = self.verification_service.stat_source(path)
        if state == "missing":
            try:
                self.evidence_repository.observe_dataset(
                    file.id, task_id=task_id, dataset_type=file.dataset_type,
                    status=EvidenceIntegrityStatus.MISSING.value,
                    source_locator=str(file.path),
                    truncate_after=-1,
                )
            except Exception:
                pass
            return EvidenceIntegrityStatus.MISSING.value, count
        if state == "unreadable":
            # Metadata unavailable: conservatively unverifiable, no scan.
            return EvidenceIntegrityStatus.UNVERIFIABLE.value, count
        if not owned:
            # Nothing captured to verify.  A non-verified failure marker
            # remains authoritative, but an old "verified" marker has no
            # content proof for this summary and must degrade.
            status = (
                marker["status"]
                if marker is not None and marker["status"] != EvidenceIntegrityStatus.VERIFIED.value
                else EvidenceIntegrityStatus.VERIFICATION_REQUIRED.value
            )
            return status, count
        try:
            outcome = self.verification_service.verify(file, path, dataset)
            self.verification_service.persist(file, path, dataset, outcome)
        except Exception:
            return EvidenceIntegrityStatus.VERIFICATION_REQUIRED.value, count
        # Read the persisted marker rather than trusting the transient
        # outcome: an ambiguous v15 migration intentionally remains
        # ``unverifiable`` until a successful fresh capture replaces it.
        return self.evidence_repository.dataset_status(file.id)

    # ---------------------------------------------------------------- export

    def export(self, task_id: str, dataset_id: str, output_format: str) -> tuple[Path, int]:
        if output_format not in {"json", "jsonl", "csv"}:
            raise ResultExportError("export format must be json, jsonl, or csv")
        file = self.repository.get_file(task_id, dataset_id)
        task = self.task_repository.get(task_id)
        temporary: Path | None = None
        task_root: Path | None = None
        try:
            task_root = self.discovery.task_root(task)
            directory = ensure_directory(task_root, task.output_directory / "exports", create=True)
            if not directory.is_relative_to(task_root):
                raise ResultExportError("export directory is outside the product task directory")
            target = directory / f"{task.platform}_{file.dataset_type}_{uuid4().hex[:8]}.{output_format}"
            temporary = target.with_suffix(target.suffix + ".tmp")
            ensure_file_target(task_root, temporary)

            def export_values() -> Iterator[dict[str, Any]]:
                """Managed export writes snapshot content (EvidenceReadService,
                never the mutated current source); legacy export reads source
                records through LegacyResultReader."""
                adapter = get_platform_adapter(task.platform)
                if file.evidence_mode == EVIDENCE_MODE_MANAGED:
                    for _, _, raw, _ in self._dispatch(task, file, adapter, ""):
                        yield raw
                elif file.evidence_mode == EVIDENCE_MODE_LEGACY:
                    path = self._indexed_path(file)
                    yield from self.legacy_reader.raws(path, file)
                else:
                    raise EvidenceMetadataMissing(
                        f"result file {file.id} has no valid evidence_mode classification"
                    )

            fieldnames = None
            if output_format == "csv":
                fieldnames = list(dict.fromkeys(
                    key for record in export_values() for key in record
                ))
            ensure_file_target(task_root, temporary)
            count = self._write_export(
                temporary, export_values(), output_format, fieldnames
            )
            ensure_file_target(task_root, temporary)
            ensure_directory(task_root, directory)
            ensure_file_target(task_root, target)
            temporary.replace(target)
            ensure_file_target(task_root, target)
            return target, count
        except (ResultFileMissingError, ResultParseError, ResultExportError, EvidenceUnavailable, EvidenceMetadataMissing):
            raise
        except PathSafetyError as exc:
            raise ResultExportError(str(exc)) from exc
        except Exception as exc:
            raise ResultExportError(str(exc)) from exc
        finally:
            if temporary and task_root:
                try:
                    safe_temporary = ensure_file_target(task_root, temporary)
                    if safe_temporary.is_file():
                        safe_temporary.unlink()
                except (OSError, PathSafetyError):
                    pass

    @staticmethod
    def _write_export(
        path: Path,
        values: Iterator[dict[str, Any]],
        output_format: str,
        fieldnames: list[str] | None = None,
    ) -> int:
        import csv
        import json

        count = 0
        with path.open("w", encoding="utf-8-sig" if output_format == "csv" else "utf-8", newline="") as file:
            if output_format == "json":
                file.write("[")
                for value in values:
                    file.write(("," if count else "") + json.dumps(value, ensure_ascii=False))
                    count += 1
                file.write("]")
            elif output_format == "jsonl":
                for value in values:
                    file.write(json.dumps(value, ensure_ascii=False) + "\n")
                    count += 1
            elif fieldnames is not None:
                def csv_cell(item: Any) -> Any:
                    if isinstance(item, (dict, list)):
                        item = json.dumps(item, ensure_ascii=False)
                    if isinstance(item, str) and item.startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
                        return "'" + item
                    return item

                writer = csv.DictWriter(file, fieldnames=fieldnames)
                csv.writer(file).writerow(csv_cell(key) for key in fieldnames)
                for value in values:
                    writer.writerow({key: csv_cell(item) for key, item in value.items()})
                    count += 1
        return count

    def open_result_folder(self, task_id: str) -> Path:
        result = self.get_task_result(task_id)
        if not result.files:
            raise ResultFileMissingError("task has no result files")
        file = self._indexed_path(result.files[0])
        directory = file.parent
        self._folder_opener(directory)
        return directory

    # ------------------------------------------------------------ path layer

    def _indexed_path(self, file: ResultFile) -> Path:
        try:
            task = self.task_repository.get(file.task_id)
            adapter = get_platform_adapter(task.platform)
            for root in self.result_roots:
                try:
                    directory = assert_contained_without_reparse(
                        root, root / adapter.result_directory(file.format)
                    )
                    if file.format != "excel":
                        directory = assert_contained_without_reparse(
                            root, directory / file.format
                        )
                    path = LocatorPersistencePolicy.resolve(file.path, directory)
                except PathSafetyError:
                    continue
                if path.is_file():
                    return path
            try:
                task_root = self.discovery.task_root(task)
                output_root = ensure_directory(
                    task_root, task.output_directory / "engine-output"
                )
                path = LocatorPersistencePolicy.resolve(file.path, output_root)
                if path.name == "records.jsonl" and path.parent == output_root and path.is_file():
                    return path
            except (PathSafetyError, ResultExportError):
                pass
        except (OSError, TypeError, ValueError) as exc:
            raise ResultFileMissingError("Indexed result path is invalid.") from exc
        self.repository.mark_missing(file.task_id)
        raise ResultFileMissingError("Indexed result file is outside a trusted result directory.")

    @staticmethod
    def _default_folder_opener(path: Path) -> None:
        if not hasattr(os, "startfile"):
            raise ResultExportError("opening folders is only supported on Windows")
        os.startfile(path)  # type: ignore[attr-defined]

    @classmethod
    def _sanitize(cls, value: Any, key: str = "") -> Any:
        """Single SafeSerializer boundary for legacy preview/export reads: a
        pathological (deep/wide) source record degrades to a bounded value
        instead of exhausting the stack or memory."""
        return project(value, key).value
