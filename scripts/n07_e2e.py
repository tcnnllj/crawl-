"""N07 real optional-engine lifecycle proof.

This is intentionally a standalone HTTP E2E runner, not a pytest test.  It
uses the real hash-pinned yt-dlp wheel plus its isolated Python runtime and a
public Bilibili detail page, then leaves a redacted, repeatable JSON artifact
under data/.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import psutil
import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.api import create_app
from backend.engine import (
    CrawlerGateway,
    EngineLifecycleService,
    EngineRegistry,
    MediaCrawlerAdapter,
    MediaCrawlerCliEngine,
    TrustedEnginePackage,
    YT_DLP_PACKAGES,
)
from backend.path_safety import PathSafetyError, assert_contained_without_reparse, is_reparse_point
from backend.result_repository import SQLiteResultRepository
from backend.result_service import ResultService
from backend.runtime import ProcessManager, ProcessSpec, RuntimeResolver
from backend.task_service import TaskService
from backend.task_repository import SQLiteTaskRepository


TARGET = "https://www.bilibili.com/video/BV13x41117TL"
TERMINAL = {"completed", "failed", "cancelled"}
_ENGINE_MANIFEST = "engine-manifest.json"
_ENGINE_MANIFEST_SCHEMA = "yt-dlp-isolated-python-wheel-v1"
_RUNTIME_DIRECTORY = "runtime"
_PYTHON_LAUNCHER = "python.exe"
_PYTHON_ISOLATION_FLAGS = ("-I", "-s", "-E", "-B")
_YT_DLP_HARDENING_FLAGS = ("--ignore-config", "--no-plugin-dirs", "--no-remote-components")
_PROFILE_ARTIFACT_NAMES = {"cookies", "login data", "web data", "local storage", "session storage"}
_EVIDENCE_SECRET_PATTERNS = {
    "credential": re.compile(
        rb"(?i)[\"']?(?:authorization|cookie|cookies|sessdata|bili_jct|dedeuserid(?:_ckmd5)?|"
        rb"buvid(?:3|4|_fp(?:_plain)?)?|b_lsid|b_nut|access_?token|api_?key|password|"
        rb"proxy_?password)[\"']?\s*[:=]\s*[\"']?(?!\*{3}(?:[\s&#\"',}&]|$))(?=[^\s\"',}&])"
    ),
    "sensitive_url_query": re.compile(
        rb"(?i)[?&](?:sessdata|bili_jct|dedeuserid(?:_ckmd5)?|buvid(?:3|4|_fp(?:_plain)?)?|"
        rb"b_lsid|b_nut|access_?token|api_?key|token|signature|sign|upsig)="
        rb"(?!\*{3}(?:[&#\"'\s]|$))"
    ),
    "url_credentials": re.compile(rb"(?i)https?://[^/\s:@]+:[^@/\s]+@"),
    "qr_payload": re.compile(
        rb"(?i)[\"']?(?:qr_?code(?:_?(?:key|payload|url))?|qrcode(?:_?(?:key|payload|url))?)[\"']?"
        rb"\s*[:=]\s*[\"']?(?!\*{3}(?:[\s&#\"',}&]|$))(?=[^\s\"',}&])"
    ),
}


class E2EFailure(RuntimeError):
    pass


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            hasher.update(chunk)
    return hasher.hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise E2EFailure(message)


def relative(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return "<outside-artifact-root>"


def _manifest_object(value: object, label: str) -> dict[str, Any]:
    require(isinstance(value, dict), f"installed {label} manifest section is invalid")
    return value


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        require(key not in value, "installed optional-runtime manifest contains duplicate keys")
        value[key] = item
    return value


def _manifest_path(section: dict[str, Any], label: str) -> str:
    value = section.get("path")
    require(isinstance(value, str) and value, f"installed {label} manifest path is invalid")
    return value


def _manifest_sha256(section: dict[str, Any], label: str) -> str:
    value = section.get("sha256")
    require(
        isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None,
        f"installed {label} manifest hash is invalid",
    )
    return value


def _expected_isolated_pth(package: TrustedEnginePackage) -> str:
    version_parts = package.runtime.version.split(".")
    require(
        len(version_parts) >= 2 and all(part.isdecimal() for part in version_parts[:2]),
        "catalog Python runtime version is invalid",
    )
    return f"python{version_parts[0]}{version_parts[1]}.zip\n.\n{package.wheel.asset_name}\n"


def installed_runtime_provenance(root: Path, package: TrustedEnginePackage) -> dict[str, object]:
    """Verify the fixed wheel runtime and retain only stable, nonsecret provenance."""
    require(root.name == package.version, "installed engine root is not version-scoped")
    try:
        safe_root = assert_contained_without_reparse(root.parent, root)
        runtime_root = assert_contained_without_reparse(safe_root, safe_root / _RUNTIME_DIRECTORY)
        manifest_path = assert_contained_without_reparse(safe_root, safe_root / _ENGINE_MANIFEST)
        launcher = assert_contained_without_reparse(
            safe_root, runtime_root / package.runtime.interpreter_name
        )
        pth = assert_contained_without_reparse(safe_root, runtime_root / package.runtime.pth_name)
        runtime_license = assert_contained_without_reparse(
            safe_root, runtime_root / package.runtime.license_name
        )
        wheel = assert_contained_without_reparse(safe_root, runtime_root / package.wheel.asset_name)
        wheel_license = assert_contained_without_reparse(
            safe_root, runtime_root / package.wheel_license_name
        )
    except PathSafetyError as exc:
        raise E2EFailure("installed optional runtime contains an unsafe reparse point") from exc

    require(runtime_root.is_dir(), "installed Python runtime directory is missing")
    require(package.runtime.interpreter_name.casefold() == _PYTHON_LAUNCHER, "catalog launcher changed")
    require(package.runtime.license_name == "LICENSE.txt", "catalog runtime license layout changed")
    require(package.wheel_license_name == "yt-dlp-LICENSE.txt", "catalog yt-dlp license layout changed")
    require(launcher.is_file(), "installed Python launcher is missing")
    require(pth.is_file(), "installed Python isolation file is missing")
    require(runtime_license.is_file(), "installed Python license is missing")
    require(wheel.is_file(), "installed yt-dlp wheel is missing")
    require(wheel_license.is_file(), "installed yt-dlp license is missing")
    try:
        manifest = json.loads(
            manifest_path.read_text(encoding="utf-8"), object_pairs_hook=_unique_json_object
        )
    except (OSError, ValueError) as exc:
        raise E2EFailure("installed optional-runtime manifest is unreadable") from exc
    manifest = _manifest_object(manifest, "root")
    require(manifest.get("schema") == _ENGINE_MANIFEST_SCHEMA, "installed manifest schema is unexpected")
    require(
        manifest.get("engineId") == package.engine_id and manifest.get("version") == package.version,
        "installed manifest engine identity is unexpected",
    )
    runtime_manifest = _manifest_object(manifest.get("runtime"), "runtime")
    archive_manifest = _manifest_object(runtime_manifest.get("archive"), "runtime archive")
    interpreter_manifest = _manifest_object(runtime_manifest.get("interpreter"), "runtime interpreter")
    pth_manifest = _manifest_object(runtime_manifest.get("pth"), "runtime pth")
    runtime_license_manifest = _manifest_object(runtime_manifest.get("license"), "runtime license")
    wheel_manifest = _manifest_object(manifest.get("wheel"), "wheel")
    wheel_license_manifest = _manifest_object(wheel_manifest.get("license"), "wheel license")
    files_manifest = _manifest_object(manifest.get("files"), "files")
    require(
        all(
            isinstance(path, str)
            and path.startswith(f"{_RUNTIME_DIRECTORY}/")
            and isinstance(file_digest, str)
            and re.fullmatch(r"[0-9a-f]{64}", file_digest) is not None
            for path, file_digest in files_manifest.items()
        ),
        "installed manifest contains a non-runtime payload path",
    )

    def runtime_path(path: Path) -> str:
        return str(path.relative_to(safe_root)).replace("\\", "/")

    expected_interpreter = runtime_path(launcher)
    expected_pth = runtime_path(pth)
    expected_runtime_license = runtime_path(runtime_license)
    expected_wheel = runtime_path(wheel)
    expected_wheel_license = runtime_path(wheel_license)
    require(runtime_manifest.get("version") == package.runtime.version, "runtime version manifest mismatch")
    require(
        runtime_manifest.get("architecture") == package.runtime.architecture,
        "runtime architecture manifest mismatch",
    )
    require(
        archive_manifest == {
            "asset": package.runtime.archive.asset_name,
            "sha256": package.runtime.archive.sha256,
            "bytes": package.runtime.archive.expected_bytes,
            "licenseSpdx": package.runtime.archive.license_spdx,
        },
        "runtime archive manifest mismatch",
    )
    require(
        _manifest_path(interpreter_manifest, "runtime interpreter") == expected_interpreter,
        "runtime launcher path mismatch",
    )
    require(
        _manifest_path(pth_manifest, "runtime pth") == expected_pth,
        "runtime pth path mismatch",
    )
    require(
        _manifest_path(runtime_license_manifest, "runtime license") == expected_runtime_license
        and _manifest_sha256(runtime_license_manifest, "runtime license") == package.runtime.license_sha256,
        "runtime license manifest mismatch",
    )
    require(
        _manifest_path(wheel_manifest, "wheel") == expected_wheel
        and _manifest_sha256(wheel_manifest, "wheel") == package.wheel.sha256
        and wheel_manifest.get("bytes") == package.wheel.expected_bytes
        and wheel_manifest.get("licenseSpdx") == package.wheel.license_spdx,
        "wheel manifest mismatch",
    )
    require(
        _manifest_path(wheel_license_manifest, "wheel license") == expected_wheel_license
        and wheel_license_manifest.get("wheelPath") == package.wheel_license_path
        and _manifest_sha256(wheel_license_manifest, "wheel license") == package.wheel_license_sha256,
        "wheel license manifest mismatch",
    )
    require(digest(runtime_license) == package.runtime.license_sha256, "installed Python license hash mismatch")
    require(wheel.stat().st_size == package.wheel.expected_bytes, "installed wheel size mismatch")
    require(digest(wheel) == package.wheel.sha256, "installed wheel hash mismatch")
    require(digest(wheel_license) == package.wheel_license_sha256, "installed yt-dlp license hash mismatch")
    require(
        str(PROJECT_ROOT).casefold() not in pth.read_text(encoding="utf-8").casefold(),
        "installed Python isolation file references the workspace",
    )
    require(
        pth.read_text(encoding="utf-8") == _expected_isolated_pth(package),
        "installed Python isolation file content is unexpected",
    )
    try:
        with zipfile.ZipFile(wheel) as archive:
            wheel_license_contents = archive.read(package.wheel_license_path)
    except (KeyError, OSError, zipfile.BadZipFile) as exc:
        raise E2EFailure("installed wheel does not retain the declared license source") from exc
    require(
        hashlib.sha256(wheel_license_contents).hexdigest() == package.wheel_license_sha256
        and wheel_license_contents == wheel_license.read_bytes(),
        "installed yt-dlp license does not match the pinned wheel source",
    )
    for path, file_digest in {
        expected_interpreter: digest(launcher),
        expected_pth: digest(pth),
        expected_runtime_license: digest(runtime_license),
        expected_wheel: digest(wheel),
        expected_wheel_license: digest(wheel_license),
    }.items():
        require(files_manifest.get(path) == file_digest, f"manifest file hash mismatch for {path}")
    return {
        "manifestSchema": _ENGINE_MANIFEST_SCHEMA,
        "manifestSha256": digest(manifest_path),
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
            "interpreter": {"path": expected_interpreter},
            "pth": {"path": expected_pth},
            "license": {"path": expected_runtime_license, "sha256": package.runtime.license_sha256},
        },
        "wheel": {
            "path": expected_wheel,
            "sha256": package.wheel.sha256,
            "bytes": package.wheel.expected_bytes,
            "licenseSpdx": package.wheel.license_spdx,
            "license": {
                "path": expected_wheel_license,
                "wheelPath": package.wheel_license_path,
                "sha256": package.wheel_license_sha256,
            },
        },
    }


def catalog_pin_provenance(package: TrustedEnginePackage) -> dict[str, object]:
    """Use the same stable field names as the installed wheel manifest."""

    def runtime_path(name: str) -> str:
        return f"{_RUNTIME_DIRECTORY}/{name}"

    return {
        "manifestSchema": _ENGINE_MANIFEST_SCHEMA,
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
            "interpreter": {"path": runtime_path(package.runtime.interpreter_name)},
            "pth": {"path": runtime_path(package.runtime.pth_name)},
            "license": {
                "path": runtime_path(package.runtime.license_name),
                "sha256": package.runtime.license_sha256,
            },
        },
        "wheel": {
            "path": runtime_path(package.wheel.asset_name),
            "sha256": package.wheel.sha256,
            "bytes": package.wheel.expected_bytes,
            "licenseSpdx": package.wheel.license_spdx,
            "license": {
                "path": runtime_path(package.wheel_license_name),
                "wheelPath": package.wheel_license_path,
                "sha256": package.wheel_license_sha256,
            },
        },
    }


_BINARY_PAYLOAD_SUFFIXES = {".dll", ".pyd", ".exe", ".cat", ".zip", ".whl"}


def inspect_evidence_secrets(root: Path, evidence: dict[str, Any]) -> dict[str, Any]:
    """Report only leak categories and artifact-relative files, never matched values.

    Catalog-pinned engine payload binaries are excluded from regex scanning:
    their bytes are upstream-owned and were hash-verified against the closed
    catalog during installation, so static strings inside third-party DLLs
    carry no product-secret signal.  Every product-generated file (SQLite,
    JSON, JSONL, logs, text) is still scanned.
    """
    matches: dict[str, set[str]] = {name: set() for name in _EVIDENCE_SECRET_PATTERNS}
    files = [path for path in root.rglob("*") if path.is_file()]
    binary_payload = [
        path
        for path in files
        if "engines" in {part.casefold() for part in path.relative_to(root).parts}
        and path.suffix.lower() in _BINARY_PAYLOAD_SUFFIXES
    ]
    binary_payload_set = set(binary_payload)
    profile_entries = sorted(
        relative(path, root)
        for path in files
        if any(part.casefold() in _PROFILE_ARTIFACT_NAMES for part in path.relative_to(root).parts)
    )

    def inspect_bytes(value: bytes, location: str) -> None:
        for name, pattern in _EVIDENCE_SECRET_PATTERNS.items():
            if pattern.search(value):
                matches[name].add(location)

    for path in files:
        if path in binary_payload_set:
            continue
        try:
            with path.open("rb") as source:
                tail = b""
                while chunk := source.read(1024 * 1024):
                    block = tail + chunk
                    inspect_bytes(block, relative(path, root))
                    tail = block[-1024:]
        except OSError:
            matches.setdefault("unreadable_artifact", set()).add(relative(path, root))
    inspect_bytes(json.dumps(evidence, ensure_ascii=False).encode("utf-8"), "artifact.json")
    reported = {name: sorted(locations) for name, locations in matches.items() if locations}
    return {
        "passed": not reported and not profile_entries,
        "filesScanned": len(files),
        "binaryPayloadExcluded": sorted(relative(path, root) for path in binary_payload),
        "sqliteIncluded": (root / "app-data" / "app.db").is_file(),
        "profileEntries": profile_entries,
        "matches": reported,
    }


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


class PauseAfterJsonProcessManager(ProcessManager):
    """Test-only harness: suspend a real yt-dlp PID at its JSON-result boundary."""

    def __init__(self, engine_root: Path) -> None:
        super().__init__()
        self.engine_root = engine_root.resolve()
        self.pause_enabled = threading.Event()
        self.json_seen = threading.Event()
        self._paused = threading.Event()
        self.paused_pid: int | None = None
        self.external_specs: list[dict[str, Any]] = []

    def prepare_pause(self) -> None:
        self._paused.clear()
        self.json_seen.clear()
        self.pause_enabled.set()

    def disable_pause(self) -> None:
        self.pause_enabled.clear()

    def _semantic_ytdlp_launch(
        self, spec: ProcessSpec
    ) -> tuple[dict[str, Any], tuple[Path, int] | None] | None:
        """Summarize only a structured, nonsecret optional-runtime invocation."""
        argv = list(spec.argv)
        if not argv:
            return None
        launcher: Path | None = None
        relative_launcher: Path | None = None
        try:
            launcher = Path(argv[0]).resolve()
            relative_launcher = launcher.relative_to(self.engine_root)
        except (OSError, RuntimeError, TypeError, ValueError):
            pass

        module_indices = [index for index, argument in enumerate(argv) if argument == "-m"]
        module_index = module_indices[0] if len(module_indices) == 1 else None
        module_is_ytdlp = (
            module_index is not None
            and module_index + 1 < len(argv)
            and argv[module_index + 1] == "yt_dlp"
        )
        if relative_launcher is None and not module_is_ytdlp:
            return None

        scope = "unexpected"
        version: str | None = None
        owned_layout = False
        if relative_launcher is not None:
            parts = relative_launcher.parts
            if (
                len(parts) == 4
                and parts[0].casefold() == "yt-dlp"
                and parts[2].casefold() == _RUNTIME_DIRECTORY
                and parts[3].casefold() == _PYTHON_LAUNCHER
            ):
                scope = "installed-version"
                version = parts[1]
                owned_layout = re.fullmatch(r"[0-9][0-9.]{0,31}", version) is not None
            elif (
                len(parts) == 5
                and parts[0].casefold() == ".staging"
                and parts[2].casefold() == "version"
                and parts[3].casefold() == _RUNTIME_DIRECTORY
                and parts[4].casefold() == _PYTHON_LAUNCHER
            ):
                scope = "staging"
                owned_layout = True

        interpreter_arguments = (
            argv[1:module_index] if module_is_ytdlp and module_index is not None else []
        )
        interpreter_flags_exact = interpreter_arguments == list(_PYTHON_ISOLATION_FLAGS)
        trailing_arguments = (
            argv[module_index + 2:] if module_is_ytdlp and module_index is not None else []
        )
        try:
            cwd_is_runtime = launcher is not None and Path(spec.cwd).resolve() == launcher.parent
        except (OSError, RuntimeError, TypeError, ValueError):
            cwd_is_runtime = False
        semantic_match = (
            owned_layout and module_is_ytdlp and interpreter_flags_exact and cwd_is_runtime
        )
        rejection: list[str] = []
        if not owned_layout:
            rejection.append("launcher-layout")
        if not module_is_ytdlp:
            rejection.append("module-invocation")
        if not interpreter_flags_exact:
            rejection.append("interpreter-flags")
        if not cwd_is_runtime:
            rejection.append("runtime-cwd")
        provenance: dict[str, Any] = {
            "semanticMatch": semantic_match,
            "launchScope": scope,
            "launcherPath": "runtime/python.exe" if owned_layout else "unexpected",
            "module": "yt_dlp" if module_is_ytdlp else "unexpected",
            "interpreterFlags": [
                flag for flag in _PYTHON_ISOLATION_FLAGS if flag in interpreter_arguments
            ],
            "interpreterFlagsExact": interpreter_flags_exact,
            "hardeningFlags": [
                flag for flag in _YT_DLP_HARDENING_FLAGS if flag in trailing_arguments
            ],
            "purpose": "health-check" if "--version" in trailing_arguments else "task",
            "cwd": "runtime" if cwd_is_runtime else "unexpected",
            "inheritEnv": spec.inherit_env,
            "environmentKeys": sorted(spec.env or {}),
        }
        if version is not None:
            provenance["version"] = version
        if rejection:
            provenance["rejection"] = rejection
        return provenance, ((launcher, module_index) if semantic_match else None)

    async def start(self, spec: ProcessSpec):
        observation = self._semantic_ytdlp_launch(spec)
        launch = None
        if observation is not None:
            provenance, launch = observation
            self.external_specs.append(provenance)
        if not launch or not self.pause_enabled.is_set():
            return await super().start(spec)
        original_sink = spec.log_sink
        holder: dict[str, int] = {}

        def sink(line) -> None:
            if (
                line.source == "stdout"
                and (
                    line.text.lstrip().startswith("{")
                    # ProcessManager intentionally truncates an oversized
                    # single-line yt-dlp JSON result. With --dump-single-json
                    # and no stdout diagnostics, that marker is still the
                    # real result boundary and must be pausable.
                    or line.text.startswith("[oversized log line omitted]")
                )
                and not self._paused.is_set()
                and holder.get("pid")
            ):
                try:
                    psutil.Process(holder["pid"]).suspend()
                    self.paused_pid = holder["pid"]
                    self._paused.set()
                    self.json_seen.set()
                except (psutil.Error, OSError):
                    pass
            if original_sink:
                original_sink(line)

        handle = await super().start(replace(spec, log_sink=sink))
        holder["pid"] = handle.pid
        return handle


def require_ytdlp_task_launch(
    provenance: list[dict[str, Any]], expected_version: str, phase: str
) -> list[dict[str, Any]]:
    """Require the actual task, not a staging health check, used the owned wheel runtime."""
    require(provenance, f"{phase} did not launch a yt-dlp process")
    require(
        all(item.get("semanticMatch") for item in provenance),
        f"{phase} included an invalid optional-runtime launch",
    )
    task_launches = [item for item in provenance if item.get("purpose") == "task"]
    require(task_launches, f"{phase} did not launch a yt-dlp task process")
    require(
        all(
            item.get("launchScope") == "installed-version"
            and item.get("version") == expected_version
            and item.get("launcherPath") == "runtime/python.exe"
            and item.get("module") == "yt_dlp"
            and item.get("interpreterFlagsExact")
            and item.get("cwd") == "runtime"
            and not item.get("inheritEnv")
            for item in task_launches
        ),
        f"{phase} did not use the installed isolated Python wheel launcher",
    )
    return task_launches


def forbidden_python_environment_key(name: str) -> bool:
    normalized = name.upper()
    return (
        normalized in {"MEDIACRAWLER_API_TOKEN", "VIRTUAL_ENV"}
        or normalized.startswith(("PYTHON", "PYLAUNCHER_", "CONDA", "UV_", "PIP_"))
    )


def build_service(
    app_data: Path,
    packages: tuple[TrustedEnginePackage, ...],
    manager: PauseAfterJsonProcessManager,
    *,
    use_packaged_crawler: bool,
    crawler_work_root: Path | None,
) -> TaskService:
    product_root = Path(__file__).resolve().parents[1]
    os.environ["MEDIACRAWLER_DATA_ROOT"] = str(app_data)
    os.environ["MEDIACRAWLER_RESULTS_ROOT"] = str(app_data / "results")
    if use_packaged_crawler:
        sidecar_root = product_root / "dist" / "backend"
        engine_root = sidecar_root / "engine"
        crawler_executable = sidecar_root / "backend.exe"
        required = (crawler_executable, engine_root / "runtime-manifest.json", engine_root / "libs" / "stealth.min.js")
        require(all(path.is_file() for path in required), "packaged crawler sidecar is incomplete")
        os.environ["MEDIACRAWLER_RUNTIME_MODE"] = "packaged"
        os.environ["MEDIACRAWLER_ENGINE_ROOT"] = str(engine_root)
        os.environ["MEDIACRAWLER_CRAWLER_EXECUTABLE"] = str(crawler_executable)
        require(crawler_work_root is not None, "interactive overlap profile root is unavailable")
        os.environ["MEDIACRAWLER_CRAWLER_WORK_ROOT"] = str(crawler_work_root)
    else:
        # Make the ordinary lifecycle suite deterministic even if the caller
        # has desktop runtime variables in its environment.
        os.environ.pop("MEDIACRAWLER_RUNTIME_MODE", None)
        os.environ["MEDIACRAWLER_ENGINE_ROOT"] = str(product_root.parent / "MediaCrawler-main")
        os.environ.pop("MEDIACRAWLER_CRAWLER_EXECUTABLE", None)
        os.environ.pop("MEDIACRAWLER_CRAWLER_WORK_ROOT", None)
    (app_data / "results").mkdir(parents=True, exist_ok=True)
    repository = SQLiteTaskRepository(app_data / "app.db")
    resolver = RuntimeResolver(product_root)
    gateway = CrawlerGateway(manager, resolver)
    engine = MediaCrawlerCliEngine(gateway)
    registry = EngineRegistry((MediaCrawlerAdapter(gateway, engine),), state_path=repository.path)
    lifecycle = EngineLifecycleService(registry, repository.path, lambda: app_data, manager, packages)
    result_service = ResultService(
        SQLiteResultRepository(repository.path),
        repository,
        resolver.engine_root,
        app_data,
        result_root=resolver.result_root,
    )
    service = TaskService(repository, engine, app_data, result_service=result_service, registry=registry)
    lifecycle.bind_task_service(service)
    lifecycle.restore()
    service.engine_lifecycle = lifecycle
    return service


class Backend:
    def __init__(
        self,
        app_data: Path,
        packages: tuple[TrustedEnginePackage, ...],
        manager: PauseAfterJsonProcessManager,
        token: str,
        *,
        use_packaged_crawler: bool,
        crawler_work_root: Path | None,
    ) -> None:
        self.app_data = app_data
        self.manager = manager
        self.service = build_service(
            app_data,
            packages,
            manager,
            use_packaged_crawler=use_packaged_crawler,
            crawler_work_root=crawler_work_root,
        )
        self.port = free_port()
        self.server = uvicorn.Server(
            uvicorn.Config(
                create_app(self.service, token),
                host="127.0.0.1",
                port=self.port,
                log_level="error",
                access_log=False,
            )
        )
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.client = httpx.Client(
            base_url=f"http://127.0.0.1:{self.port}", timeout=150, trust_env=False
        )

    def start(self) -> None:
        self.thread.start()
        for _ in range(150):
            try:
                if self.client.get("/api/health").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        raise E2EFailure("backend did not become ready")

    def close(self) -> None:
        self.server.should_exit = True
        self.thread.join(20)
        self.client.close()
        if self.thread.is_alive():
            raise E2EFailure("backend did not stop")


def task_payload(allowed: list[str]) -> dict[str, Any]:
    return {
        "platform": "bili",
        "crawlerType": "detail",
        "input": TARGET,
        "loginType": "qrcode",
        "maxItems": 1,
        "comments": False,
        "subComments": False,
        "saveOption": "jsonl",
        "headless": True,
        "browserMode": "managed",
        "proxyMode": "none",
        "proxyUrl": "",
        "cookies": "",
        "allowedEngineIds": allowed,
    }


def wait_task(client: httpx.Client, headers: dict[str, str], task_id: str, timeout: float = 120) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}", headers=headers)
        require(response.status_code == 200, "task lookup failed")
        value = response.json()
        if value["status"] in TERMINAL:
            return value
        time.sleep(0.2)
    raise E2EFailure(f"task {task_id} did not become terminal")


def wait_task_or_login(
    client: httpx.Client, headers: dict[str, str], task_id: str, timeout: float = 180
) -> dict:
    """Give a visible QR flow time to finish, then report its true last state."""
    deadline = time.monotonic() + timeout
    latest: dict | None = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}", headers=headers)
        require(response.status_code == 200, "task lookup failed")
        latest = response.json()
        if latest["status"] in TERMINAL:
            return latest
        time.sleep(0.2)
    require(latest is not None, "task lookup produced no state")
    return latest


def wait_result(client: httpx.Client, headers: dict[str, str], task_id: str, timeout: float = 30) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}/results", headers=headers)
        if response.status_code == 200:
            return response.json()
        time.sleep(0.2)
    raise E2EFailure(f"task {task_id} result was not indexed")


def first_result_record(
    client: httpx.Client, headers: dict[str, str], task_id: str, result: dict
) -> dict[str, Any]:
    datasets = [
        dataset for dataset in result.get("datasets") or []
        if dataset.get("type") == "contents" and dataset.get("recordCount", 0) >= 1
    ]
    require(datasets, "result did not expose a dataset")
    records = client.get(
        f"/api/tasks/{task_id}/results/{datasets[0]['id']}/records?limit=1", headers=headers
    )
    require(records.status_code == 200, "result record lookup failed")
    items = records.json().get("items") or []
    require(items and isinstance(items[0].get("normalized"), dict), "result did not expose normalized data")
    return items[0]


def first_normalized_record(
    client: httpx.Client, headers: dict[str, str], task_id: str, result: dict
) -> dict[str, Any]:
    return first_result_record(client, headers, task_id, result)["normalized"]


def title_fingerprint(record: dict[str, Any]) -> str:
    title = " ".join(str(record.get("title") or "").split())
    require(title, "result did not expose a title")
    return hashlib.sha256(title.encode("utf-8")).hexdigest()


def ytdlp_archive_aid(record: dict[str, Any]) -> str:
    """Return yt-dlp's numeric Bilibili aid for the requested BVID result."""
    raw = record.get("raw")
    source = raw.get("source") if isinstance(raw, dict) else record.get("source")
    archive_ids = source.get("_old_archive_ids") if isinstance(source, dict) else None
    require(isinstance(archive_ids, list), "yt-dlp did not expose a Bilibili archive ID")
    for value in archive_ids:
        match = re.fullmatch(r"bilibili\s+(\d+)(?:_part\d+)?", str(value), flags=re.IGNORECASE)
        if match:
            return match.group(1)
    raise E2EFailure("yt-dlp did not expose the numeric Bilibili aid")


_OVERLAP_PROFILE_PREFIX = "mediacrawler-n07-profile-"


def remove_tree_without_reparse(root: Path, directory: Path) -> None:
    """Remove a private temporary tree without descending into a reparse point."""
    try:
        safe_directory = assert_contained_without_reparse(root, directory)
        if is_reparse_point(safe_directory):
            raise PathSafetyError("path contains a reparse point")
        entries = list(os.scandir(safe_directory))
    except PathSafetyError as exc:
        raise E2EFailure("overlap browser tree contains an unsafe reparse point") from exc
    except OSError as exc:
        raise E2EFailure("overlap browser tree could not be inspected safely") from exc
    for entry in entries:
        child = Path(entry.path)
        try:
            safe_child = assert_contained_without_reparse(root, child)
            if is_reparse_point(safe_child):
                raise PathSafetyError("path contains a reparse point")
            if entry.is_dir(follow_symlinks=False):
                remove_tree_without_reparse(root, safe_child)
            else:
                assert_contained_without_reparse(root, safe_child).unlink()
        except PathSafetyError as exc:
            raise E2EFailure("overlap browser tree contains an unsafe reparse point") from exc
        except OSError as exc:
            raise E2EFailure("overlap browser tree could not be removed safely") from exc
    try:
        assert_contained_without_reparse(root, safe_directory).rmdir()
    except PathSafetyError as exc:
        raise E2EFailure("overlap browser tree contains an unsafe reparse point") from exc
    except OSError as exc:
        raise E2EFailure("overlap browser tree could not be removed safely") from exc


def remove_overlap_profile(profile_root: Path) -> bool:
    """Delete only the generated, temporary E2E browser root after shutdown."""
    if not profile_root.name.startswith(_OVERLAP_PROFILE_PREFIX):
        raise E2EFailure("overlap browser root is not an E2E-owned temporary directory")
    try:
        safe_root = assert_contained_without_reparse(profile_root.parent, profile_root)
    except PathSafetyError as exc:
        raise E2EFailure("overlap browser root is unsafe to remove") from exc
    if not safe_root.exists():
        return True
    if not safe_root.is_dir():
        raise E2EFailure("overlap browser root is not a directory")
    remove_tree_without_reparse(safe_root, safe_root)
    return not safe_root.exists()


def revision() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True, cwd=Path(__file__).resolve().parents[1]
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def worktree_state() -> str:
    try:
        status = subprocess.check_output(
            ["git", "status", "--porcelain=v1"],
            text=True,
            cwd=Path(__file__).resolve().parents[1],
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return "dirty" if status.strip() else "clean"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-root", type=Path)
    parser.add_argument(
        "--media-crawler-overlap",
        action="store_true",
        help=(
            "Run the same public Bilibili detail through the packaged MediaCrawler sidecar in a "
            "fresh, visible managed browser profile. A human must complete any QR login."
        ),
    )
    parser.add_argument(
        "--overlap-timeout-seconds",
        type=int,
        default=300,
        help="How long the interactive MediaCrawler overlap may wait before it is stopped (default: 300).",
    )
    args = parser.parse_args()
    if args.overlap_timeout_seconds < 30:
        parser.error("--overlap-timeout-seconds must be at least 30")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    project_root = Path(__file__).resolve().parents[1]
    artifact_root = args.artifact_root or project_root / "data" / "n07-e2e" / stamp
    artifact_root.mkdir(parents=True, exist_ok=False)
    app_data = artifact_root / "app-data"
    token = secrets.token_urlsafe(32)
    headers = {"Authorization": f"Bearer {token}"}
    evidence: dict[str, Any] = {
        "phase": "N07",
        "artifactSchema": 3,
        "startedAt": datetime.now(timezone.utc).isoformat(),
        "commit": revision(),
        "worktreeState": worktree_state(),
        "command": [
            "uv", "run", "python", "scripts/n07_e2e.py",
            *(["--media-crawler-overlap"] if args.media_crawler_overlap else []),
            *(
                ["--overlap-timeout-seconds", str(args.overlap_timeout_seconds)]
                if args.media_crawler_overlap else []
            ),
        ],
        "platform": {"system": platform.system(), "machine": platform.machine()},
        "target": "bili:BV13x41117TL",
        "catalogPins": [catalog_pin_provenance(package) for package in YT_DLP_PACKAGES],
        "timeline": [],
        "checks": {},
        "manualRequired": ([] if args.media_crawler_overlap else [
            "Run `uv run python scripts/n07_e2e.py --media-crawler-overlap` and complete the QR login in its fresh, ephemeral packaged-sidecar profile. It is outside the artifact and is removed after backend shutdown."
        ]),
        "realOverlapPass": False,
        "realOverlapAttempted": args.media_crawler_overlap,
        "releaseEligible": False,
        "controlledProcessManagerHarness": True,
    }
    backend: Backend | None = None
    overlap: dict[str, Any] | None = None
    overlap_work_root: Path | None = None
    return_code = 1

    def call(method: str, path: str, *, authenticated: bool = True, **kwargs) -> httpx.Response:
        assert backend is not None
        response = backend.client.request(method, path, headers=headers if authenticated else None, **kwargs)
        error_code = None
        try:
            payload = response.json()
            if isinstance(payload, dict):
                error_code = (payload.get("error") or {}).get("code")
        except ValueError:
            pass
        evidence["timeline"].append({
            "method": method,
            "path": path,
            "status": response.status_code,
            "errorCode": error_code,
        })
        return response

    try:
        if args.media_crawler_overlap:
            overlap_work_root = Path(tempfile.mkdtemp(prefix=_OVERLAP_PROFILE_PREFIX))
        first_manager = PauseAfterJsonProcessManager(app_data / "engines")
        backend = Backend(
            app_data, (YT_DLP_PACKAGES[0],), first_manager, token,
            use_packaged_crawler=args.media_crawler_overlap,
            crawler_work_root=overlap_work_root,
        )
        backend.start()

        require(call("GET", "/api/engines", authenticated=False).status_code == 401, "engine list lacks auth")
        require(
            call("POST", "/api/engines/yt-dlp/install", authenticated=False, json={}).status_code == 401,
            "engine install lacks auth",
        )
        initial = call("GET", "/api/engines")
        require(initial.status_code == 200, "initial engine list failed")
        initial_ytdlp = next(item for item in initial.json() if item["engineId"] == "yt-dlp")
        require(
            initial_ytdlp["installationStatus"] == "not_installed" and not initial_ytdlp["enabled"],
            "optional engine initial state is not conservative",
        )
        rejected_body = call(
            "POST", "/api/engines/yt-dlp/install", json={"downloadUrl": "https://invalid"}
        )
        require(
            rejected_body.status_code in {400, 422},
            "lifecycle accepted arbitrary download input",
        )
        require(
            next(item for item in call("GET", "/api/engines").json() if item["engineId"] == "yt-dlp")[
                "installationStatus"
            ] == "not_installed",
            "rejected lifecycle input changed engine state",
        )
        require(
            call("POST", "/api/engines/not-in-catalog/install", json={}).status_code == 404,
            "unknown engine did not fail safely",
        )

        installed = call("POST", "/api/engines/yt-dlp/install", json={})
        require(installed.status_code == 200, "trusted old-version install failed")
        installed_value = installed.json()
        require(
            installed_value["installedVersion"] == YT_DLP_PACKAGES[0].version
            and installed_value["health"] == "healthy"
            and not installed_value["enabled"],
            "install state was not healthy and disabled",
        )
        installed_root = app_data / "engines" / "yt-dlp" / YT_DLP_PACKAGES[0].version
        provenance = installed_runtime_provenance(installed_root, YT_DLP_PACKAGES[0])
        evidence["checks"]["trustedInstall"] = {
            "version": YT_DLP_PACKAGES[0].version,
            "root": relative(installed_root, artifact_root),
            "provenance": provenance,
        }
        require(
            call("POST", "/api/tasks", json=task_payload(["yt-dlp"])).status_code == 409,
            "disabled optional engine was selected or silently fell back",
        )
        require(call("POST", "/api/engines/yt-dlp/enable", json={}).status_code == 200, "enable failed")
        created = call("POST", "/api/tasks", json=task_payload(["yt-dlp"]))
        require(created.status_code == 200, "yt-dlp task creation failed")
        old_task_id = created.json()["id"]
        require(created.json()["engineVersion"] == YT_DLP_PACKAGES[0].version, "old task version was not frozen")
        first_task_process_start = len(first_manager.external_specs)
        require(call("POST", f"/api/tasks/{old_task_id}/start").status_code == 200, "yt-dlp task start failed")
        old_task = wait_task(backend.client, headers, old_task_id)
        require(old_task["status"] == "completed", f"real yt-dlp detail failed: {old_task.get('errorCode')}")
        first_task_processes = first_manager.external_specs[first_task_process_start:]
        evidence["checks"]["initialYtDlpProcessLaunch"] = {
            "expectedVersion": YT_DLP_PACKAGES[0].version,
            "processProvenance": first_task_processes,
        }
        require_ytdlp_task_launch(
            first_task_processes, YT_DLP_PACKAGES[0].version, "initial yt-dlp detail"
        )
        old_result = wait_result(backend.client, headers, old_task_id)
        require(old_result["status"] == "available" and old_result["recordCount"] >= 1, "yt-dlp result was not available")
        stored_result = backend.service.result_service.get_task_result(old_task_id)
        require(stored_result.files, "result repository lost yt-dlp file")
        result_path = stored_result.files[0].path
        require(
            result_path.is_relative_to(backend.service.data_root / "tasks"),
            "optional output escaped task root",
        )
        require(not result_path.is_relative_to(app_data / "results"), "optional output used global MediaCrawler root")
        stored_text = result_path.read_text(encoding="utf-8")
        require(
            not re.search(
                r"(?i)(?:upsig|buvid(?:3|4|_fp(?:_plain)?)?|b_lsid|b_nut)=(?!\*{3}(?:[&#\"\s]|$))",
                stored_text,
            ),
            "optional output retained a sensitive Bilibili URL value",
        )
        require(not (result_path.parent / "work").exists(), "optional runtime work remained in evidence")
        evidence["checks"]["realYtDlpDetail"] = {
            "taskId": old_task_id,
            "engineId": old_task["engineId"],
            "taskStatus": old_task["status"],
            "engineVersion": old_task["engineVersion"],
            "resultStatus": old_result["status"],
            "recordCount": old_result["recordCount"],
            "output": relative(result_path, artifact_root),
            "outputSha256": digest(result_path),
            "sensitiveSourceQueriesRedacted": True,
            "processProvenance": first_task_processes,
        }
        if args.media_crawler_overlap:
            require(overlap_work_root is not None, "temporary overlap browser root was not created")
            profile_root = overlap_work_root
            profile = profile_root / "browser_data" / "cdp_bili_user_data_dir"
            try:
                profile_root = assert_contained_without_reparse(profile_root.parent, profile_root)
            except PathSafetyError as exc:
                raise E2EFailure("temporary overlap browser root is unsafe") from exc
            profile_outside_artifact = not profile_root.resolve().is_relative_to(artifact_root.resolve())
            require(profile_outside_artifact, "overlap browser profile must stay outside the artifact")
            overlap = {
                "profileStorage": "ephemeral-system-temp",
                "profileOutsideArtifact": profile_outside_artifact,
                "profileWasFresh": not profile.exists(),
                "packagedSidecar": "dist/backend/backend.exe",
                "ytDlpTaskId": old_task_id,
                "ytDlpEngineId": old_task["engineId"],
                "ytDlpEngineVersion": old_task["engineVersion"],
                "ytDlpResultStatus": old_result["status"],
                "targetContentId": "BV13x41117TL",
                "platform": "bili",
                "operation": "detail",
            }
            overlap_task_id: str | None = None
            try:
                require(overlap["profileWasFresh"], "fresh MediaCrawler profile already existed")
                overlap_created = call("POST", "/api/tasks", json={
                    **task_payload(["mediacrawler"]),
                    "headless": False,
                })
                overlap["createStatus"] = overlap_created.status_code
                require(overlap_created.status_code == 200, "MediaCrawler overlap task creation failed")
                overlap_task_id = overlap_created.json()["id"]
                overlap["mediaCrawlerTaskId"] = overlap_task_id
                started = call("POST", f"/api/tasks/{overlap_task_id}/start")
                overlap["startStatus"] = started.status_code
                require(started.status_code == 200, "MediaCrawler overlap task start failed")
                overlap_task = wait_task_or_login(
                    backend.client, headers, overlap_task_id, args.overlap_timeout_seconds
                )
                overlap.update({
                    "mediaCrawlerEngineId": overlap_task["engineId"],
                    "mediaCrawlerTaskStatus": overlap_task["status"],
                    "mediaCrawlerErrorCode": overlap_task.get("errorCode"),
                    "mediaCrawlerEngineVersion": overlap_task.get("engineVersion"),
                })
                require(
                    overlap_task["status"] == "completed",
                    "MediaCrawler overlap requires a completed authorized public-detail run; "
                    f"observed {overlap_task['status']} ({overlap_task.get('errorCode')})",
                )
                require(old_task["engineId"] == "yt-dlp", "yt-dlp task attribution was incorrect")
                require(overlap_task["engineId"] == "mediacrawler", "MediaCrawler task attribution was incorrect")
                overlap_result = wait_result(backend.client, headers, overlap_task_id)
                require(
                    overlap_result["status"] == "available" and overlap_result["recordCount"] >= 1,
                    "MediaCrawler overlap result was not available",
                )
                ytdlp_page = first_result_record(backend.client, headers, old_task_id, old_result)
                ytdlp_record = ytdlp_page["normalized"]
                crawler_record = first_normalized_record(backend.client, headers, overlap_task_id, overlap_result)
                require(ytdlp_record.get("id") == "BV13x41117TL", "yt-dlp did not return the requested BVID")
                expected_aid = ytdlp_archive_aid(ytdlp_page)
                require(
                    str(crawler_record.get("id") or "") == expected_aid,
                    "MediaCrawler result was not the numeric Bilibili aid bound to the requested BVID",
                )
                ytdlp_title = title_fingerprint(ytdlp_record)
                crawler_title = title_fingerprint(crawler_record)
                require(ytdlp_title == crawler_title, "engine results did not identify the same Bilibili title")
                overlap.update({
                    "mediaCrawlerResultStatus": overlap_result["status"],
                    "mediaCrawlerRecordCount": overlap_result["recordCount"],
                    "mediaCrawlerResultId": str(crawler_record["id"]),
                    "ytDlpArchiveAid": expected_aid,
                    "titleSha256": ytdlp_title,
                })
                evidence["realOverlapPass"] = True
            except (E2EFailure, httpx.HTTPError) as exc:
                overlap["failure"] = str(exc)
            finally:
                overlap["profileCreated"] = profile.exists()
                overlap["profileCleanupDeferredUntilBackendShutdown"] = True
                if overlap_task_id:
                    try:
                        current = call("GET", f"/api/tasks/{overlap_task_id}")
                        if current.status_code == 200:
                            overlap["taskStatusBeforeCleanup"] = current.json()["status"]
                        if current.status_code == 200 and current.json()["status"] not in TERMINAL:
                            stopped_overlap = call("POST", f"/api/tasks/{overlap_task_id}/stop")
                            overlap["stopStatus"] = stopped_overlap.status_code
                            if stopped_overlap.status_code == 200:
                                final_overlap = wait_task(backend.client, headers, overlap_task_id, timeout=30)
                                overlap["stoppedTaskStatus"] = final_overlap["status"]
                    except (E2EFailure, httpx.HTTPError) as exc:
                        overlap["cleanupFailure"] = str(exc)
            if not evidence["realOverlapPass"]:
                evidence["manualRequired"].append(
                    "MediaCrawler did not complete the authorized same-target overlap; retry the packaged-sidecar flow after QR authorization."
                )
            evidence["checks"]["realEngineOverlap"] = overlap
        backend.close()
        backend = None

        # This remains a real yt-dlp download, but uses an intentionally wrong
        # in-memory pin to deterministically exercise hash-failure rollback.
        bad_update = replace(
            YT_DLP_PACKAGES[1],
            wheel=replace(YT_DLP_PACKAGES[1].wheel, sha256="0" * 64),
        )
        second_manager = PauseAfterJsonProcessManager(app_data / "engines")
        backend = Backend(
            app_data, (YT_DLP_PACKAGES[0], bad_update), second_manager, token,
            use_packaged_crawler=args.media_crawler_overlap,
            crawler_work_root=overlap_work_root,
        )
        backend.start()
        restored = call("GET", "/api/engines")
        restored_ytdlp = next(item for item in restored.json() if item["engineId"] == "yt-dlp")
        require(
            restored_ytdlp["installedVersion"] == YT_DLP_PACKAGES[0].version
            and restored_ytdlp["health"] == "healthy",
            "restart did not reconstruct the verified old engine",
        )

        failed_update = call("POST", "/api/engines/yt-dlp/update", json={})
        failed_update_body = failed_update.json()
        require(
            failed_update.status_code == 502
            and failed_update_body.get("error", {}).get("code") == "ENGINE_INTEGRITY_FAILED",
            "hash-pinned update did not fail integrity verification",
        )
        after_failed_update = call("GET", "/api/engines").json()
        after_failed_ytdlp = next(item for item in after_failed_update if item["engineId"] == "yt-dlp")
        require(
            after_failed_ytdlp["installedVersion"] == YT_DLP_PACKAGES[0].version
            and after_failed_ytdlp["installationStatus"] == "installed",
            "failed update replaced the working engine",
        )
        backend.close()
        backend = None

        second_manager = PauseAfterJsonProcessManager(app_data / "engines")
        backend = Backend(
            app_data, YT_DLP_PACKAGES, second_manager, token,
            use_packaged_crawler=args.media_crawler_overlap,
            crawler_work_root=overlap_work_root,
        )
        backend.start()
        recovered = call("GET", "/api/engines")
        recovered_ytdlp = next(item for item in recovered.json() if item["engineId"] == "yt-dlp")
        require(
            recovered_ytdlp["installedVersion"] == YT_DLP_PACKAGES[0].version
            and recovered_ytdlp["health"] == "healthy",
            "failed update did not restart with the verified old engine",
        )
        updated = call("POST", "/api/engines/yt-dlp/update", json={})
        require(updated.status_code == 200, "trusted update failed")
        require(updated.json()["installedVersion"] == YT_DLP_PACKAGES[1].version, "update did not select the pinned release")
        updated_root = app_data / "engines" / "yt-dlp" / YT_DLP_PACKAGES[1].version
        updated_provenance = installed_runtime_provenance(updated_root, YT_DLP_PACKAGES[1])
        old_after_update = call("GET", f"/api/tasks/{old_task_id}").json()
        require(old_after_update["engineVersion"] == YT_DLP_PACKAGES[0].version, "update rewrote task provenance")
        evidence["checks"]["updateRollbackAndProvenance"] = {
            "failedUpdateStatus": failed_update.status_code,
            "failedUpdateErrorCode": failed_update_body["error"]["code"],
            "forcedFailure": "sha256_mismatch",
            "currentVersion": updated.json()["installedVersion"],
            "currentProvenance": updated_provenance,
            "oldTaskVersion": old_after_update["engineVersion"],
        }

        second_manager.prepare_pause()
        cancelled_created = call("POST", "/api/tasks", json=task_payload(["yt-dlp"]))
        require(cancelled_created.status_code == 200, "controlled cancellation task creation failed")
        cancel_task_id = cancelled_created.json()["id"]
        cancellation_process_start = len(second_manager.external_specs)
        require(call("POST", f"/api/tasks/{cancel_task_id}/start").status_code == 200, "controlled task start failed")
        require(second_manager.json_seen.wait(120), "real yt-dlp result was not observed for cancellation")
        cancellation_processes = second_manager.external_specs[cancellation_process_start:]
        evidence["checks"]["updatedYtDlpProcessLaunch"] = {
            "expectedVersion": YT_DLP_PACKAGES[1].version,
            "processProvenance": cancellation_processes,
        }
        require_ytdlp_task_launch(
            cancellation_processes, YT_DLP_PACKAGES[1].version, "updated yt-dlp cancellation"
        )
        require(
            call("POST", "/api/engines/yt-dlp/update", json={}).status_code == 409,
            "update was allowed during a pinned nonterminal task",
        )
        require(
            call("POST", "/api/engines/yt-dlp/uninstall", json={}).status_code == 409,
            "uninstall was allowed during a pinned nonterminal task",
        )
        stopped = call("POST", f"/api/tasks/{cancel_task_id}/stop")
        require(stopped.status_code == 200 and stopped.json()["status"] == "cancelled", "stop was not truthful")
        require(
            second_manager.paused_pid is not None and not psutil.pid_exists(second_manager.paused_pid),
            "cancelled optional-engine process remained alive",
        )
        cancelled = wait_task(backend.client, headers, cancel_task_id)
        require(cancelled["status"] == "cancelled", "cancelled task was rewritten")
        partial = wait_result(backend.client, headers, cancel_task_id)
        require(partial["status"] == "partial" and partial["recordCount"] >= 1, "cancelled metadata was not partial")
        second_manager.disable_pause()
        require(
            second_manager.external_specs
            and all(
                item["semanticMatch"]
                and not item["inheritEnv"]
                and not any(forbidden_python_environment_key(key) for key in item["environmentKeys"])
                for item in second_manager.external_specs
            ),
            "optional process inherited backend or developer Python environment",
        )
        required_hardening_flags = set(_YT_DLP_HARDENING_FLAGS)
        require(
            second_manager.external_specs
            and all(
                required_hardening_flags.issubset(item["hardeningFlags"])
                for item in second_manager.external_specs
            ),
            "optional engine execution or staging health check allowed config or plugin discovery",
        )
        evidence["checks"]["controlledCancellationPartial"] = {
            "taskStatus": cancelled["status"],
            "taskId": cancel_task_id,
            "resultStatus": partial["status"],
            "recordCount": partial["recordCount"],
            "pausedPidExited": True,
            "processProvenance": cancellation_processes,
        }

        require(call("POST", "/api/engines/yt-dlp/disable", json={}).status_code == 200, "disable failed")
        require(
            call("POST", "/api/tasks", json=task_payload(["yt-dlp"])).status_code == 409,
            "disabled engine was selected after enable-state change",
        )
        require(call("POST", "/api/engines/yt-dlp/enable", json={}).status_code == 200, "re-enable failed")
        removed = call("POST", "/api/engines/yt-dlp/uninstall", json={})
        require(removed.status_code == 200 and removed.json()["installationStatus"] == "not_installed", "uninstall failed")
        for package in YT_DLP_PACKAGES:
            require(
                not (app_data / "engines" / package.engine_id / package.version).exists(),
                "uninstall left a catalog-owned engine version behind",
            )
        require(wait_result(backend.client, headers, old_task_id)["recordCount"] >= 1, "uninstall removed historical results")
        core_task = call("POST", "/api/tasks", json=task_payload(["mediacrawler"]))
        require(core_task.status_code == 200, "core engine stopped working after optional uninstall")
        require(
            call("POST", f"/api/tasks/{core_task.json()['id']}/stop").status_code == 200,
            "core pending task could not be cancelled after optional uninstall",
        )
        evidence["checks"]["uninstallAndCoreIsolation"] = {
            "installationStatus": removed.json()["installationStatus"],
            "removedVersions": [package.version for package in YT_DLP_PACKAGES],
            "historicalRecords": wait_result(backend.client, headers, old_task_id)["recordCount"],
            "coreTaskStatus": "cancelled",
        }
        evidence["automatedPass"] = True
    except Exception as exc:
        evidence["automatedPass"] = False
        evidence["failure"] = str(exc)
        if args.media_crawler_overlap and not evidence["realOverlapPass"] and not evidence["manualRequired"]:
            evidence["manualRequired"].append(
                "MediaCrawler did not complete the authorized same-target overlap run; inspect the redacted task log and retry after QR authorization."
            )
        return_code = 1
    else:
        return_code = 0 if not args.media_crawler_overlap or evidence["realOverlapPass"] else 1
    finally:
        backend_shutdown = True
        if backend is not None:
            try:
                backend.close()
            except Exception as exc:
                evidence.setdefault("shutdownFailure", str(exc))
                backend_shutdown = False
                return_code = 1
        if overlap_work_root is not None:
            cleanup: dict[str, Any] = {
                "storage": "ephemeral-system-temp",
                "attemptedAfterBackendShutdown": backend_shutdown,
            }
            try:
                require(backend_shutdown, "backend shutdown did not complete; profile was retained")
                removed = remove_overlap_profile(overlap_work_root)
                require(removed, "temporary overlap browser profile was not removed")
                cleanup["removed"] = True
                if overlap is not None:
                    overlap["profileRemoved"] = True
            except (E2EFailure, OSError, PathSafetyError) as exc:
                cleanup["removed"] = False
                cleanup["failure"] = str(exc)
                if overlap is not None:
                    overlap["profileRemoved"] = False
                    overlap["profileRemovalFailure"] = str(exc)
                evidence["realOverlapPass"] = False
                return_code = 1
            evidence["overlapProfileCleanup"] = cleanup
        if args.media_crawler_overlap and not evidence["realOverlapPass"] and not evidence["manualRequired"]:
            evidence["manualRequired"].append(
                "MediaCrawler did not complete a cleaned-up, authorized same-target overlap run; retry after QR authorization."
            )
        evidence["finishedAt"] = datetime.now(timezone.utc).isoformat()
        evidence["artifactRoot"] = relative(artifact_root, project_root)
        inspection = inspect_evidence_secrets(artifact_root, evidence)
        evidence["secretSafetyInspection"] = inspection
        if not inspection["passed"]:
            evidence["automatedPass"] = False
            evidence["realOverlapPass"] = False
            evidence.setdefault("failure", "secret-safety inspection found unsafe evidence")
            return_code = 1
        (artifact_root / "artifact.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(artifact_root / "artifact.json")
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
