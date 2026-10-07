import itertools
import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .platforms import get_platform_adapter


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
_QUOTED_PAIR_PATTERN = re.compile(
    r"(?P<key_quote>[\"'])(?P<key>[A-Za-z][\w-]*(?:\[\])?)(?P=key_quote)"
    r"(?P<separator>\s*[:=]\s*)(?P<value_quote>[\"']).*?(?P=value_quote)"
)
# Plain ``key=value`` / ``key: value`` text: a single-token value, used for
# non-sensitive pairs and as the fallback pass after the sensitive pass.
_PLAIN_PAIR_PATTERN = re.compile(
    r"(?i)(?<![\w-])(?P<key>[a-z][\w-]*(?:\[\])?)(?P<separator>\s*[:=]\s*)[^\s,&{}\[\]]+"
)
# Sensitive plain pairs may carry a STRUCTURED value with spaces
# (``auth=Bearer SECRET``): the whole value must be replaced, never just the
# first token.  The value runs to the next structural delimiter (``, & { [``,
# quote, end of line or end of string); the next whitespace-separated token
# is part of the value unless a delimiter stops it, so ``auth=Bearer SECRET``
# redacts to ``auth=***`` while ``monkey=1 keyboard=2`` stays untouched
# (``monkey`` is not sensitive and this pass returns non-sensitive matches
# unchanged).  Fail closed: when the value really is followed by more
# key=value text on the same line, the sensitive value wins and the tail is
# redacted with it - leaking a secret is never acceptable, over-redaction
# is.
_SENSITIVE_PLAIN_PAIR_PATTERN = re.compile(
    r"(?i)(?<![\w-])(?P<key>[a-z][\w-]*(?:\[\])?)(?P<separator>\s*[:=]\s*)"
    r"(?P<value>(?:[^\s,&{}\[\]\"'\r\n]+(?:[ \t]+[^\s,&\{}\[\]\"'\r\n]+)*)?)"
    r"[ \t]*(?=,|&|\{|\[|\r|\n|$)"
)


def _normalize_key(key: str) -> str:
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key).casefold()
    return re.sub(r"[^a-z0-9]+", "_", value).strip("_")


def is_sensitive_key(key: str) -> bool:
    normalized = _normalize_key(str(key) if key is not None else "")
    parts = normalized.split("_")
    return (
        normalized in _SENSITIVE_KEYS
        or bool(set(parts).intersection(_SENSITIVE_PARTS))
        or (normalized and parts[-1] in _SENSITIVE_SUFFIX_PARTS)
    )


def _redact_fragment(fragment: str) -> str:
    """Fragment credentials are as dangerous as query credentials.

    A fragment that parses as query-string style (`a=1&access_token=x`) is
    redacted key by key; anything else (plain anchor, unparseable text) is
    dropped entirely so no secret can survive verbatim.
    """
    if not fragment or "=" not in fragment:
        return ""
    pairs = parse_qsl(fragment, keep_blank_values=True)
    if not pairs or not all(
        re.fullmatch(r"[A-Za-z0-9_.\-\[\]]*", key) for key, _ in pairs
    ):
        return ""
    return urlencode(
        [(key, "***" if is_sensitive_key(key) else value) for key, value in pairs],
        doseq=True,
        safe="*",
    )


def redact_url(url: str) -> str:
    try:
        parsed = urlsplit(url)
        if parsed.scheme.casefold() not in {"http", "https"}:
            return url
        netloc = parsed.netloc
        if "@" in netloc:
            netloc = "***:***@" + netloc.rsplit("@", 1)[1]
        query = urlencode(
            [(key, "***" if is_sensitive_key(key) else value) for key, value in parse_qsl(
                parsed.query, keep_blank_values=True
            )],
            doseq=True,
            safe="*",
        )
        return urlunsplit((parsed.scheme, netloc, parsed.path, query, _redact_fragment(parsed.fragment)))
    except ValueError:
        return url


def redact_text(text: str) -> str:
    text = _URL_PATTERN.sub(lambda match: redact_url(match.group(0)), text)
    text = _HEADER_PATTERN.sub(r"\1\2***", text)

    def quoted(match: re.Match[str]) -> str:
        if not is_sensitive_key(match.group("key")):
            return match.group(0)
        quote = match.group("key_quote")
        value_quote = match.group("value_quote")
        return f"{quote}{match.group('key')}{quote}{match.group('separator')}{value_quote}***{value_quote}"

    def sensitive_plain(match: re.Match[str]) -> str:
        # A sensitive key's WHOLE structured value (e.g. ``Bearer SECRET``)
        # is replaced; only the first token is not enough.
        if not is_sensitive_key(match.group("key")):
            return match.group(0)
        return f"{match.group('key')}{match.group('separator')}***"

    def plain(match: re.Match[str]) -> str:
        if not is_sensitive_key(match.group("key")):
            return match.group(0)
        return f"{match.group('key')}{match.group('separator')}***"

    text = _SENSITIVE_PLAIN_PAIR_PATTERN.sub(sensitive_plain, text)
    return _PLAIN_PAIR_PATTERN.sub(plain, _QUOTED_PAIR_PATTERN.sub(quoted, text))


def sanitize_recursive(value: Any, key: str = "") -> Any:
    if is_sensitive_key(key):
        return "***"
    if isinstance(value, dict):
        return {item_key: sanitize_recursive(item, item_key) for item_key, item in value.items()}
    if isinstance(value, list):
        return [sanitize_recursive(item) for item in value]
    if isinstance(value, tuple):
        return tuple(sanitize_recursive(item) for item in value)
    return redact_text(value) if isinstance(value, str) else value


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


_TRUNCATION_MARKER = "…"


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """UTF-8 byte bound with a SINGLE full encode.

    A huge input string must not be fully encoded multiple times: encode
    once, keep the bounded slice, decode once.  The byte boundary stays
    exact (the slice is cut at a byte offset; a split code point is dropped
    by errors="ignore" on decode, never exceeded).
    """
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def sanitize_recursive_bounded(
    value: Any, key: str = "", *, bounds: SanitizeBounds | None = None
) -> BoundedSanitize:
    """Budget-consuming variant of sanitize_recursive (same redaction rules).

    Iterative so a 1000-level nested input cannot exhaust the interpreter
    stack; depth, node count, container item counts and accumulated UTF-8
    bytes are consumed live while the walk proceeds.  Hard budget exhaustion
    (nodes, total bytes) stops the walk entirely; local limits (depth, item
    counts, string size) truncate in place.  Either way the result is marked
    truncated and must never be fingerprinted or presented as verified.
    """
    limits = bounds or SanitizeBounds()
    truncated = False
    nodes = 0
    total_bytes = 0
    # Entries: (depth, key, value, parent slot or None for the root).
    stack: list[tuple[int, str, Any, Any]] = [(0, key, value, None)]
    root: Any = None

    def charge(size: int) -> None:
        nonlocal truncated, total_bytes
        total_bytes += size
        if total_bytes > limits.max_total_bytes:
            truncated = True

    while stack:
        depth, item_key, item, slot = stack.pop()
        nodes += 1
        if nodes > limits.max_nodes or total_bytes > limits.max_total_bytes:
            truncated = True
            break
        if is_sensitive_key(item_key):
            result: Any = "***"
            charge(len('"***"'))
        elif depth > limits.max_depth:
            truncated = True
            result = _TRUNCATION_MARKER
            charge(len('"…"'))
        elif isinstance(item, dict):
            if len(item) > limits.max_dict_items:
                truncated = True
            # Bounded traversal: read AT MOST max_dict_items entries live
            # from the original container (source insertion order).  Never
            # materialize the whole mapping first - a 250k-key dict must
            # cost max_dict_items item visits, not 250k.
            entries = list(itertools.islice(item.items(), limits.max_dict_items))
            result = {}
            charge(2)  # braces
            for child_key, child in reversed(entries):
                stack.append((depth + 1, child_key, child, result))
        elif isinstance(item, (list, tuple)):
            if len(item) > limits.max_list_items:
                truncated = True
                item = item[: limits.max_list_items]
            result = []
            charge(2)  # brackets
            for child in reversed(item):
                stack.append((depth + 1, "", child, result))
        elif isinstance(item, str):
            text = _truncate_utf8(item, limits.max_string_bytes)
            if text != item:
                truncated = True
            text = redact_text(text)
            result = text
            charge(len(text.encode("utf-8")) + 2)  # quotes
        else:
            result = item
            charge(len(repr(item)) + 2)

        if isinstance(slot, dict):
            slot[item_key] = result
            charge(len(item_key.encode("utf-8")) + 3)  # key + quotes + colon
        elif isinstance(slot, list):
            slot.append(result)
            charge(1)  # comma
        else:
            root = result
    return BoundedSanitize(value=root, truncated=truncated)
