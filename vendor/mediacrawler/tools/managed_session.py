"""Product-owned login sessions; credentials never leave the browser profile."""
from __future__ import annotations

from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import stat
from typing import Awaitable, Callable

import config


class LoginRequiredError(RuntimeError):
    pass


def account_mode() -> str:
    return os.environ.get("MEDIACRAWLER_ACCOUNT_MODE", "crawl")


def profile_directory(platform: str | None = None) -> str:
    platform = platform or config.PLATFORM
    if platform not in {"xhs", "dy", "ks", "bili", "wb", "tieba", "zhihu"}:
        raise ValueError("unsupported managed platform")
    root = Path(os.environ.get("MEDIACRAWLER_BROWSER_DATA_ROOT", "browser_data")).absolute()
    path = root / f"cdp_{platform}_user_data_dir"
    _check_path(path)
    path.mkdir(parents=True, exist_ok=True)
    _check_path(path)
    return str(path)


def _check_path(path: Path) -> None:
    for parent in (*reversed(path.parents), path):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise RuntimeError("managed profile must not contain a reparse point")


def _owns_persistent_profile() -> bool:
    return bool(config.SAVE_LOGIN_STATE and not config.CDP_CONNECT_EXISTING)


def _state_path() -> Path:
    path = Path(profile_directory()) / "session-state.json"
    _check_path(path)
    return path


async def restore_session(crawler) -> None:
    """Chromium persists LocalStorage; explicitly restore session-only cookies."""
    if not _owns_persistent_profile():
        return
    path = _state_path()
    if not path.is_file():
        return
    try:
        with path.open("rb") as stream:
            content = stream.read(2 * 1024 * 1024 + 1)
        if len(content) > 2 * 1024 * 1024:
            raise ValueError("managed session state is too large")
        cookies = json.loads(content)
        if not isinstance(cookies, list) or len(cookies) > 3000:
            raise ValueError("invalid cookie list")
        keys = {"name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite", "partitionKey"}
        for cookie in cookies:
            if not isinstance(cookie, dict) or not set(cookie) <= keys:
                raise ValueError("invalid cookie fields")
            if not all(isinstance(cookie.get(key), str) for key in ("name", "value", "domain", "path")):
                raise ValueError("invalid cookie identity")
            if cookie.get("expires", -1) != -1:
                raise ValueError("only session cookies are restored")
        await crawler.browser_context.add_cookies(cookies)
    except Exception:
        raise RuntimeError("managed session state cannot be restored") from None


def require_interactive_login() -> None:
    if account_mode() == "login":
        return
    if account_mode() == "crawl" and config.LOGIN_TYPE == "cookie" and config.COOKIES:
        return
    print("ACCOUNT_LOGIN_REQUIRED", flush=True)
    raise LoginRequiredError("Authenticate in the account center before collecting")


async def account_ready(crawler, probe: Callable[[], Awaitable[bool]]) -> bool:
    if account_mode() not in {"login", "verify"}:
        return False
    if not await probe():
        print("ACCOUNT_LOGIN_REQUIRED", flush=True)
        raise LoginRequiredError("Account verification failed")
    crawler._managed_authenticated = True
    return True


async def _close_browser(crawler) -> None:
    manager = getattr(crawler, "cdp_manager", None)
    if manager and manager.browser and manager.owns_browser:
        await manager.close_owned()
    elif manager and manager.browser and not manager.owns_browser:
        return
    elif context := getattr(crawler, "browser_context", None):
        await context.close()
    crawler.browser_context = None


@asynccontextmanager
async def managed_session(crawler):
    # Runtime cookies must not be written into the reusable account profile.
    if account_mode() == "crawl" and config.LOGIN_TYPE == "cookie":
        config.SAVE_LOGIN_STATE = False
        config.ENABLE_CDP_MODE = False
        config.CDP_CONNECT_EXISTING = False
    elif account_mode() in {"login", "verify"}:
        config.SAVE_LOGIN_STATE = True
        config.CDP_CONNECT_EXISTING = False
        config.HEADLESS = config.CDP_HEADLESS = account_mode() == "verify"
    else:
        config.SAVE_LOGIN_STATE = True
    completed = False
    crawler._managed_authenticated = False
    try:
        yield
        completed = True
    finally:
        state = None
        try:
            if completed and _owns_persistent_profile() and getattr(crawler, "browser_context", None):
                state = [cookie for cookie in await crawler.browser_context.cookies() if cookie.get("expires") == -1]
        finally:
            await _close_browser(crawler)
        if state is not None:
            path = _state_path()
            temporary = path.with_suffix(".tmp")
            _check_path(temporary)
            content = json.dumps(state, ensure_ascii=False)
            if len(content.encode("utf-8")) > 2 * 1024 * 1024 or len(state) > 3000:
                raise RuntimeError("managed session state is too large")
            with temporary.open("w", encoding="utf-8") as stream:
                os.chmod(temporary, 0o600)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            _check_path(path)
            temporary.replace(path)
        if completed and crawler._managed_authenticated and state is not None:
            print("MEDIACRAWLER_SESSION_SAVED", flush=True)
