"""Shared JSONL logical-record contract with byte-span locators (N09-RF).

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
- byte span: every event carries ``byte_start`` / ``byte_end`` - the 0-based
  offsets of the line's content bytes (BOM excluded, trailing CR/LF
  excluded).  Verification seeks to ``byte_start`` and reads exactly
  ``byte_end - byte_start`` bytes, so a legal append never requires a tail
  scan and a whole-file rewrite surfaces as a span content mismatch.

Task-owned span semantics live with the consumers: a malformed line whose
logical position v satisfies ``start <= v <= end`` (inclusive of both
boundaries, where the range of owned records is ``[start, end)``) belongs to
the task-owned span and must fail the capture; a malformed line strictly
before the span belongs to an earlier task's records and is skipped, so
corruption in another task's range never expands this task's failure scope.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

KIND_RECORD = "record"
KIND_PARSE_ERROR = "parse_error"
MAX_VERIFICATION_SPAN_BYTES = 1024 * 1024

_UTF8_BOM = b"\xef\xbb\xbf"


@dataclass(frozen=True)
class JsonlEvent:
    """One event of the logical JSONL walk.

    For ``kind == "record"``, ``ordinal`` is the record's logical ordinal and
    ``record`` the parsed object.  For ``kind == "parse_error"``, ``ordinal``
    is the number of valid records seen BEFORE the malformed line (its
    logical position, used by span ownership checks) and ``error`` carries
    the parser message; ``record`` is None.

    ``byte_start`` / ``byte_end`` are the 0-based byte offsets of the line
    CONTENT (BOM and trailing CR/LF excluded); ``byte_start == byte_end`` for
    an empty content line.  These are capture-time immutable locator inputs
    for JSONL byte-span verification.
    """

    kind: str
    ordinal: int
    physical_line: int
    byte_start: int
    byte_end: int
    record: dict[str, Any] | None = None
    error: str | None = None


def _iter_content_lines(path: Path) -> Iterator[tuple[int, int, int, bytes]]:
    """Yield (physical_line, byte_start, byte_end, content_bytes).

    Binary walk: byte offsets are exact file offsets (BOM stripped from the
    first line's content start; CR/LF excluded from the span).  Decoding
    errors are the consumer's concern - spans never depend on decoding.
    """
    with path.open("rb") as stream:
        offset = 0
        first = True
        for physical_line, raw in enumerate(stream, start=1):
            content = raw
            if first:
                first = False
                if content.startswith(_UTF8_BOM):
                    content = content[3:]
            if content.endswith(b"\n"):
                content = content[:-1]
            if content.endswith(b"\r"):
                content = content[:-1]
            content_start = offset + (3 if physical_line == 1 and raw.startswith(_UTF8_BOM) else 0)
            yield physical_line, content_start, content_start + len(content), content
            offset += len(raw)


def iter_jsonl_records(path: Path) -> Iterator[JsonlEvent]:
    """Yield the logical events of one JSONL file in physical order.

    One authoritative implementation; consumers must not re-implement JSONL
    line parsing themselves.
    """
    ordinal = 0
    for physical_line, byte_start, byte_end, content in _iter_content_lines(path):
        if not content.strip():
            continue
        try:
            value = json.loads(content.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            yield JsonlEvent(
                kind=KIND_PARSE_ERROR,
                ordinal=ordinal,
                physical_line=physical_line,
                byte_start=byte_start,
                byte_end=byte_end,
                error=str(exc),
            )
            continue
        if isinstance(value, dict):
            yield JsonlEvent(
                kind=KIND_RECORD,
                ordinal=ordinal,
                physical_line=physical_line,
                byte_start=byte_start,
                byte_end=byte_end,
                record=value,
            )
            ordinal += 1


def read_span_record(path: Path, byte_start: int, byte_end: int) -> dict[str, Any]:
    """Read and parse the EXACT captured span of one JSONL record.

    ``seek(byte_start)`` + bounded read: the whole file is never walked, so
    an appended tail of any size costs nothing here.  A span that is no
    longer fully available (file truncated) raises OSError - the span read
    must distinguish "truncated" (missing) from "content mismatch"
    (json.JSONDecodeError / ValueError when the span no longer parses as a
    JSON object, e.g. after a whole-file rewrite).
    """
    if (type(byte_start) is not int or type(byte_end) is not int
            or byte_start < 0 or not 0 < byte_end - byte_start <= MAX_VERIFICATION_SPAN_BYTES):
        raise ValueError("captured span exceeds bounded verification limits")
    with path.open("rb") as stream:
        stream.seek(byte_start)
        content = stream.read(byte_end - byte_start)
    if len(content) < byte_end - byte_start:
        raise OSError("captured span is truncated")
    value = json.loads(content.decode("utf-8", errors="replace"))
    if not isinstance(value, dict):
        raise ValueError("captured span is not a JSON object")
    return value
