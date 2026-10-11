"""EvidenceIdentityService: the single identity authority (N09-RF).

Four deliberately separated layers:

- **FULL platformRecordId** - the identity INPUT.  It is NEVER truncated
  before hashing (DISTINCT_SOURCE_IDS_NEVER_COLLIDE): up to
  ``MAX_IDENTITY_INPUT_BYTES`` of UTF-8 the full ID enters the canonical
  hash verbatim; beyond that the full raw bytes are hashed streaming (a
  chunked SHA-256 over the original bytes) and THAT digest enters the
  canonical tuple, so two distinct full IDs can never collide through
  display truncation.
- **displayPlatformRecordId** - sanitized and truncated (256 B UTF-8) for
  DISPLAY and snapshot metadata only; it never feeds an identity hash.
- **SourceIdentity** - ``SHA256(canonical_json(["platform-record", platform,
  datasetType, fullPlatformRecordId]))``.  The same real platform record
  captured by a different engine or task keeps the SAME SourceIdentity
  (engine/task/dataset UUID are deliberately not part of it).
- **OccurrenceIdentity** - ``SHA256(canonical_json(["occurrence",
  sourceDigest | internalNamespace, captureId, absoluteOrdinal]))``.  Every
  occurrence in one capture is structurally unique by absolute ordinal -
  duplicates of one platform ID inside a capture share the SourceIdentity
  but keep distinct OccurrenceIdentities, with no string-suffix magic
  (``#occ:`` / ``~dup:`` are gone, so a crafted real ID containing those
  strings can never collide with a synthetic identity).

``evidence_id`` is the opaque digest form ``occ:<hex>``; the human-readable
``platform:datasetType:<digest>`` base stays the shared logical source
identity.  Re-capture determinism: an already-captured ordinal always REUSES
its stored identity (capture-time immutable fact); new ordinals derive from
(source identity, captureId, absolute ordinal) where captureId is the
persisted ResultFile dataset id - stable across restart without any
in-memory registry.
"""
from __future__ import annotations

import codecs
import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from .redactor import redact_text

# Identity input bound: full IDs up to this many UTF-8 bytes are hashed
# verbatim; larger IDs are hashed streaming over the original bytes.  This
# is an INPUT bound, never a truncation before hashing.
MAX_IDENTITY_INPUT_BYTES = 64 * 1024
MAX_DISPLAY_RECORD_ID_BYTES = 256


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _hash_bytes_streaming(text: str) -> tuple[str, int]:
    """SHA-256 over the FULL original UTF-8 bytes, consumed in bounded chunks.

    SHA-256 is incremental, so digest.update over sequential slices equals
    hashing the complete byte string - nothing is truncated or re-framed.
    """
    digest = sha256()
    encoder = codecs.getincrementalencoder("utf-8")()
    encoded_length = 0
    step = 4096
    for start in range(0, len(text), step):
        encoded = encoder.encode(text[start:start + step])
        digest.update(encoded)
        encoded_length += len(encoded)
    final = encoder.encode("", final=True)
    digest.update(final)
    return digest.hexdigest(), encoded_length + len(final)


def full_record_id(value: Any) -> str | None:
    """The identity INPUT: the complete platform record ID, never truncated
    and never redacted (redaction would make two distinct IDs collide on
    their shared secret-looking segment - identity must hash the RAW ID).

    None for missing / empty / boolean values (no platform record exists).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    text = str(value)
    if text == "":
        return None
    return text


def display_record_id(value: Any) -> str | None:
    """Sanitized + truncated display form; NEVER an identity input."""
    full = full_record_id(value)
    if full is None:
        return None
    text = redact_text(full[:MAX_DISPLAY_RECORD_ID_BYTES + 1])
    encoded = text.encode("utf-8")
    if len(encoded) <= MAX_DISPLAY_RECORD_ID_BYTES:
        return text or None
    return encoded[:MAX_DISPLAY_RECORD_ID_BYTES].decode("utf-8", errors="ignore") or None


def source_identity_digest(platform: str, dataset_type: str, full_id: str) -> str:
    """SourceIdentity digest of the FULL platform record ID.

    Within the input byte bound the full ID enters the canonical JSON tuple
    verbatim; beyond it the full original bytes are hashed streaming and the
    byte length is carried, so distinct full IDs always produce distinct
    digests (SHA-256 collision resistance) without ever truncating first.
    """
    streaming, encoded_length = _hash_bytes_streaming(full_id)
    if encoded_length <= MAX_IDENTITY_INPUT_BYTES:
        canonical = _canonical(["platform-record", platform, dataset_type, full_id])
        return sha256(canonical.encode("utf-8")).hexdigest()
    canonical = _canonical(
        ["platform-record-hashed", platform, dataset_type, streaming, encoded_length]
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def source_identity_key(platform: str, dataset_type: str, record_id: str) -> str:
    """Unambiguous digest of the base logical source identity (full-ID input)."""
    return source_identity_digest(platform, dataset_type, record_id)


def occurrence_digest(source_digest: str, capture_id: str, ordinal: int) -> str:
    """OccurrenceIdentity digest: (source, capture, absolute ordinal) tuple.

    Duplicates of one SourceIdentity inside one capture differ by absolute
    ordinal; occurrences across captures/cross-engine differ by capture_id.
    """
    canonical = _canonical(["occurrence", source_digest, capture_id, ordinal])
    return sha256(canonical.encode("utf-8")).hexdigest()


def internal_occurrence_digest(
    task_id: str, dataset_type: str, capture_id: str, ordinal: int
) -> str:
    """OccurrenceIdentity for records WITHOUT a platform record ID.

    A missing source ID has no cross-capture identity to merge.  The concrete
    ResultFile capture id is therefore part of its internal occurrence tuple;
    otherwise two same-task/type ResultFiles at ordinal zero would collide.
    """
    canonical = _canonical(
        ["occurrence-internal", task_id, dataset_type, capture_id, ordinal]
    )
    return sha256(canonical.encode("utf-8")).hexdigest()


def logical_identity(
    platform: str, dataset_type: str, record_id_value: Any, task_id: str, ordinal: int
) -> tuple[str, str | None]:
    """Base logical SOURCE identity (shared by duplicate occurrences).

    ``platform:datasetType:<sha256 digest>`` for records with a platform
    record ID.  A missing ID falls back to the dedicated internal namespace
    ``internal:<taskId>:<datasetType>:<absoluteRecordOrdinal>`` that cannot
    collide with the platform space (the prefix separates them).
    """
    candidate = full_record_id(record_id_value)
    if candidate is not None:
        digest = source_identity_digest(platform, dataset_type, candidate)
        return f"{platform}:{dataset_type}:{digest}", display_record_id(candidate)
    return f"internal:{task_id}:{dataset_type}:{ordinal}", None


def occurrence_identity(
    platform: str,
    dataset_type: str,
    record_id_value: Any,
    task_id: str,
    ordinal: int,
    capture_id: str,
) -> tuple[str, str, str | None]:
    """Occurrence-unique evidence identity (no in-memory state needed).

    Returns (logical_identity, evidence_id, display_record_id).  The
    occurrence digest is derived from (SourceIdentity digest, captureId,
    absolute ordinal) - deterministic across restart and re-capture without
    any seen-registry, and structurally distinct for duplicate platform IDs.
    """
    candidate = full_record_id(record_id_value)
    if candidate is not None:
        digest = source_identity_digest(platform, dataset_type, candidate)
        base = f"{platform}:{dataset_type}:{digest}"
        evidence_id = f"occ:{occurrence_digest(digest, capture_id, ordinal)}"
        return base, evidence_id, display_record_id(candidate)
    digest = internal_occurrence_digest(task_id, dataset_type, capture_id, ordinal)
    base = f"internal:{task_id}:{dataset_type}:{digest}"
    evidence_id = f"occ:{digest}"
    return base, evidence_id, None


@dataclass(frozen=True)
class SourceIdentity:
    """The platform-level identity of one real record (full-ID based)."""

    platform: str
    dataset_type: str
    full_platform_record_id: str

    @property
    def digest(self) -> str:
        return source_identity_digest(
            self.platform, self.dataset_type, self.full_platform_record_id
        )


@dataclass(frozen=True)
class OccurrenceIdentity:
    """One concrete occurrence inside ONE capture."""

    source_digest: str
    capture_id: str
    absolute_ordinal: int

    @property
    def digest(self) -> str:
        return occurrence_digest(self.source_digest, self.capture_id, self.absolute_ordinal)
