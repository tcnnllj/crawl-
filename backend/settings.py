from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from uuid import uuid4
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .contract import CrawlerRequest, redact_text, validate_proxy_url
from .path_safety import PathSafetyError, assert_contained_without_reparse
from .platforms import get_platform_adapter, list_platforms
from .runtime import RuntimeResolver
from .task_service import TaskService


class SettingsError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class _SettingsModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class GeneralSettings(_SettingsModel):
    language: Literal["zh-CN"] = "zh-CN"
    theme: Literal["light", "dark", "system"] = "light"
    start_behavior: Literal["dashboard", "new", "tasks"] = Field("dashboard", alias="startBehavior")


class BrowserSettings(_SettingsModel):
    mode: Literal["managed", "existing"] = "managed"


class DataSettings(_SettingsModel):
    data_directory: str = Field(alias="dataDirectory", min_length=1, max_length=1024)
    results_directory: str = Field(alias="resultsDirectory", min_length=1, max_length=1024)


class ProxySettings(_SettingsModel):
    mode: Literal["none", "system", "manual"] = "none"
    url: str = Field("", max_length=2048)

    @model_validator(mode="after")
    def validate_url(self):
        self.url = self.url.strip()
        if self.mode == "manual":
            self.url = validate_proxy_url(self.url)
        elif self.url:
            raise ValueError("proxy URL is only allowed in manual mode")
        return self


class AdvancedSettings(_SettingsModel):
    default_max_items: int = Field(3, ge=1, le=10_000, alias="defaultMaxItems")
    comments_default: bool = Field(False, alias="commentsDefault")
    debug_log_level: Literal["error", "warning", "info", "debug"] = Field("info", alias="debugLogLevel")


class SettingsUpdate(_SettingsModel):
    general: GeneralSettings
    browser: BrowserSettings
    data: DataSettings
    proxy: ProxySettings
    advanced: AdvancedSettings


class SettingsService:
    PRODUCT_ID = "mediacrawler-desktop"
    OWNED_DIRECTORY = "MediaCrawlerDesktop"
    OWNER_MARKER = ".mediacrawler-owner.json"

    def __init__(
        self,
        database: Path,
        task_service: TaskService,
        accounts,
        resolver: RuntimeResolver | None = None,
        backend_port: int | None = None,
    ):
        self.database = Path(database).resolve()
        self.task_service = task_service
        self.accounts = accounts
        self.resolver = resolver or RuntimeResolver()
        self.backend_port = backend_port or int(os.environ.get("MEDIACRAWLER_API_PORT", "8765"))
        self._initial_data_root = task_service.data_root.resolve()
        self._initial_results_root = (
            task_service.result_service.result_root
            if task_service.result_service
            else self.resolver.result_root
        ).resolve()
        self._data_roots = {self._initial_data_root}
        self._result_roots = {self._initial_results_root}
        self._trusted_data_roots: set[Path] = set()
        self._trusted_result_roots: set[Path] = set()
        self._lock = threading.Lock()
        with self._connect() as connection:
            for row in connection.execute("SELECT kind, path, trusted FROM storage_roots"):
                try:
                    root = Path(row["path"]).resolve()
                except (OSError, ValueError):
                    continue
                roots = self._data_roots if row["kind"] == "data" else self._result_roots
                roots.add(root)
                if row["trusted"]:
                    try:
                        trusted = self._validate_directory(str(root))
                    except SettingsError:
                        continue
                    trusted_roots = (
                        self._trusted_data_roots
                        if row["kind"] == "data"
                        else self._trusted_result_roots
                    )
                    trusted_roots.add(trusted)
        try:
            self._apply(self.get())
        except SettingsError:
            pass

    def _connect(self):
        connection = sqlite3.connect(self.database, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _default(self) -> SettingsUpdate:
        return SettingsUpdate(
            general=GeneralSettings(),
            browser=BrowserSettings(),
            data=DataSettings(
                data_directory=str(self._initial_data_root),
                results_directory=str(self._initial_results_root),
            ),
            proxy=ProxySettings(),
            advanced=AdvancedSettings(),
        )

    def get(self) -> SettingsUpdate:
        try:
            with self._connect() as connection:
                row = connection.execute("SELECT * FROM application_settings WHERE id = 1").fetchone()
        except sqlite3.Error as exc:
            raise SettingsError("SETTINGS_READ_FAILED", "Settings could not be read.", 500) from exc
        if row is None:
            return self._default()
        try:
            return SettingsUpdate(
                general={
                    "language": row["language"],
                    "theme": row["theme"],
                    "startBehavior": row["start_behavior"],
                },
                browser={"mode": row["browser_mode"]},
                data={
                    "dataDirectory": row["data_directory"],
                    "resultsDirectory": row["results_directory"] or str(self._initial_results_root),
                },
                proxy={"mode": row["proxy_mode"], "url": row["proxy_url"]},
                advanced={
                    "defaultMaxItems": row["default_max_items"],
                    "commentsDefault": bool(row["comments_default"]),
                    "debugLogLevel": row["debug_log_level"],
                },
            )
        except (KeyError, ValueError) as exc:
            raise SettingsError("SETTINGS_INVALID", "Stored settings are invalid.", 500) from exc

    def update(self, settings: SettingsUpdate) -> SettingsUpdate:
        settings.data.data_directory = str(self._validate_directory(settings.data.data_directory))
        settings.data.results_directory = str(self._validate_directory(settings.data.results_directory))
        current = self.get()
        current_results = Path(current.data.results_directory).resolve()
        if (
            Path(settings.data.results_directory) != current_results
            and (
                self.task_service.scheduler.active_task_id
                or self.task_service.repository.get_pending_tasks()
            )
        ):
            raise SettingsError(
                "DATA_BUSY",
                "Cancel non-terminal tasks before changing the crawler result directory.",
                409,
            )
        now = datetime.now(timezone.utc).isoformat()
        values = (
            settings.general.language,
            settings.general.theme,
            settings.general.start_behavior,
            settings.browser.mode,
            settings.data.data_directory,
            settings.data.results_directory,
            settings.proxy.mode,
            settings.proxy.url,
            settings.advanced.default_max_items,
            int(settings.advanced.comments_default),
            settings.advanced.debug_log_level,
            now,
        )
        try:
            with self._lock, self._connect() as connection:
                connection.execute(
                    """INSERT INTO application_settings (
                    id, language, theme, start_behavior, browser_mode, data_directory,
                    results_directory, proxy_mode, proxy_url, default_max_items,
                    comments_default, debug_log_level, updated_at
                    ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                    language=excluded.language, theme=excluded.theme,
                    start_behavior=excluded.start_behavior, browser_mode=excluded.browser_mode,
                    data_directory=excluded.data_directory, results_directory=excluded.results_directory,
                    proxy_mode=excluded.proxy_mode,
                    proxy_url=excluded.proxy_url, default_max_items=excluded.default_max_items,
                    comments_default=excluded.comments_default, debug_log_level=excluded.debug_log_level,
                    updated_at=excluded.updated_at""",
                    values,
                )
        except sqlite3.Error as exc:
            raise SettingsError("SETTINGS_SAVE_FAILED", "Settings could not be saved.", 500) from exc
        self._apply(settings)
        return settings

    def get_default_model_profile_id(self) -> str | None:
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT default_model_profile_id FROM application_settings WHERE id = 1"
                ).fetchone()
        except sqlite3.Error as exc:
            raise SettingsError("SETTINGS_READ_FAILED", "Settings could not be read.", 500) from exc
        return str(row["default_model_profile_id"]) if row and row["default_model_profile_id"] else None

    def set_default_model_profile_id(self, profile_id: str | None) -> None:
        """Persist the one non-secret AI setting alongside existing application settings."""
        default = self._default()
        now = datetime.now(timezone.utc).isoformat()
        values = (
            default.general.language,
            default.general.theme,
            default.general.start_behavior,
            default.browser.mode,
            default.data.data_directory,
            default.data.results_directory,
            default.proxy.mode,
            default.proxy.url,
            default.advanced.default_max_items,
            int(default.advanced.comments_default),
            default.advanced.debug_log_level,
            profile_id,
            now,
        )
        try:
            with self._lock, self._connect() as connection:
                connection.execute(
                    """INSERT INTO application_settings (
                    id, language, theme, start_behavior, browser_mode, data_directory,
                    results_directory, proxy_mode, proxy_url, default_max_items,
                    comments_default, debug_log_level, default_model_profile_id, updated_at
                    ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                    default_model_profile_id=excluded.default_model_profile_id,
                    updated_at=excluded.updated_at""",
                    values,
                )
        except sqlite3.Error as exc:
            raise SettingsError("SETTINGS_SAVE_FAILED", "Settings could not be saved.", 500) from exc

    @staticmethod
    def _validate_directory(value: str) -> Path:
        try:
            path = Path(value).expanduser()
        except (OSError, ValueError) as exc:
            raise SettingsError("DIRECTORY_INVALID", "Data directory is invalid.") from exc
        if ".." in path.parts:
            raise SettingsError("DIRECTORY_INVALID", "Data directory cannot contain path traversal.")
        if not path.is_absolute():
            raise SettingsError("DIRECTORY_INVALID", "Data directory must be an absolute path.")
        if path.parent == path:
            raise SettingsError("DIRECTORY_INVALID", "A filesystem root cannot be used as a data directory.")
        try:
            path = path.resolve()
            home = Path.home().resolve()
        except (OSError, ValueError) as exc:
            raise SettingsError("DIRECTORY_INVALID", "Data directory is invalid.") from exc
        if path.parent == path or path == home:
            raise SettingsError("DIRECTORY_INVALID", "A filesystem root cannot be used as a data directory.")
        product_root = Path(__file__).resolve().parents[1]
        exact_forbidden = {product_root, product_root.parent / "MediaCrawler-main"}
        for name in ("APPDATA", "LOCALAPPDATA"):
            if configured := os.environ.get(name):
                exact_forbidden.add(Path(configured).resolve().parent)
        if configured := os.environ.get("MEDIACRAWLER_ENGINE_ROOT"):
            exact_forbidden.add(Path(configured).resolve())
        if getattr(sys, "frozen", False):
            exact_forbidden.add(Path(sys.executable).resolve().parent)
        system_roots = {
            Path(configured).resolve()
            for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "SYSTEMROOT")
            if (configured := os.environ.get(name))
        }
        if path in exact_forbidden or any(
            path == root or path.is_relative_to(root) for root in system_roots
        ):
            raise SettingsError("DIRECTORY_INVALID", "A protected directory cannot be used as a data directory.")
        if not path.is_dir():
            raise SettingsError("DIRECTORY_NOT_FOUND", "Data directory does not exist.")
        try:
            with tempfile.NamedTemporaryFile(prefix=".mediacrawler-write-", dir=path):
                pass
        except OSError as exc:
            raise SettingsError("DIRECTORY_NOT_WRITABLE", "Data directory is not writable.") from exc
        return path

    def _apply(self, settings: SettingsUpdate) -> None:
        try:
            data_parent = self._validate_directory(settings.data.data_directory)
            results_parent = self._validate_directory(settings.data.results_directory)
            data_root = self._ensure_owned_root(data_parent)
            results_root = self._ensure_owned_root(results_parent)
        except SettingsError:
            return
        self.task_service.data_root = data_root
        self._data_roots.add(data_root)
        self._result_roots.add(results_root)
        self._trusted_data_roots.add(data_root)
        self._trusted_result_roots.add(results_root)
        try:
            with self._lock, self._connect() as connection:
                connection.executemany(
                    """INSERT INTO storage_roots (kind, path, trusted) VALUES (?, ?, 1)
                    ON CONFLICT(kind, path) DO UPDATE SET trusted=1""",
                    (("data", str(data_root)), ("results", str(results_root))),
                )
        except sqlite3.Error as exc:
            raise SettingsError("SETTINGS_SAVE_FAILED", "Trusted data roots could not be saved.", 500) from exc
        if self.task_service.result_service:
            for known_root in self._trusted_data_roots:
                self.task_service.result_service.add_data_root(known_root)
            self.task_service.result_service.add_data_root(data_root)
            for known_root in self._trusted_result_roots:
                self.task_service.result_service.add_result_root(known_root)
            self.task_service.result_service.result_root = results_root
        self.resolver.set_result_root(results_root)
        logging.getLogger().setLevel(settings.advanced.debug_log_level.upper())

    def _owned_root_for(self, parent: Path) -> Path:
        return parent if parent.name == self.OWNED_DIRECTORY else parent / self.OWNED_DIRECTORY

    def _ensure_owned_root(self, parent: Path) -> Path:
        root = self._owned_root_for(parent)
        root.mkdir(parents=True, exist_ok=True)
        return self._validate_owned_root(root)

    def _validate_owned_root(self, root: Path) -> Path:
        try:
            root = root.resolve()
        except (OSError, ValueError) as exc:
            raise SettingsError("DATA_CLEAR_UNSAFE", "Owned data root is invalid.", 500) from exc
        marker = root / self.OWNER_MARKER
        if marker.exists():
            try:
                data = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise SettingsError("DATA_CLEAR_UNSAFE", "Owned data marker is invalid.", 500) from exc
            if (
                data.get("productId") != self.PRODUCT_ID
                or data.get("formatVersion") != 1
                or not isinstance(data.get("rootId"), str)
                or len(data["rootId"]) < 16
            ):
                raise SettingsError("DATA_CLEAR_UNSAFE", "Owned data marker is invalid.", 500)
            return root
        marker.write_text(
            json.dumps(
                {
                    "productId": self.PRODUCT_ID,
                    "formatVersion": 1,
                    "rootId": uuid4().hex,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return root

    def _known_root_contains(self, path: Path, roots: set[Path], expected_parts: tuple[str, ...] = ()) -> bool:
        return any(
            path.is_relative_to(root)
            and all(part in path.parts for part in expected_parts)
            for root in roots
        )

    def _clear_data_plan(self) -> dict[str, object]:
        settings = self.get()
        current_data_parent = self._validate_directory(settings.data.data_directory)
        current_results_parent = self._validate_directory(settings.data.results_directory)
        current_data_root = self._ensure_owned_root(current_data_parent)
        current_results_root = self._ensure_owned_root(current_results_parent)
        trusted_data_roots = {self._validate_owned_root(root) for root in self._trusted_data_roots}
        trusted_result_roots = {self._validate_owned_root(root) for root in self._trusted_result_roots}
        trusted_data_roots.add(current_data_root)
        trusted_result_roots.add(current_results_root)

        known_data_roots = set(self._data_roots)
        known_result_roots = set(self._result_roots)
        with self._connect() as connection:
            for row in connection.execute("SELECT kind, path FROM storage_roots").fetchall():
                try:
                    root = Path(row["path"]).resolve()
                except (OSError, ValueError):
                    continue
                if row["kind"] == "data":
                    known_data_roots.add(root)
                else:
                    known_result_roots.add(root)
            tasks = connection.execute("SELECT id, output_directory FROM crawler_tasks").fetchall()
            result_files = connection.execute("SELECT DISTINCT path FROM result_files").fetchall()

        targets: set[Path] = set()
        preserved: set[Path] = set()
        for row in tasks:
            try:
                directory = Path(row["output_directory"]).resolve()
            except (OSError, ValueError) as exc:
                raise SettingsError("DATA_CLEAR_UNSAFE", "A task directory path is invalid.", 500) from exc
            owned_allowed = {
                (root / "tasks" / row["id"]).resolve()
                for root in trusted_data_roots
            }
            if directory in owned_allowed:
                targets.add(directory)
            elif self._known_root_contains(directory, known_data_roots, ("tasks", row["id"])):
                preserved.add(directory)
            else:
                raise SettingsError("DATA_CLEAR_UNSAFE", "A task directory is outside the expected layout.", 500)

        result_directories = {
            get_platform_adapter(definition.id).result_directory(save_format)
            for definition in list_platforms()
            for save_format in ("jsonl", "excel")
        }
        allowed_owned_result_directories: set[Path] = set()
        for root in trusted_result_roots:
            for directory in result_directories:
                candidate = (root / directory).resolve()
                if not candidate.is_relative_to(root):
                    raise SettingsError(
                        "DATA_CLEAR_UNSAFE", "A result directory escapes its trusted root.", 500
                    )
                allowed_owned_result_directories.add(candidate)
        for row in result_files:
            try:
                path = Path(row["path"]).resolve()
            except (OSError, ValueError) as exc:
                raise SettingsError(
                    "DATA_CLEAR_UNSAFE", "A result file path is invalid.", 500
                ) from exc
            directory = next(
                (candidate for candidate in allowed_owned_result_directories if path.is_relative_to(candidate)),
                None,
            )
            if directory is not None:
                targets.add(directory)
            elif any(path.is_relative_to(root) for root in known_result_roots):
                preserved.add(path.parent)
            else:
                raise SettingsError("DATA_CLEAR_UNSAFE", "A result file is outside known crawler directories.", 500)
        targets.update(allowed_owned_result_directories)
        return {
            "tasks": tasks,
            "current_data_root": current_data_root,
            "current_results_root": current_results_root,
            "targets": targets,
            "preserved": preserved,
            "owned_roots": trusted_data_roots | trusted_result_roots,
        }

    def clear_data(self) -> dict[str, int]:
        if (
            self.task_service.scheduler.active_task_id
            or self.task_service.repository.oldest_queued()
            or bool(getattr(self.accounts, "is_busy", False))
        ):
            raise SettingsError("DATA_BUSY", "Stop active and queued operations before clearing data.", 409)

        plan = self._clear_data_plan()
        tasks = plan["tasks"]
        targets: set[Path] = plan["targets"]  # type: ignore[assignment]
        preserved: set[Path] = plan["preserved"]  # type: ignore[assignment]
        current_data_root: Path = plan["current_data_root"]  # type: ignore[assignment]
        current_results_root: Path = plan["current_results_root"]  # type: ignore[assignment]
        owned_roots: set[Path] = plan["owned_roots"]  # type: ignore[assignment]

        removed = 0
        try:
            for target in sorted(targets, key=lambda path: len(path.parts), reverse=True):
                try:
                    resolved = assert_contained_without_reparse(
                        next(root for root in owned_roots if target.is_relative_to(root)),
                        target,
                    )
                except (StopIteration, PathSafetyError):
                    raise SettingsError(
                        "DATA_CLEAR_UNSAFE", "A data path changed outside its trusted root.", 500
                    )
                if resolved.is_dir():
                    shutil.rmtree(resolved)
                    removed += 1
                elif resolved.exists():
                    raise SettingsError(
                        "DATA_CLEAR_UNSAFE", "An owned data directory has an unexpected type.", 500
                    )
        except SettingsError:
            raise
        except OSError as exc:
            raise SettingsError("DATA_CLEAR_FAILED", "Application data could not be fully removed.", 500) from exc

        with self._lock, self._connect() as connection:
            connection.execute("DELETE FROM result_files")
            connection.execute("DELETE FROM task_results")
            connection.execute("DELETE FROM crawler_tasks")
            connection.execute("DELETE FROM storage_roots")
            connection.executemany(
                "INSERT INTO storage_roots (kind, path, trusted) VALUES (?, ?, 1)",
                (("data", str(current_data_root)), ("results", str(current_results_root))),
            )
        self._data_roots = {current_data_root}
        self._result_roots = {current_results_root}
        self._trusted_data_roots = {current_data_root}
        self._trusted_result_roots = {current_results_root}
        if self.task_service.result_service:
            self.task_service.result_service.data_root = current_data_root
            self.task_service.result_service.data_roots = {current_data_root}
            self.task_service.result_service.result_root = current_results_root
            self.task_service.result_service.result_roots = {current_results_root}
        return {"tasks": len(tasks), "paths": removed, "preserved": len(preserved)}

    def apply_task_defaults(self, request: CrawlerRequest) -> None:
        settings = self.get()
        definition = get_platform_adapter(request.platform).definition
        if "max_items" not in request.model_fields_set:
            minimum = definition.search_min_items if request.crawler_type == "search" else 1
            request.max_items = min(definition.max_items, max(minimum, settings.advanced.default_max_items))
        if "comments" not in request.model_fields_set:
            request.comments = settings.advanced.comments_default and definition.comments
        if "browser_mode" not in request.model_fields_set:
            request.browser_mode = settings.browser.mode
        request.proxy_mode = settings.proxy.mode
        request.proxy_url = settings.proxy.url
        get_platform_adapter(request.platform).validate_request(request)

    def response(self, settings: SettingsUpdate | None = None) -> dict:
        settings = settings or self.get()
        browsers = self._browsers()
        profiles = self._profiles()
        data_root = Path(settings.data.data_directory)
        response = settings.model_dump(by_alias=True)
        response["browser"].update({
            "currentBrowser": next((item["id"] for item in browsers if item["installed"]), None),
            "detectedBrowsers": browsers,
            "managedProfiles": profiles,
        })
        response["data"].update({
            "exportDirectory": str(data_root / "tasks") + os.sep + "<task-id>" + os.sep + "exports",
        })
        response["advanced"]["backendPort"] = self.backend_port
        return response

    def diagnostics(self, credential_store_available: bool | None = None) -> dict:
        settings = self.get()
        checks: list[dict] = []

        def add(identifier: str, label: str, status: str, code: str, message: str) -> None:
            checks.append({"id": identifier, "label": label, "status": status, "code": code, "message": redact_text(message)})

        add("desktop", "Desktop version", "ok", "DESKTOP_OK", self._version())
        add("backend", "Backend health", "ok", "BACKEND_OK", "Local FastAPI service is responding.")
        try:
            with self._connect() as connection:
                integrity = connection.execute("PRAGMA quick_check").fetchone()[0]
                schema = connection.execute("PRAGMA user_version").fetchone()[0]
            status = "ok" if integrity == "ok" else "error"
            add("sqlite", "SQLite", status, "SQLITE_OK" if status == "ok" else "SQLITE_ERROR", f"quick_check={integrity}; schema={schema}")
        except sqlite3.Error:
            add("sqlite", "SQLite", "error", "SQLITE_ERROR", "Database check failed.")
        for identifier, label, value in (
            ("data", "Task and log directory", settings.data.data_directory),
            ("results", "Crawler result directory", settings.data.results_directory),
        ):
            try:
                directory = self._validate_directory(value)
                add(identifier, label, "ok", "DATA_WRITABLE", str(directory))
            except SettingsError as exc:
                add(identifier, label, "error", exc.code, str(exc))
        browsers = self._browsers()
        installed = [item["name"] for item in browsers if item["installed"]]
        add(
            "browser", "Browser", "ok" if installed else "error",
            "BROWSER_OK" if installed else "BROWSER_NOT_FOUND",
            ", ".join(installed) if installed else "Chrome or Edge was not found.",
        )
        try:
            runtime = self.resolver.resolve()
            engine_message = (
                f"Engine resource available: {runtime.engine_root}"
                if runtime.packaged
                else str(runtime.engine_root)
            )
            runtime_message = (
                "Bundled crawler runtime available."
                if runtime.packaged
                else f"Python {sys.version.split()[0]}; launcher available"
            )
            add("engine", "MediaCrawler engine", "ok", "ENGINE_OK", engine_message)
            add("runtime", "Python/backend runtime", "ok", "RUNTIME_OK", runtime_message)
        except Exception as exc:
            add("engine", "MediaCrawler engine", "error", "ENGINE_UNAVAILABLE", str(exc))
            runtime_message = (
                "Bundled crawler runtime unavailable"
                if self.resolver.packaged
                else f"Python {sys.version.split()[0]}; crawler launcher unavailable"
            )
            add("runtime", "Python/backend runtime", "error", "RUNTIME_UNAVAILABLE", runtime_message)
        development = not self.resolver.packaged
        add("development", "Development state", "ok", "DEVELOPMENT" if development else "PACKAGED", "Source development tree" if development else "Packaged runtime")
        sidecar_ready = (
            not development
            and bool(getattr(sys, "frozen", False))
            and Path(sys.executable).is_file()
        )
        add(
            "sidecar",
            "Packaged sidecar",
            "warning" if development else ("ok" if sidecar_ready else "error"),
            "SIDECAR_PLACEHOLDER" if development else ("SIDECAR_READY" if sidecar_ready else "SIDECAR_UNAVAILABLE"),
            "Not used in development mode."
            if development
            else (
                "Backend sidecar installed."
                if sidecar_ready
                else "Packaged sidecar executable is unavailable."
            ),
        )
        add("port", "Backend port", "ok", "PORT_OWNED", f"127.0.0.1:{self.backend_port} is owned by the responding backend.")
        active = self.task_service.scheduler.active_task_id
        account_busy = bool(getattr(self.accounts, "is_busy", False))
        add("crawler", "Active crawler", "warning" if active or account_busy else "ok", "CRAWLER_ACTIVE" if active or account_busy else "CRAWLER_IDLE", active or ("account operation" if account_busy else "No active crawler."))
        profiles = self._profiles()
        existing = sum(1 for profile in profiles if profile["exists"])
        add("profiles", "Known profiles", "ok", "PROFILES_OK", f"{existing}/{len(profiles)} managed profiles exist.")
        if credential_store_available is not None:
            available = bool(credential_store_available)
            add(
                "credential-store",
                "Windows Credential Store",
                "ok" if available else "error",
                "CREDENTIAL_AVAILABLE" if available else "CREDENTIAL_UNAVAILABLE",
                "Secure credential storage is available." if available else "Secure credential storage is unavailable.",
            )
        overall = "error" if any(item["status"] == "error" for item in checks) else "warning" if any(item["status"] == "warning" for item in checks) else "ok"
        return {"generatedAt": datetime.now(timezone.utc).isoformat(), "overallStatus": overall, "checks": checks}

    def report(self, credential_store_available: bool | None = None) -> dict:
        diagnostics = self.diagnostics(credential_store_available)
        settings = self.get()
        allowed = {
            "generatedAt": diagnostics["generatedAt"],
            "desktopVersion": self._version(),
            "overallStatus": diagnostics["overallStatus"],
            "configuration": {
                "language": settings.general.language,
                "theme": settings.general.theme,
                "startBehavior": settings.general.start_behavior,
                "browserMode": settings.browser.mode,
                "proxyMode": settings.proxy.mode,
                "defaultMaxItems": settings.advanced.default_max_items,
                "commentsDefault": settings.advanced.comments_default,
                "debugLogLevel": settings.advanced.debug_log_level,
                "backendPort": self.backend_port,
            },
            "checks": diagnostics["checks"],
        }
        content = redact_text(json.dumps(allowed, ensure_ascii=False, indent=2))
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return {"fileName": f"mediacrawler-diagnostics-{stamp}.json", "content": content}

    def _profiles(self) -> list[dict]:
        try:
            browser_data = self.resolver.resolve().browser_data_root
        except Exception:
            browser_data = None
        return [
            {
                "platform": definition.id,
                "platformName": definition.display_name,
                "profileId": get_platform_adapter(definition.id).managed_profile,
                "exists": bool(browser_data and (browser_data / get_platform_adapter(definition.id).managed_profile).is_dir()),
            }
            for definition in list_platforms()
        ]

    @staticmethod
    def _browsers() -> list[dict]:
        program_files = [os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")]
        candidates = {
            "chrome": [shutil.which("chrome"), shutil.which("google-chrome"), *(
                str(Path(root) / "Google/Chrome/Application/chrome.exe") for root in program_files if root
            )],
            "edge": [shutil.which("msedge"), *(
                str(Path(root) / "Microsoft/Edge/Application/msedge.exe") for root in program_files if root
            )],
        }
        names = {"chrome": "Google Chrome", "edge": "Microsoft Edge"}
        return [
            {"id": identifier, "name": names[identifier], "installed": any(path and Path(path).is_file() for path in paths)}
            for identifier, paths in candidates.items()
        ]

    @staticmethod
    def _version() -> str:
        try:
            return version("mediacrawler-desktop")
        except PackageNotFoundError:
            return "1.0.0"
