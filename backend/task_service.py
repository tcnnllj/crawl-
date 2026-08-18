from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Callable, Protocol
from uuid import uuid4

from .contract import CrawlerRequest, redact_text
from .runtime import LogLine, ProcessResult
from .task import ACTIVE_STATUSES, TERMINAL_STATUSES, CrawlerTask, TaskStateError, TaskStatus, utc_now
from .task_repository import TaskRepository


class CrawlerEngine(Protocol):
    async def start(self, config: CrawlerRequest, log_sink: Callable[[LogLine], None] | None = None): ...
    async def wait(self, run_id: str) -> ProcessResult: ...
    async def stop(self, run_id: str) -> ProcessResult: ...


class TaskScheduler:
    def __init__(self, repository: TaskRepository, engine: CrawlerEngine, snapshot: Callable[[CrawlerTask], None]):
        self.repository = repository
        self.engine = engine
        self.snapshot = snapshot
        self._event = asyncio.Event()
        self._worker: asyncio.Task | None = None
        self._active_task_id: str | None = None
        self._runtime_configs: dict[str, CrawlerRequest] = {}
        self._shutting_down = False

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

    def _log_sink(self, task: CrawlerTask):
        log_path = task.output_directory / "logs" / "crawler.log"

        def write(line: LogLine) -> None:
            with log_path.open("a", encoding="utf-8") as file:
                file.write(f"{line.timestamp.isoformat()} {line.source.upper()} {redact_text(line.text)}\n")

        return write

    async def _execute(self, task: CrawlerTask) -> None:
        self._active_task_id = task.id
        try:
            task.transition_to(TaskStatus.STARTING)
            self._save(task)
            run = await self.engine.start(self._configuration(task), self._log_sink(task))
            task = self.repository.get(task.id)
            task.run_id, task.pid = run.id, run.pid
            if task.status == TaskStatus.STOPPING:
                result = await self.engine.stop(run.id)
                task.exit_code = result.exit_code
                task.transition_to(TaskStatus.CANCELLED)
                self._save(task)
                return
            task.transition_to(TaskStatus.RUNNING)
            self._save(task)
            result = await self.engine.wait(run.id)
            task = self.repository.get(task.id)
            task.exit_code = result.exit_code
            if task.status in {TaskStatus.STOPPING, TaskStatus.CANCELLED} or result.was_terminated:
                if task.status == TaskStatus.STOPPING:
                    task.transition_to(TaskStatus.CANCELLED)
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
    def __init__(self, repository: TaskRepository, engine: CrawlerEngine, data_root: Path | None = None):
        self.repository = repository
        self.engine = engine
        self.data_root = Path(data_root or Path(__file__).resolve().parents[1] / "data")
        self.scheduler = TaskScheduler(repository, engine, self._write_snapshot)
        self._started = False
        self._accepting = True

    async def _ensure_started(self) -> None:
        if not self._started:
            await self.scheduler.start()
            self._started = True

    @staticmethod
    def _persisted_config(request: CrawlerRequest) -> dict:
        config = request.model_dump(by_alias=True)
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
        await self._ensure_started()
        now = utc_now()
        task_id = f"task_{uuid4().hex}"
        output_directory = self.data_root / "tasks" / task_id
        (output_directory / "logs").mkdir(parents=True)
        task = CrawlerTask(
            id=task_id,
            platform=request.platform,
            crawler_type=request.crawler_type,
            input=request.input,
            configuration=self._persisted_config(request),
            status=TaskStatus.PENDING,
            created_at=now,
            updated_at=now,
            output_directory=output_directory,
        )
        self.repository.create(task)
        self._write_snapshot(task)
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
            self.repository.update(task)
            self._write_snapshot(task)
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

    async def shutdown(self) -> None:
        self._accepting = False
        if not self._started:
            return
        await self.scheduler.shutdown()
