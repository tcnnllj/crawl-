from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import Enum
from typing import Callable
from uuid import uuid4

from .contract import CrawlerRequest, build_command, build_help_command
from .runtime import (
    LogLine,
    ProcessHandle,
    ProcessManager,
    ProcessResult,
    ProcessSpec,
    RuntimeResolver,
)


class CrawlerAlreadyRunningError(RuntimeError):
    pass


class RunNotFoundError(KeyError):
    pass


class RunStatus(str, Enum):
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    EXITED = "exited"
    FAILED = "failed"


class CrawlerGateway:
    def __init__(self, manager: ProcessManager, resolver: RuntimeResolver):
        self.manager = manager
        self.resolver = resolver

    def _spec(self, argv: list[str], log_sink: Callable[[LogLine], None] | None = None) -> ProcessSpec:
        runtime = self.resolver.resolve()
        argv = argv.copy()
        argv[0] = runtime.launcher
        return ProcessSpec(argv=argv, cwd=runtime.engine_root, env=runtime.env, log_sink=log_sink)

    async def start(
        self, config: CrawlerRequest, log_sink: Callable[[LogLine], None] | None = None
    ) -> ProcessHandle:
        return await self.manager.start(self._spec(build_command(config), log_sink))

    async def start_help(self) -> ProcessHandle:
        return await self.manager.start(self._spec(build_help_command()))


@dataclass
class CrawlerRun:
    id: str
    process: ProcessHandle
    status: RunStatus

    @property
    def pid(self) -> int:
        return self.process.pid


class MediaCrawlerCliEngine:
    def __init__(self, gateway: CrawlerGateway, graceful_timeout: float = 8.0):
        self.gateway = gateway
        self.graceful_timeout = graceful_timeout
        self._runs: dict[str, CrawlerRun] = {}
        self._active_id: str | None = None
        self._start_lock = asyncio.Lock()

    async def start(
        self, config: CrawlerRequest, log_sink: Callable[[LogLine], None] | None = None
    ) -> CrawlerRun:
        async with self._start_lock:
            if self._active_id and self.is_running(self._active_id):
                raise CrawlerAlreadyRunningError("a crawler is already running")
            run_id = uuid4().hex
            process = await self.gateway.start(config, log_sink)
            run = CrawlerRun(run_id, process, RunStatus.RUNNING)
            self._runs[run_id] = run
            self._active_id = run_id
            return run

    def _run(self, run_id: str) -> CrawlerRun:
        try:
            return self._runs[run_id]
        except KeyError as exc:
            raise RunNotFoundError(run_id) from exc

    def is_running(self, run_id: str) -> bool:
        return self.gateway.manager.is_running(self._run(run_id).process)

    def status(self, run_id: str) -> RunStatus:
        run = self._run(run_id)
        if run.status == RunStatus.STOPPING and self.is_running(run_id):
            return run.status
        if not self.is_running(run_id):
            run.status = RunStatus.EXITED if run.process.process.returncode == 0 else RunStatus.FAILED
        return run.status

    def get_logs(self, run_id: str) -> list[LogLine]:
        return list(self._run(run_id).process.logs)

    async def wait(self, run_id: str) -> ProcessResult:
        run = self._run(run_id)
        result = await self.gateway.manager.wait(run.process)
        run.status = RunStatus.EXITED if result.success or result.was_terminated else RunStatus.FAILED
        if self._active_id == run_id:
            self._active_id = None
        return result

    async def stop(self, run_id: str) -> ProcessResult:
        run = self._run(run_id)
        run.status = RunStatus.STOPPING
        await self.gateway.manager.terminate(run.process)
        try:
            await asyncio.wait_for(run.process.process.wait(), self.graceful_timeout)
        except TimeoutError:
            await self.gateway.manager.kill(run.process)
        else:
            await self.gateway.manager.kill(run.process)
        return await self.wait(run_id)
