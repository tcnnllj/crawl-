from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PlatformDefinition:
    id: str
    display_name: str
    crawler_types: tuple[str, ...]
    login_methods: tuple[str, ...]
    runtime_login_methods: tuple[str, ...]
    browser_modes: tuple[str, ...]
    input_labels: dict[str, str]
    comments: bool
    sub_comments: bool
    media: bool
    default_max_items: int
    search_min_items: int
    max_items: int = 10_000
    result_datasets: tuple[str, ...] = ("contents", "comments")
    result_formats: tuple[str, ...] = ("jsonl", "json", "csv", "excel")

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.display_name,
            "crawlerTypes": list(self.crawler_types),
            "loginMethods": list(self.login_methods),
            "browserModes": list(self.browser_modes),
            "inputs": self.input_labels,
            "capabilities": {
                "search": "search" in self.crawler_types,
                "detail": "detail" in self.crawler_types,
                "creator": "creator" in self.crawler_types,
                "comments": self.comments,
                "subComments": self.sub_comments,
                "media": self.media,
            },
            "defaults": {
                "maxItems": self.default_max_items,
                "comments": False,
                "subComments": False,
                "headless": False,
            },
            "limits": {"minItems": self.search_min_items, "maxItems": self.max_items},
            "result": {
                "datasets": list(self.result_datasets),
                "formats": list(self.result_formats),
            },
        }


@dataclass(frozen=True)
class PlatformAdapter:
    definition: PlatformDefinition
    output_markers: tuple[str, ...]
    waiting_login_markers: tuple[str, ...]
    running_markers: tuple[str, ...]
    auth_failure_markers: tuple[str, ...]
    content_fields: dict[str, tuple[str, ...]]
    comment_fields: dict[str, tuple[str, ...]]
    dataset_aliases: dict[str, str]
    managed_profile: str
    account_logged_in_markers: tuple[str, ...]
    account_logged_out_markers: tuple[str, ...]
    excel_directory: str | None = None
    auth_expired_markers: tuple[str, ...] = ()
    platform_limit_markers: tuple[str, ...] = ()

    def validate(
        self,
        crawler_type: str,
        login_type: str,
        max_items: int,
        comments: bool,
        sub_comments: bool,
    ) -> None:
        definition = self.definition
        if crawler_type not in definition.crawler_types:
            raise ValueError(f"{definition.id} does not support {crawler_type}")
        if login_type not in definition.runtime_login_methods:
            raise ValueError(f"{definition.id} does not support {login_type} login")
        if crawler_type == "search" and max_items < definition.search_min_items:
            raise ValueError(
                f"{definition.id} search requires at least {definition.search_min_items} items"
            )
        if max_items > definition.max_items:
            raise ValueError(f"{definition.id} supports at most {definition.max_items} items")
        if comments and not definition.comments:
            raise ValueError(f"{definition.id} does not support comments")
        if sub_comments and not definition.sub_comments:
            raise ValueError(f"{definition.id} does not support sub-comments")

    def dataset_type(self, stem: str, suffix: str) -> str:
        if suffix == ".xlsx":
            return "workbook"
        for source, target in self.dataset_aliases.items():
            if f"_{source}_" in f"_{stem.lower()}_" or stem.lower().endswith(f"_{source}"):
                return target
        return "unknown"

    def result_directory(self, save_format: str) -> str:
        if save_format == "excel" and self.excel_directory:
            return self.excel_directory
        return self.definition.id

    def normalize(self, dataset_type: str, raw: dict[str, Any]) -> dict[str, Any]:
        fields = self.comment_fields if dataset_type == "comments" else self.content_fields
        return {
            "platform": self.definition.id,
            **{name: _first(raw, keys) for name, keys in fields.items()},
        }

    def runtime_parser(self) -> PlatformRuntimeParser:
        return PlatformRuntimeParser(self)

    def map_failure(self, parser: PlatformRuntimeParser, exit_code: int) -> CrawlerFailure | None:
        name = self.definition.display_name
        if parser.auth_failure:
            return CrawlerFailure("AUTH_REQUIRED", f"需要登录{name}，请在浏览器中完成登录后重试。")
        if parser.auth_expired:
            return CrawlerFailure("AUTH_EXPIRED", f"{name}登录状态已失效，请重新登录。")
        if parser.browser_failure:
            return CrawlerFailure("BROWSER_ERROR", "浏览器启动失败，请确认 Chrome、Edge 或 Playwright 浏览器可用。")
        if parser.network_failure:
            return CrawlerFailure("NETWORK_ERROR", "网络连接异常，请检查网络或代理设置。")
        if parser.platform_limit:
            return CrawlerFailure("PLATFORM_LIMIT", "平台暂时限制了本次访问，请稍后再试。")
        if exit_code != 0:
            return CrawlerFailure("PROCESS_CRASH", f"Crawler exited with code {exit_code}.")
        if not parser.output_seen:
            return CrawlerFailure("OUTPUT_ERROR", f"采集进程已结束，但没有发现{name}内容输出。")
        return None


@dataclass(frozen=True)
class CrawlerFailure:
    code: str
    message: str


class PlatformRuntimeParser:
    def __init__(self, adapter: PlatformAdapter) -> None:
        self.adapter = adapter
        self.output_seen = False
        self.auth_failure = False
        self.auth_expired = False
        self.browser_failure = False
        self.network_failure = False
        self.platform_limit = False

    def feed(self, text: str) -> str | None:
        adapter = self.adapter
        self.output_seen |= _contains(text, adapter.output_markers)
        self.auth_failure |= _contains(text, adapter.auth_failure_markers)
        self.auth_expired |= _contains(text, adapter.auth_expired_markers)
        self.browser_failure |= _contains(text, _BROWSER_FAILURE_MARKERS)
        self.network_failure |= _contains(text, _NETWORK_FAILURE_MARKERS)
        self.platform_limit |= _contains(text, adapter.platform_limit_markers)
        if _contains(text, adapter.waiting_login_markers):
            return "waiting_login"
        if _contains(text, adapter.running_markers):
            return "running"
        return None


_CONTENT_FIELDS = {
    "id": ("note_id",),
    "title": ("title",),
    "content": ("desc",),
    "author": ("nickname",),
    "url": ("note_url",),
    "publishTime": ("time", "create_time"),
    "likes": ("liked_count",),
    "comments": ("comment_count",),
    "collects": ("collected_count",),
    "shares": ("share_count",),
}
_COMMENT_FIELDS = {
    "id": ("comment_id",),
    "contentId": ("note_id",),
    "author": ("nickname",),
    "content": ("content",),
    "publishTime": ("create_time",),
    "likes": ("like_count",),
    "parentId": ("parent_comment_id",),
}


_ADAPTERS = {
    "xhs": PlatformAdapter(
        definition=PlatformDefinition(
            id="xhs",
            display_name="小红书",
            crawler_types=("search", "detail", "creator"),
            login_methods=("qrcode",),
            runtime_login_methods=("qrcode", "cookie"),
            browser_modes=("managed", "existing"),
            input_labels={
                "search": "关键词",
                "detail": "内容 ID / 内容链接",
                "creator": "作者 ID / 作者主页链接",
            },
            comments=True,
            sub_comments=True,
            media=False,
            default_max_items=3,
            search_min_items=1,
        ),
        output_markers=("[store.xhs.update_xhs_note] xhs note:",),
        waiting_login_markers=("waiting for scan code login",),
        running_markers=("Login successful then wait", "Login status confirmed by"),
        auth_failure_markers=(
            "Login xiaohongshu failed by qrcode login method",
            "login failed , have not found qrcode",
        ),
        auth_expired_markers=("XHS request blocked with HTTP 401", "XHS request blocked with HTTP 403"),
        platform_limit_markers=(
            "XHS request blocked with HTTP 429",
            "XHS account security restriction",
            "CAPTCHA appeared, request failed",
            "Access restricted while getting note",
        ),
        content_fields=_CONTENT_FIELDS,
        comment_fields=_COMMENT_FIELDS,
        dataset_aliases={"contents": "contents", "comments": "comments", "creators": "creators"},
        managed_profile="cdp_xhs_user_data_dir",
        account_logged_in_markers=("Login state result: True",),
        account_logged_out_markers=("Login state result: False",),
    ),
    "bili": PlatformAdapter(
        definition=PlatformDefinition(
            id="bili",
            display_name="哔哩哔哩",
            crawler_types=("search", "detail"),
            login_methods=("qrcode",),
            runtime_login_methods=("qrcode", "cookie"),
            browser_modes=("managed", "existing"),
            input_labels={"search": "关键词", "detail": "视频 BV 号 / 视频链接"},
            comments=True,
            sub_comments=True,
            media=False,
            default_max_items=20,
            search_min_items=20,
        ),
        output_markers=("[store.bilibili.update_bilibili_video] bilibili video id:",),
        waiting_login_markers=("Waiting for scan code login",),
        running_markers=("Login successful then wait",),
        auth_failure_markers=(
            "Login bilibili failed by qrcode login method",
            "login failed , have not found qrcode",
        ),
        platform_limit_markers=("Bilibili request blocked with HTTP 429",),
        content_fields={
            "id": ("video_id",),
            "title": ("title",),
            "content": ("desc",),
            "author": ("nickname",),
            "url": ("video_url",),
            "publishTime": ("create_time",),
            "likes": ("liked_count",),
            "comments": ("video_comment",),
            "collects": ("video_favorite_count",),
            "shares": ("video_share_count",),
        },
        comment_fields={
            "id": ("comment_id",),
            "contentId": ("video_id",),
            "author": ("nickname",),
            "content": ("content",),
            "publishTime": ("create_time",),
            "likes": ("like_count",),
            "parentId": ("parent_comment_id",),
        },
        dataset_aliases={
            "videos": "contents",
            "contents": "contents",
            "comments": "comments",
            "creators": "creators",
        },
        managed_profile="cdp_bili_user_data_dir",
        account_logged_in_markers=("Use cache login state get web interface successfull!",),
        account_logged_out_markers=("Begin login Bilibili",),
        excel_directory="bilibili",
    ),
}

_BROWSER_FAILURE_MARKERS = (
    "No available browser found",
    "Browser failed to start within",
    "Executable doesn't exist",
    "TargetClosedError",
)
_NETWORK_FAILURE_MARKERS = (
    "Network connection error, please check network settings or restart",
    "ConnectError",
    "ConnectTimeout",
    "[Errno 11001]",
)


def get_platform_adapter(platform: str) -> PlatformAdapter:
    try:
        return _ADAPTERS[platform]
    except KeyError as exc:
        raise ValueError(f"unsupported platform: {platform}") from exc


def list_platforms() -> list[PlatformDefinition]:
    return [adapter.definition for adapter in _ADAPTERS.values()]


def _contains(text: str, markers: tuple[str, ...]) -> bool:
    return any(marker in text for marker in markers)


def _first(raw: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in raw and raw[key] is not None:
            return raw[key]
    return None
