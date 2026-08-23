import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .platforms import get_platform_adapter


class CrawlerRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    platform: str
    crawler_type: Literal["search", "detail", "creator"] = Field(alias="crawlerType")
    input: str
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
    cookies: str = ""

    @model_validator(mode="after")
    def validate_combination(self):
        self.input = self.input.strip()
        if not self.input:
            raise ValueError(f"{self.crawler_type} mode requires input")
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
        adapter.validate(
            self.crawler_type,
            self.login_type,
            self.max_items,
            self.comments,
            self.sub_comments,
        )
        return self


def build_command(request: CrawlerRequest) -> list[str]:
    input_flag = {
        "search": "--keywords",
        "detail": "--specified_id",
        "creator": "--creator_id",
    }[request.crawler_type]
    command = [
        "uv",
        "run",
        "python",
        "main.py",
        "--platform",
        request.platform,
        "--lt",
        request.login_type,
        "--type",
        request.crawler_type,
        input_flag,
        request.input,
        "--crawler_max_notes_count",
        str(request.max_items),
        "--get_comment",
        str(request.comments).lower(),
        "--get_sub_comment",
        str(request.sub_comments).lower(),
        "--save_data_option",
        request.save_option,
        "--headless",
        str(request.headless).lower(),
        "--cdp_connect_existing",
        str(request.browser_mode == "existing").lower(),
    ]
    if request.cookies:
        command.extend(["--cookies", request.cookies])
    if request.proxy_mode == "manual":
        command.extend([
            "--enable_ip_proxy", "true",
            "--ip_proxy_provider_name", "static",
            "--static_proxy_url", request.proxy_url,
        ])
    else:
        command.extend(["--enable_ip_proxy", "false"])
    return command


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


_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(cookie|authorization)\b(\s*:\s*)[^\r\n]+"),
    re.compile(
        r"(?i)([\"'])(cookie|authorization|password|(?:[\w-]*token)|(?:web_)?session|sessdata|bili_jct|dedeuserid_ckmd5)\1"
        r"(\s*[:=]\s*)([\"']).*?\4"
    ),
    re.compile(
        r"(?i)\b(cookie|authorization|password|(?:[\w-]*token)|(?:web_)?session|sessdata|bili_jct|dedeuserid_ckmd5)\b"
        r"(\s*[:=]\s*)[^\s,&}\]]+"
    ),
    re.compile(r"(?i)(https?://)([^\s/@:]+):([^\s/@]+)@"),
)


def redact_text(text: str) -> str:
    text = _SECRET_PATTERNS[0].sub(r"\1\2***", text)
    text = _SECRET_PATTERNS[1].sub(r"\1\2\1\3\4***\4", text)
    text = _SECRET_PATTERNS[2].sub(r"\1\2***", text)
    return _SECRET_PATTERNS[3].sub(r"\1***:***@", text)
