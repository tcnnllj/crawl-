from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform as host_platform
import re
import sqlite3
import shutil
import stat
import time
import zipfile
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from pathlib import PurePosixPath
from typing import Any, Callable, Iterable, Protocol, TYPE_CHECKING
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

import psutil

from .contract import CrawlerRequest, build_account_command, build_command, build_help_command, redact_text
from .path_safety import PathSafetyError, assert_contained_without_reparse, ensure_directory, ensure_file_target
from .platforms import CrawlerFailure, PlatformRuntimeParser, get_platform_adapter
from .runtime import (
    LogLine,
    ProcessHandle,
    ProcessManager,
    ProcessResult,
    ProcessSpec,
    RuntimeResolver,
)
from .safe_serializer import SafePolicy, project
from .task import TERMINAL_STATUSES

if TYPE_CHECKING:
    from .task_service import TaskService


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
        self, platform: str, log_sink: Callable[[LogLine], None] | None = None,
        *, mode: str = "login",
    ) -> ProcessHandle:
        if mode not in {"login", "verify"}:
            raise ValueError("invalid account operation")
        spec = self._spec(build_account_command(platform), log_sink)
        env = dict(spec.env or {})
        env["MEDIACRAWLER_ACCOUNT_MODE"] = mode
        return await self.manager.start(replace(spec, env=env))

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
        *, mode: str = "login",
    ) -> CrawlerRun:
        async with self._start_lock:
            if self._active_id and self.is_running(self._active_id):
                raise CrawlerAlreadyRunningError("a crawler is already running")
            if reset:
                await asyncio.to_thread(self.gateway.clear_account_profile, platform)
            run_id = uuid4().hex
            process = await self.gateway.start_account(platform, log_sink, mode=mode)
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

    async def _wait_run(self, run: CrawlerRun) -> ProcessResult:
        result = await self.gateway.manager.wait(run.process)
        run.status = RunStatus.EXITED if result.success or result.was_terminated else RunStatus.FAILED
        if self._active_id == run.id:
            self._active_id = None
        return result

    async def wait(self, run_id: str) -> ProcessResult:
        return await self._wait_run(self._run(run_id))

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
        return await self._wait_run(run)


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
    license_spdx: str | None = None
    legal_review_required: bool = False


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
    last_error_code: str | None = None
    last_error_message: str | None = None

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
            "licenseSpdx": self.catalog.license_spdx,
            "legalReviewRequired": self.catalog.legal_review_required,
            "lastErrorCode": self.last_error_code,
            "lastErrorMessage": self.last_error_message,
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


@dataclass(frozen=True)
class EngineOutcome:
    failure: CrawlerFailure | None = None


class EngineAdapter(Protocol):
    engine_id: str
    engine_version: str
    catalog: EngineCatalogEntry
    adapter_version: str

    def supports(self, platform: str, operation: str) -> bool: ...
    def health_check(self) -> EngineHealth: ...
    async def start(self, config, log_sink=None, *, output_directory: Path | None = None): ...
    async def wait(self, run_id: str) -> ProcessResult: ...
    async def stop(self, run_id: str) -> ProcessResult: ...
    def runtime_parser(self, config) -> PlatformRuntimeParser: ...
    def map_outcome(
        self, run_id: str, config, parser: PlatformRuntimeParser, result: ProcessResult
    ) -> EngineOutcome: ...


def _platform_capabilities() -> tuple[EngineCapability, ...]:
    from .platforms import list_platforms

    return tuple(
        EngineCapability(item.id, operation, media=item.media, requires_account=True)
        for item in list_platforms()
        if item.login_methods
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

        try:
            definition = get_platform_adapter(platform).definition
            if not definition.login_methods:
                return False
            if operation == "account":
                return hasattr(self.engine, "start_account")
            return operation in definition.crawler_types
        except ValueError:
            return False

    def health_check(self) -> EngineHealth:
        try:
            self.gateway.resolver.resolve()
        except Exception:
            return EngineHealth.UNHEALTHY
        return EngineHealth.HEALTHY

    async def start(self, config, log_sink=None, *, output_directory: Path | None = None):
        return await self.engine.start(config, log_sink)

    async def wait(self, run_id: str) -> ProcessResult:
        return await self.engine.wait(run_id)

    async def stop(self, run_id: str) -> ProcessResult:
        return await self.engine.stop(run_id)

    def runtime_parser(self, config) -> PlatformRuntimeParser:
        return get_platform_adapter(config.platform).runtime_parser()

    def map_outcome(
        self, run_id: str, config, parser: PlatformRuntimeParser, result: ProcessResult
    ) -> EngineOutcome:
        if any(line.text.strip() == "ACCOUNT_LOGIN_REQUIRED" for line in self.engine.get_logs(run_id)):
            return EngineOutcome(CrawlerFailure(
                "ACCOUNT_LOGIN_REQUIRED", "登录状态不可用，请在账号中心登录后新建采集任务。"
            ))
        return EngineOutcome(get_platform_adapter(config.platform).map_failure(parser, result.exit_code))

    async def start_account(self, platform: str, log_sink=None, reset: bool = False, *, mode: str = "login"):
        return await self.engine.start_account(platform, log_sink, reset, mode=mode)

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

        try:
            definition = get_platform_adapter(platform).definition
            if not definition.login_methods:
                return False
            if operation == "account":
                return hasattr(self.engine, "start_account")
            return operation in definition.crawler_types
        except ValueError:
            return False

    def health_check(self) -> EngineHealth:
        return EngineHealth.HEALTHY

    async def start(self, config, log_sink=None, *, output_directory: Path | None = None):
        return await self.engine.start(config, log_sink)

    async def wait(self, run_id: str) -> ProcessResult:
        return await self.engine.wait(run_id)

    async def stop(self, run_id: str) -> ProcessResult:
        return await self.engine.stop(run_id)

    def runtime_parser(self, config) -> PlatformRuntimeParser:
        return get_platform_adapter(config.platform).runtime_parser()

    def map_outcome(
        self, run_id: str, config, parser: PlatformRuntimeParser, result: ProcessResult
    ) -> EngineOutcome:
        return EngineOutcome(get_platform_adapter(config.platform).map_failure(parser, result.exit_code))

    async def start_account(self, platform: str, log_sink=None, reset: bool = False, *, mode: str = "login"):
        return await self.engine.start_account(platform, log_sink, reset, mode=mode)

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
        self, platform: str, operation: str, allowed_engine_ids: Iterable[str] | None = None,
        *, request: CrawlerRequest | None = None,
    ) -> EngineSelection:
        allowed = set(allowed_engine_ids) if allowed_engine_ids is not None else None
        candidates: list[EngineDefinition] = []
        rejected: list[EngineSelectionError] = []
        for definition in sorted(self.registry.definitions(), key=lambda item: item.engine_id):
            if allowed is not None and definition.engine_id not in allowed:
                continue
            if definition.installation_status is not InstallationStatus.INSTALLED:
                continue
            if not definition.enabled or not definition.supports(platform, operation):
                continue
            if (
                definition.health is EngineHealth.UNKNOWN
                or definition.catalog.installation_type == "optional"
            ):
                self.registry.refresh_health(definition.engine_id)
                definition = self.registry.get(definition.engine_id)
            if definition.health is EngineHealth.HEALTHY:
                validator = getattr(self.registry.adapter(definition.engine_id), "validate_request", None)
                if request is not None and validator is not None:
                    try:
                        validator(request)
                    except EngineSelectionError as exc:
                        rejected.append(exc)
                        continue
                candidates.append(definition)
        if not candidates:
            if rejected:
                raise rejected[0]
            code = "ENGINE_NOT_ALLOWED" if allowed is not None else "ENGINE_UNAVAILABLE"
            raise EngineSelectionError(
                f"No healthy enabled engine supports {platform}/{operation}.", code
            )
        if request is not None:
            # Public requests can run without taking ownership of a login session.
            candidates.sort(key=lambda definition: any(
                capability.requires_account
                for capability in definition.capabilities
                if capability.platform == platform and capability.operation == operation
            ))
        chosen = candidates[0]
        return EngineSelection(
            chosen.engine_id,
            chosen.installed_version or "unknown",
            f"eligible:{chosen.engine_id};{'request-capabilities' if request is not None else 'ordered-engine-id'}",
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

    def register_catalog(
        self,
        catalog: EngineCatalogEntry,
        capabilities: Iterable[EngineCapability],
        *,
        enabled: bool = False,
    ) -> EngineDefinition:
        if catalog.engine_id in self._definitions:
            raise ValueError(f"engine already registered: {catalog.engine_id}")
        enabled = self._stored_enabled(catalog.engine_id, enabled)
        definition = EngineDefinition(
            catalog=catalog,
            installed_version=None,
            installation_status=InstallationStatus.NOT_INSTALLED,
            enabled=enabled,
            health=EngineHealth.UNKNOWN,
            capabilities=tuple(capabilities),
            adapter_version=catalog.adapter_version,
        )
        self._definitions[catalog.engine_id] = definition
        self._store_enabled(catalog.engine_id, enabled)
        return definition

    def register(self, adapter: EngineAdapter, *, enabled: bool = True) -> EngineDefinition:
        definition = self._definitions.get(adapter.engine_id)
        if definition is None:
            enabled = self._stored_enabled(adapter.engine_id, enabled)
            definition = EngineDefinition(
                catalog=adapter.catalog,
                installed_version=adapter.engine_version,
                installation_status=InstallationStatus.INSTALLED,
                enabled=enabled,
                health=EngineHealth.UNKNOWN,
                capabilities=tuple(
                    item for item in getattr(adapter, "capabilities", _platform_capabilities())
                    if adapter.supports(item.platform, item.operation)
                ),
                adapter_version=adapter.adapter_version,
            )
            self._definitions[adapter.engine_id] = definition
            self._store_enabled(adapter.engine_id, enabled)
        elif (
            adapter.engine_id in self._adapters
            and definition.catalog.installation_type != "optional"
        ):
            raise ValueError(f"engine already registered: {adapter.engine_id}")
        else:
            definition.installed_version = adapter.engine_version
            definition.installation_status = InstallationStatus.INSTALLED
            definition.health = EngineHealth.UNKNOWN
            definition.adapter_version = adapter.adapter_version
            definition.last_error_code = None
            definition.last_error_message = None
        self._adapters[adapter.engine_id] = adapter
        return definition

    def set_installation(
        self,
        engine_id: str,
        status: InstallationStatus,
        *,
        installed_version: str | None = None,
        health: EngineHealth | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> EngineDefinition:
        definition = self.get(engine_id)
        definition.installation_status = status
        definition.installed_version = installed_version
        if health is not None:
            definition.health = health
        definition.last_error_code = error_code
        definition.last_error_message = error_message
        return definition

    def unregister_optional(self, engine_id: str) -> EngineDefinition:
        definition = self.get(engine_id)
        if definition.catalog.installation_type != "optional":
            raise EngineSelectionError("Built-in engines cannot be uninstalled.", "ENGINE_NOT_OPTIONAL")
        self._adapters.pop(engine_id, None)
        self.set_enabled(engine_id, False)
        return self.set_installation(
            engine_id,
            InstallationStatus.NOT_INSTALLED,
            installed_version=None,
            health=EngineHealth.UNKNOWN,
        )

    def mark_optional_failed(
        self, engine_id: str, error_code: str, error_message: str
    ) -> EngineDefinition:
        definition = self.get(engine_id)
        if definition.catalog.installation_type != "optional":
            raise EngineSelectionError("Built-in engines cannot be marked unavailable.", "ENGINE_NOT_OPTIONAL")
        self._adapters.pop(engine_id, None)
        self.set_enabled(engine_id, False)
        return self.set_installation(
            engine_id,
            InstallationStatus.FAILED,
            installed_version=None,
            health=EngineHealth.UNHEALTHY,
            error_code=error_code,
            error_message=error_message,
        )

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
            if engine_id in self._definitions:
                raise EngineSelectionError(
                    f"Engine is not installed: {engine_id}", "ENGINE_NOT_INSTALLED"
                ) from exc
            raise EngineSelectionError(f"Unknown engine: {engine_id}", "ENGINE_UNKNOWN") from exc

    def set_enabled(self, engine_id: str, enabled: bool) -> None:
        self.get(engine_id).enabled = enabled
        self._store_enabled(engine_id, enabled)

    def set_health(self, engine_id: str, health: EngineHealth) -> None:
        self.get(engine_id).health = health

    def refresh_health(self, engine_id: str) -> EngineHealth:
        definition = self.get(engine_id)
        if definition.installation_status is not InstallationStatus.INSTALLED:
            return definition.health
        try:
            health = self.adapter(engine_id).health_check()
        except Exception:
            health = EngineHealth.UNHEALTHY
        self.set_health(engine_id, health)
        return health

    def select(self, platform: str, operation: str, allowed_engine_ids=None) -> EngineSelection:
        return self.selector.select(platform, operation, allowed_engine_ids)

    def select_for_request(self, request: CrawlerRequest, allowed_engine_ids=None) -> EngineSelection:
        return self.selector.select(
            request.platform, request.crawler_type, allowed_engine_ids, request=request
        )


class RegistryTaskEngine:
    """One scheduler-facing dispatcher; the registry owns engine resolution."""

    def __init__(self, registry: EngineRegistry):
        self.registry = registry
        self._runs: dict[str, EngineAdapter] = {}

    @property
    def gateway(self):
        adapter = self.registry.adapter("mediacrawler")
        return getattr(adapter, "gateway", None)

    async def start_for(
        self, engine_id: str, config, log_sink=None, *, output_directory: Path | None = None
    ):
        adapter = self.registry.adapter(engine_id)
        run = await adapter.start(config, log_sink, output_directory=output_directory)
        self._runs[run.id] = adapter
        return run

    async def start(self, config, log_sink=None, *, output_directory: Path | None = None):
        selection = self.registry.select_for_request(config)
        return await self.start_for(
            selection.engine_id, config, log_sink, output_directory=output_directory
        )

    async def wait(self, run_id: str) -> ProcessResult:
        return await self._runs[run_id].wait(run_id)

    async def stop(self, run_id: str) -> ProcessResult:
        return await self._runs[run_id].stop(run_id)

    def forget_run(self, run_id: str) -> None:
        adapter = self._runs.pop(run_id, None)
        cleanup = getattr(adapter, "forget_run", None) if adapter is not None else None
        if cleanup is not None:
            cleanup(run_id)

    def runtime_parser(self, engine_id: str, config) -> PlatformRuntimeParser:
        adapter = self.registry.adapter(engine_id)
        parser_factory = getattr(adapter, "runtime_parser", None)
        if parser_factory is not None:
            return parser_factory(config)
        return get_platform_adapter(config.platform).runtime_parser()

    def map_outcome(
        self, run_id: str, config, parser: PlatformRuntimeParser, result: ProcessResult
    ) -> EngineOutcome:
        adapter = self._runs.get(run_id)
        if adapter is None:
            return EngineOutcome(CrawlerFailure("ENGINE_RUN_UNKNOWN", "Engine run state is unavailable."))
        try:
            mapper = getattr(adapter, "map_outcome", None)
            if mapper is not None:
                return mapper(run_id, config, parser, result)
            return EngineOutcome(get_platform_adapter(config.platform).map_failure(parser, result.exit_code))
        finally:
            self.forget_run(run_id)

    async def start_account(self, platform: str, log_sink=None, reset: bool = False, *, mode: str = "login"):
        selection = self.registry.select(platform, "account")
        adapter = self.registry.adapter(selection.engine_id)
        start_account = getattr(adapter, "start_account", None)
        if start_account is None:
            raise EngineSelectionError("Selected engine cannot manage accounts.", "ENGINE_ACCOUNT_UNSUPPORTED")
        run = await start_account(platform, log_sink, reset, mode=mode)
        self._runs[run.id] = adapter
        return run

    async def clear_account_profile(self, platform: str) -> bool:
        selection = self.registry.select(platform, "account")
        clear = getattr(self.registry.adapter(selection.engine_id), "clear_account_profile", None)
        if clear is None:
            raise EngineSelectionError("Selected engine cannot manage accounts.", "ENGINE_ACCOUNT_UNSUPPORTED")
        return await clear(platform)


class EngineLifecycleError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 409):
        self.code = code
        self.status_code = status_code
        super().__init__(message)


@dataclass(frozen=True)
class TrustedEngineArtifact:
    """One fixed, product-owned download; this is not a package resolver."""

    asset_name: str
    download_url: str
    sha256: str
    expected_bytes: int
    max_bytes: int
    license_spdx: str


@dataclass(frozen=True)
class TrustedPythonRuntime:
    """The dedicated interpreter carried by one optional yt-dlp installation."""

    version: str
    archive: TrustedEngineArtifact
    interpreter_name: str
    pth_name: str
    license_name: str
    license_sha256: str
    architecture: str = "x86_64"


@dataclass(frozen=True)
class TrustedEnginePackage:
    catalog: EngineCatalogEntry
    version: str
    runtime: TrustedPythonRuntime
    wheel: TrustedEngineArtifact
    wheel_license_path: str
    wheel_license_name: str
    wheel_license_sha256: str
    capabilities: tuple[EngineCapability, ...]

    @property
    def engine_id(self) -> str:
        return self.catalog.engine_id


YT_DLP_CAPABILITIES = (
    EngineCapability("bili", "detail", media=False, requires_account=False, supports_cancel=True),
)

YT_DLP_CATALOG = EngineCatalogEntry(
    engine_id="yt-dlp",
    display_name="yt-dlp",
    description="Optional account-free Bilibili detail metadata engine.",
    trusted_source="https://pypi.org/project/yt-dlp/",
    supported_os=("windows",),
    supported_architecture=("x86_64",),
    channel="stable",
    installation_type="optional",
    integrity="sha256:1d57897e94c6665a0a6f9bc54b34e584284e32c034ffab3a7df25d8f7b24eedf",
    adapter_type="YtDlpPythonAdapter",
    adapter_version="2",
    license_spdx="Unlicense",
    legal_review_required=False,
)

CPYTHON_31315_EMBEDDED = TrustedPythonRuntime(
    version="3.13.15",
    archive=TrustedEngineArtifact(
        "python-3.13.15-embed-amd64.zip",
        "https://www.python.org/ftp/python/3.13.15/python-3.13.15-embed-amd64.zip",
        "d1f04d990aee1253d8569e8e5104e30fa9f5fa830899f14843448872d936a2cf",
        11009825,
        12 * 1024 * 1024,
        "PSF-2.0",
    ),
    interpreter_name="python.exe",
    pth_name="python313._pth",
    license_name="LICENSE.txt",
    license_sha256="62bec384df47b0328307db41455ff6ea2559e5546b394ac69148561b21703120",
)

YT_DLP_PACKAGES = (
    TrustedEnginePackage(
        YT_DLP_CATALOG,
        "2026.07.04",
        CPYTHON_31315_EMBEDDED,
        TrustedEngineArtifact(
            "yt_dlp-2026.7.4-py3-none-any.whl",
            "https://files.pythonhosted.org/packages/f9/8a/cd4c9b02c10c563adfe78118310129641900e1cd6de888cfae2452072696/yt_dlp-2026.7.4-py3-none-any.whl",
            "f11f2b11d5a8ac4059f9bdf29fa4407dc7c6bb00c5097e95ca22a7a9db518266",
            3184705,
            4 * 1024 * 1024,
            "Unlicense",
        ),
        "yt_dlp-2026.7.4.dist-info/licenses/LICENSE",
        "yt-dlp-LICENSE.txt",
        "7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c",
        YT_DLP_CAPABILITIES,
    ),
    TrustedEnginePackage(
        YT_DLP_CATALOG,
        "2026.08.19",
        CPYTHON_31315_EMBEDDED,
        TrustedEngineArtifact(
            "yt_dlp-2026.8.19-py3-none-any.whl",
            "https://files.pythonhosted.org/packages/69/b2/8cd1613f56eed7ceb64fbd4df3f1c01246bfb098e6f398228bafda22b80b/yt_dlp-2026.8.19-py3-none-any.whl",
            "1d57897e94c6665a0a6f9bc54b34e584284e32c034ffab3a7df25d8f7b24eedf",
            3185533,
            4 * 1024 * 1024,
            "Unlicense",
        ),
        "yt_dlp-2026.8.19.dist-info/licenses/LICENSE",
        "yt-dlp-LICENSE.txt",
        "7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c",
        YT_DLP_CAPABILITIES,
    ),
)

_ENGINE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_ENGINE_VERSION = re.compile(r"^[0-9][0-9.]{0,31}$")
_ENGINE_ROOT_MARKER = ".mediacrawler-engine-root.json"
_ENGINE_MANIFEST = "engine-manifest.json"
_ENGINE_MANIFEST_SCHEMA = "yt-dlp-isolated-python-wheel-v1"
_RUNTIME_DIRECTORY = "runtime"
_TRUSTED_ARTIFACT_HOSTS = {
    "files.pythonhosted.org",
    "www.python.org",
}
_MAX_RUNTIME_FILES = 128
_MAX_RUNTIME_EXPANDED_BYTES = 32 * 1024 * 1024
_MAX_ARTIFACT_DOWNLOAD_BYTES = 16 * 1024 * 1024
_SAFE_ARTIFACT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_LEGACY_YT_DLP_INSTALLS = {
    "2026.07.04": {
        "sha256": "52fe3c26dcf71fbdc85b528589020bb0b8e383155cfa81b64dd447bbe35e24b8",
        "notices": [
            {"asset": "LICENSE", "sha256": "7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c"},
            {"asset": "THIRD_PARTY_LICENSES.txt", "sha256": "b085c65586a953cdb4b13c6390d63ec984d66912e4b6a19e66ba3582f2ed104b"},
        ],
    },
    "2026.08.19": {
        "sha256": "66674953fe251b89f4d08c5f0e35e0728679bd67ab3d7d05c0562af101dd3e7a",
        "notices": [
            {"asset": "LICENSE", "sha256": "7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c"},
            {"asset": "THIRD_PARTY_LICENSES.txt", "sha256": "472aefe951c7db35e1657c1d13fd337140511ed6f2b329205105ad441c5a02b7"},
        ],
    },
}


def _assert_trusted_artifact_url(value: str) -> None:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise EngineLifecycleError("ENGINE_DOWNLOAD_UNTRUSTED", "Trusted engine download could not be verified.", 502) from exc
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").casefold() not in _TRUSTED_ARTIFACT_HOSTS
        or parsed.username
        or parsed.password
        or port not in {None, 443}
    ):
        raise EngineLifecycleError(
            "ENGINE_DOWNLOAD_UNTRUSTED", "Trusted engine download could not be verified.", 502
        )


def _validate_trusted_artifact(artifact: TrustedEngineArtifact) -> None:
    if (
        not _SAFE_ARTIFACT_NAME.fullmatch(artifact.asset_name)
        or not re.fullmatch(r"[0-9a-f]{64}", artifact.sha256)
        or artifact.expected_bytes < 1
        or artifact.max_bytes < artifact.expected_bytes
        or artifact.max_bytes > _MAX_ARTIFACT_DOWNLOAD_BYTES
    ):
        raise ValueError("optional engine catalog contains an invalid artifact")
    _assert_trusted_artifact_url(artifact.download_url)


class _TrustedArtifactRedirectHandler(HTTPRedirectHandler):
    """Reject a redirect as soon as it leaves the fixed HTTPS artifact allowlist."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _assert_trusted_artifact_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def trusted_optional_packages() -> tuple[TrustedEnginePackage, ...]:
    return YT_DLP_PACKAGES


def _digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _promote_staged_version(staged_version: Path, final: Path) -> None:
    """Rename the verified payload into place.

    Windows antivirus/indexing can briefly hold handles on freshly written
    binaries, which surfaces as a transient PermissionError on directory
    renames; retry with a bounded backoff before reporting the failure.
    """
    for attempt in range(10):
        try:
            staged_version.replace(final)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.25)


def _write_json_atomically(root: Path, target: Path, value: dict[str, object]) -> None:
    target = ensure_file_target(root, target)
    temporary = ensure_file_target(root, target.with_name(f".{target.name}.{uuid4().hex}.tmp"))
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        ensure_file_target(root, temporary)
        ensure_file_target(root, target)
        temporary.replace(target)
        ensure_file_target(root, target)
    finally:
        try:
            safe_temporary = ensure_file_target(root, temporary)
            if safe_temporary.is_file():
                safe_temporary.unlink()
        except (OSError, PathSafetyError):
            pass


def _read_json(root: Path, target: Path) -> dict[str, object]:
    try:
        safe = ensure_file_target(root, target)
        value = json.loads(safe.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, PathSafetyError) as exc:
        raise EngineLifecycleError("ENGINE_MANIFEST_INVALID", "Engine installation metadata is invalid.") from exc
    if not isinstance(value, dict):
        raise EngineLifecycleError("ENGINE_MANIFEST_INVALID", "Engine installation metadata is invalid.")
    return value


def _relative_runtime_path(name: str) -> str:
    return f"{_RUNTIME_DIRECTORY}/{name}"


def _runtime_paths(root: Path, package: TrustedEnginePackage) -> tuple[Path, Path, Path, Path, Path, Path]:
    safe_root = ensure_directory(root, root)
    runtime = ensure_directory(safe_root, safe_root / _RUNTIME_DIRECTORY)
    return (
        runtime,
        ensure_file_target(safe_root, runtime / package.runtime.interpreter_name),
        ensure_file_target(safe_root, runtime / package.runtime.pth_name),
        ensure_file_target(safe_root, runtime / package.runtime.license_name),
        ensure_file_target(safe_root, runtime / package.wheel.asset_name),
        ensure_file_target(safe_root, runtime / package.wheel_license_name),
    )


def _manifest_template(package: TrustedEnginePackage) -> dict[str, object]:
    return {
        "schema": _ENGINE_MANIFEST_SCHEMA,
        "engineId": package.engine_id,
        "version": package.version,
        "runtime": {
            "version": package.runtime.version,
            "architecture": package.runtime.architecture,
            "archive": {
                "asset": package.runtime.archive.asset_name,
                "sha256": package.runtime.archive.sha256,
                "bytes": package.runtime.archive.expected_bytes,
                "licenseSpdx": package.runtime.archive.license_spdx,
            },
            "interpreter": {"path": _relative_runtime_path(package.runtime.interpreter_name)},
            "pth": {"path": _relative_runtime_path(package.runtime.pth_name)},
            "license": {
                "path": _relative_runtime_path(package.runtime.license_name),
                "sha256": package.runtime.license_sha256,
            },
        },
        "wheel": {
            "path": _relative_runtime_path(package.wheel.asset_name),
            "sha256": package.wheel.sha256,
            "bytes": package.wheel.expected_bytes,
            "licenseSpdx": package.wheel.license_spdx,
            "license": {
                "path": _relative_runtime_path(package.wheel_license_name),
                "wheelPath": package.wheel_license_path,
                "sha256": package.wheel_license_sha256,
            },
        },
    }


def _engine_file_hashes(root: Path) -> dict[str, str]:
    """Hash every installed payload file while rejecting reparses and extras."""
    safe_root = ensure_directory(root, root)
    files: dict[str, str] = {}
    for current, directories, names in os.walk(safe_root, topdown=True, followlinks=False):
        directory = ensure_directory(safe_root, Path(current))
        for name in directories:
            ensure_directory(safe_root, directory / name)
        for name in names:
            target = ensure_file_target(safe_root, directory / name)
            if not target.is_file():
                raise PathSafetyError("optional engine payload contains a non-file entry")
            relative = target.relative_to(safe_root).as_posix()
            if relative == _ENGINE_MANIFEST:
                continue
            if relative in files:
                raise PathSafetyError("optional engine payload contains duplicate paths")
            files[relative] = _digest_file(target)
    return dict(sorted(files.items()))


def _isolated_pth(package: TrustedEnginePackage) -> str:
    return f"python313.zip\n.\n{package.wheel.asset_name}\n"


def _verified_engine_runtime(root: Path, package: TrustedEnginePackage) -> Path:
    try:
        safe_root = ensure_directory(root, root)
        manifest = _read_json(safe_root, safe_root / _ENGINE_MANIFEST)
        expected = _manifest_template(package)
        if set(manifest) != {*expected, "files"} or any(
            manifest.get(key) != value for key, value in expected.items()
        ):
            raise EngineLifecycleError("ENGINE_MANIFEST_INVALID", "Engine installation metadata is invalid.")
        expected_files = manifest.get("files")
        if not isinstance(expected_files, dict) or not all(
            isinstance(path, str) and isinstance(digest, str)
            and re.fullmatch(r"[0-9a-f]{64}", digest)
            for path, digest in expected_files.items()
        ):
            raise EngineLifecycleError("ENGINE_MANIFEST_INVALID", "Engine installation metadata is invalid.")
        if expected_files != _engine_file_hashes(safe_root):
            raise EngineLifecycleError("ENGINE_INTEGRITY_FAILED", "Engine integrity verification failed.")
        _, launcher, pth, runtime_license, wheel, wheel_license = _runtime_paths(safe_root, package)
        if (
            not launcher.is_file()
            or not pth.is_file()
            or not runtime_license.is_file()
            or not wheel.is_file()
            or not wheel_license.is_file()
            or _digest_file(runtime_license) != package.runtime.license_sha256
            or _digest_file(wheel) != package.wheel.sha256
            or _digest_file(wheel_license) != package.wheel_license_sha256
            or pth.read_text(encoding="utf-8") != _isolated_pth(package)
        ):
            raise EngineLifecycleError("ENGINE_INTEGRITY_FAILED", "Engine integrity verification failed.")
        return launcher
    except EngineLifecycleError:
        raise
    except (OSError, PathSafetyError, ValueError) as exc:
        raise EngineLifecycleError("ENGINE_INTEGRITY_FAILED", "Engine integrity verification failed.") from exc


def _verified_legacy_engine_install(root: Path, package: TrustedEnginePackage) -> bool:
    """Recognize only the previous product-owned executable layout for reinstallation."""
    legacy = _LEGACY_YT_DLP_INSTALLS.get(package.version)
    if package.engine_id != "yt-dlp" or legacy is None:
        return False
    try:
        safe_root = ensure_directory(root, root)
        manifest = _read_json(safe_root, safe_root / _ENGINE_MANIFEST)
        base = {
            "engineId": "yt-dlp",
            "version": package.version,
            "sha256": legacy["sha256"],
            "relativeExecutable": "yt-dlp.exe",
        }
        notices = legacy["notices"]
        if manifest == base:
            expected_files = {_ENGINE_MANIFEST, "yt-dlp.exe"}
            expected_notices: list[dict[str, str]] = []
        elif manifest == {**base, "notices": notices}:
            expected_files = {_ENGINE_MANIFEST, "yt-dlp.exe", *(notice["asset"] for notice in notices)}
            expected_notices = notices
        else:
            return False
        if {item.name for item in safe_root.iterdir()} != expected_files:
            return False
        executable = ensure_file_target(safe_root, safe_root / "yt-dlp.exe")
        if not executable.is_file() or _digest_file(executable) != legacy["sha256"]:
            return False
        for notice in expected_notices:
            target = ensure_file_target(safe_root, safe_root / notice["asset"])
            if not target.is_file() or _digest_file(target) != notice["sha256"]:
                return False
        return True
    except (EngineLifecycleError, OSError, PathSafetyError, ValueError):
        return False


def _zip_relative_path(value: str) -> PurePosixPath:
    pure = PurePosixPath(value)
    if (
        not value
        or "\x00" in value
        or "\\" in value
        or pure.is_absolute()
        or any(part in {"", ".", ".."} or ":" in part for part in pure.parts)
        or pure.as_posix() != value.rstrip("/")
    ):
        raise EngineLifecycleError("ENGINE_RUNTIME_ARCHIVE_INVALID", "Runtime archive is invalid.", 502)
    return pure


def _extract_runtime_archive(archive_path: Path, destination: Path) -> None:
    try:
        safe_destination = ensure_directory(destination, destination, create=True)
        with zipfile.ZipFile(archive_path) as archive:
            files = 0
            expanded_bytes = 0
            seen: set[str] = set()
            for member in archive.infolist():
                relative = _zip_relative_path(member.filename)
                key = relative.as_posix()
                if key in seen or member.flag_bits & 0x1 or stat.S_ISLNK(member.external_attr >> 16):
                    raise EngineLifecycleError("ENGINE_RUNTIME_ARCHIVE_INVALID", "Runtime archive is invalid.", 502)
                seen.add(key)
                target = assert_contained_without_reparse(safe_destination, safe_destination / Path(*relative.parts))
                if member.is_dir():
                    ensure_directory(safe_destination, target, create=True)
                    continue
                files += 1
                expanded_bytes += member.file_size
                if files > _MAX_RUNTIME_FILES or expanded_bytes > _MAX_RUNTIME_EXPANDED_BYTES:
                    raise EngineLifecycleError("ENGINE_RUNTIME_ARCHIVE_TOO_LARGE", "Runtime archive is too large.", 502)
                target = ensure_file_target(safe_destination, target)
                with archive.open(member) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output, 1024 * 1024)
    except EngineLifecycleError:
        raise
    except (OSError, PathSafetyError, zipfile.BadZipFile, ValueError) as exc:
        raise EngineLifecycleError("ENGINE_RUNTIME_ARCHIVE_INVALID", "Runtime archive is invalid.", 502) from exc


def _write_wheel_license(package: TrustedEnginePackage, wheel: Path, destination: Path) -> None:
    try:
        _zip_relative_path(package.wheel_license_path)
        with zipfile.ZipFile(wheel) as archive:
            members = [member for member in archive.infolist() if member.filename == package.wheel_license_path]
            if len(members) != 1 or members[0].is_dir() or stat.S_ISLNK(members[0].external_attr >> 16):
                raise EngineLifecycleError("ENGINE_WHEEL_INVALID", "Optional engine wheel is invalid.", 502)
            contents = archive.read(members[0])
        if hashlib.sha256(contents).hexdigest() != package.wheel_license_sha256:
            raise EngineLifecycleError("ENGINE_INTEGRITY_FAILED", "Engine integrity verification failed.", 502)
        target = ensure_file_target(destination.parent, destination)
        with target.open("xb") as output:
            output.write(contents)
    except EngineLifecycleError:
        raise
    except (OSError, PathSafetyError, zipfile.BadZipFile, ValueError) as exc:
        raise EngineLifecycleError("ENGINE_WHEEL_INVALID", "Optional engine wheel is invalid.", 502) from exc


def _write_isolated_pth(package: TrustedEnginePackage, target: Path) -> None:
    safe = ensure_file_target(target.parent.parent, target)
    with safe.open("w", encoding="utf-8", newline="\n") as output:
        output.write(_isolated_pth(package))


def _isolated_engine_environment(work_directory: Path) -> dict[str, str]:
    environment = {"TEMP": str(work_directory), "TMP": str(work_directory)}
    for name in ("SystemRoot", "WINDIR", "ComSpec"):
        if value := os.environ.get(name):
            environment[name] = value
    return environment


class _YtDlpRuntimeParser:
    def feed(self, text: str) -> str | None:
        return None


ENGINE_METADATA_POLICY = SafePolicy(
    max_depth=16,
    max_nodes=4096,
    max_mapping_items=512,
    max_sequence_items=1024,
    max_string_bytes=32 * 1024,
    max_total_bytes=32 * 1024,
)
ENGINE_OUTPUT_MAX_BYTES = 64 * 1024


@dataclass
class _YtDlpRun:
    id: str
    process: ProcessHandle
    config: CrawlerRequest
    task_directory: Path
    status: RunStatus
    output_written: bool = False
    output_error: CrawlerFailure | None = None

    @property
    def pid(self) -> int:
        return self.process.pid


class YtDlpAdapter:
    adapter_version = "2"

    def __init__(self, manager: ProcessManager, package: TrustedEnginePackage, install_root: Path):
        self.manager = manager
        self.package = package
        self.engine_id = package.engine_id
        self.engine_version = package.version
        self.catalog = package.catalog
        self.install_root = Path(os.path.abspath(install_root))
        self._runs: dict[str, _YtDlpRun] = {}
        self._active_id: str | None = None
        self._start_lock = asyncio.Lock()

    def supports(self, platform: str, operation: str) -> bool:
        return any(
            capability.platform == platform and capability.operation == operation
            for capability in self.package.capabilities
        )

    def health_check(self) -> EngineHealth:
        try:
            _verified_engine_runtime(self.install_root, self.package)
        except EngineLifecycleError:
            return EngineHealth.UNHEALTHY
        return EngineHealth.HEALTHY

    def runtime_parser(self, config) -> _YtDlpRuntimeParser:
        return _YtDlpRuntimeParser()

    @staticmethod
    def _bilibili_url(value: str) -> str:
        value = value.strip()
        if re.fullmatch(r"BV[0-9A-Za-z]{10}", value):
            return f"https://www.bilibili.com/video/{value}"
        try:
            parsed = urlsplit(value)
            port = parsed.port
        except ValueError as exc:
            raise EngineSelectionError("Bilibili detail input is invalid.", "ENGINE_INPUT_INVALID") from exc
        host = (parsed.hostname or "").casefold()
        allowed = host == "b23.tv" or host == "bilibili.com" or host.endswith(".bilibili.com")
        if (
            parsed.scheme != "https"
            or not allowed
            or parsed.username
            or parsed.password
            or port
            or not parsed.path
            or value.startswith("-")
        ):
            raise EngineSelectionError("Bilibili detail input is invalid.", "ENGINE_INPUT_INVALID")
        return value

    def validate_request(self, config: CrawlerRequest) -> str:
        if not self.supports(config.platform, config.crawler_type):
            raise EngineSelectionError("Selected engine does not support this operation.", "ENGINE_CAPABILITY_UNSUPPORTED")
        if (config.comments or config.sub_comments or config.cookies
                or config.proxy_mode != "none" or config.browser_mode != "managed"
                or config.save_option != "jsonl"):
            raise EngineSelectionError(
                "Selected engine only supports public Bilibili detail metadata.",
                "ENGINE_CAPABILITY_UNSUPPORTED",
            )
        return self._bilibili_url(config.input)

    async def start(self, config, log_sink=None, *, output_directory: Path | None = None):
        if output_directory is None:
            raise EngineSelectionError("Engine output directory is unavailable.", "ENGINE_OUTPUT_UNAVAILABLE")
        async with self._start_lock:
            if self._active_id and self._active_id in self._runs:
                active = self._runs[self._active_id]
                if self.manager.is_running(active.process):
                    raise CrawlerAlreadyRunningError("an optional engine is already running")
            url = self.validate_request(config)
            launcher = _verified_engine_runtime(self.install_root, self.package)
            runtime_directory = ensure_directory(self.install_root, launcher.parent)
            task_root = ensure_directory(Path(output_directory), Path(output_directory))
            output_root = ensure_directory(task_root, task_root / "engine-output", create=True)
            work_directory = ensure_directory(output_root, output_root / "work", create=True)
            spec = ProcessSpec(
                argv=[
                    str(launcher),
                    "-I",
                    "-s",
                    "-E",
                    "-B",
                    "-m",
                    "yt_dlp",
                    "--ignore-config",
                    "--no-plugin-dirs",
                    "--no-remote-components",
                    "--no-playlist",
                    "--dump-single-json",
                    "--skip-download",
                    "--no-warnings",
                    url,
                ],
                cwd=runtime_directory,
                env=_isolated_engine_environment(work_directory),
                inherit_env=False,
                log_sink=log_sink,
            )
            run_id = uuid4().hex
            process = await self.manager.start(spec)
            run = _YtDlpRun(run_id, process, config, task_root, RunStatus.RUNNING)
            self._runs[run_id] = run
            self._active_id = run_id
            return run

    def _run(self, run_id: str) -> _YtDlpRun:
        try:
            return self._runs[run_id]
        except KeyError as exc:
            raise RunNotFoundError(run_id) from exc

    @staticmethod
    def _metadata(stdout: Iterable[LogLine]) -> dict[str, Any] | None:
        for line in reversed(list(stdout)):
            try:
                value = json.loads(line.text)
            except (TypeError, ValueError):
                continue
            if isinstance(value, dict) and value.get("id"):
                return value
        return None

    def _write_output(self, run: _YtDlpRun) -> None:
        metadata = self._metadata(run.process.stdout_buffer)
        if metadata is None:
            return
        projection = project(metadata, policy=ENGINE_METADATA_POLICY)
        # An incomplete projection cannot become a complete, verified result.
        if projection.truncated or not isinstance(projection.value, dict):
            raise ValueError("Optional engine metadata exceeds safe persistence limits.")
        safe_metadata = projection.value

        def value(name: str) -> Any:
            return safe_metadata.get(name)

        record = {
            "task_id": run.task_directory.name,
            "engine_id": self.engine_id,
            "engine_version": self.engine_version,
            "platform": run.config.platform,
            "operation": run.config.crawler_type,
            "video_id": value("id"),
            "title": value("title"),
            "desc": value("description"),
            "nickname": value("uploader") or value("channel"),
            "video_url": value("webpage_url") or value("original_url"),
            "create_time": value("timestamp"),
            "liked_count": value("like_count"),
            "video_comment": value("comment_count"),
            "video_favorite_count": None,
            "video_share_count": value("repost_count"),
            "source": safe_metadata,
        }
        payload = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        if len(payload) > ENGINE_OUTPUT_MAX_BYTES:
            raise ValueError("Optional engine output exceeds safe persistence limits.")
        output_root = ensure_directory(run.task_directory, run.task_directory / "engine-output", create=True)
        target = ensure_file_target(output_root, output_root / "records.jsonl")
        temporary = ensure_file_target(output_root, output_root / ".records.jsonl.tmp")
        try:
            temporary.write_bytes(payload)
            ensure_file_target(output_root, temporary)
            ensure_file_target(output_root, target)
            temporary.replace(target)
            ensure_file_target(output_root, target)
            run.output_written = True
        finally:
            try:
                safe_temporary = ensure_file_target(output_root, temporary)
                if safe_temporary.is_file():
                    safe_temporary.unlink()
            except (OSError, PathSafetyError):
                pass

    @staticmethod
    def _cleanup_work_directory(run: _YtDlpRun) -> None:
        output_root = ensure_directory(run.task_directory, run.task_directory / "engine-output", create=True)
        work_directory = output_root / "work"
        if not work_directory.exists():
            return
        safe_work = ensure_directory(output_root, work_directory)
        if safe_work.parent != output_root:
            raise PathSafetyError("optional engine work directory escaped task output")
        shutil.rmtree(safe_work)

    async def _wait_run(self, run: _YtDlpRun) -> ProcessResult:
        result = await self.manager.wait(run.process)
        try:
            self._write_output(run)
        except Exception:
            run.output_error = CrawlerFailure(
                "ENGINE_OUTPUT_ERROR", "Optional engine output could not be stored safely."
            )
        try:
            self._cleanup_work_directory(run)
        except (OSError, PathSafetyError):
            if run.output_error is None:
                run.output_error = CrawlerFailure(
                    "ENGINE_WORK_CLEANUP_FAILED", "Optional engine runtime files could not be removed safely."
                )
        run.status = RunStatus.EXITED if result.success or result.was_terminated else RunStatus.FAILED
        if self._active_id == run.id:
            self._active_id = None
        return result

    async def wait(self, run_id: str) -> ProcessResult:
        return await self._wait_run(self._run(run_id))

    async def stop(self, run_id: str) -> ProcessResult:
        run = self._run(run_id)
        run.status = RunStatus.STOPPING
        await self.manager.terminate(run.process)
        try:
            await asyncio.wait_for(run.process.process.wait(), 8.0)
        except TimeoutError:
            await self.manager.kill(run.process)
        return await self._wait_run(run)

    def forget_run(self, run_id: str) -> None:
        self._runs.pop(run_id, None)

    def map_outcome(
        self, run_id: str, config, parser: PlatformRuntimeParser, result: ProcessResult
    ) -> EngineOutcome:
        try:
            run = self._run(run_id)
            if run.output_error:
                return EngineOutcome(run.output_error)
            if run.output_written and not result.success:
                return EngineOutcome(
                    CrawlerFailure(
                        "ENGINE_PARTIAL_RESULT",
                        "Optional engine exited after producing a partial result.",
                    )
                )
            if not run.output_written:
                return EngineOutcome(
                    CrawlerFailure(
                        "ENGINE_OUTPUT_ERROR" if result.success else "ENGINE_PROCESS_FAILED",
                        "Optional engine did not produce a complete result."
                        if result.success
                        else "Optional engine exited without a complete result.",
                    )
                )
            return EngineOutcome()
        finally:
            self._runs.pop(run_id, None)


class EngineLifecycleService:
    """Catalog-only, hash-pinned optional-engine lifecycle service."""

    def __init__(
        self,
        registry: EngineRegistry,
        state_path: Path,
        data_root_provider: Callable[[], Path],
        manager: ProcessManager,
        packages: Iterable[TrustedEnginePackage] = YT_DLP_PACKAGES,
    ):
        self.registry = registry
        self.state_path = Path(state_path)
        self._data_root_provider = data_root_provider
        self.manager = manager
        self._task_service: TaskService | None = None
        self._mutation_lock = asyncio.Lock()
        self._packages: dict[str, dict[str, TrustedEnginePackage]] = {}
        self._current: dict[str, TrustedEnginePackage] = {}
        for package in packages:
            if not _ENGINE_ID.fullmatch(package.engine_id) or not _ENGINE_VERSION.fullmatch(package.version):
                raise ValueError("optional engine catalog contains an unsafe identifier")
            _validate_trusted_artifact(package.runtime.archive)
            _validate_trusted_artifact(package.wheel)
            if (
                not _ENGINE_VERSION.fullmatch(package.runtime.version)
                or package.runtime.architecture != "x86_64"
                or not all(
                    _SAFE_ARTIFACT_NAME.fullmatch(name)
                    for name in (
                        package.runtime.interpreter_name,
                        package.runtime.pth_name,
                        package.runtime.license_name,
                        package.wheel_license_name,
                    )
                )
                or not re.fullmatch(r"[0-9a-f]{64}", package.runtime.license_sha256)
                or not re.fullmatch(r"[0-9a-f]{64}", package.wheel_license_sha256)
            ):
                raise ValueError("optional engine catalog contains an invalid runtime")
            _zip_relative_path(package.wheel_license_path)
            versions = self._packages.setdefault(package.engine_id, {})
            if package.version in versions:
                raise ValueError("optional engine catalog contains a duplicate version")
            versions[package.version] = package
            self._current[package.engine_id] = package
        self._initialize()
        for engine_id, package in self._current.items():
            try:
                self.registry.get(engine_id)
            except EngineSelectionError:
                self.registry.register_catalog(package.catalog, package.capabilities, enabled=False)

    def bind_task_service(self, task_service: TaskService) -> None:
        self._task_service = task_service

    def _initialize(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.state_path) as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS engine_installations (
                    engine_id TEXT PRIMARY KEY,
                    version TEXT,
                    status TEXT NOT NULL,
                    sha256 TEXT,
                    relative_executable TEXT,
                    root_id TEXT,
                    error_code TEXT,
                    error_message TEXT,
                    updated_at TEXT NOT NULL
                )"""
            )

    def _record(self, engine_id: str) -> dict[str, object] | None:
        with sqlite3.connect(self.state_path) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM engine_installations WHERE engine_id=?", (engine_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def _store(
        self,
        engine_id: str,
        *,
        version: str | None,
        status: InstallationStatus,
        sha256: str | None,
        relative_executable: str | None,
        root_id: str | None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        with sqlite3.connect(self.state_path) as connection:
            connection.execute(
                """INSERT INTO engine_installations
                   (engine_id, version, status, sha256, relative_executable, root_id,
                    error_code, error_message, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(engine_id) DO UPDATE SET
                     version=excluded.version, status=excluded.status, sha256=excluded.sha256,
                     relative_executable=excluded.relative_executable, root_id=excluded.root_id,
                     error_code=excluded.error_code, error_message=excluded.error_message,
                     updated_at=excluded.updated_at""",
                (
                    engine_id,
                    version,
                    status.value,
                    sha256,
                    relative_executable,
                    root_id,
                    error_code,
                    error_message,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )

    def _package(self, engine_id: str, version: str | None = None) -> TrustedEnginePackage:
        versions = self._packages.get(engine_id)
        if versions is None:
            raise EngineLifecycleError("ENGINE_UNKNOWN", "Engine is not in the trusted catalog.", 404)
        package = self._current[engine_id] if version is None else versions.get(version)
        if package is None:
            raise EngineLifecycleError("ENGINE_VERSION_UNKNOWN", "Engine version is not in the trusted catalog.", 404)
        return package

    def catalog(self) -> list[dict[str, object]]:
        items: list[dict[str, object]] = []
        for engine_id in sorted(self._current):
            package = self._current[engine_id]
            items.append({
                "engineId": engine_id,
                "displayName": package.catalog.display_name,
                "trustedSource": package.catalog.trusted_source,
                "channel": package.catalog.channel,
                "supportedOs": list(package.catalog.supported_os),
                "supportedArchitecture": list(package.catalog.supported_architecture),
                "licenseSpdx": package.catalog.license_spdx,
                "legalReviewRequired": package.catalog.legal_review_required,
                "currentVersion": self._current[engine_id].version,
                "versions": [
                    {
                        "version": candidate.version,
                        # Keep the original catalog summary fields stable;
                        # the wheel is now the executable engine payload.
                        "asset": candidate.wheel.asset_name,
                        "sha256": candidate.wheel.sha256,
                        "runtime": {
                            "version": candidate.runtime.version,
                            "architecture": candidate.runtime.architecture,
                            "archive": candidate.runtime.archive.asset_name,
                            "sha256": candidate.runtime.archive.sha256,
                            "bytes": candidate.runtime.archive.expected_bytes,
                            "licenseSpdx": candidate.runtime.archive.license_spdx,
                        },
                        "wheel": {
                            "asset": candidate.wheel.asset_name,
                            "sha256": candidate.wheel.sha256,
                            "bytes": candidate.wheel.expected_bytes,
                            "licenseSpdx": candidate.wheel.license_spdx,
                            "licensePath": candidate.wheel_license_path,
                            "licenseSha256": candidate.wheel_license_sha256,
                        },
                    }
                    for candidate in self._packages[engine_id].values()
                ],
            })
        return items

    def _engine_root(self, *, create: bool) -> tuple[Path, str] | None:
        try:
            data_root = Path(os.path.abspath(self._data_root_provider()))
            data_root = ensure_directory(data_root, data_root, create=create)
            root = assert_contained_without_reparse(data_root, data_root / "engines")
        except PathSafetyError as exc:
            if not create:
                return None
            raise EngineLifecycleError(
                "ENGINE_ROOT_UNTRUSTED", "Engine installation root is unavailable."
            ) from exc
        if not root.exists():
            if not create:
                return None
            root.mkdir(parents=False, exist_ok=False)
            root = ensure_directory(data_root, root)
            root_id = uuid4().hex
            _write_json_atomically(root, root / _ENGINE_ROOT_MARKER, {
                "owner": "MediaCrawlerDesktopEngineRoot", "rootId": root_id,
            })
            return root, root_id
        root = ensure_directory(data_root, root)
        marker = _read_json(root, root / _ENGINE_ROOT_MARKER)
        root_id = marker.get("rootId")
        if marker.get("owner") != "MediaCrawlerDesktopEngineRoot" or not isinstance(root_id, str):
            raise EngineLifecycleError("ENGINE_ROOT_UNTRUSTED", "Engine installation root is not product-owned.")
        return root, root_id

    @staticmethod
    def _version_root(engine_root: Path, package: TrustedEnginePackage) -> Path:
        engine_directory = assert_contained_without_reparse(engine_root, engine_root / package.engine_id)
        return assert_contained_without_reparse(engine_root, engine_directory / package.version)

    @staticmethod
    def _remove_staging(staging_root: Path, staging: Path) -> None:
        try:
            safe = ensure_directory(staging_root, staging)
            if safe.parent == staging_root and safe.name.startswith("stage-"):
                shutil.rmtree(safe)
        except (OSError, PathSafetyError):
            pass

    def _assert_platform(self, package: TrustedEnginePackage) -> None:
        system = host_platform.system().casefold()
        machine = host_platform.machine().casefold()
        if system not in package.catalog.supported_os or machine not in {"amd64", "x86_64"}:
            raise EngineLifecycleError(
                "ENGINE_PLATFORM_UNSUPPORTED", "This optional engine is supported only on Windows x64.", 400
            )

    @staticmethod
    def _download(artifact: TrustedEngineArtifact, destination: Path) -> None:
        try:
            _assert_trusted_artifact_url(artifact.download_url)
            target_path = ensure_file_target(destination.parent, destination)
            request = Request(artifact.download_url, headers={"User-Agent": "MediaCrawler-Desktop"})
            opener = build_opener(_TrustedArtifactRedirectHandler())
            with opener.open(request, timeout=30) as response, target_path.open("xb") as target:
                _assert_trusted_artifact_url(response.geturl())
                total = 0
                while chunk := response.read(1024 * 1024):
                    total += len(chunk)
                    if total > artifact.max_bytes:
                        raise EngineLifecycleError("ENGINE_DOWNLOAD_TOO_LARGE", "Trusted engine download is too large.", 502)
                    target.write(chunk)
            if total != artifact.expected_bytes:
                raise EngineLifecycleError("ENGINE_DOWNLOAD_SIZE_MISMATCH", "Trusted engine download is incomplete.", 502)
            if _digest_file(target_path) != artifact.sha256:
                raise EngineLifecycleError("ENGINE_INTEGRITY_FAILED", "Engine integrity verification failed.", 502)
        except EngineLifecycleError:
            raise
        except (HTTPError, URLError, OSError, ValueError, PathSafetyError) as exc:
            raise EngineLifecycleError("ENGINE_DOWNLOAD_FAILED", "Trusted engine download failed.", 502) from exc

    async def _health_check_staging(
        self, package: TrustedEnginePackage, version_root: Path, staging: Path
    ) -> None:
        work = ensure_directory(staging, staging / "work", create=True)
        launcher = _verified_engine_runtime(version_root, package)
        runtime_directory = ensure_directory(version_root, launcher.parent)
        try:
            handle = await self.manager.start(ProcessSpec(
                argv=[
                    str(launcher),
                    "-I",
                    "-s",
                    "-E",
                    "-B",
                    "-m",
                    "yt_dlp",
                    "--ignore-config",
                    "--no-plugin-dirs",
                    "--no-remote-components",
                    "--version",
                ],
                cwd=runtime_directory,
                env=_isolated_engine_environment(work),
                inherit_env=False,
            ))
        except Exception as exc:
            raise EngineLifecycleError("ENGINE_HEALTH_FAILED", "Engine health check failed.", 502) from exc
        try:
            result = await asyncio.wait_for(self.manager.wait(handle), timeout=30.0)
        except TimeoutError as exc:
            await self.manager.kill(handle)
            await self.manager.wait(handle)
            raise EngineLifecycleError("ENGINE_HEALTH_TIMEOUT", "Engine health check timed out.", 502) from exc
        if not result.success or package.version not in "\n".join(line.text for line in handle.stdout_buffer):
            raise EngineLifecycleError("ENGINE_HEALTH_FAILED", "Engine health check failed.", 502)

    def _task_service_or_error(self) -> TaskService:
        if self._task_service is None:
            raise EngineLifecycleError("ENGINE_LIFECYCLE_UNAVAILABLE", "Engine lifecycle is unavailable.", 503)
        return self._task_service

    @staticmethod
    def _has_nonterminal_task(task_service: TaskService, engine_id: str) -> bool:
        return any(
            task.engine_id == engine_id and task.status not in TERMINAL_STATUSES
            for task in task_service.repository.list_all()
        )

    def _installed_root(
        self, package: TrustedEnginePackage, record: dict[str, object] | None
    ) -> Path:
        """Return a persisted engine root only after its DB record and files agree."""
        if (
            not record
            or record.get("version") != package.version
            or record.get("sha256") != package.wheel.sha256
            or record.get("relative_executable")
            != _relative_runtime_path(package.runtime.interpreter_name)
        ):
            raise EngineLifecycleError(
                "ENGINE_INSTALL_CORRUPT", "Installed engine metadata is invalid."
            )
        owned_root = self._engine_root(create=False)
        if owned_root is None or record.get("root_id") != owned_root[1]:
            raise EngineLifecycleError(
                "ENGINE_ROOT_UNTRUSTED", "Engine installation root is unavailable."
            )
        root = self._version_root(owned_root[0], package)
        _verified_engine_runtime(root, package)
        return root

    def _adapter_for(self, package: TrustedEnginePackage, root: Path) -> EngineAdapter:
        if package.engine_id == "yt-dlp":
            return YtDlpAdapter(self.manager, package, root)
        raise EngineLifecycleError(
            "ENGINE_ADAPTER_UNAVAILABLE", "Trusted engine adapter is unavailable.", 503
        )

    def _remove_verified_legacy_versions(self, engine_root: Path, engine_id: str) -> None:
        """Remove only exact, old executable payloads under the marker-owned root."""
        engine_directory = self._version_root(engine_root, self._package(engine_id)).parent
        if not engine_directory.exists():
            return
        engine_directory = ensure_directory(engine_root, engine_directory)
        for candidate in self._packages[engine_id].values():
            version_root = self._version_root(engine_root, candidate)
            if not version_root.exists():
                continue
            safe = ensure_directory(engine_directory, version_root)
            if safe.parent != engine_directory or safe.name != candidate.version:
                raise EngineLifecycleError(
                    "ENGINE_ROOT_UNTRUSTED", "Engine installation root is invalid."
                )
            if _verified_legacy_engine_install(safe, candidate):
                shutil.rmtree(safe)

    def _mark_failed_locked(
        self,
        package: TrustedEnginePackage,
        record: dict[str, object] | None,
        error: EngineLifecycleError,
    ) -> EngineDefinition:
        """Make an invalid optional engine immediately unselectable.

        The in-memory registry changes first so a database I/O failure cannot leave a
        known-bad executable runnable in this process.  Startup re-verifies files
        before it ever restores a persisted installation.
        """
        definition = self.registry.mark_optional_failed(
            package.engine_id, error.code, str(error)
        )
        self._store(
            package.engine_id,
            version=None,
            status=InstallationStatus.FAILED,
            sha256=None,
            relative_executable=None,
            root_id=str(record.get("root_id")) if record and record.get("root_id") else None,
            error_code=error.code,
            error_message=str(error),
        )
        return definition

    async def _begin_mutation(
        self, package: TrustedEnginePackage, status: InstallationStatus, *, require_installed: bool
    ) -> tuple[EngineDefinition, dict[str, object] | None]:
        task_service = self._task_service_or_error()
        async with task_service.engine_change_lock:
            definition = self.registry.get(package.engine_id)
            if require_installed and definition.installation_status is not InstallationStatus.INSTALLED:
                raise EngineLifecycleError("ENGINE_NOT_INSTALLED", "Engine is not installed.", 409)
            if definition.installation_status in {
                InstallationStatus.INSTALLING, InstallationStatus.UPDATING, InstallationStatus.UNINSTALLING,
            }:
                raise EngineLifecycleError("ENGINE_LIFECYCLE_BUSY", "Engine lifecycle operation is already running.", 409)
            if require_installed and self._has_nonterminal_task(task_service, package.engine_id):
                raise EngineLifecycleError(
                    "ENGINE_TASKS_ACTIVE", "Engine cannot change while it owns a nonterminal task.", 409
                )
            previous = replace(definition)
            record = self._record(package.engine_id)
            self._store(
                package.engine_id,
                version=definition.installed_version,
                status=status,
                sha256=str(record.get("sha256")) if record and record.get("sha256") else None,
                relative_executable=str(record.get("relative_executable"))
                if record and record.get("relative_executable") else None,
                root_id=str(record.get("root_id")) if record and record.get("root_id") else None,
            )
            self.registry.set_installation(
                package.engine_id,
                status,
                installed_version=definition.installed_version,
                health=EngineHealth.UNKNOWN,
            )
            return previous, record

    async def _restore_after_failure(
        self,
        package: TrustedEnginePackage,
        previous: EngineDefinition,
        record: dict[str, object] | None,
        error: EngineLifecycleError,
    ) -> None:
        task_service = self._task_service_or_error()
        async with task_service.engine_change_lock:
            if previous.installed_version and record:
                try:
                    previous_package = self._package(package.engine_id, previous.installed_version)
                    previous_root = self._installed_root(previous_package, record)
                except EngineLifecycleError:
                    self._mark_failed_locked(
                        package,
                        record,
                        EngineLifecycleError(
                            "ENGINE_INSTALL_CORRUPT",
                            "Previously installed engine integrity verification failed.",
                        ),
                    )
                    return
                self._store(
                    package.engine_id,
                    version=previous_package.version,
                    status=InstallationStatus.INSTALLED,
                    sha256=previous_package.wheel.sha256,
                    relative_executable=_relative_runtime_path(
                        previous_package.runtime.interpreter_name
                    ),
                    root_id=str(record.get("root_id")) if record.get("root_id") else None,
                    error_code=error.code,
                    error_message=str(error),
                )
                self.registry.register(self._adapter_for(previous_package, previous_root))
                self.registry.set_installation(
                    package.engine_id,
                    InstallationStatus.INSTALLED,
                    installed_version=previous_package.version,
                    health=EngineHealth.HEALTHY,
                    error_code=error.code,
                    error_message=str(error),
                )
                return
            self._mark_failed_locked(package, record, error)

    async def install(self, engine_id: str, *, target_version: str | None = None) -> EngineDefinition:
        package = self._package(engine_id, target_version)
        async with self._mutation_lock:
            definition = self.registry.get(engine_id)
            if definition.installation_status is InstallationStatus.INSTALLED:
                task_service = self._task_service_or_error()
                async with task_service.engine_change_lock:
                    try:
                        if not definition.installed_version:
                            raise EngineLifecycleError(
                                "ENGINE_INSTALL_CORRUPT", "Installed engine metadata is invalid."
                            )
                        installed = self._package(engine_id, definition.installed_version)
                        self._installed_root(installed, self._record(engine_id))
                    except EngineLifecycleError as exc:
                        failure = EngineLifecycleError(
                            "ENGINE_INSTALL_CORRUPT", "Installed engine integrity verification failed."
                        )
                        self._mark_failed_locked(package, self._record(engine_id), failure)
                        raise failure from exc
                    return self.registry.get(engine_id)
            return await self._install(package, InstallationStatus.INSTALLING, require_installed=False)

    async def update(self, engine_id: str) -> EngineDefinition:
        package = self._package(engine_id)
        async with self._mutation_lock:
            definition = self.registry.get(engine_id)
            if definition.installation_status is not InstallationStatus.INSTALLED:
                raise EngineLifecycleError("ENGINE_NOT_INSTALLED", "Engine is not installed.", 409)
            if definition.installed_version == package.version:
                task_service = self._task_service_or_error()
                async with task_service.engine_change_lock:
                    if self._has_nonterminal_task(task_service, engine_id):
                        raise EngineLifecycleError(
                            "ENGINE_TASKS_ACTIVE",
                            "Engine cannot change while it owns a nonterminal task.",
                            409,
                        )
                    try:
                        self._installed_root(package, self._record(engine_id))
                    except EngineLifecycleError as exc:
                        failure = EngineLifecycleError(
                            "ENGINE_INSTALL_CORRUPT", "Installed engine integrity verification failed."
                        )
                        self._mark_failed_locked(package, self._record(engine_id), failure)
                        raise failure from exc
                    return self.registry.get(engine_id)
            return await self._install(package, InstallationStatus.UPDATING, require_installed=True)

    async def _install(
        self, package: TrustedEnginePackage, status: InstallationStatus, *, require_installed: bool
    ) -> EngineDefinition:
        previous, record = await self._begin_mutation(package, status, require_installed=require_installed)
        staging: Path | None = None
        staging_root: Path | None = None
        try:
            self._assert_platform(package)
            owned_root = self._engine_root(create=True)
            assert owned_root is not None
            engine_root, root_id = owned_root
            staging_root = ensure_directory(engine_root, engine_root / ".staging", create=True)
            staging = ensure_directory(staging_root, staging_root / f"stage-{uuid4().hex}", create=True)
            staged_version = ensure_directory(staging, staging / "version", create=True)
            runtime_dir = ensure_directory(staged_version, staged_version / _RUNTIME_DIRECTORY, create=True)
            # 1. Pinned Python runtime archive: download, verify, extract safely.
            staged_archive = ensure_file_target(
                staged_version, staged_version / package.runtime.archive.asset_name
            )
            await asyncio.to_thread(self._download, package.runtime.archive, staged_archive)
            _extract_runtime_archive(staged_archive, runtime_dir)
            staged_archive.unlink()
            # 2. Pinned wheel: download, verify, and retain its fixed license copy.
            staged_wheel = ensure_file_target(runtime_dir, runtime_dir / package.wheel.asset_name)
            await asyncio.to_thread(self._download, package.wheel, staged_wheel)
            wheel_license = ensure_file_target(runtime_dir, runtime_dir / package.wheel_license_name)
            _write_wheel_license(package, staged_wheel, wheel_license)
            # 3. Product-owned isolation file and the retained runtime license.
            runtime_license = ensure_file_target(runtime_dir, runtime_dir / package.runtime.license_name)
            if not runtime_license.is_file() or _digest_file(runtime_license) != package.runtime.license_sha256:
                raise EngineLifecycleError("ENGINE_INTEGRITY_FAILED", "Engine integrity verification failed.", 502)
            _write_isolated_pth(package, ensure_file_target(runtime_dir, runtime_dir / package.runtime.pth_name))
            launcher = ensure_file_target(runtime_dir, runtime_dir / package.runtime.interpreter_name)
            if not launcher.is_file():
                raise EngineLifecycleError("ENGINE_INTEGRITY_FAILED", "Engine integrity verification failed.", 502)
            # 4. Manifest the whole verified payload, health-check it, then promote atomically.
            _write_json_atomically(staged_version, staged_version / _ENGINE_MANIFEST, {
                **_manifest_template(package),
                "files": _engine_file_hashes(staged_version),
            })
            await self._health_check_staging(package, staged_version, staging)
            self._remove_verified_legacy_versions(engine_root, package.engine_id)
            final = self._version_root(engine_root, package)
            parent = ensure_directory(engine_root, final.parent, create=True)
            promote = True
            if final.exists():
                final = ensure_directory(engine_root, final)
                if _verified_legacy_engine_install(final, package):
                    # Controlled replacement of the pre-acceptance executable
                    # layout; its content was hash-verified as product-owned
                    # material before removal.
                    shutil.rmtree(final)
                else:
                    _verified_engine_runtime(final, package)
                    promote = False
            if promote:
                ensure_directory(staging, staged_version)
                _promote_staged_version(staged_version, final)
                final = ensure_directory(parent, final)
            _verified_engine_runtime(final, package)
            adapter = self._adapter_for(package, final)
            task_service = self._task_service_or_error()
            async with task_service.engine_change_lock:
                self._store(
                    package.engine_id,
                    version=package.version,
                    status=InstallationStatus.INSTALLED,
                    sha256=package.wheel.sha256,
                    relative_executable=_relative_runtime_path(package.runtime.interpreter_name),
                    root_id=root_id,
                )
                self.registry.register(adapter)
                definition = self.registry.set_installation(
                    package.engine_id,
                    InstallationStatus.INSTALLED,
                    installed_version=package.version,
                    health=EngineHealth.HEALTHY,
                )
                return definition
        except EngineLifecycleError as exc:
            await self._restore_after_failure(package, previous, record, exc)
            raise
        except Exception as exc:
            failure = EngineLifecycleError("ENGINE_INSTALL_FAILED", "Trusted engine installation failed.", 502)
            await self._restore_after_failure(package, previous, record, failure)
            raise failure from exc
        finally:
            if staging is not None and staging_root is not None:
                self._remove_staging(staging_root, staging)

    async def uninstall(self, engine_id: str) -> EngineDefinition:
        package = self._package(engine_id)
        async with self._mutation_lock:
            previous, record = await self._begin_mutation(
                package, InstallationStatus.UNINSTALLING, require_installed=True
            )
            try:
                if not record or not previous.installed_version:
                    raise EngineLifecycleError("ENGINE_INSTALLATION_INVALID", "Engine installation metadata is unavailable.")
                installed = self._package(engine_id, previous.installed_version)
                owned_root = self._engine_root(create=False)
                if owned_root is None:
                    raise EngineLifecycleError("ENGINE_ROOT_UNTRUSTED", "Engine installation root is unavailable.")
                engine_root, root_id = owned_root
                if record.get("root_id") != root_id:
                    raise EngineLifecycleError("ENGINE_ROOT_UNTRUSTED", "Engine installation root is not product-owned.")
                self._installed_root(installed, record)
                engine_directory = ensure_directory(
                    engine_root, assert_contained_without_reparse(engine_root, engine_root / engine_id)
                )
                version_roots: list[Path] = []
                for candidate in self._packages[engine_id].values():
                    version_root = self._version_root(engine_root, candidate)
                    if not version_root.exists():
                        continue
                    # The live version was hash-verified above.  Retained
                    # rollback versions are cleanup-only: a corrupt obsolete
                    # artifact must not block uninstall, but its static
                    # catalog path still has to be directly below this
                    # marker-owned, reparse-free engine directory.
                    safe = ensure_directory(engine_directory, version_root)
                    if safe.parent != engine_directory or safe.name != candidate.version:
                        raise EngineLifecycleError(
                            "ENGINE_ROOT_UNTRUSTED", "Engine installation root is invalid."
                        )
                    version_roots.append(safe)
                task_service = self._task_service_or_error()
                async with task_service.engine_change_lock:
                    self._store(
                        engine_id,
                        version=None,
                        status=InstallationStatus.NOT_INSTALLED,
                        sha256=None,
                        relative_executable=None,
                        root_id=root_id,
                    )
                    definition = self.registry.unregister_optional(engine_id)
                for version_root in sorted(
                    version_roots, key=lambda path: path.name == installed.version
                ):
                    shutil.rmtree(version_root)
                return definition
            except EngineLifecycleError as exc:
                await self._restore_after_failure(package, previous, record, exc)
                raise
            except Exception as exc:
                failure = EngineLifecycleError("ENGINE_UNINSTALL_FAILED", "Optional engine uninstall failed.", 502)
                await self._restore_after_failure(package, previous, record, failure)
                raise failure from exc

    async def set_enabled(self, engine_id: str, enabled: bool) -> EngineDefinition:
        self._package(engine_id)
        async with self._mutation_lock:
            task_service = self._task_service_or_error()
            async with task_service.engine_change_lock:
                definition = self.registry.get(engine_id)
                if definition.installation_status is not InstallationStatus.INSTALLED:
                    raise EngineLifecycleError("ENGINE_NOT_INSTALLED", "Engine is not installed.", 409)
                self.registry.set_enabled(engine_id, enabled)
                return definition

    def _restore_legacy_install(
        self, package: TrustedEnginePackage, record: dict[str, object]
    ) -> None:
        """Recognize a pre-acceptance executable layout; it is never reused.

        The legacy `yt-dlp.exe` distribution has a different license boundary
        than the wheel runtime, so a verified old layout must not be reported
        or registered as the new installation.  It is surfaced as
        `failed` with a reinstall hint; a later install performs the
        controlled replacement.
        """
        legacy_root: Path | None = None
        try:
            owned_root = self._engine_root(create=False)
            if owned_root is not None and record.get("root_id") == owned_root[1]:
                candidate = self._version_root(owned_root[0], package)
                if _verified_legacy_engine_install(candidate, package):
                    legacy_root = candidate
        except (EngineLifecycleError, OSError, PathSafetyError):
            legacy_root = None
        error_code = (
            "ENGINE_DISTRIBUTION_LEGACY_REINSTALL_REQUIRED"
            if legacy_root is not None
            else "ENGINE_INSTALL_CORRUPT"
        )
        error_message = (
            "A previous executable-based installation requires reinstall of the isolated wheel runtime."
            if legacy_root is not None
            else "Installed engine integrity verification failed."
        )
        self.registry.mark_optional_failed(package.engine_id, error_code, error_message)
        self._store(
            package.engine_id,
            version=None,
            status=InstallationStatus.FAILED,
            sha256=None,
            relative_executable=None,
            root_id=str(record.get("root_id")) if record.get("root_id") else None,
            error_code=error_code,
            error_message=error_message,
        )

    def restore(self) -> None:
        for engine_id in self._current:
            record = self._record(engine_id)
            if record is None:
                continue
            status_value = str(record.get("status") or InstallationStatus.FAILED.value)
            try:
                status = InstallationStatus(status_value)
            except ValueError:
                status = InstallationStatus.FAILED
            version = record.get("version")
            if status is InstallationStatus.NOT_INSTALLED:
                self.registry.set_installation(engine_id, status, health=EngineHealth.UNKNOWN)
                continue
            if status in {InstallationStatus.FAILED, InstallationStatus.INSTALLING}:
                failure = EngineLifecycleError(
                    str(record.get("error_code") or "ENGINE_INSTALL_INTERRUPTED"),
                    "Engine installation did not complete.",
                )
                self.registry.mark_optional_failed(engine_id, failure.code, str(failure))
                self._store(
                    engine_id,
                    version=None,
                    status=InstallationStatus.FAILED,
                    sha256=None,
                    relative_executable=None,
                    root_id=str(record.get("root_id")) if record.get("root_id") else None,
                    error_code=failure.code,
                    error_message=str(failure),
                )
                continue
            if not isinstance(version, str):
                failure = EngineLifecycleError(
                    "ENGINE_INSTALL_INTERRUPTED", "Engine installation did not complete."
                )
                self.registry.mark_optional_failed(engine_id, failure.code, str(failure))
                self._store(
                    engine_id,
                    version=None,
                    status=InstallationStatus.FAILED,
                    sha256=None,
                    relative_executable=None,
                    root_id=str(record.get("root_id")) if record.get("root_id") else None,
                    error_code=failure.code,
                    error_message=str(failure),
                )
                continue
            try:
                package = self._package(engine_id, version)
                if record.get("relative_executable") == "yt-dlp.exe":
                    self._restore_legacy_install(package, record)
                    continue
                install_root = self._installed_root(package, record)
                error_code = (
                    "ENGINE_UPDATE_INTERRUPTED"
                    if status is InstallationStatus.UPDATING
                    else "ENGINE_UNINSTALL_INTERRUPTED"
                    if status is InstallationStatus.UNINSTALLING
                    else None
                )
                error_message = (
                    "Previous installed engine was retained after an interrupted update."
                    if status is InstallationStatus.UPDATING
                    else "Previous installed engine was retained after an interrupted uninstall."
                    if status is InstallationStatus.UNINSTALLING
                    else None
                )
                self._store(
                    engine_id,
                    version=version,
                    status=InstallationStatus.INSTALLED,
                    sha256=package.wheel.sha256,
                    relative_executable=_relative_runtime_path(package.runtime.interpreter_name),
                    root_id=str(record.get("root_id")),
                    error_code=error_code,
                    error_message=error_message,
                )
                self.registry.register(self._adapter_for(package, install_root))
                self.registry.set_installation(
                    engine_id,
                    InstallationStatus.INSTALLED,
                    installed_version=version,
                    health=EngineHealth.HEALTHY,
                    error_code=error_code,
                    error_message=error_message,
                )
            except EngineLifecycleError:
                failure = EngineLifecycleError(
                    "ENGINE_INSTALL_CORRUPT", "Installed engine integrity verification failed."
                )
                self.registry.mark_optional_failed(engine_id, failure.code, str(failure))
                self._store(
                    engine_id,
                    version=None,
                    status=InstallationStatus.FAILED,
                    sha256=None,
                    relative_executable=None,
                    root_id=str(record.get("root_id")) if record.get("root_id") else None,
                    error_code=failure.code,
                    error_message=str(failure),
                )
