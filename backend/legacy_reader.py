"""LegacyResultReader: the ONLY reader for pre-N09 legacy datasets (N09-RF).

Used exclusively for ``ResultFile.evidence_mode == 'legacy'`` (a dataset
that predates N09 by construction - never a runtime fallback for a managed
dataset).  Managed datasets must never reach this reader; the mode dispatch
in ResultService enforces that.

Semantics are the pre-N09 Result Center contract: records come from the
current source file (sanitized through the single SafeSerializer boundary,
normalized through the platform adapter), malformed JSONL lines inside the
task-owned span raise, a malformed line before the span belongs to an
earlier task and is skipped, and the walk stops at the last owned record so
an appended tail is never parsed.  Legacy content is NEVER presented as
verified history.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

from .jsonl_records import KIND_PARSE_ERROR, iter_jsonl_records
from .record_readers import FORMAT_JSONL, RecordReaderRegistry
from .result import ResultFile, ResultParseError
from .safe_serializer import project


class LegacyResultReader:
    def __init__(self, registry: RecordReaderRegistry):
        self.registry = registry

    def owned_records(self, path: Path, file: ResultFile) -> Iterator[tuple[int, dict[str, Any]]]:
        """Task-owned records with absolute LOGICAL ordinals (sanitized)."""
        if self.registry.format_of(path) == FORMAT_JSONL:
            yield from self._span_walk(path, file)
            return
        end = file.start_record + file.record_count
        for index, raw in enumerate(self.registry.records(path)):
            if index < file.start_record:
                continue
            if index >= end:
                break
            yield index, self._sanitize(raw)

    def _span_walk(self, path: Path, file: ResultFile) -> Iterator[tuple[int, dict[str, Any]]]:
        """Walk one task-owned span through the shared logical-record contract.

        A malformed non-blank line at logical position v fails the walk when
        ``start <= v < end`` (the read span); a malformed line strictly
        before the span belongs to an earlier task and is skipped; the walk
        stops at the last owned record, so an appended tail (even malformed)
        is never parsed.
        """
        start = file.start_record
        end = file.start_record + file.record_count
        for event in iter_jsonl_records(path):
            if event.kind == KIND_PARSE_ERROR:
                if start <= event.ordinal < end:
                    raise ResultParseError(
                        f"task-owned JSONL line {event.physical_line} is malformed"
                    )
                continue
            if event.ordinal >= end:
                break
            if event.ordinal < start:
                continue
            yield event.ordinal, self._sanitize(event.record)

    @staticmethod
    def _sanitize(value: Any, key: str = "") -> Any:
        return project(value, key).value

    def projections(
        self, path: Path, file: ResultFile, adapter: Any
    ) -> Iterator[tuple[int, dict[str, Any], dict[str, Any], None]]:
        """(ordinal, normalized, raw, None) - evidence is always None here."""
        for ordinal, raw in self.owned_records(path, file):
            yield ordinal, adapter.normalize_result(file.dataset_type, raw), raw, None

    def raws(self, path: Path, file: ResultFile) -> Iterator[dict[str, Any]]:
        for _, raw in self.owned_records(path, file):
            yield raw
