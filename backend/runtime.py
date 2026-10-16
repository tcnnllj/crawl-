from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

import psutil

from .contract import redact_text


class RuntimeResolutionError(RuntimeError):
    pass


class ProcessStartError(RuntimeError):
    pass


@dataclass(frozen=True)
class RuntimeSpec:
    engine_root: Path
    launcher: str
    env: Mapping[str, str]
    packaged: bool
    data_root: Path
    result_root: Path
    work_root: Path
    browser_data_root: Path
    stealth_script: Path


class RuntimeResolver:
    def __init__(self, product_root: Path | None = None):
        self.product_root = product_root or Path(__file__).resolve().parents[1]
        self._result_root: Path | None = None

    @property
    def engine_root(self) -> Path:
        return Path(
            os.environ.get("MEDIACRAWLER_ENGINE_ROOT", self.product_root / "vendor" / "mediacrawler")
        ).resolve()

    @property
    def packaged(self) -> bool:
        return os.environ.get("MEDIACRAWLER_RUNTIME_MODE") == "packaged"

    @property
    def data_root(self) -> Path:
        return Path(os.path.abspath(
            os.environ.get("MEDIACRAWLER_DATA_ROOT", self.product_root / "data")
        ))

    @property
    def result_root(self) -> Path:
        if self._result_root is not None:
            return self._result_root
        # ponytail: one product-owned output root in every runtime mode; the
        # old development fallback caused R13 (crawler and indexer diverged).
        default = self.data_root / "results"
        return Path(os.path.abspath(os.environ.get("MEDIACRAWLER_RESULTS_ROOT", default)))

    def set_result_root(self, path: Path) -> None:
        self._result_root = Path(os.path.abspath(path))

    def engine_version(self) -> str:
        """Return a truthful runtime identity, never an invented semver."""
        manifest = self.engine_root / "runtime-manifest.json"
        if manifest.is_file():
            try:
                data = json.loads(manifest.read_text(encoding="utf-8-sig"))
                for key in ("version", "buildId", "build_id", "revision", "id"):
                    value = data.get(key)
                    if isinstance(value, (str, int)) and str(value).strip():
                        return str(value)
            except (OSError, ValueError, TypeError):
                pass
        source = self.engine_root / "main.py"
        try:
            return f"sha256:{hashlib.sha256(source.read_bytes()).hexdigest()[:16]}"
        except OSError:
            return "unknown"

    @property
    def work_root(self) -> Path:
        default = self.data_root / "browser_profiles"
        return Path(os.path.abspath(os.environ.get("MEDIACRAWLER_CRAWLER_WORK_ROOT", default)))

    def resolve(self) -> RuntimeSpec:
        engine_root = self.engine_root
        engine_marker = "runtime-manifest.json" if self.packaged else "main.py"
        if not engine_root.is_dir() or not (engine_root / engine_marker).is_file():
            raise RuntimeResolutionError(f"MediaCrawler engine not found: {engine_root}")
        if self.packaged:
            launcher = os.environ.get("MEDIACRAWLER_CRAWLER_EXECUTABLE", sys.executable)
            if not Path(launcher).is_file():
                raise RuntimeResolutionError(f"bundled crawler launcher not found: {launcher}")
        else:
            launcher = shutil.which("uv")
            if not launcher:
                raise RuntimeResolutionError("uv launcher not found in PATH")
        libs_root = engine_root / "libs"
        missing_resources = [
            name
            for name in ("douyin.js", "stealth.min.js", "zhihu.js")
            if not (libs_root / name).is_file()
        ]
        if missing_resources:
            raise RuntimeResolutionError(f"MediaCrawler resources not found: {', '.join(missing_resources)}")
        data_root = self.data_root
        result_root = self.result_root
        work_root = self.work_root
        no_proxy = ",".join(filter(None, (
            os.environ.get("NO_PROXY") or os.environ.get("no_proxy"),
            "127.0.0.1,localhost,::1",
        )))
        return RuntimeSpec(
            engine_root=engine_root,
            launcher=launcher,
            env={
                "PYTHONUTF8": "1",
                "PYTHONIOENCODING": "utf-8",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONUNBUFFERED": "1",
                "NO_PROXY": no_proxy,
                "MEDIACRAWLER_BROWSER_DATA_ROOT": str(work_root / "browser_data"),
                "MEDIACRAWLER_ACCOUNT_MODE": "crawl",
            },
            packaged=self.packaged,
            data_root=data_root,
            result_root=result_root,
            work_root=work_root,
            browser_data_root=work_root / "browser_data",
            stealth_script=libs_root / "stealth.min.js",
        )


@dataclass(frozen=True)
class ProcessSpec:
    argv: list[str]
    cwd: Path
    env: Mapping[str, str] | None = None
    inherit_env: bool = True
    encoding: str = "utf-8"
    errors: str = "replace"
    log_sink: Callable[[LogLine], None] | None = None


@dataclass(frozen=True)
class LogLine:
    timestamp: datetime
    source: str
    text: str
    sequence: int = 0


@dataclass
class ProcessHandle:
    process: asyncio.subprocess.Process
    started_at: datetime
    stdout_buffer: deque[LogLine]
    stderr_buffer: deque[LogLine]
    logs: deque[LogLine]
    reader_tasks: tuple[asyncio.Task, asyncio.Task]
    was_terminated: bool = False
    was_killed: bool = False
    _started_clock: float = field(default_factory=time.perf_counter)
    _result: ProcessResult | None = None
    _wait_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _tree: list[psutil.Process] = field(default_factory=list)

    @property
    def pid(self) -> int:
        return self.process.pid


@dataclass(frozen=True)
class ProcessResult:
    pid: int
    exit_code: int
    started_at: datetime
    finished_at: datetime
    duration: float
    was_terminated: bool
    was_killed: bool

    @property
    def success(self) -> bool:
        return self.exit_code == 0


class ProcessManager:
    def __init__(self, buffer_size: int = 1000):
        if buffer_size < 1:
            raise ValueError("buffer_size must be positive")
        self.buffer_size = buffer_size

    async def start(self, spec: ProcessSpec) -> ProcessHandle:
        if not spec.cwd.is_dir():
            raise ProcessStartError(f"working directory not found: {spec.cwd}")
        env = os.environ.copy() if spec.inherit_env else {}
        env.update(spec.env or {})
        try:
            process = await asyncio.create_subprocess_exec(
                *spec.argv,
                cwd=spec.cwd,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except (OSError, ValueError) as exc:
            raise ProcessStartError(f"process could not start: {exc}") from exc

        stdout_buffer: deque[LogLine] = deque(maxlen=self.buffer_size)
        stderr_buffer: deque[LogLine] = deque(maxlen=self.buffer_size)
        logs: deque[LogLine] = deque(maxlen=self.buffer_size)
        sequence = [0]
        tasks = (
            asyncio.create_task(self._read(process.stdout, "stdout", stdout_buffer, logs, sequence, spec)),
            asyncio.create_task(self._read(process.stderr, "stderr", stderr_buffer, logs, sequence, spec)),
        )
        try:
            root_process = psutil.Process(process.pid)
            root_process.create_time()
            process_tree = [root_process]
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            process_tree = []
        return ProcessHandle(
            process,
            datetime.now(timezone.utc),
            stdout_buffer,
            stderr_buffer,
            logs,
            tasks,
            _tree=process_tree,
        )

    async def _read(self, stream, source, target, logs, sequence, spec: ProcessSpec) -> None:
        assert stream is not None
        def emit(line: bytes, was_truncated: bool = False) -> None:
            sequence[0] += 1
            text = (
                "[oversized log line omitted]"
                if was_truncated
                else redact_text(line.decode(spec.encoding, errors=spec.errors).rstrip("\r"))
            )
            entry = LogLine(
                datetime.now(timezone.utc),
                source,
                text + (" ... [truncated]" if was_truncated else ""),
                sequence[0],
            )
            target.append(entry)
            logs.append(entry)
            if spec.log_sink:
                try:
                    spec.log_sink(entry)
                except Exception:
                    pass

        pending = bytearray()
        truncated = False
        while chunk := await stream.read(64 * 1024):
            parts = chunk.split(b"\n")
            for index, part in enumerate(parts):
                if not truncated:
                    remaining = 64 * 1024 - len(pending)
                    pending.extend(part[:remaining])
                    truncated = len(part) > remaining
                if index < len(parts) - 1:
                    emit(bytes(pending), truncated)
                    pending.clear()
                    truncated = False
        if pending or truncated:
            emit(bytes(pending), truncated)

    def is_running(self, handle: ProcessHandle) -> bool:
        return handle.process.returncode is None

    async def wait(self, handle: ProcessHandle) -> ProcessResult:
        async with handle._wait_lock:
            if handle._result is not None:
                return handle._result
            exit_code = await handle.process.wait()
            await asyncio.gather(*handle.reader_tasks)
            finished_at = datetime.now(timezone.utc)
            handle._result = ProcessResult(
                pid=handle.pid,
                exit_code=exit_code,
                started_at=handle.started_at,
                finished_at=finished_at,
                duration=time.perf_counter() - handle._started_clock,
                was_terminated=handle.was_terminated,
                was_killed=handle.was_killed,
            )
            return handle._result

    async def terminate(self, handle: ProcessHandle) -> None:
        if self.is_running(handle):
            handle.was_terminated = True
            handle._tree = await asyncio.to_thread(self._signal_tree, handle.pid, False, handle._tree)

    async def kill(self, handle: ProcessHandle) -> None:
        handle._tree, killed = await asyncio.to_thread(self._signal_tree, handle.pid, True, handle._tree)
        if killed:
            handle.was_killed = True

    @staticmethod
    def _signal_tree(
        pid: int, kill: bool, known: list[psutil.Process]
    ) -> tuple[list[psutil.Process], bool] | list[psutil.Process]:
        processes = list(known)
        root = next((process for process in processes if process.pid == pid), None)
        if root is not None:
            try:
                if root.is_running():
                    processes.extend(root.children(recursive=True))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        processes = list({process.pid: process for process in processes}.values())
        signaled = False
        for process in [process for process in processes if process.is_running()]:
            try:
                process.kill() if kill else process.terminate()
                signaled = True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        psutil.wait_procs(processes, timeout=1)
        return (processes, signaled) if kill else processes
