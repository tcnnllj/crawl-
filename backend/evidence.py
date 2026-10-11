"""Versioned Evidence domain (N09 / N09-RF).

Evidence is the product-owned, versioned, referenceable evidence layer that
sits between the Result Center and Analysis/Report.  The Result Center keeps
its ownership/discovery/preview/export role; Evidence adds:

- stable logical identity via EvidenceIdentityService (full platform record
  ID hashed verbatim - never truncated first; occurrences carry an opaque
  ``occ:<digest>`` identity derived from (SourceIdentity, captureId,
  absolute ordinal), with no string-suffix magic),
- immutable EvidenceVersion snapshots with provenance, content fingerprint
  AND an immutable CapturedSourceLocator (physical line + byte span for
  JSONL); a captured version row is never UPDATEd after insert,
- a separate mutable CurrentSourceObservation (``evidence_verifications``)
  per version, so verification never touches history,
- source-integrity states: verified / changed / missing / unverifiable /
  parse_error / verification_required / legacy_unverifiable,
- normalized time, metrics and relations with raw values preserved.

Snapshots are bounded (UTF-8 bytes, live budget consumption) and sanitized
through the single SafeSerializer boundary; only the Evidence capture
services / EvidenceRepository perform capture - no AI/model path ever
receives a filesystem, SQLite or evidence-file capability.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from hashlib import sha256
from typing import Any

from .evidence_identity import (
    display_record_id,
    logical_identity,
    occurrence_identity,
    source_identity_key,
)
from .redactor import redact_text, redact_url
from .safe_serializer import SafePolicy, project

SCHEMA_VERSION = 1

# All public limits are UTF-8 byte limits, never character counts: a record
# of 9000 emoji is 36 KiB on disk and must be treated as oversized even
# though it is only 9000 characters.  Budgets are consumed live during the
# bounded walk (see SafeSerializer.project), never after a full
# serialization.
MAX_EVIDENCE_RECORD_BYTES = 32 * 1024
MAX_EVIDENCE_SNAPSHOT_BYTES = 16 * 1024
MAX_EVIDENCE_CONTENT_BYTES = 8 * 1024
MAX_EVIDENCE_TITLE_BYTES = 1 * 1024
MAX_EVIDENCE_AUTHOR_BYTES = 512
MAX_EVIDENCE_PLATFORM_RECORD_ID_BYTES = 256
MAX_EVIDENCE_URL_BYTES = 2 * 1024
MAX_EVIDENCE_METRIC_RAW_BYTES = 256
MAX_EVIDENCE_RELATION_ID_BYTES = 256

# ``None`` is a real source-ID value meaning "missing".  A dedicated sentinel
# lets build_evidence_snapshot preserve that fact while remaining compatible
# with callers that do not yet provide an unsanitized source ID.
_IDENTITY_UNSET = object()

EVIDENCE_POLICY = SafePolicy(
    max_depth=16,
    max_nodes=4096,
    max_mapping_items=512,
    max_sequence_items=1024,
    max_string_bytes=MAX_EVIDENCE_RECORD_BYTES,
    max_total_bytes=MAX_EVIDENCE_RECORD_BYTES,
)

# Budget constants (compat alias for the single SafeSerializer policy; new
# code uses SafePolicy/EVIDENCE_POLICY directly).
EVIDENCE_SANITIZE_BOUNDS = EVIDENCE_POLICY

_METRIC_FIELDS = ("likes", "comments", "collects", "shares")
_CREATOR_ID_KEYS = ("user_id", "author_id", "creator_id", "userid", "authorId", "creatorId")
_CN_MULTIPLIERS = {"万": 10_000, "亿": 100_000_000}
_NUMBER_PATTERN = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")
_CN_NUMBER_PATTERN = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([万亿])\s*$")
_TIME_FORMATS = (
    ("%Y-%m-%d %H:%M:%S", "second"),
    ("%Y-%m-%dT%H:%M:%S", "second"),
    ("%Y-%m-%d %H:%M", "minute"),
    ("%Y-%m-%dT%H:%M", "minute"),
    ("%Y-%m-%d", "day"),
)


class EvidenceIntegrityStatus(str, Enum):
    VERIFIED = "verified"
    CHANGED = "changed"
    MISSING = "missing"
    UNVERIFIABLE = "unverifiable"
    PARSE_ERROR = "parse_error"
    # The stored observation cannot be trusted as current (e.g. the source
    # changed but no bounded verification is possible); the caller must
    # re-verify before the state may be presented as current.
    VERIFICATION_REQUIRED = "verification_required"
    LEGACY_UNVERIFIABLE = "legacy_unverifiable"


class EvidenceError(RuntimeError):
    code = "EVIDENCE_ERROR"


class EvidenceUnavailable(EvidenceError):
    """The Evidence repository could not serve a managed dataset.

    Fail-closed: a managed dataset must NEVER degrade to the legacy raw read
    when its metadata/repository fails - the safe error is surfaced instead.
    """

    code = "EVIDENCE_UNAVAILABLE"


class EvidenceMetadataMissing(EvidenceError):
    """The ResultFile classification metadata is missing or corrupt."""

    code = "EVIDENCE_METADATA_MISSING"


class EvidenceMetadataCorrupt(EvidenceMetadataMissing):
    """Capture metadata contradicts its ResultFile or immutable provenance."""

    code = "EVIDENCE_METADATA_CORRUPT"


@dataclass(frozen=True)
class EvidenceProvenance:
    """Where and by what this record was captured; never fabricated for history."""

    task_id: str
    dataset_id: str
    dataset_type: str
    record_ordinal: int
    engine_id: str | None
    engine_version: str | None
    operation: str | None
    captured_at: datetime

    def as_dict(self) -> dict[str, Any]:
        return {
            "taskId": self.task_id,
            "datasetId": self.dataset_id,
            "datasetType": self.dataset_type,
            "recordOrdinal": self.record_ordinal,
            "engineId": self.engine_id,
            "engineVersion": self.engine_version,
            "operation": self.operation,
            "capturedAt": self.captured_at.isoformat(),
        }


@dataclass(frozen=True)
class CapturedSourceLocator:
    """Immutable capture-time physical source locator (N09-RF).

    Recorded during capture and frozen with the EvidenceVersion row; a
    verification uses it to re-read the EXACT captured span (``seek(byte_start)``,
    read ``byte_end - byte_start`` bytes) so a legal append never requires a
    tail scan and verification cost scales with owned evidence, not with the
    whole shared daily file.  Non-JSONL formats may leave byte fields None
    (their verification stays conservative - capability difference is
    explicit, never silent).
    """

    format: str
    source_locator: str
    physical_line: int | None = None
    byte_start: int | None = None
    byte_end: int | None = None
    logical_ordinal: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "sourceLocator": self.source_locator,
            "physicalLine": self.physical_line,
            "byteStart": self.byte_start,
            "byteEnd": self.byte_end,
            "logicalOrdinal": self.logical_ordinal,
        }


@dataclass(frozen=True)
class EvidenceReference:
    """Read-only per-record evidence projection exposed to preview/analysis."""

    evidence_id: str
    evidence_version_id: str
    integrity_status: str
    logical_identity: str
    provenance: EvidenceProvenance

    def as_dict(self) -> dict[str, Any]:
        return {
            "evidenceId": self.evidence_id,
            "evidenceVersionId": self.evidence_version_id,
            "integrityStatus": self.integrity_status,
            "logicalIdentity": self.logical_identity,
            "provenance": self.provenance.as_dict(),
        }


@dataclass(frozen=True)
class CurrentSourceObservation:
    """Mutable per-version observation of the CURRENT source.

    Kept deliberately separate from EvidenceVersion: a captured version is an
    immutable historical fact (snapshot, hash, capture provenance, captured
    source locator), while an observation is the product's latest state about
    the source behind it (verified / changed / missing / unverifiable /
    parse_error / verification_required) and the locators used for that
    observation.  Updating an observation must never mutate any
    captured-version field.
    """

    evidence_version_id: str
    integrity_status: str
    last_verified_at: datetime
    current_source_locator: str | None = None
    current_dataset_locator: str | None = None
    verification_error: str | None = None


# Backward-compatible name for the pre-refactor mutable observation type.
EvidenceVerification = CurrentSourceObservation


@dataclass(frozen=True)
class EvidenceVersion:
    """One immutable captured observation of one record of one task.

    Every field here is a capture-time fact and is never UPDATEd after the
    row is inserted.  ``integrity_status`` is the integrity AT CAPTURE
    (verified / unverifiable); the current source observation lives in a
    separate ``evidence_verifications`` row and must be read from there.
    ``physical_line`` / ``source_byte_start`` / ``source_byte_end`` are the
    immutable CapturedSourceLocator columns (JSONL byte-span provenance).
    """

    evidence_version_id: str
    evidence_id: str
    schema_version: int
    platform: str
    dataset_type: str
    platform_record_id: str | None
    logical_identity: str
    task_id: str
    dataset_id: str
    record_ordinal: int
    engine_id: str | None
    engine_version: str | None
    operation: str | None
    captured_at: datetime
    content_hash: str | None
    integrity_status: str
    snapshot_json: str | None
    created_at: datetime
    physical_line: int | None = None
    source_byte_start: int | None = None
    source_byte_end: int | None = None
    # Migration preserves the old snapshot namespace without rewriting history.
    legacy_dataset_id: str | None = None

    def snapshot(self) -> dict[str, Any] | None:
        if not self.snapshot_json:
            return None
        try:
            return json.loads(self.snapshot_json)
        except json.JSONDecodeError:
            return None

    def provenance(self) -> EvidenceProvenance:
        return EvidenceProvenance(
            self.task_id, self.dataset_id, self.dataset_type, self.record_ordinal,
            self.engine_id, self.engine_version, self.operation, self.captured_at,
        )

    def source_locator(self) -> CapturedSourceLocator:
        return CapturedSourceLocator(
            format="jsonl" if self.source_byte_start is not None else "",
            source_locator="",
            physical_line=self.physical_line,
            byte_start=self.source_byte_start,
            byte_end=self.source_byte_end,
            logical_ordinal=self.record_ordinal,
        )


def _truncate_utf8(text: str, max_bytes: int) -> str:
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    return text.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")


def clean_record_id(value: Any) -> str | None:
    """Display form of a platform record ID; the identity input never truncates."""
    return display_record_id(value)


def canonical_serialize(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_fingerprint(sanitized: dict[str, Any]) -> str | None:
    """Deterministic canonical fingerprint of one sanitized raw record.

    None when the record exceeds MAX_EVIDENCE_RECORD_BYTES of UTF-8 bytes:
    oversized records are captured as unverifiable instead of being
    fingerprinted.  Callers must already have bounded the record (see
    SafeSerializer.project) so this serialization is bounded.
    """
    canonical = canonical_serialize(sanitized)
    if len(canonical.encode("utf-8")) > MAX_EVIDENCE_RECORD_BYTES:
        return None
    return sha256(canonical.encode("utf-8")).hexdigest()


def _tz_offset(value: datetime) -> str:
    offset = value.utcoffset()
    if offset is None or not offset:
        return "UTC"
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    hours, remainder = divmod(abs(total), 3600)
    minutes = remainder // 60
    return f"{sign}{hours:02d}:{minutes:02d}"


def _iso_precision(text: str) -> str:
    time_part = ""
    if " " in text:
        time_part = text.rsplit(" ", 1)[1]
    elif "T" in text:
        time_part = text.rsplit("T", 1)[1]
    if time_part.count(":") >= 2:
        return "second"
    if time_part.count(":") == 1:
        return "minute"
    return "day"


def parse_published_time(value: Any) -> dict[str, Any]:
    """Conservative normalized time: never pretends more precision than the source.

    Returns publishedAt (ISO, offset only when the source carries one), the
    preserved raw value, the timezone when known, and the precision actually
    supported by the source format (second/minute/day/unknown).
    """
    if value is None:
        return {"publishedAt": None, "publishedAtRaw": None, "timezone": None, "timePrecision": "unknown"}
    if isinstance(value, bool):
        return {"publishedAt": None, "publishedAtRaw": str(value), "timezone": None, "timePrecision": "unknown"}
    if isinstance(value, (int, float)):
        raw = str(value)
        seconds: float
        if 1e9 <= value < 1e11:
            seconds = float(value)
        elif 1e11 <= value < 1e14:
            seconds = float(value) / 1000
        else:
            return {"publishedAt": None, "publishedAtRaw": raw, "timezone": None, "timePrecision": "unknown"}
        try:
            parsed = datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return {"publishedAt": None, "publishedAtRaw": raw, "timezone": None, "timePrecision": "unknown"}
        return {"publishedAt": parsed.isoformat(), "publishedAtRaw": raw, "timezone": "UTC", "timePrecision": "second"}
    text = str(value).strip()
    if not text:
        return {"publishedAt": None, "publishedAtRaw": None, "timezone": None, "timePrecision": "unknown"}
    raw = text[:64]
    try:
        parsed = datetime.fromisoformat(text)
        timezone_name = _tz_offset(parsed) if parsed.tzinfo is not None else None
        return {
            "publishedAt": parsed.isoformat(), "publishedAtRaw": raw,
            "timezone": timezone_name, "timePrecision": _iso_precision(text),
        }
    except ValueError:
        pass
    for pattern, precision in _TIME_FORMATS:
        try:
            parsed = datetime.strptime(text, pattern)
            return {
                "publishedAt": parsed.isoformat(), "publishedAtRaw": raw,
                "timezone": None, "timePrecision": precision,
            }
        except ValueError:
            continue
    return {"publishedAt": None, "publishedAtRaw": raw, "timezone": None, "timePrecision": "unknown"}


def _parse_metric_value(raw: Any) -> float | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str):
        match = _CN_NUMBER_PATTERN.match(raw)
        if match:
            return float(match.group(1)) * _CN_MULTIPLIERS[match.group(2)]
        match = _NUMBER_PATTERN.match(raw)
        if match:
            return float(match.group(1))
    return None


def metric_entries(legacy: dict[str, Any], observed_at: str) -> list[dict[str, Any]]:
    """Metric list with name/value/raw/unit/missing/observedAt semantics.

    A missing metric is an explicit entry with missing=True, never an implicit
    zero.  Parsed numerics always keep the original raw value (bounded to
    MAX_EVIDENCE_METRIC_RAW_BYTES of UTF-8); unparseable values keep the raw
    text and a null numeric.  The numeric is parsed from the ORIGINAL raw
    text, never from the bounded copy.
    """
    entries: list[dict[str, Any]] = []
    for name in _METRIC_FIELDS:
        raw = legacy.get(name)
        if raw is None:
            entries.append({
                "name": name, "value": None, "raw": None, "unit": None,
                "missing": True, "observedAt": observed_at,
            })
            continue
        value = _parse_metric_value(raw)
        bounded_raw = (
            _truncate_utf8(str(raw), MAX_EVIDENCE_METRIC_RAW_BYTES)
            if not isinstance(raw, (int, float))
            else raw
        )
        entries.append({
            "name": name, "value": value, "raw": bounded_raw,
            "unit": "count" if value is not None else None,
            "missing": False, "observedAt": observed_at,
        })
    return entries


def _bounded_relation(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (int, float, bool)):
        return value
    return _truncate_utf8(str(value), MAX_EVIDENCE_RELATION_ID_BYTES) or None


def build_evidence_snapshot(
    adapter: Any,
    dataset_type: str,
    raw_sanitized: dict[str, Any],
    *,
    task_id: str,
    dataset_id: str,
    ordinal: int,
    engine_id: str | None,
    engine_version: str | None,
    operation: str | None,
    captured_at: datetime,
    content_hash: str | None,
    existing_identity: tuple[str, str, str | None] | None = None,
    raw_truncated: bool = False,
    capture_id: str | None = None,
    source_record_id: Any = _IDENTITY_UNSET,
) -> dict[str, Any]:
    """Product-owned bounded normalized snapshot for one captured record.

    Identity: the caller may pass ``existing_identity``
    (logical_identity, evidence_id, platform_record_id) to REUSE the stored
    identity of an already-captured ordinal - identities are capture-time
    immutable facts, so a re-capture must never renumber them.  Otherwise the
    identity is derived with EvidenceIdentityService: the FULL platform
    record ID enters the SourceIdentity hash verbatim (never truncated
    first), and the OccurrenceIdentity derives deterministically from
    (source digest, captureId, absolute ordinal) - no in-memory registry.
    ``source_record_id`` is the optional, unsanitized adapter-normalized ID
    used only for identity hashing; it is never persisted verbatim. Omitting
    it preserves the legacy caller behavior of using the sanitized ID.

    The caller must already have bounded `raw_sanitized` through the single
    SafeSerializer boundary; `raw_truncated` reports whether that walk hit a
    budget (such a record must be captured unverifiable and its rawSanitized
    must not be stored as if complete).  Field-level limits
    (content/title/author/metric raw/relations/sourceUrl) are UTF-8 byte
    limits, and the final serialized snapshot is hard-verified against
    MAX_EVIDENCE_SNAPSHOT_BYTES.
    """
    legacy = adapter.normalize_result(dataset_type, raw_sanitized)
    if existing_identity is not None:
        record_identity, evidence_id, platform_record_id = existing_identity
    else:
        identity_record_id = (
            legacy.get("id") if source_record_id is _IDENTITY_UNSET else source_record_id
        )
        record_identity, evidence_id, platform_record_id = occurrence_identity(
            adapter.definition.id, dataset_type, identity_record_id, task_id, ordinal,
            capture_id=capture_id or dataset_id,
        )
    captured_iso = captured_at.isoformat()
    time_info = parse_published_time(legacy.get("timestamp"))
    content = legacy.get("content")
    content_truncated = False
    if isinstance(content, str):
        bounded = _truncate_utf8(content, MAX_EVIDENCE_CONTENT_BYTES)
        content_truncated = bounded != content
        content = bounded
    title = legacy.get("title")
    if isinstance(title, str):
        title = _truncate_utf8(title, MAX_EVIDENCE_TITLE_BYTES)
    author = legacy.get("author")
    if isinstance(author, str):
        author = _truncate_utf8(author, MAX_EVIDENCE_AUTHOR_BYTES)
    source_url = legacy.get("url")
    if not (isinstance(source_url, str) and source_url):
        source_url = _first(raw_sanitized, (
            "url", "note_url", "video_url", "aweme_url", "content_url", "comment_url",
        ))
    if isinstance(source_url, str) and source_url:
        source_url = _truncate_utf8(redact_url(source_url), MAX_EVIDENCE_URL_BYTES) or None
    else:
        source_url = None
    snapshot: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "logicalIdentity": record_identity,
        "evidenceId": evidence_id,
        "platform": adapter.definition.id,
        "datasetType": dataset_type,
        "platformRecordId": platform_record_id,
        "taskId": task_id,
        "datasetId": dataset_id,
        "recordOrdinal": ordinal,
        "engineId": engine_id,
        "engineVersion": engine_version,
        "operation": operation,
        "capturedAt": captured_iso,
        "publishedAt": time_info["publishedAt"],
        "publishedAtRaw": time_info["publishedAtRaw"],
        "timezone": time_info["timezone"],
        "timePrecision": time_info["timePrecision"],
        "title": title,
        "content": content,
        "contentTruncated": content_truncated,
        "author": author,
        "metrics": metric_entries(legacy, captured_iso),
        "relations": {
            "contentId": _bounded_relation(legacy.get("contentId")),
            "parentId": _bounded_relation(legacy.get("parentId")),
            "creatorId": _bounded_relation(_first(raw_sanitized, _CREATOR_ID_KEYS)),
            "sourceUrl": source_url,
        },
        "contentHash": content_hash,
    }
    if not raw_truncated:
        body = json.dumps(
            {**snapshot, "rawSanitized": raw_sanitized},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        if len(body.encode("utf-8")) <= MAX_EVIDENCE_SNAPSHOT_BYTES:
            snapshot["rawSanitized"] = raw_sanitized
            snapshot["snapshotTruncated"] = False
            return snapshot
    snapshot["snapshotTruncated"] = True
    # Hard guarantee: even the reduced snapshot must fit the byte budget.
    # Metrics raw values, relations and every string field above are already
    # bounded, so the reduced form fits by construction; this raise turns a
    # future budget regression into a loud capture failure (unverifiable)
    # instead of an oversized persisted row.
    core = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(core.encode("utf-8")) > MAX_EVIDENCE_SNAPSHOT_BYTES:
        raise EvidenceError("evidence snapshot exceeds the serialized byte budget")
    return snapshot


def snapshot_projection(
    adapter: Any, dataset_type: str, snapshot: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Rebuild the Result Center normalized/raw projections from a snapshot.

    Historical content authority for evidence-backed records is the immutable
    snapshot; the projection the UI/Analysis/export consume must therefore be
    derived here, never from the current raw source.  When rawSanitized is
    present the normalized record is rebuilt through the platform adapter so
    the shape is byte-compatible with legacy source reads; otherwise a
    minimal equivalent shape is derived from the bounded snapshot fields.
    """
    raw = snapshot.get("rawSanitized")
    if isinstance(raw, dict):
        normalized = adapter.normalize_result(dataset_type, raw)
        return normalized, raw
    relations = snapshot.get("relations") or {}
    metrics = {}
    for entry in snapshot.get("metrics") or []:
        if entry.get("missing"):
            continue
        metrics[entry["name"]] = entry["raw"] if entry["raw"] is not None else entry["value"]
    raw_text = snapshot.get("publishedAtRaw")
    timestamp = raw_text if raw_text is not None else snapshot.get("publishedAt")
    source_url = relations.get("sourceUrl")
    legacy = {
        "id": snapshot.get("platformRecordId"),
        "title": snapshot.get("title"),
        "content": snapshot.get("content"),
        "author": snapshot.get("author"),
        "url": source_url,
        "publishTime": timestamp,
        "likes": metrics.get("likes"),
        "comments": metrics.get("comments"),
        "collects": metrics.get("collects"),
        "shares": metrics.get("shares"),
    }
    normalized = {
        **legacy,
        "id": legacy["id"],
        "platform": snapshot.get("platform"),
        "dataset": snapshot.get("datasetType"),
        "author": legacy["author"],
        "content": legacy["content"],
        "timestamp": timestamp,
        "metrics": metrics,
        "source_url": source_url,
        "raw_sanitized": {},
    }
    return normalized, {}


def sanitize_record(raw: dict[str, Any]) -> Any:
    """The single SafeSerializer boundary every captured record passes through.

    Depth/node/item/byte budgets are consumed live while walking; a result
    marked truncated must be captured unverifiable (no fingerprint) and its
    rawSanitized must not be persisted as a complete sanitization.
    """
    return project(raw, policy=EVIDENCE_POLICY)


def _first(raw: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in raw and raw[key] is not None:
            return project(raw[key], key, policy=EVIDENCE_POLICY).value
    return None
