"""SafeSerializer: the ONE safe projection boundary for untrusted data (N09-RF).

Every projection of untrusted data - Evidence snapshots, Analysis input,
Result/export projections, diagnostics - must pass through :func:`project`.
There is no second recursive sanitizer / compactor.

Guarantees (BOUND_IS_ON_WORK_PERFORMED_NOT_ONLY_OUTPUT_SIZE):

- ``collections.abc.Mapping`` / ``collections.abc.Sequence`` are recognized
  (``str`` / ``bytes`` / ``bytearray`` / ``memoryview`` are explicitly
  excluded and treated as opaque scalars), so a CUSTOM Mapping is walked
  with the same budgets as a dict - it can never slip through unsanitized.
- A Mapping is traversed by iterating its ``items()`` iterator directly and
  visiting AT MOST ``max_mapping_items`` entries - ``list(mapping.items())``,
  ``sorted(...)`` and ``dict(mapping)`` copies are forbidden.  A Sequence is
  sliced via ``itertools.islice``, never copied whole first.
- Depth / visited nodes / per-container item counts / accumulated UTF-8
  bytes are consumed LIVE during the walk.  A 250k-key custom Mapping costs
  ``max_mapping_items`` (+1 truncation probe) iterator polls, not 250k.
- Sensitive keys replace the WHOLE value with ``***`` without descending
  (structured redaction is the primary secret defense; free-text redaction
  is applied to surviving scalar strings).
- Oversized strings are bounded with a SINGLE full encode (encode once,
  slice at the byte boundary, decode once).
- ``truncated=True`` means the projection is NOT a complete faithful
  sanitization: such a value must never be fingerprinted or presented as
  verified content.
"""
from __future__ import annotations

import itertools
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .redactor import REDACTION, is_sensitive_key, redact_text_counted

_TRUNCATION_MARKER = "…"


@dataclass(frozen=True)
class SafePolicy:
    """Resource budgets consumed live while a value is walked."""

    max_depth: int = 16
    max_nodes: int = 4096
    max_mapping_items: int = 512
    max_sequence_items: int = 1024
    # Any single string larger than this can never fit a max_total_bytes
    # record anyway; the knob exists so the per-string cost is explicit.
    # None disables the bound (used by compat wrappers whose contract is
    # "sanitize without truncating").
    max_string_bytes: int | None = 32 * 1024
    max_total_bytes: int | None = 32 * 1024

    # Pre-refactor field-name aliases (SanitizeBounds compatibility).
    @property
    def max_dict_items(self) -> int:
        return self.max_mapping_items

    @property
    def max_list_items(self) -> int:
        return self.max_sequence_items


@dataclass(frozen=True)
class SafeProjection:
    """Result of one bounded safe projection walk."""

    value: Any
    # True when any budget was consumed: the result is NOT a complete,
    # faithful sanitization of the input and must never be fingerprinted or
    # presented as verified content.
    truncated: bool
    redaction_count: int
    visited_nodes: int
    utf8_bytes: int


_OPAQUE_TYPES = (str, bytes, bytearray, memoryview)


def _bounded_string(text: str, max_bytes: int | None) -> tuple[str, bool, int]:
    """UTF-8 byte bound with a SINGLE full encode; returns (text, truncated, byte_len).

    ``max_bytes=None`` disables the string bound (compat wrappers that must
    not truncate their input).
    """
    encoded = text.encode("utf-8")
    if max_bytes is None or len(encoded) <= max_bytes:
        return text, False, len(encoded)
    return encoded[:max_bytes].decode("utf-8", errors="ignore"), True, max_bytes


def project(
    value: Any, key: str = "", *, policy: SafePolicy | None = None
) -> SafeProjection:
    """Project one untrusted value through the single safe serializer.

    Iterative (a 1000-level nested input cannot exhaust the interpreter
    stack); every budget is checked during traversal, never after a full
    serialization.
    """
    limits = policy or SafePolicy()
    truncated = False
    visited = 0
    redacted = 0
    charged_bytes = 0
    # Entries: (depth, key, value, parent slot or None for the root).
    stack: list[tuple[int, str, Any, Any]] = [(0, key, value, None)]
    root: Any = None

    def charge(size: int) -> None:
        nonlocal truncated, charged_bytes
        charged_bytes += size
        if limits.max_total_bytes is not None and charged_bytes > limits.max_total_bytes:
            truncated = True

    while stack:
        depth, item_key, item, slot = stack.pop()
        visited += 1
        if visited > limits.max_nodes or (
            limits.max_total_bytes is not None and charged_bytes > limits.max_total_bytes
        ):
            truncated = True
            break
        if is_sensitive_key(item_key):
            result: Any = REDACTION
            redacted += 1
            charge(len(REDACTION.encode("utf-8")) + 2)
        elif depth > limits.max_depth:
            truncated = True
            result = _TRUNCATION_MARKER
            charge(len('"…"'))
        elif isinstance(item, Mapping):
            # Bounded traversal: read AT MOST max_mapping_items entries live
            # from the original items() iterator (source insertion order for
            # dicts).  Never materialize the whole mapping first - a
            # 250k-key custom Mapping must cost max_mapping_items + 1
            # iterator polls, not 250k.  The +1 poll is the truncation
            # probe: one extra entry proves the mapping was wider than the
            # budget (this avoids ever calling len() on an arbitrary
            # Mapping, which may be missing or expensive).
            bounded: list[tuple[Any, Any]] = []
            iterator = iter(item.items())
            for _ in range(limits.max_mapping_items):
                try:
                    bounded.append(next(iterator))
                except StopIteration:
                    break
            try:
                next(iterator)
                truncated = True
            except StopIteration:
                pass
            result = {}
            charge(2)  # braces
            # Reversed push keeps the projected dict in source order.
            for child_key, child in reversed(bounded):
                stack.append((depth + 1, child_key, child, result))
        elif isinstance(item, Sequence) and not isinstance(item, _OPAQUE_TYPES):
            bounded = list(itertools.islice(item, limits.max_sequence_items))
            try:
                next(itertools.islice(item, limits.max_sequence_items, None))
                truncated = True
            except StopIteration:
                pass
            result = []
            charge(2)  # brackets
            for child in reversed(bounded):
                stack.append((depth + 1, "", child, result))
        elif isinstance(item, str):
            text, string_truncated, byte_len = _bounded_string(item, limits.max_string_bytes)
            truncated = truncated or string_truncated
            cleaned, string_redacted = redact_text_counted(text)
            redacted += string_redacted
            result = cleaned
            charge(byte_len + 2)  # quotes
        else:
            result = item
            charge(len(repr(item)) + 2)

        if isinstance(slot, dict):
            slot[item_key] = result
            charge(len(str(item_key).encode("utf-8")) + 3)  # key + quotes + colon
        elif isinstance(slot, list):
            slot.append(result)
            charge(1)  # comma
        else:
            root = result
    return SafeProjection(
        value=root,
        truncated=truncated,
        redaction_count=redacted,
        visited_nodes=visited,
        utf8_bytes=charged_bytes,
    )
