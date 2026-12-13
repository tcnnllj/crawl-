from __future__ import annotations

import asyncio
import json
import os
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Callable, Protocol
from uuid import uuid4

from .contract import CrawlerRequest, redact_text
from .engine import (
    EngineRegistry,
    LegacyEngineAdapter,
    MediaCrawlerCliEngine,
    MediaCrawlerAdapter,
    RegistryTaskEngine,
)
from .path_safety import PathSafetyError, assert_contained_without_reparse, ensure_directory, ensure_file_target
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
TaskBusyCheck = Callable[[], bool]
TaskDefaultsResolver = Callable[[CrawlerRequest], None]
TaskLogPathResolver = Callable[[CrawlerTask], Path]
TaskDirectoryResolver = Callable[[CrawlerTask], Path]


class TaskBusyError(RuntimeError):
    code = "ACCOUNT_BUSY"


class SchedulerDegradedError(RuntimeError):
    pass


class TaskScheduler:
    def __init__(
        self,
        repository: TaskRepository,
        engine: CrawlerEngine,
        snapshot: Callable[[CrawlerTask], None],
        log_path: TaskLogPathResolver,
        event_sink: TaskEventSink | None = None,
        result_service: ResultService | None = None,
        task_directory: TaskDirectoryResolver | None = None,
    ):
        self.repository = repository
        self.engine = engine
        self.snapshot = snapshot
        self.log_path = log_path
        self.task_directory = task_directory or (lambda task: task.output_directory)
        self._event = asyncio.Event()
        self._worker: asyncio.Task | None = None
        self._active_task_id: str | None = None
        self._active_run_id: str | None = None
        self._runtime_configs: dict[str, CrawlerRequest] = {}
        self._shutting_down = False
        self._health = "stopped"
        self._last_error_code: str | None = None
        self._last_error_message: str | None = None
        self.event_sink = event_sink
        self.result_service = result_service

    @property
    def is_running(self) -> bool:
        return bool(self._worker and not self._worker.done())

    @property
    def health(self) -> dict[str, str | None]:
        state = self._health
        error_code = self._last_error_code
        error_message = self._last_error_message
        if state != "degraded" and self.is_running:
            state = "running"
        elif state == "running" and self._worker and self._worker.done():
            state = "degraded"
            error_code = error_code or "SCHEDULER_WORKER_FAILED"
            error_message = error_message or "Scheduler worker stopped unexpectedly."
        return {
            "status": state,
            "lastErrorCode": error_code,
            "lastErrorMessage": error_message,
        }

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
        if self._worker and not self._worker.done():
            return
        if self._worker and self._worker.done():
            if self._health == "running":
                self._record_error(
                    "SCHEDULER_WORKER_FAILED",
                    "Scheduler worker stopped unexpectedly.",
                    degraded=True,
                )
            return
        if self._health == "degraded":
            return
        try:
            queued = self._recover()
        except SchedulerDegradedError:
            return
        except Exception as exc:
            self._record_error("SQLITE_READ_FAILED", str(exc), degraded=True)
            return
        self._health = "running"
        self._worker = asyncio.create_task(self._run())
        if queued:
            self._event.set()

    def remember_config(self, task_id: str, config: CrawlerRequest) -> None:
        self._runtime_configs[task_id] = config

    def has_runtime_config(self, task_id: str) -> bool:
        return task_id in self._runtime_configs

    def enqueue(self) -> None:
        self._event.set()

    def _save(self, task: CrawlerTask) -> None:
        try:
            self.repository.update(task)
        except Exception as exc:
            self._record_error("SQLITE_WRITE_FAILED", redact_text(str(exc)), degraded=True)
            raise SchedulerDegradedError("authoritative task state could not be saved") from exc
        try:
            self.snapshot(task)
        except Exception as exc:
            self._record_error("SNAPSHOT_WRITE_FAILED", redact_text(str(exc)), degraded=False)
        self.publish_status(task)

    def _get(self, task_id: str) -> CrawlerTask:
        try:
            return self.repository.get(task_id)
        except Exception as exc:
            self._record_error("SQLITE_READ_FAILED", redact_text(str(exc)), degraded=True)
            raise SchedulerDegradedError("authoritative task state could not be read") from exc

    async def _stop_active_run(self) -> None:
        if not self._active_run_id:
            return
        run_id = self._active_run_id
        try:
            await self.engine.stop(run_id)
        finally:
            if hasattr(self.engine, "forget_run"):
                self.engine.forget_run(run_id)
        self._active_run_id = None

    def _record_error(self, code: str, message: str, degraded: bool) -> None:
        self._last_error_code = code
        self._last_error_message = redact_text(message)
        if degraded:
            self._health = "degraded"

    def _recover(self) -> bool:
        for task in self.repository.get_active_tasks():
            task.transition_to(TaskStatus.FAILED)
            task.error_code = "APP_INTERRUPTED"
            task.error_message = "The application stopped while this task was running."
            self._save(task)
        queued = self.repository.list_by_status(TaskStatus.QUEUED)
        for task in queued:
            if task.configuration.get("requiresRuntimeSecret"):
                task.transition_to(TaskStatus.FAILED)
                task.error_code = "MISSING_RUNTIME_SECRET"
                task.error_message = "This queued task requires credentials that were not persisted."
                self._save(task)
        return any(task.status == TaskStatus.QUEUED for task in queued)

    async def _run(self) -> None:
        while True:
            await self._event.wait()
            self._event.clear()
            while not self._shutting_down and self._health != "degraded":
                try:
                    task = self.repository.oldest_queued()
                except Exception as exc:
                    self._record_error("SQLITE_READ_FAILED", str(exc), degraded=True)
                    return
                if task is None:
                    break
                try:
                    await self._execute(task)
                except Exception as exc:
                    if self._health != "degraded":
                        self._record_error("SCHEDULER_DEGRADED", str(exc), degraded=True)
                    return
                if self._health == "degraded":
                    return
            if self._shutting_down:
                self._health = "stopped"
                return
            if self._health == "degraded":
                return

    def _configuration(self, task: CrawlerTask) -> CrawlerRequest:
        if task.id in self._runtime_configs:
            return self._runtime_configs[task.id]
        return CrawlerRequest.model_validate(task.configuration)

    def _log_sink(self, task: CrawlerTask, parser: PlatformRuntimeParser):
        def write(line: LogLine) -> None:
            message = redact_text(line.text)
            try:
                with self.log_path(task).open("a", encoding="utf-8") as file:
                    file.write(f"{line.timestamp.isoformat()} {line.source.upper()} {message}\n")
            except Exception as exc:
                self._record_error("LOG_WRITE_FAILED", str(exc), degraded=False)
            try:
                if event := parser.feed(message):
                    self._apply_runtime_event(task.id, event)
            except SchedulerDegradedError:
                pass
            except Exception as exc:
                self._record_error("RUNTIME_EVENT_FAILED", str(exc), degraded=False)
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
        task = self._get(task_id)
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
        capture_started = False
        try:
            task.transition_to(TaskStatus.STARTING)
            self._save(task)
            if self.result_service:
                try:
                    self.result_service.begin_capture(task)
                    capture_started = True
                except Exception as exc:
                    self._record_error("RESULT_CAPTURE_FAILED", str(exc), degraded=False)
            config = self._configuration(task)
            if hasattr(self.engine, "start_for") and task.engine_id:
                parser = self.engine.runtime_parser(task.engine_id, config)
                try:
                    output_directory = self.task_directory(task)
                except (PathSafetyError, OSError):
                    # A tampered task directory must never become an
                    # optional-engine output root.  The optional adapter
                    # re-validates the directory it receives and rejects a
                    # missing one; the bundled engine keeps its historical
                    # tolerant snapshot/log error behavior.
                    output_directory = None
                run = await self.engine.start_for(
                    task.engine_id,
                    config,
                    self._log_sink(task, parser),
                    output_directory=output_directory,
                )
            else:
                parser = adapter.runtime_parser()
                run = await self.engine.start(config, self._log_sink(task, parser))
            self._active_run_id = run.id
            if self._health == "degraded":
                raise SchedulerDegradedError("authoritative task state failed during crawler startup")
            task = self._get(task.id)
            task.run_id, task.pid = run.id, run.pid
            if task.status == TaskStatus.STOPPING:
                result = await self.engine.stop(run.id)
                self._active_run_id = None
                task.exit_code = result.exit_code
                task.transition_to(TaskStatus.CANCELLED)
                self._save(task)
                if hasattr(self.engine, "forget_run"):
                    self.engine.forget_run(run.id)
                return
            if task.status == TaskStatus.STARTING:
                task.transition_to(TaskStatus.RUNNING)
            self._save(task)
            result = await self.engine.wait(run.id)
            self._active_run_id = None
            if self._health == "degraded":
                raise SchedulerDegradedError("authoritative task state failed while crawler was running")
            task = self._get(task.id)
            task.exit_code = result.exit_code
            if task.status in {TaskStatus.STOPPING, TaskStatus.CANCELLED} or result.was_terminated:
                if task.status == TaskStatus.STOPPING:
                    task.transition_to(TaskStatus.CANCELLED)
                if hasattr(self.engine, "forget_run"):
                    self.engine.forget_run(run.id)
            else:
                if hasattr(self.engine, "map_outcome") and task.engine_id:
                    failure = self.engine.map_outcome(run.id, config, parser, result).failure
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
        except SchedulerDegradedError:
            try:
                await self._stop_active_run()
            except Exception:
                pass
            raise
        except Exception as exc:
            if self._active_run_id:
                self._record_error("CRAWLER_WAIT_FAILED", str(exc), degraded=True)
                try:
                    await self._stop_active_run()
                except Exception:
                    pass
                raise SchedulerDegradedError(
                    "crawler process state could not be observed safely"
                ) from exc
            try:
                task = self._get(task.id)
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
            except SchedulerDegradedError:
                try:
                    await self._stop_active_run()
                except Exception:
                    pass
                raise
        finally:
            if capture_started and self.result_service:
                try:
                    finished = self._get(task.id)
                    if finished.status in TERMINAL_STATUSES:
                        self.result_service.finish_capture(finished)
                except SchedulerDegradedError:
                    pass
                except Exception:
                    self._record_error("RESULT_CAPTURE_FAILED", "Result capture failed.", degraded=False)
            self._runtime_configs.pop(task.id, None)
            if self._active_run_id is None:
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
            if self._active_run_id == task.run_id:
                self._active_run_id = None
            task = self._get(task.id)
            task.exit_code = result.exit_code
            if task.status == TaskStatus.STOPPING:
                task.transition_to(TaskStatus.CANCELLED)
                self._save(task)
        return task

    async def shutdown(self) -> None:
        self._shutting_down = True
        if self._active_task_id:
            try:
                await self.stop_task(self._get(self._active_task_id))
            except SchedulerDegradedError:
                pass
        if self._active_run_id:
            await self._stop_active_run()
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
        registry: EngineRegistry | None = None,
    ):
        self.repository = repository
        self.engine = engine
        if registry is None:
            adapter = (
                MediaCrawlerAdapter(engine.gateway, engine)
                if isinstance(engine, MediaCrawlerCliEngine)
                else LegacyEngineAdapter(engine)
            )
            registry = EngineRegistry((adapter,), state_path=repository.path)
        self.engine_registry = registry
        self.dispatcher = RegistryTaskEngine(registry)
        self.data_root = Path(
            os.path.abspath(data_root or Path(__file__).resolve().parents[1] / "data")
        )
        self.result_service = result_service
        self.scheduler = TaskScheduler(
            repository,
            self.dispatcher,
            self._write_snapshot,
            self._log_path,
            event_sink,
            result_service,
            task_directory=self._task_directory,
        )
        self._started = False
        self._accepting = True
        self._busy_check: TaskBusyCheck = lambda: False
        self._defaults_resolver: TaskDefaultsResolver | None = None
        # Selection and task persistence share this lock with optional-engine
        # lifecycle changes so an engine cannot change beneath a new snapshot.
        self.engine_change_lock = asyncio.Lock()
        self.engine_lifecycle = None

    def set_busy_check(self, busy_check: TaskBusyCheck | None) -> None:
        self._busy_check = busy_check or (lambda: False)

    def set_defaults_resolver(self, resolver: TaskDefaultsResolver | None) -> None:
        self._defaults_resolver = resolver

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

    def _task_directory(self, task: CrawlerTask, create: bool = False) -> Path:
        data_root = ensure_directory(self.data_root, self.data_root, create=create)
        tasks_root = ensure_directory(data_root, data_root / "tasks", create=create)
        expected = assert_contained_without_reparse(tasks_root, tasks_root / task.id)
        candidate = assert_contained_without_reparse(tasks_root, task.output_directory)
        if candidate != expected:
            raise PathSafetyError("task directory does not match its task ID")
        return ensure_directory(tasks_root, candidate, create=create)

    def _write_snapshot(self, task: CrawlerTask) -> None:
        task_directory = self._task_directory(task)
        target = ensure_file_target(self.data_root, task_directory / "task.json")
        temporary = target.with_suffix(".json.tmp")
        ensure_file_target(self.data_root, temporary)
        temporary.write_text(
            json.dumps(task.snapshot(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self._task_directory(task)
        ensure_file_target(self.data_root, temporary)
        ensure_file_target(self.data_root, target)
        temporary.replace(target)
        ensure_file_target(self.data_root, target)

    def _log_path(self, task: CrawlerTask) -> Path:
        task_directory = self._task_directory(task)
        ensure_directory(self.data_root, task_directory / "logs")
        return ensure_file_target(
            self.data_root, task_directory / "logs" / "crawler.log"
        )

    async def create_task(
        self,
        request: CrawlerRequest,
        auto_start: bool = False,
        *,
        research_id: str | None = None,
        operation_fingerprint: str | None = None,
        max_collection_tasks: int | None = None,
        require_research_running: bool = False,
        apply_defaults: bool = True,
        allowed_engine_ids: tuple[str, ...] | list[str] | None = None,
    ) -> CrawlerTask:
        if not self._accepting:
            raise RuntimeError("task service is shutting down")
        if bool(research_id) != bool(operation_fingerprint):
            raise ValueError("research task ownership requires an operation fingerprint")
        if research_id and hasattr(self.repository, "get_research_operation"):
            existing = self.repository.get_research_operation(research_id, operation_fingerprint)
            if existing is not None:
                return existing
        if auto_start and self._busy_check():
            raise TaskBusyError("An account operation is currently running.")
        if apply_defaults and self._defaults_resolver:
            self._defaults_resolver(request)
        request = get_platform_adapter(request.platform).create_task(request)
        await self._ensure_started()
        async with self.engine_change_lock:
            selection = self.engine_registry.select_for_request(request, allowed_engine_ids)
            now = utc_now()
            task_id = f"task_{uuid4().hex}"
            data_root = ensure_directory(self.data_root, self.data_root, create=True)
            tasks_root = ensure_directory(data_root, data_root / "tasks", create=True)
            output_directory = ensure_directory(
                tasks_root, tasks_root / task_id, create=True
            )
            ensure_directory(data_root, output_directory / "logs", create=True)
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
                research_id=research_id,
                operation_fingerprint=operation_fingerprint,
                engine_id=selection.engine_id,
                engine_version=selection.engine_version,
                engine_selection_reason=selection.reason,
            )
            if research_id and hasattr(self.repository, "create_or_get_research_task"):
                task, created = self.repository.create_or_get_research_task(
                    task, max_collection_tasks or 1, require_research_running
                )
                if not created:
                    return task
            else:
                self.repository.create(task)
        try:
            self._write_snapshot(task)
        except Exception as exc:
            self.scheduler._record_error("SNAPSHOT_WRITE_FAILED", redact_text(str(exc)), degraded=False)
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
        if task.engine_id is None:
            # A migration-era pending task has no immutable engine snapshot.
            # Select and persist it under the same lock lifecycle mutations use,
            # then re-read in case another starter completed the migration.
            async with self.engine_change_lock:
                task = self.repository.get(task_id)
                if task.engine_id is None:
                    if task.configuration.get("requiresRuntimeSecret") and not self.scheduler.has_runtime_config(task.id):
                        # This task will fail below without executing; its secrets cannot be reconstructed.
                        selection = self.engine_registry.select(task.platform, task.crawler_type)
                    else:
                        selection = self.engine_registry.select_for_request(self.scheduler._configuration(task))
                    task.engine_id = selection.engine_id
                    task.engine_version = selection.engine_version
                    task.engine_selection_reason = selection.reason
                    self.scheduler._save(task)
        if task.status == TaskStatus.PENDING:
            if self._busy_check():
                raise TaskBusyError("An account operation is currently running.")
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

    async def list_research_tasks(self, research_id: str) -> list[CrawlerTask]:
        await self._ensure_started()
        return self.repository.list_by_research_id(research_id)

    async def get_logs(self, task_id: str, limit: int = 200) -> list[str]:
        task = await self.get_task(task_id)
        try:
            task_directory = self._task_directory(task)
            path = ensure_file_target(
                self.data_root, task_directory / "logs" / "crawler.log"
            )
        except PathSafetyError:
            return []
        if not path.is_file():
            return []
        with path.open(encoding="utf-8", errors="replace") as file:
            return [redact_text(line.rstrip("\r\n")) for line in deque(file, maxlen=limit)]

    async def shutdown(self) -> None:
        self._accepting = False
        if not self._started:
            return
        await self.scheduler.shutdown()
