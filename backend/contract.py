import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CrawlerRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    platform: Literal["xhs", "dy", "ks", "bili", "wb", "tieba", "zhihu"]
    crawler_type: Literal["search", "detail", "creator"] = Field(alias="crawlerType")
    input: str
    login_type: Literal["qrcode", "phone", "cookie"] = Field("qrcode", alias="loginType")
    max_items: int = Field(100, ge=1, le=10_000, alias="maxItems")
    comments: bool = True
    sub_comments: bool = Field(False, alias="subComments")
    save_option: Literal["csv", "db", "json", "jsonl", "sqlite", "mongodb", "excel", "postgres"] = Field(
        "jsonl", alias="saveOption"
    )
    headless: bool = False
    cookies: str = ""

    @model_validator(mode="after")
    def validate_combination(self):
        self.input = self.input.strip()
        if not self.input:
            raise ValueError(f"{self.crawler_type} mode requires input")
        if self.sub_comments and not self.comments:
            raise ValueError("subComments requires comments")
        if self.login_type == "cookie" and not self.cookies.strip():
            raise ValueError("cookie login requires cookies")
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
    ]
    if request.cookies:
        command.extend(["--cookies", request.cookies])
    return command


def build_help_command() -> list[str]:
    return ["uv", "run", "python", "main.py", "--help"]


def command_for_log(command: list[str]) -> list[str]:
    safe = command.copy()
    if "--cookies" in safe:
        index = safe.index("--cookies") + 1
        if index < len(safe):
            safe[index] = "***"
    return safe


_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(cookie|authorization|token|password)\b(\s*[:=]\s*)[^\r\n]+"),
    re.compile(r"(?i)(https?://)([^\s/@:]+):([^\s/@]+)@"),
)


def redact_text(text: str) -> str:
    text = _SECRET_PATTERNS[0].sub(r"\1\2***", text)
    return _SECRET_PATTERNS[1].sub(r"\1***:***@", text)
