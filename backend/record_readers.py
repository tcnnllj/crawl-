"""RecordReaderRegistry: the one physical-format reading layer (N09-RF).

Unified physical format readers (JSONL / JSON / CSV / Excel) behind one
interface.  JSONL is the only format with byte-span locator support:
capture records (logical ordinal, physical line, byte start, byte end,
parsed dict) and verification reads the EXACT captured span with
``seek(byte_start)`` - never a walk of the whole shared daily file.

Non-JSONL capability differences are explicit: JSON/CSV read whole-file
(legacy Result Center semantics - those files are per-dataset, not shared
daily files) and have NO locator support (verification stays conservative);
Excel is metadata-only in this build.
"""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from .jsonl_records import KIND_PARSE_ERROR, iter_jsonl_records, read_span_record
from .redactor import redact_text
from .result import ResultParseError

FORMAT_JSONL = "jsonl"
FORMAT_JSON = "json"
FORMAT_CSV = "csv"
FORMAT_EXCEL = "excel"

LOCATOR_OK = "ok"
LOCATOR_MISSING = "missing"
LOCATOR_PARSE_ERROR = "parse_error"


@dataclass(frozen=True)
class LocatedRecord:
    """One parsed record with its physical/logical location."""

    logical_ordinal: int
    physical_line: int
    byte_start: int
    byte_end: int
    record: dict[str, Any]


@dataclass(frozen=True)
class LocatorRead:
    """Result of reading one captured span (verification input)."""

    outcome: str  # LOCATOR_OK / LOCATOR_MISSING / LOCATOR_PARSE_ERROR
    record: dict[str, Any] | None = None
    error: str | None = None


@dataclass(frozen=True)
class CountResult:
    record_count: int
    parse_errors: int


class JsonlRecordReader:
    """Shared logical JSONL contract with byte spans (see jsonl_records)."""

    format = FORMAT_JSONL

    def events(self, path: Path) -> Iterator[Any]:
        yield from iter_jsonl_records(path)

    def count(self, path: Path) -> CountResult:
        count = errors = 0
        for event in iter_jsonl_records(path):
            if event.kind == KIND_PARSE_ERROR:
                errors += 1
            else:
                count += 1
        return CountResult(count, errors)

    def read_locator(self, path: Path, byte_start: int, byte_end: int) -> LocatorRead:
        """Read the exact captured span; never walks the file."""
        try:
            record = read_span_record(path, byte_start, byte_end)
        except FileNotFoundError:
            return LocatorRead(LOCATOR_MISSING, error="source file is gone")
        except OSError:
            return LocatorRead(LOCATOR_MISSING, error="captured span is unavailable")
        except json.JSONDecodeError as exc:
            return LocatorRead(LOCATOR_PARSE_ERROR, error=redact_text(str(exc)))
        except ValueError as exc:
            return LocatorRead(LOCATOR_PARSE_ERROR, error=redact_text(str(exc)))
        return LocatorRead(LOCATOR_OK, record=record)


class JsonRecordReader:
    """Whole-file JSON reading (legacy Result Center semantics)."""

    format = FORMAT_JSON

    def records(self, path: Path) -> Iterator[dict[str, Any]]:
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ResultParseError(redact_text(str(exc))) from exc
        values = value if isinstance(value, list) else [value]
        for item in values:
            if isinstance(item, dict):
                yield item

    def count(self, path: Path) -> CountResult:
        count = 0
        try:
            for _ in self.records(path):
                count += 1
        except ResultParseError:
            return CountResult(count, 1)
        return CountResult(count, 0)


class CsvRecordReader:
    """Whole-file CSV reading (legacy Result Center semantics)."""

    format = FORMAT_CSV

    def records(self, path: Path) -> Iterator[dict[str, Any]]:
        try:
            with path.open(encoding="utf-8-sig", errors="replace", newline="") as file:
                yield from csv.DictReader(file)
        except (OSError, csv.Error) as exc:
            raise ResultParseError(redact_text(str(exc))) from exc

    def count(self, path: Path) -> CountResult:
        count = 0
        try:
            for _ in self.records(path):
                count += 1
        except ResultParseError:
            return CountResult(count, 1)
        return CountResult(count, 0)


class ExcelRecordReader:
    """Excel is metadata-only in this build (no random access)."""

    format = FORMAT_EXCEL

    def records(self, path: Path) -> Iterator[dict[str, Any]]:
        raise ResultParseError("Excel preview is unavailable in this build")

    def count(self, path: Path) -> CountResult:
        return CountResult(0, 0)


class RecordReaderRegistry:
    """Dispatch by file suffix; no consumer implements a second parser."""

    def __init__(self):
        self._readers = {
            FORMAT_JSONL: JsonlRecordReader(),
            FORMAT_JSON: JsonRecordReader(),
            FORMAT_CSV: CsvRecordReader(),
            FORMAT_EXCEL: ExcelRecordReader(),
        }

    def format_of(self, path: Path) -> str:
        suffix = path.suffix.lower().lstrip(".")
        if suffix == "xlsx":
            return FORMAT_EXCEL
        if suffix in self._readers:
            return suffix
        raise ResultParseError(f"unsupported result format: {suffix}")

    def reader(self, path: Path) -> Any:
        return self._readers[self.format_of(path)]

    def count(self, path: Path) -> CountResult:
        return self.reader(path).count(path)

    def records(self, path: Path) -> Iterator[dict[str, Any]]:
        """Plain record iteration (legacy semantics; no ordinals)."""
        reader = self.reader(path)
        if reader.format == FORMAT_JSONL:
            for event in iter_jsonl_records(path):
                if event.kind != KIND_PARSE_ERROR:
                    yield event.record
            return
        yield from reader.records(path)

    def located_records(self, path: Path) -> Iterator[tuple[LocatedRecord | None, str | None]]:
        """JSONL only: (LocatedRecord | None, parse_error_text | None) per event.

        Consumers that need logical ordinals + byte spans use this; formats
        without locators must use :meth:`records` and index themselves.
        """
        if self.format_of(path) != FORMAT_JSONL:
            raise ResultParseError("located records are only defined for JSONL")
        for event in iter_jsonl_records(path):
            if event.kind == KIND_PARSE_ERROR:
                yield None, event.error
            else:
                yield LocatedRecord(
                    logical_ordinal=event.ordinal,
                    physical_line=event.physical_line,
                    byte_start=event.byte_start,
                    byte_end=event.byte_end,
                    record=event.record,
                ), None

    def read_locator(self, path: Path, byte_start: int, byte_end: int) -> LocatorRead:
        if self.format_of(path) != FORMAT_JSONL:
            raise ResultParseError("byte-span locators are only defined for JSONL")
        return self.reader(path).read_locator(path, byte_start, byte_end)
