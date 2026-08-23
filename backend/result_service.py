from __future__ import annotations

import csv
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from uuid import uuid4

from .contract import redact_text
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
    ):
        self.repository = repository
        self.task_repository = task_repository
        self.engine_root = Path(engine_root).resolve()
        self.data_root = Path(data_root).resolve()
        self._captures: dict[str, dict[Path, _FileState] | Exception] = {}
        self._folder_opener = folder_opener or self._default_folder_opener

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
                        dataset_type=self._dataset_type(path),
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
        if save_format not in self.SUPPORTED_FORMATS:
            return {}
        root = self.engine_root / "data" / task.platform
        if not root.is_dir():
            return {}
        pattern = (
            f"{task.platform}_{task.crawler_type}_*.xlsx"
            if save_format == "excel"
            else f"{task.crawler_type}_*.{save_format}"
        )
        search_root = root if save_format == "excel" else root / save_format
        states: dict[Path, _FileState] = {}
        for path in search_root.glob(pattern) if search_root.is_dir() else ():
            if self._dataset_type(path) not in {"contents", "comments", "creators", "workbook"}:
                continue
            stat = path.stat()
            count, errors = self._count(path)
            states[path.resolve()] = _FileState(stat.st_size, stat.st_mtime_ns, count, errors)
        return states

    @staticmethod
    def _format(path: Path) -> str:
        return "excel" if path.suffix.lower() == ".xlsx" else path.suffix.lower().lstrip(".")

    @staticmethod
    def _dataset_type(path: Path) -> str:
        stem = path.stem.lower()
        for value in ("comments", "contents", "creators"):
            if f"_{value}_" in f"_{stem}_" or stem.endswith(f"_{value}"):
                return value
        return "workbook" if path.suffix.lower() == ".xlsx" else "unknown"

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
        if result.files and not all(file.path.is_file() for file in result.files):
            self.repository.mark_missing(result.task_id)
            result.status = ResultStatus.MISSING
        return result

    def get_records(
        self, task_id: str, dataset_id: str, offset: int = 0, limit: int = 50, query: str = ""
    ) -> tuple[list[ResultRecord], int]:
        file = self.repository.get_file(task_id, dataset_id)
        if not file.path.is_file():
            self.repository.mark_missing(task_id)
            raise ResultFileMissingError(str(file.path))
        records: list[ResultRecord] = []
        total = 0
        wanted = query.casefold().strip()
        for safe in self._task_records(file):
            normalized = self._normalize(file.dataset_type, safe)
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
        if not file.path.is_file():
            self.repository.mark_missing(task_id)
            raise ResultFileMissingError(str(file.path))
        task = self.task_repository.get(task_id)
        temporary: Path | None = None
        try:
            directory = task.output_directory.resolve() / "exports"
            if not directory.is_relative_to(self.data_root / "tasks"):
                raise ResultExportError("export directory is outside the product task directory")
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / f"{task.platform}_{file.dataset_type}_{uuid4().hex[:8]}.{output_format}"
            temporary = target.with_suffix(target.suffix + ".tmp")
            count = self._write_export(temporary, self._task_records(file), output_format)
            temporary.replace(target)
            return target, count
        except (ResultFileMissingError, ResultParseError, ResultExportError):
            raise
        except Exception as exc:
            raise ResultExportError(redact_text(str(exc))) from exc
        finally:
            if temporary and temporary.is_file():
                temporary.unlink()

    def _task_records(self, file: ResultFile) -> Iterator[dict[str, Any]]:
        end = file.start_record + file.record_count
        for index, raw in enumerate(self._iter_records(file.path)):
            if index < file.start_record:
                continue
            if index >= end:
                break
            yield self._sanitize(raw)

    @staticmethod
    def _write_export(path: Path, values: Iterator[dict[str, Any]], output_format: str) -> int:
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
            else:
                first = next(values, None)
                if first is not None:
                    writer = csv.DictWriter(file, fieldnames=list(first))
                    writer.writeheader()
                    writer.writerow({
                        key: json.dumps(item, ensure_ascii=False) if isinstance(item, (dict, list)) else item
                        for key, item in first.items()
                    })
                    count = 1
                    for value in values:
                        writer.writerow({
                            key: json.dumps(item, ensure_ascii=False) if isinstance(item, (dict, list)) else item
                            for key, item in value.items()
                        })
                        count += 1
        return count

    def open_result_folder(self, task_id: str) -> Path:
        result = self.get_task_result(task_id)
        if not result.files:
            raise ResultFileMissingError("task has no result files")
        directory = result.files[0].path.parent.resolve()
        allowed = (self.engine_root / "data").resolve()
        if not directory.is_relative_to(allowed):
            raise ResultFileMissingError("result folder is outside the engine data directory")
        self._folder_opener(directory)
        return directory

    @staticmethod
    def _default_folder_opener(path: Path) -> None:
        if not hasattr(os, "startfile"):
            raise ResultExportError("opening folders is only supported on Windows")
        os.startfile(path)  # type: ignore[attr-defined]

    @classmethod
    def _sanitize(cls, value: Any, key: str = "") -> Any:
        if re.search(r"(?i)(cookie|authorization|password|token|session)", key):
            return "***"
        if isinstance(value, dict):
            return {item_key: cls._sanitize(item, item_key) for item_key, item in value.items()}
        if isinstance(value, list):
            return [cls._sanitize(item) for item in value]
        return redact_text(value) if isinstance(value, str) else value

    @staticmethod
    def _normalize(dataset_type: str, raw: dict[str, Any]) -> dict[str, Any]:
        if dataset_type == "comments":
            return {
                "id": raw.get("comment_id"),
                "contentId": raw.get("note_id"),
                "author": raw.get("nickname"),
                "content": raw.get("content"),
                "publishTime": raw.get("create_time"),
                "likes": raw.get("like_count"),
                "parentId": raw.get("parent_comment_id"),
            }
        return {
            "id": raw.get("note_id"),
            "title": raw.get("title"),
            "content": raw.get("desc"),
            "author": raw.get("nickname"),
            "url": raw.get("note_url"),
            "publishTime": raw.get("time"),
            "likes": raw.get("liked_count"),
            "comments": raw.get("comment_count"),
            "collects": raw.get("collected_count"),
        }
