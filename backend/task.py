from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TaskStateError(RuntimeError):
    pass


class TaskStatus(str, Enum):
    PENDING = "pending"
    QUEUED = "queued"
    STARTING = "starting"
    WAITING_LOGIN = "waiting_login"
    RUNNING = "running"
    STOPPING = "stopping"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATUSES = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
ACTIVE_STATUSES = {
    TaskStatus.STARTING,
    TaskStatus.WAITING_LOGIN,
    TaskStatus.RUNNING,
    TaskStatus.STOPPING,
}
_TRANSITIONS = {
    TaskStatus.PENDING: {TaskStatus.QUEUED, TaskStatus.CANCELLED},
    TaskStatus.QUEUED: {TaskStatus.STARTING, TaskStatus.CANCELLED, TaskStatus.FAILED},
    TaskStatus.STARTING: {TaskStatus.RUNNING, TaskStatus.WAITING_LOGIN, TaskStatus.STOPPING, TaskStatus.FAILED},
    TaskStatus.WAITING_LOGIN: {TaskStatus.RUNNING, TaskStatus.STOPPING, TaskStatus.FAILED},
    TaskStatus.RUNNING: {TaskStatus.WAITING_LOGIN, TaskStatus.STOPPING, TaskStatus.COMPLETED, TaskStatus.FAILED},
    TaskStatus.STOPPING: {TaskStatus.CANCELLED, TaskStatus.FAILED},
    TaskStatus.COMPLETED: set(),
    TaskStatus.FAILED: set(),
    TaskStatus.CANCELLED: set(),
}


@dataclass
class CrawlerTask:
    id: str
    platform: str
    crawler_type: str
    input: str
    configuration: dict[str, Any]
    status: TaskStatus
    created_at: datetime
    updated_at: datetime
    output_directory: Path
    started_at: datetime | None = None
    finished_at: datetime | None = None
    run_id: str | None = None
    pid: int | None = None
    exit_code: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    # Set only by the server-side Research execution context.  Manual and
    # historical tasks deliberately remain unowned.
    research_id: str | None = None
    operation_fingerprint: str | None = None
    # Nullable for migrated history: provenance is never fabricated.
    engine_id: str | None = None
    engine_version: str | None = None
    engine_selection_reason: str | None = None

    def transition_to(self, status: TaskStatus, now: datetime | None = None) -> None:
        if status == self.status:
            return
        if status not in _TRANSITIONS[self.status]:
            raise TaskStateError(f"cannot transition {self.status.value} to {status.value}")
        now = now or utc_now()
        self.status = status
        self.updated_at = now
        if status == TaskStatus.STARTING and self.started_at is None:
            self.started_at = now
        if status in TERMINAL_STATUSES:
            self.finished_at = now

    def snapshot(self) -> dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value
        data["output_directory"] = str(self.output_directory)
        for field in ("created_at", "updated_at", "started_at", "finished_at"):
            data[field] = data[field].isoformat() if data[field] else None
        return data
