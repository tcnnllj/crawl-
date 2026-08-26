from __future__ import annotations

import asyncio
import json
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Callable, Protocol
from uuid import uuid4

from .contract import CrawlerRequest, redact_text
from .platforms import PlatformRuntimeParser, get_platform_adapter
from .runtime import LogLine, ProcessResult
from .result_service import ResultService
from .task import ACTIVE_STATUSES, TERMINAL_STATUSES, CrawlerTask, TaskStateError, TaskStatus, utc_now
from .task_repository import TaskRepository


class CrawlerEngine(Protocol):
    async def start(self, config: CrawlerRequest, log_sink: Callable[[LogLine], None] | None = None): ...
    async def wait(self, run_id: str) -> ProcessResult: ...
    async def stop(self, run_id: str) -> ProcessResult: ...


TaskEventSink = Callable[[str, str, datetime, dict], None]


class TaskScheduler:
    def __init__(
        self,
        repository: TaskRepository,
        engine: CrawlerEngine,
        snapshot: Callable[[CrawlerTask], None],
        event_sink: TaskEventSink | None = None,
        result_service: ResultService | None = None,
    ):
        self.repository = repository
        self.engine = engine
        self.snapshot = snapshot
        self._event = asyncio.Event()
        self._worker: asyncio.Task | None = None
        self._active_task_id: str | None = None
        self._runtime_configs: dict[str, CrawlerRequest] = {}
        self._shutting_down = False
        self.event_sink = event_sink
        self.result_service = result_service

    @property
    def is_running(self) -> bool:
        return bool(self._worker and not self._worker.done())

    @property
    def active_task_id(self) -> str | None:
        return self._active_task_id

    def set_event_sink(self, event_sink: TaskEventSink | None) -> None:
        self.event_sink = event_sink

    def _publish(self, event_type: str, task: CrawlerTask, data: dict) -> None:
        if self.event_sink:
            try:
                self.event_sink(event_type, task.id, task.updated_at, data)
            except Exception:
                pass

    def publish_status(self, task: CrawlerTask) -> None:
        data = {
            "status": task.status.value,
            "errorCode": task.error_code,
            "errorMessage": task.error_message,
        }
        self._publish("STATUS_CHANGED", task, data)
        if task.status == TaskStatus.COMPLETED:
            self._publish("COMPLETED", task, data)
        elif task.status == TaskStatus.FAILED:
            self._publish("FAILED", task, data)

    async def start(self) -> None:
        if self._worker:
            return
        self._recover()
        self._worker = asyncio.create_task(self._run())
        if self.repository.oldest_queued():
            self._event.set()

    def remember_config(self, task_id: str, config: CrawlerRequest) -> None:
        self._runtime_configs[task_id] = config

    def has_runtime_config(self, task_id: str) -> bool:
        return task_id in self._runtime_configs

    def enqueue(self) -> None:
        self._event.set()

    def _save(self, task: CrawlerTask) -> None:
        self.repository.update(task)
        self.snapshot(task)
        self.publish_status(task)

    def _recover(self) -> None:
        for task in self.repository.get_active_tasks():
            task.transition_to(TaskStatus.FAILED)
            task.error_code = "APP_INTERRUPTED"
            task.error_message = "The application stopped while this task was running."
            self._save(task)
        for task in self.repository.list_by_status(TaskStatus.QUEUED):
            if task.configuration.get("requiresRuntimeSecret"):
                task.transition_to(TaskStatus.FAILED)
                task.error_code = "MISSING_RUNTIME_SECRET"
                task.error_message = "This queued task requires credentials that were not persisted."
                self._save(task)

    async def _run(self) -> None:
        while True:
            await self._event.wait()
            self._event.clear()
            while not self._shutting_down and (task := self.repository.oldest_queued()):
                await self._execute(task)
            if self._shutting_down:
                return

    def _configuration(self, task: CrawlerTask) -> CrawlerRequest:
        if task.id in self._runtime_configs:
            return self._runtime_configs[task.id]
        return CrawlerRequest.model_validate(task.configuration)

    def _log_sink(self, task: CrawlerTask, parser: PlatformRuntimeParser):
        log_path = task.output_directory / "logs" / "crawler.log"

        def write(line: LogLine) -> None:
            message = redact_text(line.text)
            with log_path.open("a", encoding="utf-8") as file:
                file.write(f"{line.timestamp.isoformat()} {line.source.upper()} {message}\n")
            if event := parser.feed(message):
                self._apply_runtime_event(task.id, event)
            if self.event_sink:
                try:
                    self.event_sink(
                        "LOG",
                        task.id,
                        line.timestamp,
                        {"source": line.source.upper(), "message": message},
                    )
                except Exception:
                    pass

        return write

    def _apply_runtime_event(self, task_id: str, event: str) -> None:
        task = self.repository.get(task_id)
        if event == "waiting_login" and task.status in {TaskStatus.STARTING, TaskStatus.RUNNING}:
            task.transition_to(TaskStatus.WAITING_LOGIN)
        elif event == "running" and task.status == TaskStatus.WAITING_LOGIN:
            task.transition_to(TaskStatus.RUNNING)
        else:
            return
        self._save(task)

    async def _execute(self, task: CrawlerTask) -> None:
        self._active_task_id = task.id
        adapter = get_platform_adapter(task.platform)
        parser = adapter.runtime_parser()
        capture_started = False
        try:
            task.transition_to(TaskStatus.STARTING)
            self._save(task)
            if self.result_service:
                self.result_service.begin_capture(task)
                capture_started = True
            run = await self.engine.start(self._configuration(task), self._log_sink(task, parser))
            task = self.repository.get(task.id)
            task.run_id, task.pid = run.id, run.pid
            if task.status == TaskStatus.STOPPING:
                result = await self.engine.stop(run.id)
                task.exit_code = result.exit_code
                task.transition_to(TaskStatus.CANCELLED)
                self._save(task)
                return
            if task.status == TaskStatus.STARTING:
                task.transition_to(TaskStatus.RUNNING)
            self._save(task)
            result = await self.engine.wait(run.id)
            task = self.repository.get(task.id)
            task.exit_code = result.exit_code
            if task.status in {TaskStatus.STOPPING, TaskStatus.CANCELLED} or result.was_terminated:
                if task.status == TaskStatus.STOPPING:
                    task.transition_to(TaskStatus.CANCELLED)
            else:
                failure = adapter.map_failure(parser, result.exit_code)
                if failure:
                    task.transition_to(TaskStatus.FAILED)
                    task.error_code = failure.code
                    task.error_message = failure.message
                elif result.success:
                    task.transition_to(TaskStatus.COMPLETED)
                else:
                    task.transition_to(TaskStatus.FAILED)
                    task.error_code = "PROCESS_CRASH"
                    task.error_message = f"Crawler exited with code {result.exit_code}."
            self._save(task)
        except Exception as exc:
            task = self.repository.get(task.id)
            if task.status not in TERMINAL_STATUSES:
                if task.status == TaskStatus.STOPPING:
                    task.transition_to(TaskStatus.CANCELLED)
                    self._save(task)
                    return
                error_code = "CRAWLER_START_FAILED" if task.status == TaskStatus.STARTING else "UNKNOWN"
                task.transition_to(TaskStatus.FAILED)
                task.error_code = error_code
                task.error_message = redact_text(str(exc)) or "Crawler could not start."
                self._save(task)
        finally:
            if capture_started and self.result_service:
                try:
                    finished = self.repository.get(task.id)
                    if finished.status in TERMINAL_STATUSES:
                        self.result_service.finish_capture(finished)
                except Exception:
                    pass
            self._runtime_configs.pop(task.id, None)
            self._active_task_id = None

    async def stop_task(self, task: CrawlerTask) -> CrawlerTask:
        if task.status in TERMINAL_STATUSES:
            return task
        if task.status in {TaskStatus.PENDING, TaskStatus.QUEUED}:
            task.transition_to(TaskStatus.CANCELLED)
            self._save(task)
            self._runtime_configs.pop(task.id, None)
            return task
        if task.status in {TaskStatus.STARTING, TaskStatus.WAITING_LOGIN, TaskStatus.RUNNING}:
            task.transition_to(TaskStatus.STOPPING)
            self._save(task)
        if task.run_id:
            result = await self.engine.stop(task.run_id)
            task = self.repository.get(task.id)
            task.exit_code = result.exit_code
            if task.status == TaskStatus.STOPPING:
                task.transition_to(TaskStatus.CANCELLED)
                self._save(task)
        return task

    async def shutdown(self) -> None:
        self._shutting_down = True
        if self._active_task_id:
            await self.stop_task(self.repository.get(self._active_task_id))
        self._event.set()
        if self._worker:
            await self._worker


class TaskService:
    def __init__(
        self,
        repository: TaskRepository,
        engine: CrawlerEngine,
        data_root: Path | None = None,
        event_sink: TaskEventSink | None = None,
        result_service: ResultService | None = None,
    ):
        self.repository = repository
        self.engine = engine
        self.data_root = Path(data_root or Path(__file__).resolve().parents[1] / "data")
        self.result_service = result_service
        self.scheduler = TaskScheduler(repository, engine, self._write_snapshot, event_sink, result_service)
        self._started = False
        self._accepting = True

    async def _ensure_started(self) -> None:
        if not self._started:
            await self.scheduler.start()
            self._started = True

    async def startup(self) -> None:
        await self._ensure_started()

    def set_event_sink(self, event_sink: TaskEventSink | None) -> None:
        self.scheduler.set_event_sink(event_sink)

    @staticmethod
    def _persisted_config(request: CrawlerRequest) -> dict:
        config = request.model_dump(by_alias=True)
        safe_input = redact_text(config["input"])
        if safe_input != config["input"]:
            config["input"] = safe_input
            config["requiresRuntimeSecret"] = True
        if config.get("cookies"):
            config["cookies"] = "***"
            config["requiresRuntimeSecret"] = True
        return config

    def _write_snapshot(self, task: CrawlerTask) -> None:
        task.output_directory.mkdir(parents=True, exist_ok=True)
        target = task.output_directory / "task.json"
        temporary = target.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(task.snapshot(), ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(target)

    async def create_task(self, request: CrawlerRequest, auto_start: bool = False) -> CrawlerTask:
        if not self._accepting:
            raise RuntimeError("task service is shutting down")
        request = get_platform_adapter(request.platform).create_task(request)
        await self._ensure_started()
        now = utc_now()
        task_id = f"task_{uuid4().hex}"
        output_directory = self.data_root / "tasks" / task_id
        (output_directory / "logs").mkdir(parents=True)
        task = CrawlerTask(
            id=task_id,
            platform=request.platform,
            crawler_type=request.crawler_type,
            input=redact_text(request.input),
            configuration=self._persisted_config(request),
            status=TaskStatus.PENDING,
            created_at=now,
            updated_at=now,
            output_directory=output_directory,
        )
        self.repository.create(task)
        self._write_snapshot(task)
        self.scheduler.publish_status(task)
        self.scheduler.remember_config(task.id, request)
        if auto_start:
            return await self.start_task(task.id)
        return task

    async def start_task(self, task_id: str) -> CrawlerTask:
        if not self._accepting:
            raise RuntimeError("task service is shutting down")
        await self._ensure_started()
        task = self.repository.get(task_id)
        if task.status == TaskStatus.PENDING:
            task.transition_to(TaskStatus.QUEUED)
            if task.configuration.get("requiresRuntimeSecret") and not self.scheduler.has_runtime_config(task.id):
                task.transition_to(TaskStatus.FAILED)
                task.error_code = "MISSING_RUNTIME_SECRET"
                task.error_message = "This task requires credentials that were not persisted."
            self.scheduler._save(task)
            if task.status == TaskStatus.QUEUED:
                self.scheduler.enqueue()
        elif task.status != TaskStatus.QUEUED and task.status not in ACTIVE_STATUSES:
            raise TaskStateError(f"cannot start task in {task.status.value}")
        return task

    async def stop_task(self, task_id: str) -> CrawlerTask:
        await self._ensure_started()
        return await self.scheduler.stop_task(self.repository.get(task_id))

    async def get_task(self, task_id: str) -> CrawlerTask:
        await self._ensure_started()
        return self.repository.get(task_id)

    async def list_tasks(self) -> list[CrawlerTask]:
        await self._ensure_started()
        return self.repository.list_all()

    async def get_logs(self, task_id: str, limit: int = 200) -> list[str]:
        task = await self.get_task(task_id)
        path = task.output_directory / "logs" / "crawler.log"
        if not path.is_file():
            return []
        with path.open(encoding="utf-8", errors="replace") as file:
            return [redact_text(line.rstrip("\r\n")) for line in deque(file, maxlen=limit)]

    async def shutdown(self) -> None:
        self._accepting = False
        if not self._started:
            return
        await self.scheduler.shutdown()
