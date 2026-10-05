from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from uuid import uuid4

from .contract import redact_text, sanitize_recursive_bounded
from .evidence import (
    MAX_EVIDENCE_SNAPSHOT_BYTES,
    SCHEMA_VERSION,
    EvidenceIntegrityStatus,
    EvidenceReference,
    EvidenceVerification,
    EvidenceVersion,
    build_evidence_snapshot,
    content_fingerprint,
    sanitize_record,
    snapshot_projection,
)
from .evidence_repository import SQLiteEvidenceRepository, snapshot_to_json
from .path_safety import PathSafetyError, assert_contained_without_reparse, ensure_directory, ensure_file_target
from .platforms import get_platform_adapter
from .result import (
    ResultDiscoveryError,
    ResultExportError,
    ResultFile,
    ResultFileMissingError,
    ResultParseError,
    ResultRecord,
    ResultStatus,
    TaskResult,
)
from .result_repository import SQLiteResultRepository
from .task import CrawlerTask, TaskStatus, utc_now
from .task_repository import TaskRepository


@dataclass(frozen=True)
class _FileState:
    dataset_type: str
    size: int
    modified_ns: int
    record_count: int
    parse_errors: int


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
        self.data_root = Path(os.path.abspath(data_root))
        self.result_root = Path(os.path.abspath(result_root or self.engine_root / "data"))
        self.data_roots = {self.data_root}
        self.result_roots = {self.result_root}
        self._captures: dict[str, dict[Path, _FileState] | Exception] = {}
        self._folder_opener = folder_opener or self._default_folder_opener
        self.evidence_repository = evidence_repository or SQLiteEvidenceRepository(
            getattr(task_repository, "path", Path(self.data_root) / "app.db")
        )

    def add_data_root(self, path: Path) -> None:
        self.data_root = Path(os.path.abspath(path))
        self.data_roots.add(self.data_root)

    def add_result_root(self, path: Path) -> None:
        self.result_roots.add(Path(os.path.abspath(path)))

    def begin_capture(self, task: CrawlerTask) -> None:
        try:
            self._captures[task.id] = self._snapshot(task)
        except Exception as exc:
            self._captures[task.id] = exc

    def finish_capture(self, task: CrawlerTask) -> TaskResult:
        before = self._captures.pop(task.id, ResultDiscoveryError("start snapshot is missing"))
        try:
            if isinstance(before, Exception):
                raise before
            after = self._snapshot(task)
            result_id = f"result_{uuid4().hex}"
            adapter = get_platform_adapter(task.platform)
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
                        format=self._format(path),
                        path=path,
                        size=state.size,
                        modified_at=datetime.fromtimestamp(path.stat().st_mtime, timezone.utc),
                        start_record=start,
                        record_count=count,
                        parse_errors=parse_errors,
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
                self._capture_evidence(task, files)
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

    def _capture_evidence(self, task: CrawlerTask, files: list[ResultFile]) -> None:
        """Capture immutable evidence for the task-owned ranges that were just indexed.

        Runs inside the trusted ResultService boundary; never exposed to AI.
        One dataset capture is ONE authoritative transaction: every version
        row and the dataset marker commit together, or the whole capture
        rolls back.  A per-file failure then persists a safe failure marker
        in its own transaction and never breaks the Result Center result.
        """
        if self.evidence_repository is None:
            return
        captured_at = utc_now()
        for file in files:
            try:
                if file.format == "excel":
                    self._mark_dataset(
                        task, file, EvidenceIntegrityStatus.UNVERIFIABLE.value, captured_at
                    )
                    continue
                self._capture_evidence_file(task, file, captured_at)
            except ResultParseError:
                self._mark_dataset(task, file, EvidenceIntegrityStatus.PARSE_ERROR.value, captured_at)
            except Exception:
                self._mark_dataset(task, file, EvidenceIntegrityStatus.UNVERIFIABLE.value, captured_at)

    def _mark_dataset(
        self, task: CrawlerTask, file: ResultFile, status: str, captured_at: datetime
    ) -> None:
        try:
            self.evidence_repository.upsert_dataset_marker(
                task.id, file.dataset_type, file.id, status, captured_at.isoformat()
            )
        except Exception:
            pass

    def _capture_evidence_file(
        self, task: CrawlerTask, file: ResultFile, captured_at: datetime
    ) -> None:
        """Build all versions for one dataset, then capture them atomically.

        Any record-level failure (parse error inside the task range,
        normalization exception, snapshot budget overflow) aborts the WHOLE
        dataset capture before anything is written: no partial verified
        EvidenceVersion rows can exist.  Duplicate platform IDs inside the
        capture get deterministic unique identities via the registry.
        """
        adapter = get_platform_adapter(task.platform)
        identity_registry: dict[str, set[str]] = {}
        versions: list[EvidenceVersion] = []
        for ordinal, safe in self._capture_records(file):
            sanitized = sanitize_record(safe)
            fingerprint = None if sanitized.truncated else content_fingerprint(sanitized.value)
            snapshot = build_evidence_snapshot(
                adapter, file.dataset_type, sanitized.value,
                task_id=task.id, dataset_id=file.id, ordinal=ordinal,
                engine_id=task.engine_id, engine_version=task.engine_version,
                operation=task.crawler_type, captured_at=captured_at,
                content_hash=fingerprint,
                identity_registry=identity_registry,
                raw_truncated=sanitized.truncated,
            )
            snapshot_json = snapshot_to_json(snapshot)
            if len(snapshot_json.encode("utf-8")) > MAX_EVIDENCE_SNAPSHOT_BYTES:
                # Hard byte-boundary guard; build_evidence_snapshot already
                # guarantees this, this check protects against regressions.
                raise ValueError("evidence snapshot exceeds the serialized byte budget")
            versions.append(EvidenceVersion(
                evidence_version_id=f"evidencev_{uuid4().hex}",
                evidence_id=snapshot["logicalIdentity"],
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
            ))
        dataset_status = (
            EvidenceIntegrityStatus.VERIFIED.value
            if versions and all(version.content_hash is not None for version in versions)
            else EvidenceIntegrityStatus.UNVERIFIABLE.value
        )
        self.evidence_repository.capture_dataset(
            task.id, file.dataset_type, file.id, dataset_status, captured_at, versions
        )

    def _capture_records(self, file: ResultFile) -> Iterator[tuple[int, dict[str, Any]]]:
        """Task-owned records with absolute ordinals; a malformed JSONL line
        INSIDE the task range aborts the capture (whole dataset parse_error).

        Unlike preview reads, capture must not silently skip malformed task
        records: skipping would let a partially unparseable dataset claim
        verified evidence for the surviving lines.
        """
        path = self._indexed_path(file)
        end = file.start_record + file.record_count
        if path.suffix.lower() == ".jsonl":
            with path.open(encoding="utf-8-sig", errors="replace") as stream:
                for index, line in enumerate(stream):
                    if index < file.start_record:
                        continue
                    if index >= end:
                        break
                    if not line.strip():
                        continue
                    try:
                        value = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise ResultParseError("task-owned JSONL line is malformed") from exc
                    if isinstance(value, dict):
                        yield index, value
            return
        for index, raw in enumerate(self._iter_records(path)):
            if index < file.start_record:
                continue
            if index >= end:
                break
            yield index, raw

    def _snapshot(self, task: CrawlerTask) -> dict[Path, _FileState]:
        save_format = str(task.configuration.get("saveOption", "jsonl")).lower()
        states: dict[Path, _FileState] = {}
        if save_format in self.SUPPORTED_FORMATS:
            adapter = get_platform_adapter(task.platform)
            result_root = assert_contained_without_reparse(self.result_root, self.result_root)
            root = assert_contained_without_reparse(
                result_root, result_root / adapter.result_directory(save_format)
            )
            pattern = (
                f"{adapter.result_directory(save_format)}_{task.crawler_type}_*.xlsx"
                if save_format == "excel"
                else f"{task.crawler_type}_*.{save_format}"
            )
            search_root = assert_contained_without_reparse(
                result_root, root if save_format == "excel" else root / save_format
            )
            for path in search_root.glob(pattern) if root.is_dir() and search_root.is_dir() else ():
                if adapter.parse_result(path.stem, path.suffix.lower()) not in {
                    "contents", "comments", "creators", "workbook"
                }:
                    continue
                safe = ensure_file_target(search_root, path)
                stat = safe.stat()
                count, errors = self._count(safe)
                states[safe] = _FileState(
                    adapter.parse_result(safe.stem, safe.suffix.lower()),
                    stat.st_size,
                    stat.st_mtime_ns,
                    count,
                    errors,
                )
        states.update(self._task_output_snapshot(task))
        return states

    def _task_output_snapshot(self, task: CrawlerTask) -> dict[Path, _FileState]:
        """Index the one adapter-neutral, task-owned external-engine record file."""
        try:
            task_root = self._task_root(task)
            output_root = assert_contained_without_reparse(
                task_root, task.output_directory / "engine-output"
            )
            if not output_root.is_dir():
                return {}
            output_root = ensure_directory(task_root, output_root)
            record = ensure_file_target(output_root, output_root / "records.jsonl")
            if not record.is_file():
                return {}
            stat = record.stat()
            count, errors = self._count(record)
            return {
                record: _FileState("contents", stat.st_size, stat.st_mtime_ns, count, errors)
            }
        except (OSError, PathSafetyError, ResultExportError):
            return {}

    @staticmethod
    def _format(path: Path) -> str:
        return "excel" if path.suffix.lower() == ".xlsx" else path.suffix.lower().lstrip(".")

    def _count(self, path: Path) -> tuple[int, int]:
        if path.suffix.lower() == ".xlsx":
            return 0, 0
        if path.suffix.lower() == ".jsonl":
            count = errors = 0
            with path.open(encoding="utf-8-sig", errors="replace") as file:
                for line in file:
                    if not line.strip():
                        continue
                    try:
                        count += isinstance(json.loads(line), dict)
                    except json.JSONDecodeError:
                        errors += 1
            return count, errors
        count = errors = 0
        try:
            for _ in self._iter_records(path):
                count += 1
        except ResultParseError:
            errors += 1
        return count, errors

    def _iter_records(self, path: Path) -> Iterator[dict[str, Any]]:
        suffix = path.suffix.lower()
        try:
            if suffix == ".jsonl":
                with path.open(encoding="utf-8-sig", errors="replace") as file:
                    for line in file:
                        if not line.strip():
                            continue
                        try:
                            value = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(value, dict):
                            yield value
                return
            if suffix == ".json":
                value = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
                values = value if isinstance(value, list) else [value]
                for item in values:
                    if isinstance(item, dict):
                        yield item
                return
            if suffix == ".csv":
                with path.open(encoding="utf-8-sig", errors="replace", newline="") as file:
                    yield from csv.DictReader(file)
                return
            if suffix == ".xlsx":
                raise ResultParseError("Excel preview is unavailable in this build")
        except (OSError, csv.Error, json.JSONDecodeError) as exc:
            raise ResultParseError(redact_text(str(exc))) from exc
        raise ResultParseError(f"unsupported result format: {suffix}")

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
            if self.evidence_repository is not None:
                for file in missing_files:
                    try:
                        self.evidence_repository.mark_status_above(
                            result.task_id, file.dataset_type, -1,
                            EvidenceIntegrityStatus.MISSING.value,
                        )
                        self.evidence_repository.update_dataset_status(
                            result.task_id, file.dataset_type,
                            EvidenceIntegrityStatus.MISSING.value,
                        )
                    except Exception:
                        pass
        return result

    def get_records(
        self, task_id: str, dataset_id: str, offset: int = 0, limit: int = 50, query: str = ""
    ) -> tuple[list[ResultRecord], int]:
        """Unified historical read: Evidence-backed content comes from the
        immutable snapshot; the current source only verifies integrity.

        For a dataset with captured evidence rows the projection (preview,
        search, pagination, export, Analysis input) is rebuilt from
        EvidenceVersion snapshots.  The current raw source is read separately
        and only to recompute fingerprints and update current verification
        state; a replaced source surfaces as `changed` with snapshot content,
        a truncated/missing source still serves the snapshot with `missing`.
        Datasets without evidence rows keep the legacy Result Center
        compatibility path and are never presented as verified history.
        """
        file = self.repository.get_file(task_id, dataset_id)
        adapter = get_platform_adapter(self.task_repository.get(task_id).platform)
        evidence_rows = self._evidence_rows(file)
        verifications = self._verification_rows(file)
        records: list[ResultRecord] = []
        total = 0
        wanted = query.casefold().strip()
        for _, normalized, raw, evidence in self._project_records(
            file, adapter, evidence_rows, verifications, wanted
        ):
            if offset <= total < offset + limit:
                records.append(ResultRecord(normalized, raw, evidence))
            total += 1
        return records, total

    def _project_records(
        self,
        file: ResultFile,
        adapter: Any,
        evidence_rows: dict[int, EvidenceVersion],
        verifications: dict[str, EvidenceVerification],
        wanted: str = "",
    ) -> Iterator[tuple[int, dict[str, Any], dict[str, Any], EvidenceReference | None]]:
        """Yield the historical projection for one dataset.

        Evidence-backed ordinals project from their snapshots (content
        authority) with current verification status; ordinals without a
        captured version read from the current source (legacy compatibility).
        Verification state changes are batch-persisted after the walk, and
        versions beyond the source's current last ordinal are marked missing
        (truncation detection) - both as a best-effort cache that must never
        break the Result Center read.
        """
        source: dict[int, dict[str, Any]] = {}
        source_state = "ok"
        if evidence_rows:
            try:
                source = {
                    ordinal: safe
                    for ordinal, safe in self._task_records_with_ordinals(file)
                }
            except ResultFileMissingError:
                source_state = "missing"
            except ResultParseError:
                source_state = "unreadable"
        else:
            for _, safe in self._task_records_with_ordinals(file):
                normalized = adapter.normalize_result(file.dataset_type, safe)
                if wanted and not self._matches(normalized, wanted):
                    continue
                yield -1, normalized, safe, None
            return
        changes: list[tuple[str, str, str | None]] = []
        start = file.start_record
        end = file.start_record + file.record_count
        ordinals = sorted({
            ordinal for ordinal in evidence_rows if start <= ordinal < end
        } | set(source))
        for ordinal in ordinals:
            row = evidence_rows.get(ordinal)
            if row is None:
                safe = source[ordinal]
                normalized = adapter.normalize_result(file.dataset_type, safe)
                if wanted and not self._matches(normalized, wanted):
                    continue
                yield ordinal, normalized, safe, None
                continue
            snapshot = row.snapshot() or {}
            normalized, raw = snapshot_projection(adapter, file.dataset_type, snapshot)
            current = verifications.get(row.evidence_version_id)
            baseline = current.integrity_status if current else row.integrity_status
            status = self._verify_record(row, source, source_state, ordinal, baseline, changes)
            evidence = EvidenceReference(
                evidence_id=row.evidence_id,
                evidence_version_id=row.evidence_version_id,
                integrity_status=status,
                logical_identity=row.logical_identity,
                provenance=row.provenance(),
            )
            if wanted and not self._matches(normalized, wanted):
                continue
            yield ordinal, normalized, raw, evidence
        if self.evidence_repository is not None:
            try:
                if changes:
                    self.evidence_repository.update_verifications(changes)
                # Truncation: versions beyond the source's current last ordinal
                # can no longer be read from the file; snapshots stay immutable.
                last_ordinal = max(source) if source_state == "ok" and source else -1
                if any(row.record_ordinal > last_ordinal for row in evidence_rows.values()):
                    self.evidence_repository.mark_status_above(
                        file.task_id, file.dataset_type, last_ordinal,
                        EvidenceIntegrityStatus.MISSING.value,
                    )
            except Exception:
                # Evidence status persistence is a cache of what the read just
                # verified in memory; it must not break the Result Center read.
                pass

    @staticmethod
    def _matches(normalized: dict[str, Any], wanted: str) -> bool:
        return wanted in " ".join(
            str(normalized.get(key, "")) for key in ("title", "content", "author")
        ).casefold()

    @staticmethod
    def _verify_record(
        row: EvidenceVersion,
        source: dict[int, dict[str, Any]],
        source_state: str,
        ordinal: int,
        baseline: str,
        changes: list[tuple[str, str, str | None]],
    ) -> str:
        """Verify one ordinal against the CURRENT source; snapshot stays untouched."""
        if source_state == "missing":
            status = EvidenceIntegrityStatus.MISSING.value
        elif source_state == "unreadable":
            status = EvidenceIntegrityStatus.UNVERIFIABLE.value
        elif ordinal not in source:
            status = EvidenceIntegrityStatus.MISSING.value
        elif row.content_hash is None:
            status = EvidenceIntegrityStatus.UNVERIFIABLE.value
        else:
            bounded = sanitize_record(source[ordinal])
            fingerprint = None if bounded.truncated else content_fingerprint(bounded.value)
            if fingerprint is None:
                status = EvidenceIntegrityStatus.UNVERIFIABLE.value
            elif fingerprint == row.content_hash:
                status = EvidenceIntegrityStatus.VERIFIED.value
            else:
                status = EvidenceIntegrityStatus.CHANGED.value
        if status != baseline:
            changes.append((row.evidence_version_id, status, None))
        return status

    def _evidence_rows(self, file: ResultFile) -> dict[int, EvidenceVersion]:
        if self.evidence_repository is None:
            return {}
        try:
            return {
                row.record_ordinal: row
                for row in self.evidence_repository.list_for_dataset(file.task_id, file.dataset_type)
            }
        except Exception:
            # A broken evidence repository must not break Result Center reads.
            return {}

    def _verification_rows(self, file: ResultFile) -> dict[str, EvidenceVerification]:
        if self.evidence_repository is None:
            return {}
        try:
            return self.evidence_repository.verifications_for_dataset(
                file.task_id, file.dataset_type
            )
        except Exception:
            # A broken evidence repository must not break Result Center reads.
            return {}

    def evidence_dataset_summary(self, task_id: str, file: ResultFile) -> tuple[str, int]:
        """Dataset-level integrity status plus version count for API projection."""
        if self.evidence_repository is None:
            return EvidenceIntegrityStatus.LEGACY_UNVERIFIABLE.value, 0
        return self.evidence_repository.dataset_status(task_id, file.dataset_type)

    def export(self, task_id: str, dataset_id: str, output_format: str) -> tuple[Path, int]:
        if output_format not in {"json", "jsonl", "csv"}:
            raise ResultExportError("export format must be json, jsonl, or csv")
        file = self.repository.get_file(task_id, dataset_id)
        task = self.task_repository.get(task_id)
        temporary: Path | None = None
        task_root: Path | None = None
        try:
            task_root = self._task_root(task)
            directory = ensure_directory(task_root, task.output_directory / "exports", create=True)
            if not directory.is_relative_to(task_root):
                raise ResultExportError("export directory is outside the product task directory")
            target = directory / f"{task.platform}_{file.dataset_type}_{uuid4().hex[:8]}.{output_format}"
            temporary = target.with_suffix(target.suffix + ".tmp")
            ensure_file_target(task_root, temporary)

            def export_values() -> Iterator[dict[str, Any]]:
                """Evidence-backed export writes snapshot content (never the
                mutated current source); legacy datasets export source records."""
                adapter = get_platform_adapter(task.platform)
                evidence_rows = self._evidence_rows(file)
                if evidence_rows:
                    verifications = self._verification_rows(file)
                    for _, _, raw, _ in self._project_records(
                        file, adapter, evidence_rows, verifications, ""
                    ):
                        yield raw
                else:
                    yield from self._task_records(file)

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
        except (ResultFileMissingError, ResultParseError, ResultExportError):
            raise
        except PathSafetyError as exc:
            raise ResultExportError(str(exc)) from exc
        except Exception as exc:
            raise ResultExportError(redact_text(str(exc))) from exc
        finally:
            if temporary and task_root:
                try:
                    safe_temporary = ensure_file_target(task_root, temporary)
                    if safe_temporary.is_file():
                        safe_temporary.unlink()
                except (OSError, PathSafetyError):
                    pass

    def _task_records(self, file: ResultFile) -> Iterator[dict[str, Any]]:
        for _, raw in self._task_records_with_ordinals(file):
            yield raw

    def _task_records_with_ordinals(self, file: ResultFile) -> Iterator[tuple[int, dict[str, Any]]]:
        """Task-owned records with their absolute source-file ordinals."""
        path = self._indexed_path(file)
        end = file.start_record + file.record_count
        for index, raw in enumerate(self._iter_records(path)):
            if index < file.start_record:
                continue
            if index >= end:
                break
            yield index, self._sanitize(raw)

    @staticmethod
    def _write_export(
        path: Path,
        values: Iterator[dict[str, Any]],
        output_format: str,
        fieldnames: list[str] | None = None,
    ) -> int:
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

    def _task_root(self, task: CrawlerTask) -> Path:
        for root in self.data_roots:
            try:
                task_root = ensure_directory(root, root / "tasks")
                directory = ensure_directory(task_root, task.output_directory)
            except PathSafetyError:
                continue
            if directory == task_root / task.id:
                return task_root
        raise ResultExportError("export directory is outside the product task directory")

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
                    path = ensure_file_target(directory, file.path)
                except PathSafetyError:
                    continue
                if path.is_file():
                    return path
            try:
                task_root = self._task_root(task)
                output_root = ensure_directory(
                    task_root, task.output_directory / "engine-output"
                )
                path = ensure_file_target(output_root, file.path)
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
        """Bounded sanitizer for legacy preview/export reads: a pathological
        (deep/wide) source record degrades to a bounded value instead of
        exhausting the stack or memory."""
        return sanitize_recursive_bounded(value, key).value
