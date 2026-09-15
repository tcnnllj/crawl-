from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable
from uuid import uuid4

import psutil

from .contract import CrawlerRequest, build_account_command, build_command, build_help_command
from .path_safety import assert_contained_without_reparse, ensure_directory, ensure_file_target
from .platforms import get_platform_adapter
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


class AccountProfileInUseError(RuntimeError):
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
        if runtime.packaged:
            work_root = ensure_directory(runtime.work_root, runtime.work_root, create=True)
            libs_target = ensure_directory(work_root, work_root / "libs", create=True)
            for source in runtime.stealth_script.parent.iterdir():
                if source.is_file():
                    target = ensure_file_target(work_root, libs_target / source.name)
                    shutil.copy2(source, target)
                    ensure_file_target(work_root, target)
            result_root = ensure_directory(runtime.result_root, runtime.result_root, create=True)
            argv = [runtime.launcher, "crawler", *argv[4:], "--save_data_path", str(result_root)]
            cwd = work_root
        else:
            argv[0] = runtime.launcher
            cwd = runtime.engine_root
        return ProcessSpec(argv=argv, cwd=cwd, env=runtime.env, log_sink=log_sink)

    async def start(
        self, config: CrawlerRequest, log_sink: Callable[[LogLine], None] | None = None
    ) -> ProcessHandle:
        return await self.manager.start(self._spec(build_command(config), log_sink))

    async def start_help(self) -> ProcessHandle:
        return await self.manager.start(self._spec(build_help_command()))

    async def start_account(
        self, platform: str, log_sink: Callable[[LogLine], None] | None = None
    ) -> ProcessHandle:
        return await self.manager.start(self._spec(build_account_command(platform), log_sink))

    def clear_account_profile(self, platform: str) -> bool:
        runtime = self.resolver.resolve()
        adapter = get_platform_adapter(platform)
        browser_data = runtime.browser_data_root
        if not browser_data.is_dir():
            return False
        browser_data = ensure_directory(browser_data, browser_data)
        profile = assert_contained_without_reparse(
            browser_data, browser_data / adapter.managed_profile
        )
        if profile.parent != browser_data or profile.name != adapter.managed_profile:
            raise RuntimeError("unsafe account profile path")
        if not profile.exists():
            return False
        profile = ensure_directory(browser_data, profile)
        if _profile_in_use(profile):
            raise AccountProfileInUseError("the managed browser profile is in use")
        profile = ensure_directory(browser_data, profile)
        shutil.rmtree(profile)
        return True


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

    async def start_account(
        self,
        platform: str,
        log_sink: Callable[[LogLine], None] | None = None,
        reset: bool = False,
    ) -> CrawlerRun:
        async with self._start_lock:
            if self._active_id and self.is_running(self._active_id):
                raise CrawlerAlreadyRunningError("a crawler is already running")
            if reset:
                await asyncio.to_thread(self.gateway.clear_account_profile, platform)
            run_id = uuid4().hex
            process = await self.gateway.start_account(platform, log_sink)
            run = CrawlerRun(run_id, process, RunStatus.RUNNING)
            self._runs[run_id] = run
            self._active_id = run_id
            return run

    async def clear_account_profile(self, platform: str) -> bool:
        async with self._start_lock:
            if self._active_id and self.is_running(self._active_id):
                raise CrawlerAlreadyRunningError("a crawler is already running")
            return await asyncio.to_thread(self.gateway.clear_account_profile, platform)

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


def _profile_in_use(profile: Path) -> bool:
    browsers = {"chrome.exe", "msedge.exe", "chromium.exe", "chrome", "msedge", "chromium"}
    for process in psutil.process_iter(["name", "cmdline"]):
        try:
            for argument in process.info.get("cmdline") or ():
                value = argument.strip('"')
                if not value.startswith("--user-data-dir="):
                    continue
                candidate = Path(value.split("=", 1)[1].strip('"')).resolve()
                if candidate == profile:
                    return True
        except (OSError, psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        except psutil.AccessDenied:
            if (process.info.get("name") or "").lower() in browsers:
                return True
    return False
