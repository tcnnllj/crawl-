from __future__ import annotations

import asyncio
import sqlite3
import shutil
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, Iterable, Protocol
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
            result_root = ensure_directory(runtime.result_root, runtime.result_root, create=True)
            argv.extend(["--save_data_path", str(result_root)])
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


class EngineSelectionError(RuntimeError):
    code = "ENGINE_UNAVAILABLE"

    def __init__(self, message: str, code: str = "ENGINE_UNAVAILABLE"):
        self.code = code
        super().__init__(message)


class InstallationStatus(str, Enum):
    NOT_INSTALLED = "not_installed"
    INSTALLING = "installing"
    INSTALLED = "installed"
    UPDATING = "updating"
    UNINSTALLING = "uninstalling"
    FAILED = "failed"


class EngineHealth(str, Enum):
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class EngineCatalogEntry:
    engine_id: str
    display_name: str
    description: str
    trusted_source: str
    supported_os: tuple[str, ...] = ()
    supported_architecture: tuple[str, ...] = ()
    channel: str = "stable"
    installation_type: str = "bundled"
    integrity: str | None = None
    adapter_type: str = "builtin"
    adapter_version: str = "1"


@dataclass(frozen=True)
class EngineCapability:
    platform: str
    operation: str
    media: bool = False
    requires_account: bool = False
    supports_cancel: bool = True


@dataclass
class EngineDefinition:
    catalog: EngineCatalogEntry
    installed_version: str | None
    installation_status: InstallationStatus
    enabled: bool
    health: EngineHealth
    capabilities: tuple[EngineCapability, ...]
    adapter_version: str

    @property
    def engine_id(self) -> str:
        return self.catalog.engine_id

    def supports(self, platform: str, operation: str) -> bool:
        return any(
            item.platform == platform and item.operation == operation
            for item in self.capabilities
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "engineId": self.engine_id,
            "displayName": self.catalog.display_name,
            "description": self.catalog.description,
            "trustedSource": self.catalog.trusted_source,
            "supportedOs": list(self.catalog.supported_os),
            "supportedArchitecture": list(self.catalog.supported_architecture),
            "channel": self.catalog.channel,
            "installationType": self.catalog.installation_type,
            "installedVersion": self.installed_version,
            "installationStatus": self.installation_status.value,
            "enabled": self.enabled,
            "health": self.health.value,
            "adapterVersion": self.adapter_version,
            "capabilities": [
                {
                    "platform": item.platform,
                    "operation": item.operation,
                    "media": item.media,
                    "requiresAccount": item.requires_account,
                    "supportsCancel": item.supports_cancel,
                }
                for item in self.capabilities
            ],
        }


class EngineAdapter(Protocol):
    engine_id: str
    engine_version: str
    catalog: EngineCatalogEntry
    adapter_version: str

    def supports(self, platform: str, operation: str) -> bool: ...
    def health_check(self) -> EngineHealth: ...
    async def start(self, config, log_sink=None): ...
    async def wait(self, run_id: str) -> ProcessResult: ...
    async def stop(self, run_id: str) -> ProcessResult: ...


def _platform_capabilities() -> tuple[EngineCapability, ...]:
    from .platforms import list_platforms

    return tuple(
        EngineCapability(item.id, operation, media=item.media)
        for item in list_platforms()
        for operation in (*item.crawler_types, "account")
    )


class MediaCrawlerAdapter:
    engine_id = "mediacrawler"
    adapter_version = "1"

    def __init__(self, gateway: CrawlerGateway, engine: MediaCrawlerCliEngine | None = None):
        self.gateway = gateway
        self.engine = engine or MediaCrawlerCliEngine(gateway)
        self.catalog = EngineCatalogEntry(
            engine_id=self.engine_id,
            display_name="MediaCrawler",
            description="Bundled audited MediaCrawler runtime.",
            trusted_source="bundled://mediacrawler",
            installation_type="bundled",
            adapter_type="MediaCrawlerAdapter",
            adapter_version=self.adapter_version,
        )
        self.engine_version = gateway.resolver.engine_version()

    @property
    def resolver(self):
        return self.gateway.resolver

    def supports(self, platform: str, operation: str) -> bool:
        from .platforms import get_platform_adapter

        if operation == "account":
            return hasattr(self.engine, "start_account")
        try:
            return operation in get_platform_adapter(platform).definition.crawler_types
        except ValueError:
            return False

    def health_check(self) -> EngineHealth:
        try:
            self.gateway.resolver.resolve()
        except Exception:
            return EngineHealth.UNHEALTHY
        return EngineHealth.HEALTHY

    async def start(self, config, log_sink=None):
        return await self.engine.start(config, log_sink)

    async def wait(self, run_id: str) -> ProcessResult:
        return await self.engine.wait(run_id)

    async def stop(self, run_id: str) -> ProcessResult:
        return await self.engine.stop(run_id)

    async def start_account(self, platform: str, log_sink=None, reset: bool = False):
        return await self.engine.start_account(platform, log_sink, reset)

    async def clear_account_profile(self, platform: str) -> bool:
        return await self.engine.clear_account_profile(platform)


class LegacyEngineAdapter:
    """Compatibility wrapper for tests/embedders that still pass a CrawlerEngine."""

    engine_id = "mediacrawler"
    engine_version = "unknown"
    adapter_version = "compat"
    catalog = EngineCatalogEntry(
        engine_id=engine_id,
        display_name="MediaCrawler",
        description="Compatibility engine supplied by the caller.",
        trusted_source="runtime://caller",
        installation_type="external",
        adapter_type="LegacyEngineAdapter",
        adapter_version=adapter_version,
    )

    def __init__(self, engine):
        self.engine = engine

    def supports(self, platform: str, operation: str) -> bool:
        from .platforms import get_platform_adapter

        if operation == "account":
            return hasattr(self.engine, "start_account")
        try:
            return operation in get_platform_adapter(platform).definition.crawler_types
        except ValueError:
            return False

    def health_check(self) -> EngineHealth:
        return EngineHealth.HEALTHY

    async def start(self, config, log_sink=None):
        return await self.engine.start(config, log_sink)

    async def wait(self, run_id: str) -> ProcessResult:
        return await self.engine.wait(run_id)

    async def stop(self, run_id: str) -> ProcessResult:
        return await self.engine.stop(run_id)

    async def start_account(self, platform: str, log_sink=None, reset: bool = False):
        return await self.engine.start_account(platform, log_sink, reset)

    async def clear_account_profile(self, platform: str) -> bool:
        return await self.engine.clear_account_profile(platform)


@dataclass(frozen=True)
class EngineSelection:
    engine_id: str
    engine_version: str
    reason: str


class EngineSelector:
    def __init__(self, registry: "EngineRegistry"):
        self.registry = registry

    def select(
        self, platform: str, operation: str, allowed_engine_ids: Iterable[str] | None = None
    ) -> EngineSelection:
        allowed = set(allowed_engine_ids) if allowed_engine_ids is not None else None
        candidates: list[EngineDefinition] = []
        for definition in sorted(self.registry.definitions(), key=lambda item: item.engine_id):
            if allowed is not None and definition.engine_id not in allowed:
                continue
            if definition.installation_status is not InstallationStatus.INSTALLED:
                continue
            if not definition.enabled or not definition.supports(platform, operation):
                continue
            if definition.health is EngineHealth.UNKNOWN:
                self.registry.refresh_health(definition.engine_id)
                definition = self.registry.get(definition.engine_id)
            if definition.health is EngineHealth.HEALTHY:
                candidates.append(definition)
        if not candidates:
            code = "ENGINE_NOT_ALLOWED" if allowed is not None else "ENGINE_UNAVAILABLE"
            raise EngineSelectionError(
                f"No healthy enabled engine supports {platform}/{operation}.", code
            )
        chosen = candidates[0]
        return EngineSelection(
            chosen.engine_id,
            chosen.installed_version or "unknown",
            f"eligible:{chosen.engine_id};ordered-engine-id",
        )


class EngineRegistry:
    def __init__(self, adapters: Iterable[EngineAdapter] = (), state_path: Path | None = None):
        self._adapters: dict[str, EngineAdapter] = {}
        self._definitions: dict[str, EngineDefinition] = {}
        self._state_path = Path(state_path) if state_path else None
        if self._state_path:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(self._state_path) as connection:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS engine_states "
                    "(engine_id TEXT PRIMARY KEY, enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)))"
                )
        self.selector = EngineSelector(self)
        for adapter in adapters:
            self.register(adapter)

    def register(self, adapter: EngineAdapter, *, enabled: bool = True) -> EngineDefinition:
        if adapter.engine_id in self._adapters:
            raise ValueError(f"engine already registered: {adapter.engine_id}")
        self._adapters[adapter.engine_id] = adapter
        enabled = self._stored_enabled(adapter.engine_id, enabled)
        definition = EngineDefinition(
            catalog=adapter.catalog,
            installed_version=adapter.engine_version,
            installation_status=InstallationStatus.INSTALLED,
            enabled=enabled,
            health=EngineHealth.UNKNOWN,
            capabilities=tuple(
                item for item in _platform_capabilities()
                if adapter.supports(item.platform, item.operation)
            ),
            adapter_version=adapter.adapter_version,
        )
        self._definitions[adapter.engine_id] = definition
        self._store_enabled(adapter.engine_id, enabled)
        return definition

    def _stored_enabled(self, engine_id: str, default: bool) -> bool:
        if not self._state_path:
            return default
        with sqlite3.connect(self._state_path) as connection:
            row = connection.execute(
                "SELECT enabled FROM engine_states WHERE engine_id=?", (engine_id,)
            ).fetchone()
        return bool(row[0]) if row is not None else default

    def _store_enabled(self, engine_id: str, enabled: bool) -> None:
        if not self._state_path:
            return
        with sqlite3.connect(self._state_path) as connection:
            connection.execute(
                "INSERT INTO engine_states(engine_id, enabled) VALUES (?, ?) "
                "ON CONFLICT(engine_id) DO UPDATE SET enabled=excluded.enabled",
                (engine_id, int(enabled)),
            )

    def definitions(self) -> list[EngineDefinition]:
        return list(self._definitions.values())

    def get(self, engine_id: str) -> EngineDefinition:
        try:
            return self._definitions[engine_id]
        except KeyError as exc:
            raise EngineSelectionError(f"Unknown engine: {engine_id}", "ENGINE_UNKNOWN") from exc

    def adapter(self, engine_id: str) -> EngineAdapter:
        try:
            return self._adapters[engine_id]
        except KeyError as exc:
            raise EngineSelectionError(f"Unknown engine: {engine_id}", "ENGINE_UNKNOWN") from exc

    def set_enabled(self, engine_id: str, enabled: bool) -> None:
        self.get(engine_id).enabled = enabled
        self._store_enabled(engine_id, enabled)

    def set_health(self, engine_id: str, health: EngineHealth) -> None:
        self.get(engine_id).health = health

    def refresh_health(self, engine_id: str) -> EngineHealth:
        try:
            health = self.adapter(engine_id).health_check()
        except Exception:
            health = EngineHealth.UNHEALTHY
        self.set_health(engine_id, health)
        return health

    def select(self, platform: str, operation: str, allowed_engine_ids=None) -> EngineSelection:
        return self.selector.select(platform, operation, allowed_engine_ids)


class RegistryTaskEngine:
    """One scheduler-facing dispatcher; the registry owns engine resolution."""

    def __init__(self, registry: EngineRegistry):
        self.registry = registry
        self._runs: dict[str, EngineAdapter] = {}

    @property
    def gateway(self):
        adapter = self.registry.adapter("mediacrawler")
        return getattr(adapter, "gateway", None)

    async def start_for(self, engine_id: str, config, log_sink=None):
        adapter = self.registry.adapter(engine_id)
        run = await adapter.start(config, log_sink)
        self._runs[run.id] = adapter
        return run

    async def start(self, config, log_sink=None):
        selection = self.registry.select(config.platform, config.crawler_type)
        return await self.start_for(selection.engine_id, config, log_sink)

    async def wait(self, run_id: str) -> ProcessResult:
        return await self._runs[run_id].wait(run_id)

    async def stop(self, run_id: str) -> ProcessResult:
        return await self._runs[run_id].stop(run_id)

    async def start_account(self, platform: str, log_sink=None, reset: bool = False):
        selection = self.registry.select(platform, "account")
        adapter = self.registry.adapter(selection.engine_id)
        start_account = getattr(adapter, "start_account", None)
        if start_account is None:
            raise EngineSelectionError("Selected engine cannot manage accounts.", "ENGINE_ACCOUNT_UNSUPPORTED")
        run = await start_account(platform, log_sink, reset)
        self._runs[run.id] = adapter
        return run

    async def clear_account_profile(self, platform: str) -> bool:
        selection = self.registry.select(platform, "account")
        clear = getattr(self.registry.adapter(selection.engine_id), "clear_account_profile", None)
        if clear is None:
            raise EngineSelectionError("Selected engine cannot manage accounts.", "ENGINE_ACCOUNT_UNSUPPORTED")
        return await clear(platform)
