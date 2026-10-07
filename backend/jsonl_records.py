"""Shared JSONL logical-record contract (N09 second remediation).

ONE authoritative JSONL dataset reader.  Every consumer that walks a JSONL
result file - discovery counting, task-owned range reads, Evidence capture,
Evidence verification, preview / pagination / search / export - must use
this iterator.  There is no second parser.

Contract:

- blank line (whitespace only, CRLF or LF): NOT a logical record; it emits no
  event and never changes the logical ordinal, so blank lines can never
  create an ordinal gap between two valid records.
- logical ordinal: increments only for actually parsed dict records
  (a JSONL business record is a JSON object).  A parsed non-dict JSON value
  is not a business record and is skipped without an ordinal, matching the
  historical Result Center counting behaviour.
- malformed non-blank line: emits a parse-failure event carrying its
  1-based physical line number for diagnostics; it does NOT consume a
  logical ordinal.  A malformed line is never silently ignored.
- physical line number: diagnostics only; ownership, capture and
  verification all use logical ordinals.

Task-owned span semantics live with the consumers (see
``ResultService._span_walk``): a malformed line whose logical position v
satisfies ``start <= v <= end`` (inclusive of both boundaries, where the
range of owned records is ``[start, end)``) belongs to the task-owned span
and must fail the capture/verification; a malformed line strictly before
the span belongs to an earlier task's records and is skipped, so corruption
in another task's range never expands this task's failure scope.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

KIND_RECORD = "record"
KIND_PARSE_ERROR = "parse_error"


@dataclass(frozen=True)
class JsonlEvent:
    """One event of the logical JSONL walk.

    For ``kind == "record"``, ``ordinal`` is the record's logical ordinal and
    ``record`` the parsed object.  For ``kind == "parse_error"``, ``ordinal``
    is the number of valid records seen BEFORE the malformed line (its
    logical position, used by span ownership checks) and ``error`` carries
    the parser message; ``record`` is None.
    """

    kind: str
    ordinal: int
    physical_line: int
    record: dict[str, Any] | None = None
    error: str | None = None


def iter_jsonl_records(path: Path) -> Iterator[JsonlEvent]:
    """Yield the logical events of one JSONL file in physical order.

    One authoritative implementation; consumers must not re-implement JSONL
    line parsing themselves.
    """
    ordinal = 0
    with path.open(encoding="utf-8-sig", errors="replace") as stream:
        for physical_line, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                yield JsonlEvent(
                    kind=KIND_PARSE_ERROR,
                    ordinal=ordinal,
                    physical_line=physical_line,
                    error=str(exc),
                )
                continue
            if isinstance(value, dict):
                yield JsonlEvent(
                    kind=KIND_RECORD,
                    ordinal=ordinal,
                    physical_line=physical_line,
                    record=value,
                )
                ordinal += 1
