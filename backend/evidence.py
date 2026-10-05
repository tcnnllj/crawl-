"""Versioned Evidence domain (N09).

Evidence is the product-owned, versioned, referenceable evidence layer that
sits between the Result Center and Analysis/Report.  The Result Center keeps
its ownership/discovery/preview/export role; Evidence adds:

- stable logical identity (platform + dataset type + platform record ID, or a
  dedicated internal namespace when the platform ID is missing),
- immutable EvidenceVersion snapshots with provenance and content fingerprint,
- source-integrity states that distinguish verified / changed / missing /
  unverifiable / parse_error / legacy_unverifiable,
- normalized time, metrics and relations with raw values preserved.

Snapshots are bounded and sanitized here; only ResultService /
EvidenceRepository perform capture - no AI/model path ever receives a
filesystem, SQLite or evidence-file capability.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from hashlib import sha256
from typing import Any

from .contract import redact_text, redact_url, sanitize_recursive

SCHEMA_VERSION = 1

# A record whose canonical sanitized serialization exceeds this bound cannot
# be fingerprinted or snapshotted; it is captured as unverifiable instead of
# risking unbounded memory or unbounded database rows.
MAX_EVIDENCE_RECORD_BYTES = 32 * 1024
MAX_EVIDENCE_SNAPSHOT_CHARS = 16_000
MAX_EVIDENCE_CONTENT_CHARS = 8_000
MAX_EVIDENCE_TITLE_CHARS = 1_000
MAX_EVIDENCE_AUTHOR_CHARS = 500
MAX_EVIDENCE_PLATFORM_RECORD_ID_CHARS = 256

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
class EvidenceVersion:
    """One immutable captured observation of one record of one task."""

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


def clean_record_id(value: Any) -> str | None:
    """Bound a platform record ID to its identity representation; None if unusable."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text:
        return None
    return redact_text(text)[:MAX_EVIDENCE_PLATFORM_RECORD_ID_CHARS] or None


def logical_identity(
    platform: str, dataset_type: str, record_id_value: Any, task_id: str, ordinal: int
) -> tuple[str, str | None]:
    """Logical identity: platform + dataset type + platform record ID.

    A missing ID falls back to a dedicated internal namespace
    ``internal:<taskId>:<datasetType>:<absoluteRecordOrdinal>`` that cannot
    collide with a bare platform record ID (the platform prefix separates the
    two spaces).  The dataset type is used instead of the Result Center
    dataset ID because dataset IDs are regenerated UUIDs on re-capture and
    must not destabilize identity.
    """
    candidate = clean_record_id(record_id_value)
    if candidate:
        return f"{platform}:{dataset_type}:{candidate}", candidate
    return f"internal:{task_id}:{dataset_type}:{ordinal}", None


def canonical_serialize(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_fingerprint(sanitized: dict[str, Any]) -> str | None:
    """Deterministic canonical fingerprint of one sanitized raw record.

    None when the record exceeds MAX_EVIDENCE_RECORD_BYTES: oversized records
    are captured as unverifiable instead of being fingerprinted unboundedly.
    """
    canonical = canonical_serialize(sanitized)
    if len(canonical) > MAX_EVIDENCE_RECORD_BYTES:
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
    zero.  Parsed numerics always keep the original raw value; unparseable
    values keep the raw text and a null numeric.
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
        entries.append({
            "name": name, "value": value, "raw": raw,
            "unit": "count" if value is not None else None,
            "missing": False, "observedAt": observed_at,
        })
    return entries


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
) -> dict[str, Any]:
    """Product-owned bounded normalized snapshot for one captured record."""
    legacy = adapter.normalize_result(dataset_type, raw_sanitized)
    record_identity, platform_record_id = logical_identity(
        adapter.definition.id, dataset_type, legacy.get("id"), task_id, ordinal
    )
    captured_iso = captured_at.isoformat()
    time_info = parse_published_time(legacy.get("timestamp"))
    content = legacy.get("content")
    content_truncated = False
    if isinstance(content, str) and len(content) > MAX_EVIDENCE_CONTENT_CHARS:
        content = content[:MAX_EVIDENCE_CONTENT_CHARS]
        content_truncated = True
    title = legacy.get("title")
    if isinstance(title, str):
        title = title[:MAX_EVIDENCE_TITLE_CHARS]
    author = legacy.get("author")
    if isinstance(author, str):
        author = author[:MAX_EVIDENCE_AUTHOR_CHARS]
    source_url = legacy.get("url")
    if not (isinstance(source_url, str) and source_url):
        source_url = _first(raw_sanitized, (
            "url", "note_url", "video_url", "aweme_url", "content_url", "comment_url",
        ))
    if isinstance(source_url, str) and source_url:
        source_url = redact_url(source_url)
    else:
        source_url = None
    snapshot: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "logicalIdentity": record_identity,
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
            "contentId": legacy.get("contentId"),
            "parentId": legacy.get("parentId"),
            "creatorId": _first(raw_sanitized, _CREATOR_ID_KEYS),
            "sourceUrl": source_url,
        },
        "contentHash": content_hash,
    }
    body = json.dumps(
        {**snapshot, "rawSanitized": raw_sanitized},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    if len(body) <= MAX_EVIDENCE_SNAPSHOT_CHARS:
        snapshot["rawSanitized"] = raw_sanitized
        snapshot["snapshotTruncated"] = False
    else:
        snapshot["snapshotTruncated"] = True
    return snapshot


def sanitize_record(raw: dict[str, Any]) -> dict[str, Any]:
    """Recursive sanitizer boundary every captured record passes through."""
    return sanitize_recursive(raw)


def _first(raw: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in raw and raw[key] is not None:
            return sanitize_recursive(raw[key], key)
    return None
