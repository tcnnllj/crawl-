from __future__ import annotations

import asyncio
import sqlite3
import threading
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Callable

from .contract import redact_text
from .engine import AccountProfileInUseError, CrawlerAlreadyRunningError
from .platforms import get_platform_adapter, list_platforms
from .runtime import LogLine
from .task import utc_now


class AccountStatus(str, Enum):
    UNKNOWN = "unknown"
    LOGGED_OUT = "logged_out"
    VERIFYING = "verifying"
    WAITING_LOGIN = "waiting_login"
    LOGGED_IN = "logged_in"
    EXPIRED = "expired"
    ERROR = "error"


@dataclass(frozen=True)
class PlatformSession:
    platform: str
    profile_id: str
    status: AccountStatus
    last_verified_at: datetime | None
    updated_at: datetime
    error_code: str | None = None
    error_message: str | None = None


class AccountOperationError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 500):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class SQLiteAccountRepository:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def get(self, platform: str) -> PlatformSession | None:
        with sqlite3.connect(self.path) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM account_sessions WHERE platform=?", (platform,)
            ).fetchone()
        return self._session(row) if row else None

    def save(self, session: PlatformSession) -> None:
        with self._lock, sqlite3.connect(self.path, timeout=10) as connection:
            connection.execute(
                """INSERT INTO account_sessions VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(platform) DO UPDATE SET
                    status=excluded.status,
                    last_verified_at=excluded.last_verified_at,
                    updated_at=excluded.updated_at,
                    error_code=excluded.error_code,
                    error_message=excluded.error_message""",
                (
                    session.platform,
                    session.status.value,
                    session.last_verified_at.isoformat() if session.last_verified_at else None,
                    session.updated_at.isoformat(),
                    session.error_code,
                    session.error_message,
                ),
            )

    @staticmethod
    def _session(row: sqlite3.Row) -> PlatformSession:
        return PlatformSession(
            platform=row["platform"],
            profile_id=get_platform_adapter(row["platform"]).managed_profile,
            status=AccountStatus(row["status"]),
            last_verified_at=(
                datetime.fromisoformat(row["last_verified_at"])
                if row["last_verified_at"] else None
            ),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            error_code=row["error_code"],
            error_message=row["error_message"],
        )


class AccountService:
    VERIFY_TIMEOUT = 75
    LOGIN_TIMEOUT = 150

    def __init__(
        self,
        repository: SQLiteAccountRepository,
        engine,
        task_busy: Callable[[], bool] | None = None,
    ):
        self.repository = repository
        self.engine = engine
        self.task_busy = task_busy or (lambda: False)
        self._lock = asyncio.Lock()
        self._busy = False
        self._run_id: str | None = None
        self._operation: asyncio.Task | None = None
        self._shutting_down = False
        self._sessions: dict[str, PlatformSession] = {}
        self._prior: dict[str, AccountStatus] = {}
        for definition in list_platforms():
            if not definition.login_methods:
                continue
            stored = repository.get(definition.id)
            self._prior[definition.id] = stored.status if stored else AccountStatus.UNKNOWN
            self._sessions[definition.id] = PlatformSession(
                definition.id,
                get_platform_adapter(definition.id).managed_profile,
                AccountStatus.UNKNOWN,
                stored.last_verified_at if stored else None,
                stored.updated_at if stored else utc_now(),
            )

    @property
    def is_busy(self) -> bool:
        return self._busy

    def list_sessions(self) -> list[PlatformSession]:
        return [replace(session) for session in self._sessions.values()]

    def get_session(self, platform: str) -> PlatformSession:
        try:
            return replace(self._sessions[platform])
        except KeyError as exc:
            raise AccountOperationError("ACCOUNT_NOT_FOUND", "Platform account not found.", 404) from exc

    async def verify(self, platform: str) -> PlatformSession:
        return await self._begin(platform, "verify")

    async def login(self, platform: str) -> PlatformSession:
        return await self._begin(platform, "login")

    def observe_login_required(self, platform: str) -> None:
        if platform in self._sessions:
            self._set(
                platform, AccountStatus.EXPIRED, "ACCOUNT_LOGIN_REQUIRED",
                "登录状态不可用，请重新登录。", verified=True,
            )

    async def relogin(self, platform: str) -> PlatformSession:
        return await self._begin(platform, "login", reset=True)

    async def logout(self, platform: str) -> PlatformSession:
        self.get_session(platform)
        async with self._lock:
            self._require_idle()
            self._busy = True
            try:
                await self.engine.clear_account_profile(platform)
                return self._set(platform, AccountStatus.LOGGED_OUT, verified=True)
            except AccountProfileInUseError as exc:
                raise AccountOperationError(
                    "ACCOUNT_PROFILE_IN_USE",
                    "Managed browser profile is currently in use.",
                    409,
                ) from exc
            except CrawlerAlreadyRunningError as exc:
                raise AccountOperationError("ACCOUNT_BUSY", "Crawler is currently busy.", 409) from exc
            finally:
                self._busy = False

    async def _begin(self, platform: str, mode: str, reset: bool = False) -> PlatformSession:
        self.get_session(platform)
        async with self._lock:
            self._require_idle()
            self._busy = True
            queue: asyncio.Queue[str] = asyncio.Queue()
            parser = get_platform_adapter(platform).runtime_parser()

            def log_sink(line: LogLine) -> None:
                text = line.text.strip()
                if text == "MEDIACRAWLER_SESSION_SAVED":
                    queue.put_nowait("saved")
                elif text == "ACCOUNT_LOGIN_REQUIRED":
                    queue.put_nowait("login_required")
                elif event := parser.feed(text):
                    queue.put_nowait(event)

            try:
                run = await self.engine.start_account(platform, log_sink, reset, mode=mode)
            except CrawlerAlreadyRunningError as exc:
                self._busy = False
                raise AccountOperationError("ACCOUNT_BUSY", "Crawler is currently busy.", 409) from exc
            except AccountProfileInUseError as exc:
                self._busy = False
                raise AccountOperationError(
                    "ACCOUNT_PROFILE_IN_USE",
                    "Managed browser profile is currently in use.",
                    409,
                ) from exc
            except Exception as exc:
                self._busy = False
                self._set(platform, AccountStatus.ERROR, "ACCOUNT_START_FAILED", str(exc))
                raise AccountOperationError(
                    "ACCOUNT_START_FAILED", "Account operation could not start."
                ) from exc

            self._run_id = run.id
            self._set(platform, AccountStatus.VERIFYING)
            self._operation = asyncio.create_task(self._watch(platform, mode, run.id, queue))
            return self.get_session(platform)

    def _require_idle(self) -> None:
        if self._busy or self.task_busy():
            raise AccountOperationError("ACCOUNT_BUSY", "Crawler is currently busy.", 409)

    async def _watch(
        self, platform: str, mode: str, run_id: str, queue: asyncio.Queue[str]
    ) -> None:
        wait_task = asyncio.create_task(self.engine.wait(run_id))
        event_task = asyncio.create_task(queue.get())
        timeout = self.VERIFY_TIMEOUT if mode == "verify" else self.LOGIN_TIMEOUT
        deadline = asyncio.get_running_loop().time() + timeout
        seen: set[str] = set()
        try:
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    await self._stop(run_id)
                    self._set(
                        platform,
                        AccountStatus.ERROR,
                        "ACCOUNT_TIMEOUT",
                        "Account operation timed out.",
                    )
                    return
                done, _ = await asyncio.wait(
                    {wait_task, event_task},
                    timeout=remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    continue
                if event_task in done:
                    event = event_task.result()
                    seen.add(event)
                    if event == "waiting_login" and mode == "login":
                        self._set(platform, AccountStatus.WAITING_LOGIN)
                    event_task = asyncio.create_task(queue.get())
                if wait_task in done:
                    result = wait_task.result()
                    if self._shutting_down:
                        return
                    # ProcessManager.wait drains stdout before returning; queued
                    # final markers must be read even when exit wins this race.
                    while not queue.empty():
                        seen.add(queue.get_nowait())
                    if event_task.done():
                        seen.add(event_task.result())
                    if "login_required" in seen:
                        status = (
                            AccountStatus.EXPIRED
                            if self._prior[platform] in {AccountStatus.LOGGED_IN, AccountStatus.EXPIRED}
                            else AccountStatus.LOGGED_OUT
                        )
                        self._set(platform, status, "ACCOUNT_LOGIN_REQUIRED",
                                  "登录状态不可用，请重新登录。", verified=True)
                        return
                    if "saved" in seen and result.success and not result.was_terminated and not result.was_killed:
                        self._set(platform, AccountStatus.LOGGED_IN, verified=True)
                        return
                    code = "ACCOUNT_PROCESS_FAILED" if result.exit_code else "ACCOUNT_STATUS_UNKNOWN"
                    message = (
                        f"Account process exited with code {result.exit_code}."
                        if result.exit_code
                        else "Account status could not be determined."
                    )
                    self._set(platform, AccountStatus.ERROR, code, message)
                    return
        except Exception as exc:
            if not self._shutting_down:
                self._set(platform, AccountStatus.ERROR, "ACCOUNT_OPERATION_FAILED", str(exc))
        finally:
            for task in (wait_task, event_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(wait_task, event_task, return_exceptions=True)
            self._run_id = None
            self._busy = False
            self._operation = None
            forget = getattr(self.engine, "forget_run", None)
            if forget:
                forget(run_id)

    async def _stop(self, run_id: str) -> None:
        try:
            await self.engine.stop(run_id)
        except Exception:
            pass

    def _set(
        self,
        platform: str,
        status: AccountStatus,
        error_code: str | None = None,
        error_message: str | None = None,
        verified: bool = False,
    ) -> PlatformSession:
        now = utc_now()
        session = replace(
            self._sessions[platform],
            status=status,
            last_verified_at=now if verified else self._sessions[platform].last_verified_at,
            updated_at=now,
            error_code=error_code,
            error_message=redact_text(error_message) if error_message else None,
        )
        self._sessions[platform] = session
        if status in {AccountStatus.LOGGED_IN, AccountStatus.LOGGED_OUT, AccountStatus.EXPIRED}:
            self._prior[platform] = status
        self.repository.save(session)
        return replace(session)

    async def shutdown(self) -> None:
        self._shutting_down = True
        if self._run_id:
            await self._stop(self._run_id)
        if self._operation:
            await self._operation
