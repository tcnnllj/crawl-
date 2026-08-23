from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CrawlerFailure:
    code: str
    message: str


class XhsRuntimeEventParser:
    """Best-effort parser for stable messages emitted by the XHS engine."""

    def __init__(self) -> None:
        self.output_seen = False
        self.auth_failure = False
        self.auth_expired = False
        self.browser_failure = False
        self.network_failure = False
        self.platform_limit = False

    def feed(self, text: str) -> str | None:
        if "[store.xhs.update_xhs_note] xhs note:" in text:
            self.output_seen = True
        if "waiting for scan code login" in text:
            return "waiting_login"
        if "Login successful then wait" in text or "Login status confirmed by" in text:
            return "running"
        if "Login xiaohongshu failed by qrcode login method" in text or "login failed , have not found qrcode" in text:
            self.auth_failure = True
        if "XHS request blocked with HTTP 401" in text or "XHS request blocked with HTTP 403" in text:
            self.auth_expired = True
        if any(marker in text for marker in ("No available browser found", "Browser failed to start within", "Executable doesn't exist", "TargetClosedError")):
            self.browser_failure = True
        if any(marker in text for marker in ("Network connection error, please check network settings or restart", "ConnectError", "ConnectTimeout", "[Errno 11001]")):
            self.network_failure = True
        if any(marker in text for marker in ("XHS request blocked with HTTP 429", "XHS account security restriction", "CAPTCHA appeared, request failed", "Access restricted while getting note")):
            self.platform_limit = True
        return None


class CrawlerErrorMapper:
    @staticmethod
    def map_xhs(parser: XhsRuntimeEventParser, exit_code: int) -> CrawlerFailure | None:
        if parser.auth_failure:
            return CrawlerFailure("AUTH_REQUIRED", "需要登录小红书，请在浏览器中完成登录后重试。")
        if parser.auth_expired:
            return CrawlerFailure("AUTH_EXPIRED", "小红书登录状态已失效，请重新登录。")
        if parser.browser_failure:
            return CrawlerFailure("BROWSER_ERROR", "浏览器启动失败，请确认 Chrome、Edge 或 Playwright 浏览器可用。")
        if parser.network_failure:
            return CrawlerFailure("NETWORK_ERROR", "网络连接异常，请检查网络或代理设置。")
        if parser.platform_limit:
            return CrawlerFailure("PLATFORM_LIMIT", "平台暂时限制了本次访问，请稍后再试。")
        if exit_code != 0:
            return CrawlerFailure("PROCESS_CRASH", f"Crawler exited with code {exit_code}.")
        if not parser.output_seen:
            return CrawlerFailure("OUTPUT_ERROR", "采集进程已结束，但没有发现小红书内容输出。")
        return None
