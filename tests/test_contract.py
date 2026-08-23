import pytest
from pydantic import ValidationError

from backend.contract import CrawlerRequest, build_command, command_for_log, redact_text


@pytest.mark.parametrize(
    ("mode", "value", "flag"),
    [
        ("search", "人工智能", "--keywords"),
        ("detail", "note-1", "--specified_id"),
        ("creator", "user-1", "--creator_id"),
    ],
)
def test_modes_build_deterministic_commands(mode, value, flag):
    request = CrawlerRequest(platform="xhs", crawlerType=mode, input=value)
    first = build_command(request)

    assert first == build_command(request)
    assert first[first.index(flag) + 1] == value
    assert first[first.index("--get_comment") + 1] == "false"
    assert first[first.index("--get_sub_comment") + 1] == "false"
    assert first[first.index("--cdp_connect_existing") + 1] == "false"


@pytest.mark.parametrize(
    "payload",
    [
        {"platform": "xhs", "crawlerType": "search", "input": ""},
        {"platform": "xhs", "crawlerType": "detail", "input": "  "},
        {"platform": "xhs", "crawlerType": "creator", "input": ""},
        {"platform": "xhs", "crawlerType": "search", "input": "x", "maxItems": 0},
        {"platform": "xhs", "crawlerType": "search", "input": "x", "maxItems": 10_001},
        {
            "platform": "xhs",
            "crawlerType": "search",
            "input": "x",
            "comments": False,
            "subComments": True,
        },
        {"platform": "xhs", "crawlerType": "search", "input": "x", "loginType": "cookie"},
        {"platform": "xhs", "crawlerType": "search", "input": "x", "loginType": "phone"},
    ],
)
def test_invalid_requests_are_rejected(payload):
    with pytest.raises(ValidationError):
        CrawlerRequest.model_validate(payload)


def test_cookie_is_passed_to_process_but_redacted_from_log():
    secret = "session=top-secret"
    command = build_command(
        CrawlerRequest(
            platform="xhs",
            crawlerType="search",
            input="x",
            loginType="cookie",
            cookies=secret,
        )
    )

    assert secret in command
    assert secret not in command_for_log(command)
    assert command_for_log(command)[command.index("--cookies") + 1] == "***"


def test_xhs_browser_mode_is_explicit_and_deterministic():
    managed = build_command(CrawlerRequest(platform="xhs", crawlerType="search", input="x"))
    existing = build_command(
        CrawlerRequest(platform="xhs", crawlerType="search", input="x", browserMode="existing")
    )

    assert managed[managed.index("--cdp_connect_existing") + 1] == "false"
    assert existing[existing.index("--cdp_connect_existing") + 1] == "true"


def test_manual_proxy_uses_upstream_static_provider_without_credentials():
    command = build_command(CrawlerRequest(
        platform="xhs",
        crawlerType="search",
        input="x",
        proxyMode="manual",
        proxyUrl="http://127.0.0.1:7890",
    ))
    assert command[command.index("--enable_ip_proxy") + 1] == "true"
    assert command[command.index("--ip_proxy_provider_name") + 1] == "static"
    assert command[command.index("--static_proxy_url") + 1] == "http://127.0.0.1:7890"
    with pytest.raises(ValidationError):
        CrawlerRequest(
            platform="xhs",
            crawlerType="search",
            input="x",
            proxyMode="manual",
            proxyUrl="http://user:password@127.0.0.1:7890",
        )


def test_bilibili_contract_uses_audited_capabilities_and_page_size():
    request = CrawlerRequest(platform="bili", crawlerType="search", input="public query")
    command = build_command(request)

    assert request.max_items == 20
    assert command[command.index("--platform") + 1] == "bili"
    assert command[command.index("--crawler_max_notes_count") + 1] == "20"
    for payload in (
        {"platform": "bili", "crawlerType": "search", "input": "x", "maxItems": 3},
        {"platform": "bili", "crawlerType": "creator", "input": "x"},
        {"platform": "bili", "crawlerType": "search", "input": "x", "loginType": "phone"},
        {"platform": "unknown", "crawlerType": "search", "input": "x"},
    ):
        with pytest.raises(ValidationError):
            CrawlerRequest.model_validate(payload)


def test_xhs_url_token_is_passed_to_process_but_redacted_from_log():
    target = "https://www.xiaohongshu.com/explore/note?xsec_token=top-secret&xsec_source=pc_search"
    command = build_command(CrawlerRequest(platform="xhs", crawlerType="detail", input=target))

    assert target in command
    assert "top-secret" not in " ".join(command_for_log(command))


@pytest.mark.parametrize(
    "line",
    [
        "Cookie: secret_value",
        "Authorization: Bearer secret_value",
        "token=secret_value",
        "password: secret_value",
        "proxy=http://user:secret_value@example.com:8080",
        "note_url=https://www.xiaohongshu.com/explore/id?xsec_token=secret_value&xsec_source=pc_search",
        "web_session=secret_value",
        "SESSDATA=secret_value",
        "bili_jct=secret_value",
        "Search notes response: {'xsec_token': 'secret_value', 'user': {'web_session': 'other_secret'}}",
    ],
)
def test_sensitive_log_text_is_redacted(line):
    assert "secret_value" not in redact_text(line)
    assert "other_secret" not in redact_text(line)
