from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

if TYPE_CHECKING:
    from .evidence import EvidenceReference


class NormalizedRecord(TypedDict):
    id: Any
    platform: str
    dataset: str
    author: Any
    content: Any
    timestamp: Any
    metrics: dict[str, Any]
    source_url: Any
    raw_sanitized: dict[str, Any]
    title: NotRequired[Any]
    url: NotRequired[Any]
    publishTime: NotRequired[Any]
    likes: NotRequired[Any]
    comments: NotRequired[Any]
    collects: NotRequired[Any]
    shares: NotRequired[Any]


class ResultStatus(str, Enum):
    AVAILABLE = "available"
    EMPTY = "empty"
    PARTIAL = "partial"
    DISCOVERY_FAILED = "discovery_failed"
    MISSING = "missing"


class ResultError(RuntimeError):
    code = "RESULT_ERROR"


class ResultNotFoundError(ResultError):
    code = "RESULT_NOT_FOUND"


class ResultFileMissingError(ResultError):
    code = "RESULT_FILE_MISSING"


class ResultParseError(ResultError):
    code = "RESULT_PARSE_ERROR"


class ResultExportError(ResultError):
    code = "RESULT_EXPORT_FAILED"


class ResultDiscoveryError(ResultError):
    code = "RESULT_DISCOVERY_FAILED"


@dataclass(frozen=True)
class ResultFile:
    id: str
    result_id: str
    task_id: str
    dataset_type: str
    format: str
    path: Path
    size: int
    modified_at: datetime
    start_record: int = 0
    record_count: int = 0
    parse_errors: int = 0
    # N09-RF irreversible classification authority: "managed" means the
    # historical read must ALWAYS go through Evidence; "legacy" means the
    # ResultFile predates N09.  New (N09+) ResultFiles default to managed -
    # even capture failure / unsupported formats stay managed with an
    # appropriate integrity state, never legacy.  Classification is NEVER
    # inferred from evidence_datasets markers or runtime repository state.
    evidence_mode: str = "managed"


EVIDENCE_MODE_LEGACY = "legacy"
EVIDENCE_MODE_MANAGED = "managed"


@dataclass(frozen=True)
class ResultDataset:
    id: str
    type: str
    format: str
    record_count: int
    parse_errors: int


@dataclass(frozen=True)
class ResultRecord:
    normalized: NormalizedRecord
    raw: dict[str, Any]
    # Present for N09 evidence-backed records; None for pre-N09 legacy data.
    evidence: EvidenceReference | None = None


@dataclass
class TaskResult:
    id: str
    task_id: str
    platform: str
    crawler_type: str
    task_status: str
    status: ResultStatus
    discovered_at: datetime
    error_message: str | None = None
    files: list[ResultFile] = field(default_factory=list)

    @property
    def record_count(self) -> int:
        return sum(file.record_count for file in self.files)

    @property
    def datasets(self) -> list[ResultDataset]:
        return [
            ResultDataset(file.id, file.dataset_type, file.format, file.record_count, file.parse_errors)
            for file in self.files
        ]
