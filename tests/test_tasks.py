import asyncio
import json
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

import pytest

from backend.contract import CrawlerRequest
from backend.runtime import LogLine, ProcessResult
from backend.task import CrawlerTask, TaskStateError, TaskStatus, utc_now
from backend.task_repository import SQLiteTaskRepository
from backend.task_service import TaskService


@dataclass
class FakeRun:
    id: str
    pid: int


class FakeEngine:
    def __init__(self):
        self.started = []
        self.active = 0
        self.max_active = 0
        self.runs = {}
        self.loops = {}
        self.logs = {}
        self.log_sinks = {}
        self.fail_start_for = set()

    async def start(self, config, log_sink=None):
        if config.input in self.fail_start_for:
            raise RuntimeError("fake start failure")
        run_id = f"run-{len(self.started)}"
        self.started.append(config.input)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        loop = asyncio.get_running_loop()
        self.loops[run_id] = loop
        self.runs[run_id] = loop.create_future()
        self.logs[run_id] = [
            LogLine(datetime.now(timezone.utc), "stdout", "[store.xhs.update_xhs_note] xhs note: fake"),
            LogLine(datetime.now(timezone.utc), "stderr", "Cookie: super-secret"),
        ]
        self.log_sinks[run_id] = log_sink
        if log_sink:
            for line in self.logs[run_id]:
                log_sink(line)
        return FakeRun(run_id, 1000 + len(self.started))

    def emit(self, index, text, source="stdout"):
        sink = self.log_sinks[f"run-{index}"]
        if sink:
            sink(LogLine(datetime.now(timezone.utc), source, text))

    async def wait(self, run_id):
        result = await self.runs[run_id]
        self.active -= 1
        return result

    async def stop(self, run_id):
        result = self._result(-15, terminated=True)
        if not self.runs[run_id].done():
            self.runs[run_id].set_result(result)
        return result

    def finish(self, index=0, exit_code=0):
        run_id = f"run-{index}"
        future = self.runs[run_id]
        result = self._result(exit_code)
        self.loops[run_id].call_soon_threadsafe(future.set_result, result)

    @staticmethod
    def _result(exit_code, terminated=False):
        now = datetime.now(timezone.utc)
        return ProcessResult(1, exit_code, now, now, 0.01, terminated, False)


def make_service(tmp_path, engine=None):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    return TaskService(repository, engine or FakeEngine(), tmp_path / "data"), repository


def test_create_task_checks_engine_request_before_persisting(tmp_path, monkeypatch):
    from backend.engine import EngineHealth, EngineRegistry, EngineSelectionError, YtDlpAdapter, YT_DLP_PACKAGES
    from backend.runtime import ProcessManager

    async def scenario():
        repository = SQLiteTaskRepository(tmp_path / "app.db")
        package = YT_DLP_PACKAGES[-1]
        adapter = YtDlpAdapter(ProcessManager(), package, tmp_path)
        monkeypatch.setattr(adapter, "health_check", lambda: EngineHealth.HEALTHY)
        registry = EngineRegistry()
        registry.register_catalog(package.catalog, package.capabilities, enabled=True)
        registry.register(adapter)
        service = TaskService(repository, FakeEngine(), tmp_path / "data", registry=registry)
        try:
            request = CrawlerRequest(platform="bili", crawlerType="detail", input="BV1xx411c7mD", comments=True)
            with pytest.raises(EngineSelectionError):
                await service.create_task(request, allowed_engine_ids=["yt-dlp"])
            assert repository.list_all() == []
            valid = request.model_copy(update={"comments": False})
            task = await service.create_task(valid, allowed_engine_ids=["yt-dlp"])
            assert task.engine_id == "yt-dlp"
            assert task.status is TaskStatus.PENDING
        finally:
            await service.shutdown()

    asyncio.run(scenario())


async def wait_for(service, task_id, *statuses):
    task = None
    for _ in range(200):
        task = await service.get_task(task_id)
        if task.status in statuses:
            return task
        await asyncio.sleep(0.01)
    worker = service.scheduler._worker
    worker_error = worker.exception() if worker and worker.done() and not worker.cancelled() else None
    states = [(item.input, item.status.value, item.created_at.isoformat()) for item in await service.list_tasks()]
    raise AssertionError(
        f"task stayed {task.status}; states={states}; started={service.engine.started}; worker={worker_error!r}"
    )


async def wait_for_worker_done(service):
    for _ in range(200):
        worker = service.scheduler._worker
        if worker and worker.done():
            return worker
        await asyncio.sleep(0.01)
    raise AssertionError("scheduler worker did not stop")


def test_task_model_transitions_and_terminal_state(tmp_path):
    now = utc_now()
    task = CrawlerTask(
        "task-1", "xhs", "search", "x", {}, TaskStatus.PENDING, now, now, tmp_path
    )
    for status in (TaskStatus.QUEUED, TaskStatus.STARTING, TaskStatus.RUNNING, TaskStatus.COMPLETED):
        task.transition_to(status)

    assert task.started_at and task.finished_at
    assert task.snapshot()["status"] == "completed"
    with pytest.raises(TaskStateError):
        task.transition_to(TaskStatus.RUNNING)


def test_repository_survives_restart_and_uses_utc(tmp_path):
    service, repository = make_service(tmp_path)

    async def scenario():
        task = await service.create_task(CrawlerRequest(platform="xhs", crawlerType="search", input="x"))
        restored = SQLiteTaskRepository(repository.path).get(task.id)
        assert restored.configuration["crawlerType"] == "search"
        assert restored.created_at.tzinfo == timezone.utc
        assert restored.status == TaskStatus.PENDING
        await service.shutdown()

    asyncio.run(scenario())


def test_fifo_completion_failure_and_single_concurrency(tmp_path):
    engine = FakeEngine()
    service, _ = make_service(tmp_path, engine)

    async def scenario():
        tasks = [
            await service.create_task(CrawlerRequest(platform="xhs", crawlerType="search", input=value))
            for value in ("A", "B", "C")
        ]
        await asyncio.gather(*(service.start_task(task.id) for task in tasks))
        await wait_for(service, tasks[0].id, TaskStatus.RUNNING)
        assert (await service.get_task(tasks[1].id)).status == TaskStatus.QUEUED
        engine.finish(0)
        await wait_for(service, tasks[1].id, TaskStatus.RUNNING)
        engine.finish(1, 2)
        await wait_for(service, tasks[2].id, TaskStatus.RUNNING)
        engine.finish(2)
        await wait_for(service, tasks[2].id, TaskStatus.COMPLETED)

        assert engine.started == ["A", "B", "C"]
        assert engine.max_active == 1
        assert (await service.get_task(tasks[0].id)).status == TaskStatus.COMPLETED
        failed = await service.get_task(tasks[1].id)
        assert failed.status == TaskStatus.FAILED
        assert failed.exit_code == 2 and failed.error_code == "PROCESS_CRASH"
        await service.shutdown()

    asyncio.run(scenario())


def test_stop_queued_running_and_duplicate_start(tmp_path):
    engine = FakeEngine()
    service, _ = make_service(tmp_path, engine)

    async def scenario():
        first = await service.create_task(CrawlerRequest(platform="xhs", crawlerType="search", input="A"))
        second = await service.create_task(CrawlerRequest(platform="xhs", crawlerType="search", input="B"))
        await asyncio.gather(service.start_task(first.id), service.start_task(first.id))
        await service.start_task(second.id)
        await wait_for(service, first.id, TaskStatus.RUNNING)

        second = await service.stop_task(second.id)
        assert second.status == TaskStatus.CANCELLED
        first = await service.stop_task(first.id)
        assert first.status == TaskStatus.CANCELLED
        assert engine.started == ["A"]
        await service.shutdown()

    asyncio.run(scenario())


def test_start_failure_advances_queue(tmp_path):
    engine = FakeEngine()
    engine.fail_start_for.add("A")
    service, _ = make_service(tmp_path, engine)

    async def scenario():
        first = await service.create_task(CrawlerRequest(platform="xhs", crawlerType="search", input="A"))
        second = await service.create_task(CrawlerRequest(platform="xhs", crawlerType="search", input="B"))
        await service.start_task(first.id)
        await service.start_task(second.id)
        failed = await wait_for(service, first.id, TaskStatus.FAILED)
        await wait_for(service, second.id, TaskStatus.RUNNING)
        assert failed.error_code == "CRAWLER_START_FAILED"
        engine.finish(0)
        await wait_for(service, second.id, TaskStatus.COMPLETED)
        await service.shutdown()

    asyncio.run(scenario())


def test_snapshot_failure_does_not_kill_worker_or_queue(tmp_path):
    engine = FakeEngine()
    engine.fail_start_for.add("A")
    service, _ = make_service(tmp_path, engine)
    original_snapshot = service.scheduler.snapshot

    def flaky_snapshot(task):
        if task.status in {TaskStatus.STARTING, TaskStatus.FAILED}:
            raise OSError("snapshot locked")
        original_snapshot(task)

    service.scheduler.snapshot = flaky_snapshot

    async def scenario():
        first = await service.create_task(CrawlerRequest(platform="xhs", crawlerType="search", input="A"))
        second = await service.create_task(CrawlerRequest(platform="xhs", crawlerType="search", input="B"))
        await service.start_task(first.id)
        await service.start_task(second.id)
        failed = await wait_for(service, first.id, TaskStatus.FAILED)
        running = await wait_for(service, second.id, TaskStatus.RUNNING)
        assert failed.error_code == "CRAWLER_START_FAILED"
        assert running.status == TaskStatus.RUNNING
        assert service.scheduler.is_running
        assert service.scheduler.health["status"] == "running"
        assert service.scheduler.health["lastErrorCode"] == "SNAPSHOT_WRITE_FAILED"
        engine.finish(0)
        await wait_for(service, second.id, TaskStatus.COMPLETED)
        await service.shutdown()

    asyncio.run(scenario())


def test_log_append_failure_does_not_fail_task(tmp_path):
    engine = FakeEngine()
    service, _ = make_service(tmp_path, engine)

    async def scenario():
        task = await service.create_task(CrawlerRequest(platform="xhs", crawlerType="search", input="log-fail"))
        shutil.rmtree(task.output_directory / "logs")
        (task.output_directory / "logs").write_text("not a directory", encoding="utf-8")
        await service.start_task(task.id)
        await wait_for(service, task.id, TaskStatus.RUNNING)
        assert service.scheduler.is_running
        assert service.scheduler.health["status"] == "running"
        assert service.scheduler.health["lastErrorCode"] == "LOG_WRITE_FAILED"
        engine.finish(0)
        await wait_for(service, task.id, TaskStatus.COMPLETED)
        assert service.scheduler.is_running
        await service.shutdown()

    asyncio.run(scenario())


def test_queue_read_failure_degrades_worker_and_preserves_queued_task(tmp_path):
    engine = FakeEngine()
    service, repository = make_service(tmp_path, engine)

    async def scenario():
        task = await service.create_task(
            CrawlerRequest(platform="xhs", crawlerType="search", input="queue-read-fail")
        )
        original_oldest_queued = repository.oldest_queued
        failed = False

        def fail_once():
            nonlocal failed
            if not failed:
                failed = True
                raise sqlite3.OperationalError("database is locked")
            return original_oldest_queued()

        repository.oldest_queued = fail_once
        await service.start_task(task.id)
        worker = await wait_for_worker_done(service)
        worker_error = worker.exception()

        assert worker.done()
        assert worker_error is None
        assert service.scheduler.health["status"] == "degraded"
        assert service.scheduler.health["lastErrorCode"] == "SQLITE_READ_FAILED"
        assert repository.get(task.id).status == TaskStatus.QUEUED
        assert engine.started == []

    asyncio.run(scenario())


def test_failed_worker_is_not_automatically_restarted(tmp_path):
    engine = FakeEngine()
    service, repository = make_service(tmp_path, engine)

    async def scenario():
        task = await service.create_task(
            CrawlerRequest(platform="xhs", crawlerType="search", input="do-not-duplicate")
        )
        original_oldest_queued = repository.oldest_queued
        failed = False

        def fail_once():
            nonlocal failed
            if not failed:
                failed = True
                raise sqlite3.OperationalError("database is locked")
            return original_oldest_queued()

        repository.oldest_queued = fail_once
        await service.start_task(task.id)
        failed_worker = await wait_for_worker_done(service)
        failed_worker.exception()

        await service.scheduler.start()
        for _ in range(50):
            if engine.started:
                break
            await asyncio.sleep(0.01)
        status_after_restart = repository.get(task.id).status
        restarted = service.scheduler.is_running
        started = list(engine.started)
        await service.shutdown()

        assert not restarted
        assert service.scheduler.health["status"] == "degraded"
        assert status_after_restart == TaskStatus.QUEUED
        assert started == []

    asyncio.run(scenario())


def test_degraded_scheduler_does_not_start_an_already_enqueued_task(tmp_path):
    engine = FakeEngine()
    service, repository = make_service(tmp_path, engine)

    async def scenario():
        task = await service.create_task(
            CrawlerRequest(platform="xhs", crawlerType="search", input="queued-before-degrade")
        )
        await service.start_task(task.id)
        service.scheduler._record_error("SQLITE_WRITE_FAILED", "simulated", degraded=True)

        try:
            for _ in range(20):
                worker = service.scheduler._worker
                if engine.started or (worker and worker.done()):
                    break
                await asyncio.sleep(0)

            assert engine.started == []
            assert service.scheduler._worker and service.scheduler._worker.done()
            assert repository.get(task.id).status == TaskStatus.QUEUED
        finally:
            await service.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("failure_stage", "expected_code"),
    [("read", "SQLITE_READ_FAILED"), ("write", "SQLITE_WRITE_FAILED")],
)
def test_repository_failure_after_process_launch_keeps_single_run_owned(
    tmp_path, failure_stage, expected_code
):
    class TrackingEngine(FakeEngine):
        def __init__(self):
            super().__init__()
            self.stopped = []

        async def start(self, config, log_sink=None):
            return await super().start(config, None)

        async def stop(self, run_id):
            self.stopped.append(run_id)
            return await super().stop(run_id)

    engine = TrackingEngine()
    service, repository = make_service(tmp_path, engine)

    async def scenario():
        first = await service.create_task(
            CrawlerRequest(platform="xhs", crawlerType="search", input="first")
        )
        second = await service.create_task(
            CrawlerRequest(platform="xhs", crawlerType="search", input="second")
        )
        await service.start_task(first.id)
        await service.start_task(second.id)
        original_get = repository.get
        original_update = repository.update
        failed = False

        def fail_read_once(task_id):
            nonlocal failed
            if task_id == first.id and engine.started == ["first"] and not failed:
                failed = True
                raise sqlite3.OperationalError("database is locked")
            return original_get(task_id)

        def fail_write_once(task):
            nonlocal failed
            if task.id == first.id and task.run_id and not failed:
                failed = True
                raise sqlite3.OperationalError("database is locked")
            return original_update(task)

        if failure_stage == "read":
            repository.get = fail_read_once
        else:
            repository.update = fail_write_once

        for _ in range(200):
            worker = service.scheduler._worker
            if (
                service.scheduler.health["status"] == "degraded"
                or len(engine.started) > 1
                or (worker and worker.done())
            ):
                break
            await asyncio.sleep(0.01)

        health = service.scheduler.health
        worker = service.scheduler._worker
        worker_error = (
            worker.exception()
            if worker and worker.done() and not worker.cancelled()
            else None
        )
        await service.shutdown()

        assert failed
        assert worker_error is None
        assert health["status"] == "degraded"
        assert health["lastErrorCode"] == expected_code
        assert engine.started == ["first"]
        assert "run-0" in engine.stopped
        assert "run-1" not in engine.stopped
        assert engine.runs["run-0"].done()
        assert original_get(second.id).status == TaskStatus.QUEUED

    asyncio.run(scenario())


def test_wait_failure_does_not_abandon_live_run_or_launch_next_task(tmp_path):
    class FailingWaitEngine(FakeEngine):
        def __init__(self):
            super().__init__()
            self.stopped = []

        async def wait(self, run_id):
            if run_id == "run-0":
                raise RuntimeError("crawler wait failed")
            return await super().wait(run_id)

        async def stop(self, run_id):
            self.stopped.append(run_id)
            return await super().stop(run_id)

    engine = FailingWaitEngine()
    service, repository = make_service(tmp_path, engine)

    async def scenario():
        first = await service.create_task(
            CrawlerRequest(platform="xhs", crawlerType="search", input="first")
        )
        second = await service.create_task(
            CrawlerRequest(platform="xhs", crawlerType="search", input="second")
        )
        await service.start_task(first.id)
        await service.start_task(second.id)

        for _ in range(200):
            worker = service.scheduler._worker
            if (
                len(engine.started) > 1
                or service.scheduler.health["status"] == "degraded"
                or (worker and worker.done())
            ):
                break
            await asyncio.sleep(0.01)

        health = service.scheduler.health
        active_run_id = service.scheduler._active_run_id
        stopped = list(engine.stopped)
        first_reaped = "run-0" in stopped and engine.runs["run-0"].done()
        second_status = repository.get(second.id).status

        if not engine.runs["run-0"].done() and active_run_id != "run-0":
            await engine.stop("run-0")
        await service.shutdown()

        assert first_reaped or active_run_id == "run-0"
        if not first_reaped:
            assert health["status"] == "degraded"
        assert engine.started == ["first"]
        assert second_status == TaskStatus.QUEUED

    asyncio.run(scenario())


@pytest.mark.parametrize("failure_phase", ["begin", "finish"])
def test_result_capture_failure_does_not_kill_worker(tmp_path, failure_phase):
    class FailingCapture:
        def begin_capture(self, _task):
            if failure_phase == "begin":
                raise OSError("capture unavailable")

        def finish_capture(self, _task):
            if failure_phase == "finish":
                raise OSError("capture unavailable")

    repository = SQLiteTaskRepository(tmp_path / "app.db")
    engine = FakeEngine()
    service = TaskService(
        repository,
        engine,
        tmp_path / "data",
        result_service=FailingCapture(),
    )

    async def scenario():
        task = await service.create_task(
            CrawlerRequest(platform="xhs", crawlerType="search", input=f"capture-{failure_phase}")
        )
        await service.start_task(task.id)
        await wait_for(service, task.id, TaskStatus.RUNNING)
        engine.finish(0)
        completed = await wait_for(service, task.id, TaskStatus.COMPLETED)
        for _ in range(200):
            if service.scheduler.health["lastErrorCode"] == "RESULT_CAPTURE_FAILED":
                break
            await asyncio.sleep(0.01)

        assert completed.status == TaskStatus.COMPLETED
        assert service.scheduler.is_running
        assert service.scheduler.health["status"] == "running"
        assert service.scheduler.health["lastErrorCode"] == "RESULT_CAPTURE_FAILED"
        await service.shutdown()

    asyncio.run(scenario())


def test_snapshot_does_not_follow_replaced_task_directory_link(tmp_path):
    from tests.test_results import make_directory_link

    engine = FakeEngine()
    service, _ = make_service(tmp_path, engine)

    async def scenario():
        task = await service.create_task(
            CrawlerRequest(platform="xhs", crawlerType="search", input="snapshot-link")
        )
        outside = tmp_path / "outside-snapshot"
        outside.mkdir()
        shutil.rmtree(task.output_directory)
        make_directory_link(task.output_directory, outside)

        await service.start_task(task.id)
        await wait_for(service, task.id, TaskStatus.RUNNING)
        engine.finish(0)
        completed = await wait_for(service, task.id, TaskStatus.COMPLETED)
        escaped = (outside / "task.json").exists()
        health = service.scheduler.health
        await service.shutdown()

        assert completed.status == TaskStatus.COMPLETED
        assert not escaped
        assert health["status"] == "running"
        assert health["lastErrorCode"] == "SNAPSHOT_WRITE_FAILED"

    asyncio.run(scenario())


def test_log_does_not_follow_replaced_log_directory_link(tmp_path):
    from tests.test_results import make_directory_link

    engine = FakeEngine()
    service, _ = make_service(tmp_path, engine)

    async def scenario():
        task = await service.create_task(
            CrawlerRequest(platform="xhs", crawlerType="search", input="log-link")
        )
        outside = tmp_path / "outside-log"
        outside.mkdir()
        shutil.rmtree(task.output_directory / "logs")
        make_directory_link(task.output_directory / "logs", outside)

        await service.start_task(task.id)
        await wait_for(service, task.id, TaskStatus.RUNNING)
        engine.finish(0)
        completed = await wait_for(service, task.id, TaskStatus.COMPLETED)
        escaped = (outside / "crawler.log").exists()
        health = service.scheduler.health
        await service.shutdown()

        assert completed.status == TaskStatus.COMPLETED
        assert not escaped
        assert health["status"] == "running"
        assert health["lastErrorCode"] == "LOG_WRITE_FAILED"

    asyncio.run(scenario())


def test_sqlite_update_failure_degrades_scheduler_and_starts_no_new_task(tmp_path):
    engine = FakeEngine()
    service, repository = make_service(tmp_path, engine)
    original_update = repository.update

    def fail_starting(task):
        if task.status == TaskStatus.STARTING:
            raise sqlite3.OperationalError("database is locked")
        original_update(task)

    async def scenario():
        task = await service.create_task(CrawlerRequest(platform="xhs", crawlerType="search", input="db-fail"))
        repository.update = fail_starting
        await service.start_task(task.id)
        for _ in range(200):
            if service.scheduler.health["status"] == "degraded":
                break
            await asyncio.sleep(0.01)
        assert service.scheduler.health["status"] == "degraded"
        assert service.scheduler.health["lastErrorCode"] == "SQLITE_WRITE_FAILED"
        assert not service.scheduler.is_running
        assert engine.started == []
        await service.scheduler.start()
        assert not service.scheduler.is_running
        await service.shutdown()

    asyncio.run(scenario())


def test_startup_recovery_pending_queued_and_active(tmp_path):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    now = utc_now()
    for index, status in enumerate(
        (
            TaskStatus.PENDING,
            TaskStatus.STARTING,
            TaskStatus.WAITING_LOGIN,
            TaskStatus.RUNNING,
            TaskStatus.STOPPING,
        )
    ):
        repository.create(
            CrawlerTask(
                f"task-{index}", "xhs", "search", str(index),
                {"platform": "xhs", "crawlerType": "search", "input": str(index)},
                status, now, now, tmp_path / f"task-{index}"
            )
        )
    queued = CrawlerTask(
        "task-q", "xhs", "search", "queued",
        {"platform": "xhs", "crawlerType": "search", "input": "queued"},
        TaskStatus.QUEUED, now, now, tmp_path / "task-q"
    )
    (queued.output_directory / "logs").mkdir(parents=True)
    repository.create(queued)
    engine = FakeEngine()
    service = TaskService(repository, engine, tmp_path / "data")

    async def scenario():
        tasks = {task.id: task for task in await service.list_tasks()}
        assert tasks["task-0"].status == TaskStatus.PENDING
        for task_id in ("task-1", "task-2", "task-3", "task-4"):
            assert tasks[task_id].status == TaskStatus.FAILED
            assert tasks[task_id].error_code == "APP_INTERRUPTED"
        await wait_for(service, "task-q", TaskStatus.RUNNING)
        engine.finish(0)
        await wait_for(service, "task-q", TaskStatus.COMPLETED)
        await service.shutdown()

    asyncio.run(scenario())


def test_snapshots_logs_and_database_never_store_secret(tmp_path):
    secret = "session=do-not-store"
    engine = FakeEngine()
    service, repository = make_service(tmp_path, engine)

    async def scenario():
        task = await service.create_task(
            CrawlerRequest(
                platform="xhs", crawlerType="search", input="secret-test",
                loginType="cookie", cookies=secret
            ),
            auto_start=True,
        )
        await wait_for(service, task.id, TaskStatus.RUNNING)
        secret_value = "plaintext-hit-must-be-zero"
        for line in (
            f"sessionid={secret_value}",
            f"session_id={secret_value}",
            f"Cookie: {secret_value}",
            f"https://example.test/path?refresh_token={secret_value}&public=kept",
            f"payload={{'nested': {{'api_key': '{secret_value}'}}}}",
        ):
            engine.emit(0, line)
        engine.finish(0)
        task = await wait_for(service, task.id, TaskStatus.COMPLETED)
        snapshot = (task.output_directory / "task.json").read_text(encoding="utf-8")
        log = (task.output_directory / "logs" / "crawler.log").read_text(encoding="utf-8")
        returned_log = "\n".join(await service.get_logs(task.id))
        database = repository.path.read_bytes()

        assert json.loads(snapshot)["exit_code"] == 0
        assert "STDOUT" in log and "STDERR" in log
        assert "super-secret" not in log
        assert secret_value not in log and secret_value not in returned_log
        assert secret not in snapshot and secret.encode() not in database
        await service.shutdown()

    asyncio.run(scenario())


def test_waiting_login_runtime_events_update_task_state(tmp_path):
    engine = FakeEngine()
    service, _ = make_service(tmp_path, engine)

    async def scenario():
        task = await service.create_task(CrawlerRequest(platform="xhs", crawlerType="search", input="x"), True)
        await wait_for(service, task.id, TaskStatus.RUNNING)
        engine.emit(0, "[XiaoHongShuLogin.login_by_qrcode] waiting for scan code login, remaining time is 120s")
        assert (await service.get_task(task.id)).status == TaskStatus.WAITING_LOGIN
        engine.emit(0, "[XiaoHongShuLogin.login_by_qrcode] Login successful then wait for 5 seconds redirect")
        assert (await service.get_task(task.id)).status == TaskStatus.RUNNING
        engine.finish(0)
        await wait_for(service, task.id, TaskStatus.COMPLETED)
        await service.shutdown()

    asyncio.run(scenario())


def test_xhs_url_token_is_runtime_only(tmp_path):
    service, repository = make_service(tmp_path)
    secret = "https://www.xiaohongshu.com/explore/id?xsec_token=do-not-store&xsec_source=pc_search"

    async def scenario():
        task = await service.create_task(CrawlerRequest(platform="xhs", crawlerType="detail", input=secret))
        snapshot = (task.output_directory / "task.json").read_text(encoding="utf-8")
        database = repository.path.read_bytes()

        assert "do-not-store" not in task.input
        assert "do-not-store" not in snapshot
        assert b"do-not-store" not in database
        assert task.configuration["requiresRuntimeSecret"] is True
        await service.shutdown()

    asyncio.run(scenario())


def test_secret_queued_task_fails_recovery_and_shutdown_preserves_queue(tmp_path):
    engine = FakeEngine()
    service, repository = make_service(tmp_path, engine)

    async def first_lifetime():
        active = await service.create_task(CrawlerRequest(platform="xhs", crawlerType="search", input="A"), True)
        queued = await service.create_task(CrawlerRequest(platform="xhs", crawlerType="search", input="B"), True)
        secret = await service.create_task(
            CrawlerRequest(
                platform="xhs", crawlerType="search", input="C", loginType="cookie", cookies="secret"
            ), True
        )
        await wait_for(service, active.id, TaskStatus.RUNNING)
        await service.shutdown()
        assert (await service.get_task(active.id)).status == TaskStatus.CANCELLED
        assert repository.get(queued.id).status == TaskStatus.QUEUED
        return queued.id, secret.id

    queued_id, secret_id = asyncio.run(first_lifetime())
    next_engine = FakeEngine()
    restored = TaskService(SQLiteTaskRepository(repository.path), next_engine, tmp_path / "data")

    async def second_lifetime():
        assert (await restored.get_task(secret_id)).status == TaskStatus.FAILED
        assert (await restored.get_task(secret_id)).error_code == "MISSING_RUNTIME_SECRET"
        await wait_for(restored, queued_id, TaskStatus.RUNNING)
        next_engine.finish(0)
        await wait_for(restored, queued_id, TaskStatus.COMPLETED)
        await restored.shutdown()

    asyncio.run(second_lifetime())


def test_pending_secret_cannot_start_after_restart_and_terminal_stop_is_noop(tmp_path):
    first, repository = make_service(tmp_path)

    async def first_lifetime():
        task = await first.create_task(
            CrawlerRequest(
                platform="xhs", crawlerType="search", input="x", loginType="cookie", cookies="secret"
            )
        )
        await first.shutdown()
        return task.id

    task_id = asyncio.run(first_lifetime())
    restored = TaskService(SQLiteTaskRepository(repository.path), FakeEngine(), tmp_path / "data")

    async def second_lifetime():
        task = await restored.start_task(task_id)
        assert task.status == TaskStatus.FAILED
        assert task.error_code == "MISSING_RUNTIME_SECRET"
        assert (await restored.stop_task(task_id)).status == TaskStatus.FAILED
        await restored.shutdown()

    asyncio.run(second_lifetime())
