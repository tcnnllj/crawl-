from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any


class TaskEventType(str, Enum):
    TASK_SNAPSHOT = "TASK_SNAPSHOT"
    STATUS_CHANGED = "STATUS_CHANGED"
    LOG = "LOG"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


@dataclass(frozen=True)
class TaskEvent:
    type: TaskEventType
    task_id: str
    timestamp: datetime
    data: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "type": self.type.value,
            "taskId": self.task_id,
            "timestamp": self.timestamp.isoformat(),
            "data": self.data,
        }


class TaskEventBroker:
    def __init__(self, queue_size: int = 100):
        self.queue_size = queue_size
        self._subscribers: dict[str, set[asyncio.Queue]] = {}

    def subscribe(self, task_id: str) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=self.queue_size)
        self._subscribers.setdefault(task_id, set()).add(queue)
        return queue

    def unsubscribe(self, task_id: str, queue: asyncio.Queue) -> None:
        subscribers = self._subscribers.get(task_id)
        if not subscribers:
            return
        subscribers.discard(queue)
        if not subscribers:
            self._subscribers.pop(task_id, None)

    def publish(self, event: TaskEvent) -> None:
        for queue in list(self._subscribers.get(event.task_id, ())):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)
                self.unsubscribe(event.task_id, queue)

    def subscriber_count(self, task_id: str) -> int:
        return len(self._subscribers.get(task_id, ()))
