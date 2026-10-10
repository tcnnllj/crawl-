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
  ``sorted(...)`` and ``dict(mapping)`` copies are forbidden. A Sequence is
  consumed through one iterator, never copied whole first.
- Depth / visited nodes / per-container item counts / accumulated UTF-8
  bytes are consumed LIVE during the walk.  A 250k-key custom Mapping costs
  ``max_mapping_items`` (+1 truncation probe) iterator polls, not 250k.
- Sensitive keys replace the WHOLE value with ``***`` without descending
  (structured redaction is the primary secret defense; free-text redaction
  is applied to surviving scalar strings).
- Oversized strings are bounded from a small character prefix before UTF-8
  encoding, so a multi-megabyte input never causes a multi-megabyte encode.
- Opaque binary values and arbitrary objects are replaced with a small type
  label; their potentially unbounded ``repr`` is never evaluated.
- ``truncated=True`` means the projection is NOT a complete faithful
  sanitization: such a value must never be fingerprinted or presented as
  verified content.
"""
from __future__ import annotations

import json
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

    def __post_init__(self) -> None:
        """Budgets are limits, never Python slice offsets.

        A negative string bound would turn ``text[:bound + 1]`` into a
        near-full slice and defeat the work guarantee on an untrusted large
        string.  Reject invalid policies at construction rather than trying
        to recover after work has already happened.
        """
        for name in (
            "max_depth",
            "max_nodes",
            "max_mapping_items",
            "max_sequence_items",
        ):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        for name in ("max_string_bytes", "max_total_bytes"):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, int) or isinstance(value, bool) or value < 0
            ):
                raise ValueError(f"{name} must be a non-negative integer or None")
        if self.max_total_bytes is not None and self.max_total_bytes < 2:
            # No JSON value can occupy fewer than two bytes (``""``).
            # Reject an impossible wire budget rather than returning a value
            # that callers would serialize beyond its advertised bound.
            raise ValueError("max_total_bytes must be at least 2 or None")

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
_MAX_EXACT_SCALAR_BYTES = 1024


def _bounded_string(text: str, max_bytes: int | None) -> tuple[str, bool, int]:
    """UTF-8 byte bound without encoding an unbounded input.

    ``max_bytes=None`` disables the string bound (compat wrappers that must
    not truncate their input).
    """
    if max_bytes is None:
        return text, False, _unbounded_utf8_size(text)

    # Every UTF-8 code point costs at least one byte.  N + 1 code points are
    # enough both to build a safe N-byte prefix and to prove that a longer
    # ASCII string was truncated.  Never encode the complete `text`.
    prefix = text[:max_bytes + 1]
    encoded_prefix = prefix.encode("utf-8")
    if len(prefix) == len(text) and len(encoded_prefix) <= max_bytes:
        return text, False, len(encoded_prefix)
    bounded = encoded_prefix[:max_bytes].decode("utf-8", errors="ignore")
    return bounded, True, len(bounded.encode("utf-8"))


def _unbounded_utf8_size(text: str) -> int:
    """Compatibility-only accounting when a caller intentionally has no bound."""
    return len(text.encode("utf-8"))


def _json_string_byte_upper_bound(text: str) -> int:
    """Conservative UTF-8 size of compact ``ensure_ascii=False`` JSON text.

    Counting source UTF-8 bytes is not enough: control characters, quotes,
    and backslashes expand when the safe projection is persisted as JSON.
    This only receives an already bounded string, so the character walk is
    itself bounded.  Short JSON escapes such as ``\n`` are deliberately
    charged as their six-byte ``\u000a`` upper bound.
    """
    size = 2  # JSON quotes
    for char in text:
        if char in {'"', "\\"}:
            size += 2
        elif ord(char) <= 0x1F:
            size += 6
        else:
            size += len(char.encode("utf-8"))
    return size


def _bounded_json_string(text: str, max_bytes: int | None) -> tuple[str, bool, int]:
    """Keep the largest safe prefix whose serialized JSON stays bounded."""
    if max_bytes is None:
        return text, False, _json_string_byte_upper_bound(text)
    if max_bytes < 2:
        return "", bool(text), 2
    size = 2
    pieces: list[str] = []
    for char in text:
        if char in {'"', "\\"}:
            char_size = 2
        elif ord(char) <= 0x1F:
            char_size = 6
        else:
            char_size = len(char.encode("utf-8"))
        if size + char_size > max_bytes:
            return "".join(pieces), True, size
        pieces.append(char)
        size += char_size
    return text, False, size


def _opaque_label(value: Any, kind: str = "opaque") -> tuple[str, int]:
    """Small, non-leaking representation for a value we must not stringify.

    Calling ``repr``/``str`` on an untrusted object can allocate an arbitrary
    amount of data (and can execute application-defined code).  A bounded
    type label preserves enough diagnostic context without inspecting the
    value itself.  Even a pathologically long custom class name is bounded
    before it is encoded.
    """
    name, _, _ = _bounded_string(type(value).__name__, 96)
    label = f"<{kind}:{name or 'value'}>"
    return label, len(label.encode("utf-8"))


def _scalar_value(value: Any, policy: SafePolicy) -> tuple[Any, bool, int]:
    """Return a JSON-safe scalar without unbounded representation work."""
    if value is None:
        return None, False, 4
    if type(value) is bool:
        return value, False, 4 if value else 5
    if type(value) is float:
        # The base float representation is bounded; avoid a subclass's
        # user-defined ``__repr__`` by accepting only the exact built-in.
        text = float.__repr__(value)
        return value, False, len(text)
    if type(value) is int:
        # Decimal digits never exceed bit_length (plus a possible sign).
        # Only stringify a value whose output is provably small before the
        # conversion; large integers become opaque rather than consuming an
        # unbounded decimal representation.
        policy_bound = min(
            _MAX_EXACT_SCALAR_BYTES,
            policy.max_string_bytes if policy.max_string_bytes is not None else _MAX_EXACT_SCALAR_BYTES,
            policy.max_total_bytes if policy.max_total_bytes is not None else _MAX_EXACT_SCALAR_BYTES,
        )
        if value.bit_length() + (1 if value < 0 else 0) <= policy_bound:
            text = int.__repr__(value)
            return value, False, len(text)
    label, size = _opaque_label(value)
    return label, True, size


def _mapping_key(
    value: Any, policy: SafePolicy, *, max_bytes: int | None = None
) -> tuple[str, bool, int]:
    """Produce a bounded mapping key without evaluating arbitrary ``str``."""
    raw_limit = policy.max_string_bytes
    if max_bytes is not None:
        raw_limit = max_bytes if raw_limit is None else min(max_bytes, raw_limit)
    serialized_limit = max_bytes if max_bytes is not None else policy.max_string_bytes
    if isinstance(value, str):
        key, key_truncated, _ = _bounded_string(value, raw_limit)
        key, json_truncated, size = _bounded_json_string(key, serialized_limit)
        return key, key_truncated or json_truncated, size
    label, _ = _opaque_label(value, "key")
    label, _, _ = _bounded_string(label, raw_limit)
    label, json_truncated, size = _bounded_json_string(label, serialized_limit)
    # A non-string key cannot be faithfully represented in JSON and may have
    # had sensitive semantics.  Redact its value rather than guessing.
    return label, True, size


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
    # Entries: (depth, key, value, parent slot or None for the root,
    # force-redaction, mapping-key-already-charged). Mapping keys are normalized before they reach the
    # redactor so neither a giant key nor a hostile ``__str__`` can bypass
    # the live work limit.
    root_key, root_key_truncated, _ = _mapping_key(
        key, limits, max_bytes=limits.max_total_bytes
    )
    stack: list[tuple[int, str, Any, Any, bool, bool]] = [
        (0, root_key, value, None, root_key_truncated, False)
    ]
    root: Any = None

    def charge(size: int) -> None:
        nonlocal truncated, charged_bytes
        charged_bytes += size
        if limits.max_total_bytes is not None and charged_bytes > limits.max_total_bytes:
            truncated = True

    def charge_result(size: int, slot: Any, item_key: str, key_charged: bool) -> bool:
        """Reserve output bytes before touching an untrusted value."""
        nonlocal truncated
        placement = 1 if isinstance(slot, list) else (
            0 if key_charged or not isinstance(slot, dict)
            else _json_string_byte_upper_bound(item_key) + 2
        )
        if (
            limits.max_total_bytes is not None
            and charged_bytes + size + placement > limits.max_total_bytes
        ):
            truncated = True
            return False
        charge(size + placement)
        return True

    def result_capacity(slot: Any, item_key: str, key_charged: bool) -> int | None:
        if limits.max_total_bytes is None:
            return None
        placement = 1 if isinstance(slot, list) else (
            0 if key_charged or not isinstance(slot, dict)
            else _json_string_byte_upper_bound(item_key) + 2
        )
        return limits.max_total_bytes - charged_bytes - placement

    while stack:
        depth, item_key, item, slot, force_redaction, key_charged = stack.pop()
        visited += 1
        if visited > limits.max_nodes or (
            limits.max_total_bytes is not None and charged_bytes >= limits.max_total_bytes
        ):
            truncated = True
            break
        if force_redaction or is_sensitive_key(item_key):
            if not charge_result(_json_string_byte_upper_bound(REDACTION), slot, item_key, key_charged):
                break
            result: Any = REDACTION
            redacted += 1
        elif depth > limits.max_depth:
            if not charge_result(_json_string_byte_upper_bound(_TRUNCATION_MARKER), slot, item_key, key_charged):
                break
            truncated = True
            result = _TRUNCATION_MARKER
        elif isinstance(item, Mapping):
            # Bounded traversal: read AT MOST max_mapping_items entries live
            # from the original items() iterator (source insertion order for
            # dicts).  Never materialize the whole mapping first - a
            # 250k-key custom Mapping must cost max_mapping_items + 1
            # iterator polls, not 250k.  The +1 poll is the truncation
            # probe: one extra entry proves the mapping was wider than the
            # budget (this avoids ever calling len() on an arbitrary
            # Mapping, which may be missing or expensive).
            bounded: list[tuple[str, Any, bool]] = []
            if not charge_result(2, slot, item_key, key_charged):
                break
            iterator = iter(item.items())
            stopped_for_budget = False
            if limits.max_total_bytes is not None and charged_bytes >= limits.max_total_bytes:
                truncated = True
                stopped_for_budget = True
            for _ in range(limits.max_mapping_items):
                if stopped_for_budget:
                    break
                try:
                    child_key, child = next(iterator)
                except StopIteration:
                    break
                if limits.max_total_bytes is not None:
                    # Reserve colon/comma syntax before touching the key. This
                    # bounds every key slice/encode by the LIVE remaining
                    # output budget instead of normalizing 512 large keys
                    # and only then noticing the total limit.
                    remaining_for_key = limits.max_total_bytes - charged_bytes - 2
                    if remaining_for_key < 2:
                        truncated = True
                        stopped_for_budget = True
                        break
                else:
                    remaining_for_key = None
                safe_key, key_truncated, key_size = _mapping_key(
                    child_key, limits, max_bytes=remaining_for_key
                )
                truncated = truncated or key_truncated
                charge(key_size + 2)  # serialized key + colon + comma
                bounded.append((safe_key, child, key_truncated))
            if not stopped_for_budget:
                try:
                    next(iterator)
                    truncated = True
                except StopIteration:
                    pass
            result = {}
            # Reversed push keeps the projected dict in source order.
            for safe_key, child, key_truncated in reversed(bounded):
                stack.append((depth + 1, safe_key, child, result, key_truncated, True))
        elif isinstance(item, Sequence) and not isinstance(item, _OPAQUE_TYPES):
            # A custom Sequence can return a fresh iterator for every
            # iteration.  Keep exactly one iterator so the truncation probe
            # costs one additional access rather than a second traversal.
            bounded = []
            if not charge_result(2, slot, item_key, key_charged):
                break
            if limits.max_total_bytes is not None and charged_bytes >= limits.max_total_bytes:
                truncated = True
                result = []
                if isinstance(slot, dict):
                    slot[item_key] = result
                elif isinstance(slot, list):
                    slot.append(result)
                else:
                    root = result
                continue
            iterator = iter(item)
            for _ in range(limits.max_sequence_items):
                try:
                    bounded.append(next(iterator))
                except StopIteration:
                    break
            try:
                next(iterator)
                truncated = True
            except StopIteration:
                pass
            result = []
            for child in reversed(bounded):
                stack.append((depth + 1, "", child, result, False, False))
        elif isinstance(item, str):
            capacity = result_capacity(slot, item_key, key_charged)
            if capacity is not None and capacity < 2:
                truncated = True
                break
            raw_limit = limits.max_string_bytes
            if capacity is not None:
                raw_limit = capacity if raw_limit is None else min(raw_limit, capacity)
            text, string_truncated, _ = _bounded_string(item, raw_limit)
            cleaned, string_redacted = redact_text_counted(text)
            cleaned, cleaned_truncated, _ = _bounded_string(cleaned, raw_limit)
            json_limit = capacity if capacity is not None else limits.max_string_bytes
            cleaned, json_truncated, byte_len = _bounded_json_string(cleaned, json_limit)
            truncated = truncated or string_truncated or cleaned_truncated or json_truncated
            redacted += string_redacted
            if not charge_result(byte_len, slot, item_key, key_charged):
                break
            result = cleaned
        else:
            result, scalar_truncated, _ = _scalar_value(item, limits)
            truncated = truncated or scalar_truncated
            if isinstance(result, str):
                scalar_size = _json_string_byte_upper_bound(result)
            else:
                # JSON spells non-finite floats as Infinity/-Infinity/NaN,
                # which can exceed ``float.__repr__``; charge the wire form.
                scalar_size = len(json.dumps(result, ensure_ascii=False).encode("utf-8"))
            if not charge_result(scalar_size, slot, item_key, key_charged):
                break

        if isinstance(slot, dict):
            slot[item_key] = result
        elif isinstance(slot, list):
            slot.append(result)
        else:
            root = result
    if root is None and truncated and limits.max_total_bytes is not None:
        # A scalar such as ``None`` or ``-Infinity`` may not fit a tiny but
        # valid JSON budget.  Use the smallest JSON value rather than leak
        # past the configured output ceiling.
        root = ""
        charged_bytes = max(charged_bytes, 2)
    return SafeProjection(
        value=root,
        truncated=truncated,
        redaction_count=redacted,
        visited_nodes=visited,
        utf8_bytes=charged_bytes,
    )
