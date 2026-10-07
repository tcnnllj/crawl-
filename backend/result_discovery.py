"""ResultDiscoveryService: result-file discovery and ownership (N09-RF).

Only responsible for: discovering the task's newly produced result files,
computing task-owned source ranges, and creating ResultFile metadata
(``evidence_mode='managed'`` for every N09+ ResultFile - managed is the
creation default, never a post-hoc inference).

Not responsible for: Evidence projection, Analysis, secret redaction policy,
identity or verification - those live in their own services.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .path_safety import (
    PathSafetyError,
    assert_contained_without_reparse,
    ensure_directory,
    ensure_file_target,
)
from .platforms import get_platform_adapter
from .record_readers import RecordReaderRegistry
from .result import ResultExportError
from .task import CrawlerTask


@dataclass(frozen=True)
class FileState:
    dataset_type: str
    size: int
    modified_ns: int
    record_count: int
    parse_errors: int


class ResultDiscoveryService:
    SUPPORTED_FORMATS = {"jsonl", "json", "csv", "excel"}

    def __init__(
        self,
        registry: RecordReaderRegistry,
        result_root: Path,
        data_root: Path,
    ):
        self.registry = registry
        self.result_root = Path(os.path.abspath(result_root))
        self.data_root = Path(os.path.abspath(data_root))
        self.data_roots = {self.data_root}
        self.result_roots = {self.result_root}

    def add_data_root(self, path: Path) -> None:
        self.data_root = Path(os.path.abspath(path))
        self.data_roots.add(self.data_root)

    def add_result_root(self, path: Path) -> None:
        self.result_roots.add(Path(os.path.abspath(path)))

    def snapshot(self, task: CrawlerTask) -> dict[Path, FileState]:
        save_format = str(task.configuration.get("saveOption", "jsonl")).lower()
        states: dict[Path, FileState] = {}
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
                count, errors = self.count(safe)
                states[safe] = FileState(
                    adapter.parse_result(safe.stem, safe.suffix.lower()),
                    stat.st_size,
                    stat.st_mtime_ns,
                    count,
                    errors,
                )
        states.update(self.task_output_snapshot(task))
        return states

    def task_output_snapshot(self, task: CrawlerTask) -> dict[Path, FileState]:
        """Index the one adapter-neutral, task-owned external-engine record file."""
        try:
            task_root = self.task_root(task)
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
            count, errors = self.count(record)
            return {
                record: FileState("contents", stat.st_size, stat.st_mtime_ns, count, errors)
            }
        except (OSError, PathSafetyError, ResultExportError):
            return {}

    def task_root(self, task: CrawlerTask) -> Path:
        for root in self.data_roots:
            try:
                task_root = ensure_directory(root, root / "tasks")
                directory = ensure_directory(task_root, task.output_directory)
            except PathSafetyError:
                continue
            if directory == task_root / task.id:
                return task_root
        raise ResultExportError("export directory is outside the product task directory")

    @staticmethod
    def format_of(path: Path) -> str:
        return "excel" if path.suffix.lower() == ".xlsx" else path.suffix.lower().lstrip(".")

    def count(self, path: Path) -> tuple[int, int]:
        """Logical record count plus parse-failure count via the shared
        format readers: blank JSONL lines are never records, only parsed
        dict records count, malformed non-blank lines count as errors."""
        counted = self.registry.count(path)
        return counted.record_count, counted.parse_errors
