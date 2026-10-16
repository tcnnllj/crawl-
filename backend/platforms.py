from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic_core import PydanticCustomError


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

    def capabilities(self) -> dict[str, bool]:
        return {
            "search": "search" in self.crawler_types,
            "detail": "detail" in self.crawler_types,
            "creator": "creator" in self.crawler_types,
            "comments": self.comments,
            "subComments": self.sub_comments,
            "media": self.media,
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.display_name,
            "crawlerTypes": list(self.crawler_types),
            "loginMethods": list(self.login_methods),
            "browserModes": list(self.browser_modes),
            "inputs": self.input_labels,
            "capabilities": self.capabilities(),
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
    result_directory_name: str | None = None
    auth_expired_markers: tuple[str, ...] = ()
    platform_limit_markers: tuple[str, ...] = ()

    def capabilities(self) -> dict[str, bool]:
        return self.definition.capabilities()

    def validate_request(self, request: Any) -> None:
        definition = self.definition
        if request.crawler_type not in definition.crawler_types:
            raise PydanticCustomError(
                "unsupported_capability",
                f"{definition.id} does not support {request.crawler_type}",
            )
        if request.login_type not in definition.runtime_login_methods:
            raise PydanticCustomError(
                "unsupported_capability",
                f"{definition.id} does not support {request.login_type} login",
            )
        if request.save_option not in definition.result_formats:
            raise PydanticCustomError(
                "unsupported_capability",
                f"{definition.id} does not support {request.save_option} output",
            )
        if request.crawler_type == "search" and request.max_items < definition.search_min_items:
            raise ValueError(
                f"{definition.id} search requires at least {definition.search_min_items} items"
            )
        if request.max_items > definition.max_items:
            raise ValueError(f"{definition.id} supports at most {definition.max_items} items")
        if request.comments and not definition.comments:
            raise PydanticCustomError(
                "unsupported_capability", f"{definition.id} does not support comments"
            )
        if request.sub_comments and not definition.sub_comments:
            raise PydanticCustomError(
                "unsupported_capability", f"{definition.id} does not support sub-comments"
            )
        if definition.id == "web":
            from .crawl4ai_worker import WebCrawlError, parse_urls

            if request.cookies or request.proxy_mode != "none" or request.browser_mode != "managed":
                raise PydanticCustomError("unsupported_capability", "web only supports public URLs without cookies or proxies")
            try:
                parse_urls(request.input, request.max_items)
            except WebCrawlError as exc:
                raise PydanticCustomError("invalid_web_url", exc.code) from None

    def create_task(self, request: Any) -> Any:
        self.validate_request(request)
        return request

    def build_command(self, request: Any) -> list[str]:
        input_flag = {
            "search": "--keywords",
            "detail": "--specified_id",
            "creator": "--creator_id",
        }[request.crawler_type]
        command = [
            "uv", "run", "python", "main.py",
            "--platform", request.platform,
            "--lt", request.login_type,
            "--type", request.crawler_type,
            input_flag, request.input,
            "--crawler_max_notes_count", str(request.max_items),
            "--get_comment", str(request.comments).lower(),
            "--get_sub_comment", str(request.sub_comments).lower(),
            "--save_data_option", request.save_option,
            "--headless", str(request.headless).lower(),
            "--cdp_connect_existing", str(request.browser_mode == "existing").lower(),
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

    def parse_result(self, stem: str, suffix: str) -> str:
        if suffix == ".xlsx":
            return "workbook"
        for source, target in self.dataset_aliases.items():
            if f"_{source}_" in f"_{stem.lower()}_" or stem.lower().endswith(f"_{source}"):
                return target
        return "unknown"

    def result_directory(self, save_format: str) -> str:
        if save_format == "excel" and self.excel_directory:
            return self.excel_directory
        return self.result_directory_name or self.definition.id

    def normalize_result(self, dataset_type: str, raw: dict[str, Any]) -> dict[str, Any]:
        fields = self.comment_fields if dataset_type == "comments" else self.content_fields
        legacy = {name: _first(raw, keys) for name, keys in fields.items()}
        return {
            **legacy,
            "id": legacy.get("id"),
            "platform": self.definition.id,
            "dataset": dataset_type,
            "author": legacy.get("author"),
            "content": legacy.get("content"),
            "timestamp": legacy.get("publishTime"),
            "metrics": {
                key: legacy[key]
                for key in ("likes", "comments", "collects", "shares")
                if legacy.get(key) is not None
            },
            "source_url": legacy.get("url"),
            "raw_sanitized": raw,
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
    "web": PlatformAdapter(
        definition=PlatformDefinition(
            id="web", display_name="公开网页", crawler_types=("detail",),
            login_methods=(), runtime_login_methods=("qrcode",), browser_modes=("managed",),
            input_labels={"detail": "公开网页 URL（每行一个，最多 10 个）"},
            comments=False, sub_comments=False, media=False,
            default_max_items=10, search_min_items=1, max_items=10,
            result_datasets=("contents",), result_formats=("jsonl",),
        ),
        output_markers=("WEB_RECORD ",), waiting_login_markers=(), running_markers=(),
        auth_failure_markers=(), content_fields={
            "id": ("id",), "title": ("title",), "content": ("content",),
            "url": ("url",), "publishTime": ("published_at",),
        }, comment_fields={}, dataset_aliases={"contents": "contents"},
        managed_profile="", account_logged_in_markers=(), account_logged_out_markers=(),
    ),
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
            result_datasets=("contents", "comments", "creators"),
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
    "dy": PlatformAdapter(
        definition=PlatformDefinition(
            id="dy",
            display_name="抖音",
            crawler_types=("search", "detail"),
            login_methods=("qrcode",),
            runtime_login_methods=("qrcode", "cookie"),
            browser_modes=("managed", "existing"),
            input_labels={"search": "关键词", "detail": "视频 ID / 视频链接"},
            comments=True,
            sub_comments=True,
            media=False,
            default_max_items=10,
            search_min_items=10,
        ),
        output_markers=("[store.douyin.update_douyin_aweme] douyin aweme id:",),
        waiting_login_markers=("[DouYinLogin.begin] login finished then check login state",),
        running_markers=(
            "[DouYinLogin.begin] Login successful then wait",
            "[DouYinCrawler.get_creators_and_videos] Begin get douyin creators",
        ),
        auth_failure_markers=(
            "[DouYinLogin.begin] login failed please confirm",
            "login qrcode not found please confirm",
        ),
        platform_limit_markers=("账号也许被风控了",),
        content_fields={
            "id": ("aweme_id",),
            "title": ("title",),
            "content": ("desc",),
            "author": ("nickname",),
            "url": ("aweme_url",),
            "publishTime": ("create_time",),
            "likes": ("liked_count",),
            "comments": ("comment_count",),
            "collects": ("collected_count",),
            "shares": ("share_count",),
        },
        comment_fields={
            "id": ("comment_id",),
            "contentId": ("aweme_id",),
            "author": ("nickname",),
            "content": ("content",),
            "publishTime": ("create_time",),
            "likes": ("like_count",),
            "parentId": ("parent_comment_id",),
        },
        dataset_aliases={"contents": "contents", "comments": "comments"},
        managed_profile="cdp_dy_user_data_dir",
        account_logged_in_markers=("[DouYinLogin.begin] Login successful then wait",),
        account_logged_out_markers=(),
        result_directory_name="douyin",
    ),
    "ks": PlatformAdapter(
        definition=PlatformDefinition(
            id="ks",
            display_name="快手",
            crawler_types=("search", "detail"),
            login_methods=("qrcode",),
            runtime_login_methods=("qrcode", "cookie"),
            browser_modes=("managed", "existing"),
            input_labels={"search": "关键词", "detail": "视频 ID / 视频链接"},
            comments=True,
            sub_comments=True,
            media=False,
            default_max_items=20,
            search_min_items=20,
        ),
        output_markers=("[store.kuaishou.update_kuaishou_video] Kuaishou video id:",),
        waiting_login_markers=("[KuaishouLogin.login_by_qrcode] waiting for scan code login",),
        running_markers=(
            "[KuaishouLogin.login_by_qrcode] Login successful then wait",
            "[KuaiShouCrawler.get_creators_and_videos] Begin get kuaishou creators",
        ),
        auth_failure_markers=(
            "Login kuaishou failed by qrcode login method",
            "login failed , have not found qrcode",
        ),
        platform_limit_markers=("may be been blocked", "result: 50"),
        content_fields={
            "id": ("video_id",),
            "title": ("title",),
            "content": ("desc",),
            "author": ("nickname",),
            "url": ("video_url",),
            "publishTime": ("create_time",),
            "likes": ("liked_count",),
            "comments": ("comment_count",),
            "collects": ("collected_count",),
            "shares": ("share_count",),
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
        dataset_aliases={"contents": "contents", "comments": "comments"},
        managed_profile="cdp_ks_user_data_dir",
        account_logged_in_markers=("[KuaishouLogin.login_by_qrcode] Login successful then wait",),
        account_logged_out_markers=(),
        result_directory_name="kuaishou",
    ),
    "wb": PlatformAdapter(
        definition=PlatformDefinition(
            id="wb",
            display_name="微博",
            crawler_types=("search", "detail"),
            login_methods=("qrcode",),
            runtime_login_methods=("qrcode", "cookie"),
            browser_modes=("managed", "existing"),
            input_labels={"search": "关键词", "detail": "微博 ID"},
            comments=True,
            sub_comments=True,
            media=False,
            default_max_items=10,
            search_min_items=10,
        ),
        output_markers=("[store.weibo.update_weibo_note] weibo note id:",),
        waiting_login_markers=("[WeiboLogin.login_by_qrcode] Waiting for scan code login",),
        running_markers=(
            "[WeiboLogin.login_by_qrcode] Login successful then wait",
            "[WeiboCrawler.get_creators_and_notes] Begin get weibo creators",
        ),
        auth_failure_markers=(
            "Login weibo failed by qrcode login method",
            "login failed , have not found qrcode",
        ),
        platform_limit_markers=("may be been blocked",),
        content_fields={
            "id": ("note_id",),
            "title": ("content",),
            "content": ("content",),
            "author": ("nickname",),
            "url": ("note_url",),
            "publishTime": ("create_time",),
            "likes": ("liked_count",),
            "comments": ("comments_count",),
            "collects": ("collected_count",),
            "shares": ("shared_count",),
        },
        comment_fields={
            "id": ("comment_id",),
            "contentId": ("note_id",),
            "author": ("nickname",),
            "content": ("content",),
            "publishTime": ("create_time",),
            "likes": ("comment_like_count",),
            "parentId": ("parent_comment_id",),
        },
        dataset_aliases={"contents": "contents", "comments": "comments"},
        managed_profile="cdp_wb_user_data_dir",
        account_logged_in_markers=("[WeiboLogin.login_by_qrcode] Login successful then wait",),
        account_logged_out_markers=("[WeiboClient.pong] cookie may be invalid",),
        result_directory_name="weibo",
    ),
    "tieba": PlatformAdapter(
        definition=PlatformDefinition(
            id="tieba",
            display_name="百度贴吧",
            crawler_types=("search", "detail", "creator"),
            login_methods=("qrcode",),
            runtime_login_methods=("qrcode", "cookie"),
            browser_modes=("managed", "existing"),
            input_labels={
                "search": "关键词",
                "detail": "帖子 ID / 帖子链接",
                "creator": "作者 portrait ID / 主页链接",
            },
            comments=True,
            sub_comments=True,
            media=False,
            default_max_items=10,
            search_min_items=10,
            result_datasets=("contents", "comments", "creators"),
        ),
        output_markers=("[store.tieba.update_tieba_note] tieba note:",),
        waiting_login_markers=("[BaiduTieBaLogin.login_by_qrcode] waiting for scan code login",),
        running_markers=(
            "[BaiduTieBaLogin.login_by_qrcode] Login successful then wait",
            "[TieBaCrawler.get_creators_and_notes] Begin get tieba creators",
        ),
        auth_failure_markers=(
            "Login baidutieba failed by qrcode login method",
            "login failed , have not found qrcode",
        ),
        platform_limit_markers=("security verification",),
        content_fields={
            "id": ("note_id",),
            "title": ("title",),
            "content": ("desc",),
            "author": ("user_nickname",),
            "url": ("note_url",),
            "publishTime": ("publish_time",),
            "likes": ("liked_count",),
            "comments": ("total_replay_num",),
            "collects": ("collected_count",),
            "shares": ("share_count",),
        },
        comment_fields={
            "id": ("comment_id",),
            "contentId": ("note_id",),
            "author": ("user_nickname",),
            "content": ("content",),
            "publishTime": ("publish_time",),
            "likes": ("like_count",),
            "parentId": ("parent_comment_id",),
        },
        dataset_aliases={"contents": "contents", "comments": "comments", "creators": "creators"},
        managed_profile="cdp_tieba_user_data_dir",
        account_logged_in_markers=("[BaiduTieBaLogin.login_by_qrcode] Login successful then wait",),
        account_logged_out_markers=("No valid login cookies found, need to login",),
    ),
    "zhihu": PlatformAdapter(
        definition=PlatformDefinition(
            id="zhihu",
            display_name="知乎",
            crawler_types=("search", "detail"),
            login_methods=("qrcode",),
            runtime_login_methods=("qrcode", "cookie"),
            browser_modes=("managed", "existing"),
            input_labels={"search": "关键词", "detail": "回答 / 文章 / 视频链接"},
            comments=True,
            sub_comments=True,
            media=False,
            default_max_items=20,
            search_min_items=20,
        ),
        output_markers=("[store.zhihu.update_zhihu_content] zhihu content:",),
        waiting_login_markers=("[ZhiHu.login_by_qrcode] waiting for scan code login",),
        running_markers=(
            "[ZhiHu.login_by_qrcode] Login successful then wait",
            "[ZhihuCrawler.get_creators_and_notes] Begin get xiaohongshu creators",
        ),
        auth_failure_markers=(
            "Login zhihu failed by qrcode login method",
            "login failed , have not found qrcode",
        ),
        platform_limit_markers=("Request failed with status code 429",),
        content_fields={
            "id": ("content_id",),
            "title": ("title",),
            "content": ("content_text", "desc"),
            "author": ("user_nickname",),
            "url": ("content_url",),
            "publishTime": ("created_time",),
            "likes": ("voteup_count",),
            "comments": ("comment_count",),
            "collects": ("collected_count",),
            "shares": ("share_count",),
        },
        comment_fields={
            "id": ("comment_id",),
            "contentId": ("content_id",),
            "author": ("user_nickname",),
            "content": ("content",),
            "publishTime": ("publish_time",),
            "likes": ("like_count",),
            "parentId": ("parent_comment_id",),
        },
        dataset_aliases={"contents": "contents", "comments": "comments"},
        managed_profile="cdp_zhihu_user_data_dir",
        account_logged_in_markers=("[ZhiHu.login_by_qrcode] Login successful then wait",),
        account_logged_out_markers=("[ZhiHuClient.pong] Ping zhihu failed",),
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
