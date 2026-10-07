"""Versioned Evidence domain (N09).

Evidence is the product-owned, versioned, referenceable evidence layer that
sits between the Result Center and Analysis/Report.  The Result Center keeps
its ownership/discovery/preview/export role; Evidence adds:

- stable logical identity (platform + dataset type + platform record ID, or a
  dedicated internal namespace when the platform ID is missing; duplicates of
  a platform ID inside one capture get deterministic absolute-ordinal
  suffixes so every identity is unique),
- immutable EvidenceVersion snapshots with provenance and content fingerprint,
- a separate mutable EvidenceVerification state per version (current source
  observation), so a captured version row is never UPDATEd after insert,
- source-integrity states that distinguish verified / changed / missing /
  unverifiable / parse_error / legacy_unverifiable,
- normalized time, metrics and relations with raw values preserved.

Snapshots are bounded (UTF-8 bytes, live budget consumption) and sanitized
here; only ResultService / EvidenceRepository perform capture - no AI/model
path ever receives a filesystem, SQLite or evidence-file capability.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from hashlib import sha256
from typing import Any

from .contract import (
    BoundedSanitize,
    SanitizeBounds,
    redact_text,
    redact_url,
    sanitize_recursive,
    sanitize_recursive_bounded,
)

SCHEMA_VERSION = 1

# All public limits are UTF-8 byte limits, never character counts: a record
# of 9000 emoji is 36 KiB on disk and must be treated as oversized even
# though it is only 9000 characters.  Budgets are consumed live during the
# bounded walk (see sanitize_recursive_bounded), never after a full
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

EVIDENCE_SANITIZE_BOUNDS = SanitizeBounds(
    max_depth=16,
    max_nodes=4096,
    max_list_items=1024,
    max_dict_items=512,
    max_string_bytes=MAX_EVIDENCE_RECORD_BYTES,
    max_total_bytes=MAX_EVIDENCE_RECORD_BYTES,
)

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
    LEGACY_UNVERIFIABLE = "legacy_unverifiable"


class EvidenceError(RuntimeError):
    code = "EVIDENCE_ERROR"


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
class EvidenceVerification:
    """Mutable per-version observation of the CURRENT source.

    Kept deliberately separate from EvidenceVersion: a captured version is an
    immutable historical fact (snapshot, hash, capture provenance), while a
    verification is the product's latest observation about the source behind
    it (verified / changed / missing / unverifiable / parse_error) and the
    locators used for that observation.  Updating a verification must never
    mutate any captured-version field.
    """

    evidence_version_id: str
    integrity_status: str
    last_verified_at: datetime
    current_source_locator: str | None = None
    current_dataset_locator: str | None = None
    verification_error: str | None = None


@dataclass(frozen=True)
class EvidenceVersion:
    """One immutable captured observation of one record of one task.

    Every field here is a capture-time fact and is never UPDATEd after the
    row is inserted.  `integrity_status` is the integrity AT CAPTURE
    (verified / unverifiable); the current source observation lives in a
    separate EvidenceVerification row and must be read from there.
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


def _truncate_utf8(text: str, max_bytes: int) -> str:
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    return text.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")


def clean_record_id(value: Any) -> str | None:
    """Bound a platform record ID to its identity representation; None if unusable."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    return redact_text(text)[:MAX_EVIDENCE_PLATFORM_RECORD_ID_BYTES] or None


def source_identity_key(platform: str, dataset_type: str, record_id: str) -> str:
    """Unambiguous digest of the base logical source identity.

    The canonical JSON tuple ``["platform-record", platform, datasetType,
    platformRecordId]`` is length-delimited by construction, so distinct
    tuples can never collide through string ambiguity, and SHA-256 makes the
    key fixed-length and opaque.  A crafted platform record ID can therefore
    never collide with a synthetic duplicate marker: duplicates live in the
    separate ``#occ:<ordinal>`` segment of the evidence ID, not in the
    platform-ID namespace.  Engine, task and dataset UUID are deliberately
    NOT part of the key - the same real platform record captured by a
    different engine or task keeps the same logical source identity, while
    each capture keeps its own immutable EvidenceVersion provenance row.
    """
    canonical = json.dumps(
        ["platform-record", platform, dataset_type, record_id],
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def logical_identity(
    platform: str, dataset_type: str, record_id_value: Any, task_id: str, ordinal: int
) -> tuple[str, str | None]:
    """Base logical SOURCE identity (shared by duplicate occurrences).

    ``platform:datasetType:<sha256 digest>`` for records with a platform
    record ID - unambiguous, fixed-length, and immune to crafted-ID
    collisions.  A missing ID falls back to a dedicated internal namespace
    ``internal:<taskId>:<datasetType>:<absoluteRecordOrdinal>`` that cannot
    collide with the platform space (the prefix separates them); there is no
    platform record to identify, so the ordinal is the identity and it is
    already occurrence-unique.  The dataset type is used instead of the
    Result Center dataset ID because dataset IDs are regenerated UUIDs on
    re-capture and must not destabilize identity.
    """
    candidate = clean_record_id(record_id_value)
    if candidate:
        return (
            f"{platform}:{dataset_type}:{source_identity_key(platform, dataset_type, candidate)}",
            candidate,
        )
    return f"internal:{task_id}:{dataset_type}:{ordinal}", None


def occurrence_identity(
    platform: str,
    dataset_type: str,
    record_id_value: Any,
    task_id: str,
    ordinal: int,
    seen: set[str],
) -> tuple[str, str, str | None]:
    """Occurrence-unique evidence identity.

    The first occurrence of a platform record in one dataset keeps
    ``source:<digest>``; later duplicates get ``source:<digest>#occ:<absolute
    ordinal>`` - structurally separated from the digest namespace, so a real
    platform record ID can never collide with a synthetic duplicate marker
    (the pre-remediation ``~dup:<ordinal>`` suffix shared the platform-ID
    namespace and could collide with a crafted real ID).  ``seen`` holds the
    digests already consumed by this dataset walk - built from the current
    logical traversal AND seeded from persistent capture rows, never from
    another function call's in-memory state - so re-capture of the same
    source maps every ordinal to the same identity.  Returns
    (logical_identity, evidence_id, platform_record_id).
    """
    base, candidate = logical_identity(platform, dataset_type, record_id_value, task_id, ordinal)
    if candidate is None:
        return base, base, None
    digest = source_identity_key(platform, dataset_type, candidate)
    if digest in seen:
        evidence_id = f"source:{digest}#occ:{ordinal}"
    else:
        evidence_id = f"source:{digest}"
        seen.add(digest)
    return base, evidence_id, candidate


def canonical_serialize(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_fingerprint(sanitized: dict[str, Any]) -> str | None:
    """Deterministic canonical fingerprint of one sanitized raw record.

    None when the record exceeds MAX_EVIDENCE_RECORD_BYTES of UTF-8 bytes:
    oversized records are captured as unverifiable instead of being
    fingerprinted.  Callers must already have bounded the record (see
    sanitize_recursive_bounded) so this serialization is bounded.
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
    identity_seen: set[str] | None = None,
    existing_identity: tuple[str, str, str | None] | None = None,
    raw_truncated: bool = False,
) -> dict[str, Any]:
    """Product-owned bounded normalized snapshot for one captured record.

    Identity: the caller may pass ``existing_identity``
    (logical_identity, evidence_id, platform_record_id) to REUSE the stored
    identity of an already-captured ordinal - identities are capture-time
    immutable facts, so a re-capture must never renumber them.  Otherwise the
    identity is derived with ``occurrence_identity`` from the walk itself,
    consuming the ``identity_seen`` digest set the caller seeded from
    persistent capture rows plus earlier ordinals of the current traversal.

    The caller must already have bounded `raw_sanitized` through the bounded
    sanitizer; `raw_truncated` reports whether that walk hit a budget (such a
    record must be captured unverifiable and its rawSanitized must not be
    stored as if complete).  Field-level limits (content/title/author/metric
    raw/relations/sourceUrl) are UTF-8 byte limits, and the final serialized
    snapshot is hard-verified against MAX_EVIDENCE_SNAPSHOT_BYTES.
    """
    legacy = adapter.normalize_result(dataset_type, raw_sanitized)
    if existing_identity is not None:
        record_identity, evidence_id, platform_record_id = existing_identity
    else:
        record_identity, evidence_id, platform_record_id = occurrence_identity(
            adapter.definition.id, dataset_type, legacy.get("id"), task_id, ordinal,
            seen=identity_seen if identity_seen is not None else set(),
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
    # bounded, so the reduced form fits by construction; this assert turns a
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


def sanitize_record(raw: dict[str, Any]) -> BoundedSanitize:
    """Bounded sanitizer boundary every captured record passes through.

    Depth/node/item/byte budgets are consumed live while walking; a result
    marked truncated must be captured unverifiable (no fingerprint) and its
    rawSanitized must not be persisted as a complete sanitization.
    """
    return sanitize_recursive_bounded(raw, bounds=EVIDENCE_SANITIZE_BOUNDS)


def _first(raw: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in raw and raw[key] is not None:
            return sanitize_recursive(raw[key], key)
    return None
