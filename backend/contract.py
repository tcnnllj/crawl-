import itertools
import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .platforms import get_platform_adapter
from .redactor import is_sensitive_key, redact_text, redact_url
from .safe_serializer import SafePolicy, project


class CrawlerRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    platform: str
    crawler_type: Literal["search", "detail", "creator"] = Field(alias="crawlerType")
    input: str = Field(min_length=1, max_length=8192)
    login_type: Literal["qrcode", "phone", "cookie"] = Field("qrcode", alias="loginType")
    max_items: int = Field(3, ge=1, le=10_000, alias="maxItems")
    comments: bool = False
    sub_comments: bool = Field(False, alias="subComments")
    save_option: Literal["csv", "db", "json", "jsonl", "sqlite", "mongodb", "excel", "postgres"] = Field(
        "jsonl", alias="saveOption"
    )
    headless: bool = False
    browser_mode: Literal["managed", "existing"] = Field("managed", alias="browserMode")
    proxy_mode: Literal["none", "system", "manual"] = Field("none", alias="proxyMode")
    proxy_url: str = Field("", alias="proxyUrl", max_length=2048)
    cookies: str = Field("", max_length=16_384)

    @model_validator(mode="after")
    def validate_combination(self):
        self.input = self.input.strip()
        if not self.input:
            raise ValueError(f"{self.crawler_type} mode requires input")
        if "\0" in self.input or "\0" in self.cookies:
            raise ValueError("crawler input cannot contain NUL characters")
        adapter = get_platform_adapter(self.platform)
        if "max_items" not in self.model_fields_set:
            self.max_items = adapter.definition.default_max_items
            self.model_fields_set.discard("max_items")
        if self.sub_comments and not self.comments:
            raise ValueError("subComments requires comments")
        if self.login_type == "cookie" and not self.cookies.strip():
            raise ValueError("cookie login requires cookies")
        self.proxy_url = self.proxy_url.strip()
        if self.proxy_mode == "manual":
            self.proxy_url = validate_proxy_url(self.proxy_url)
        elif self.proxy_url:
            raise ValueError("proxy URL is only allowed in manual mode")
        adapter.validate_request(self)
        return self


def build_command(request: CrawlerRequest) -> list[str]:
    return get_platform_adapter(request.platform).build_command(request)


def build_help_command() -> list[str]:
    return ["uv", "run", "python", "main.py", "--help"]


def build_account_command(platform: str) -> list[str]:
    get_platform_adapter(platform)
    return [
        "uv", "run", "python", "main.py",
        "--platform", platform,
        "--lt", "qrcode",
        "--type", "creator",
        "--creator_id", "__account_session_probe__",
        "--crawler_max_notes_count", "0",
        "--get_comment", "false",
        "--get_sub_comment", "false",
        "--save_data_option", "jsonl",
        "--headless", "false",
        "--cdp_connect_existing", "false",
    ]


def command_for_log(command: list[str]) -> list[str]:
    safe = command.copy()
    if "--cookies" in safe:
        index = safe.index("--cookies") + 1
        if index < len(safe):
            safe[index] = "***"
    return [redact_text(argument) for argument in safe]


def validate_proxy_url(value: str) -> str:
    if "\0" in value:
        raise ValueError("manual proxy URL is invalid")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("manual proxy port is invalid") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or port is None:
        raise ValueError("manual proxy must be an HTTP(S) URL with an explicit port")
    if parsed.username or parsed.password:
        raise ValueError("proxy credentials cannot be stored")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("manual proxy URL cannot contain a path, query, or fragment")
    return value.rstrip("/")


_SENSITIVE_KEYS = {
    "api_key", "apikey", "auth", "authorization", "bili_jct", "cookie", "cookies",
    "buvid", "buvid3", "buvid4", "buvid_fp", "buvid_fp_plain", "b_lsid", "b_nut",
    "credential", "dedeuserid_ckmd5", "password", "passwd", "ptoken",
    "secret", "sessdata", "session", "session_id", "sessionid", "sig", "sign", "upsig",
    "signature", "stoken", "token", "web_session",
}
_SENSITIVE_PARTS = {
    "authorization", "cookie", "cookies", "credential", "password", "passwd",
    "secret", "session", "token",
}
# A key whose last normalized part is one of these is sensitive even when the
# whole key is not in _SENSITIVE_KEYS (accessToken, modelApiKey, x-api-key,
# proxyPassword, …).  "key" only matches as a whole part: monkey / keyboard /
# keyCount never match because "key" is never their standalone part.
_SENSITIVE_SUFFIX_PARTS = {
    "apikey", "auth", "authorization", "cookie", "cookies", "credential", "key",
    "passwd", "password", "secret", "session", "sessionid", "sig", "sign",
    "signature", "token",
}
_URL_PATTERN = re.compile(r"(?i)https?://[^\s\"'<>]+")
_HEADER_PATTERN = re.compile(
    r"(?i)\b(cookie|cookies|authorization|set-cookie|x-api-key|api-key|"
    r"x-auth-token|x-access-token|access-token|auth-token)(?:\[\])?(\s*:\s*)[^\r\n]+"
)


def _normalize_key(key: str) -> str:
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key).casefold()
    return re.sub(r"[^a-z0-9]+", "_", value).strip("_")


def sanitize_recursive(value: Any, key: str = "") -> Any:
    """Legacy UNBOUNDED recursive sanitize (compat wrapper).

    Sanitizes without truncating (the pre-refactor contract); size bounding
    belongs to explicit budgets (sanitize_recursive_bounded / SafeSerializer
    policies).  The single authoritative implementation is still
    SafeSerializer.project.
    """
    return project(
        value,
        key,
        policy=SafePolicy(
            max_depth=64,
            max_nodes=1 << 30,
            max_mapping_items=1 << 30,
            max_sequence_items=1 << 30,
            max_string_bytes=None,
            max_total_bytes=None,
        ),
    ).value


@dataclass(frozen=True)
class SanitizeBounds:
    """Resource budgets consumed live while a value is walked.

    Every budget is checked during traversal, never after a full serialization:
    hitting any of them stops the walk and marks the result truncated, so a
    pathological input can neither blow memory nor produce a silently partial
    "sanitized" value.
    """

    max_depth: int = 16
    max_nodes: int = 4096
    max_list_items: int = 1024
    max_dict_items: int = 512
    # Any single string larger than this can never fit a max_total_bytes
    # record anyway; the knob exists so the per-string cost is explicit.
    max_string_bytes: int = 32 * 1024
    max_total_bytes: int = 32 * 1024


@dataclass(frozen=True)
class BoundedSanitize:
    value: Any
    # True when any budget was consumed: the result is NOT a complete,
    # faithful sanitization of the input and must never be fingerprinted or
    # presented as verified content.
    truncated: bool


def sanitize_recursive_bounded(
    value: Any, key: str = "", *, bounds: SanitizeBounds | None = None
) -> BoundedSanitize:
    """Budget-consuming sanitize (compat wrapper over the single authority).

    The implementation is SafeSerializer.project (see
    backend/safe_serializer.py): iterative, live budget consumption,
    collections.abc Mapping/Sequence recognition with bounded live
    iteration.  Either way the result is marked truncated and must never be
    fingerprinted or presented as verified.
    """
    limits = bounds or SanitizeBounds()
    projection = project(
        value,
        key,
        policy=SafePolicy(
            max_depth=limits.max_depth,
            max_nodes=limits.max_nodes,
            max_mapping_items=limits.max_dict_items,
            max_sequence_items=limits.max_list_items,
            max_string_bytes=limits.max_string_bytes,
            max_total_bytes=limits.max_total_bytes,
        ),
    )
    return BoundedSanitize(value=projection.value, truncated=projection.truncated)
