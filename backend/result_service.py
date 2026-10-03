from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from uuid import uuid4

from .contract import redact_text, sanitize_recursive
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
            return result
        except Exception as exc:
            result = TaskResult(
                f"result_{uuid4().hex}", task.id, task.platform, task.crawler_type,
                task.status.value, ResultStatus.DISCOVERY_FAILED, utc_now(), redact_text(str(exc)),
            )
            self.repository.save(result)
            return result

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
        try:
            valid = all(self._indexed_path(file).is_file() for file in result.files)
        except ResultFileMissingError:
            valid = False
        if result.files and not valid:
            self.repository.mark_missing(result.task_id)
            result.status = ResultStatus.MISSING
        return result

    def get_records(
        self, task_id: str, dataset_id: str, offset: int = 0, limit: int = 50, query: str = ""
    ) -> tuple[list[ResultRecord], int]:
        file = self.repository.get_file(task_id, dataset_id)
        records: list[ResultRecord] = []
        total = 0
        wanted = query.casefold().strip()
        adapter = get_platform_adapter(self.task_repository.get(task_id).platform)
        for safe in self._task_records(file):
            normalized = adapter.normalize_result(file.dataset_type, safe)
            if wanted and wanted not in " ".join(
                str(normalized.get(key, "")) for key in ("title", "content", "author")
            ).casefold():
                continue
            if offset <= total < offset + limit:
                records.append(ResultRecord(normalized, safe))
            total += 1
        return records, total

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
            fieldnames = None
            if output_format == "csv":
                fieldnames = list(dict.fromkeys(
                    key for record in self._task_records(file) for key in record
                ))
            ensure_file_target(task_root, temporary)
            count = self._write_export(
                temporary, self._task_records(file), output_format, fieldnames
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
        path = self._indexed_path(file)
        end = file.start_record + file.record_count
        for index, raw in enumerate(self._iter_records(path)):
            if index < file.start_record:
                continue
            if index >= end:
                break
            yield self._sanitize(raw)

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
        return sanitize_recursive(value, key)
