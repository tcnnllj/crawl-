import pytest
from pydantic import ValidationError

from backend.contract import (
    sanitize_recursive_bounded,
    CrawlerRequest,
    build_command,
    command_for_log,
    redact_text,
    sanitize_recursive,
)
from backend.platforms import get_platform_adapter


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


@pytest.mark.parametrize(
    ("platform", "minimum"),
    [("dy", 10), ("ks", 20), ("wb", 10), ("tieba", 10), ("zhihu", 20)],
)
def test_new_platform_search_uses_registry_limits_and_shared_command(platform, minimum):
    request = CrawlerRequest(platform=platform, crawlerType="search", input="public query")
    command = build_command(request)

    assert request.max_items == minimum
    assert command[command.index("--platform") + 1] == platform
    assert command[command.index("--crawler_max_notes_count") + 1] == str(minimum)


def test_only_bounded_new_platform_creator_is_advertised():
    assert CrawlerRequest(platform="tieba", crawlerType="creator", input="portrait-id")
    assert get_platform_adapter("tieba").parse_result("creator_creators_2026-08-25", ".jsonl") == "creators"
    for platform in ("dy", "ks", "wb", "zhihu"):
        with pytest.raises(ValidationError) as exc:
            CrawlerRequest(platform=platform, crawlerType="creator", input="creator")
        assert exc.value.errors()[0]["type"] == "unsupported_capability"


@pytest.mark.parametrize("save_option", ["jsonl", "json", "csv", "excel"])
def test_registry_supported_save_options_are_accepted(save_option):
    request = CrawlerRequest(
        platform="xhs", crawlerType="search", input="public query", saveOption=save_option
    )

    assert request.save_option == save_option


@pytest.mark.parametrize(
    ("platform", "save_option"),
    [("xhs", "sqlite"), ("xhs", "mongodb"), ("xhs", "postgres"), ("bili", "db")],
)
def test_unadvertised_save_options_are_rejected(platform, save_option):
    with pytest.raises(ValidationError) as exc:
        CrawlerRequest(
            platform=platform, crawlerType="search", input="public query", saveOption=save_option
        )

    assert exc.value.errors()[0]["type"] == "unsupported_capability"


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
        "master_url=https://sns-video.example/video.mp4?sign=secret_value&t=123",
        "web_session=secret_value",
        "SESSDATA=secret_value",
        "bili_jct=secret_value",
        "Search notes response: {'xsec_token': 'secret_value', 'user': {'web_session': 'other_secret'}}",
    ],
)
def test_sensitive_log_text_is_redacted(line):
    assert "secret_value" not in redact_text(line)
    assert "other_secret" not in redact_text(line)


@pytest.mark.parametrize(
    "key",
    [
        "sessionid", "session_id", "cookies", "Cookie", "web_session",
        "access_token", "refresh_token", "stoken", "ptoken", "authorization",
        "password", "api_key", "SESSIONID", "Session_Id", "session-id",
        "accessToken", "cookies[]",
    ],
)
def test_sensitive_key_variants_are_redacted_in_plain_text_and_urls(key):
    secret = "plaintext-hit-must-be-zero"

    assert secret not in redact_text(f"{key}={secret}")
    redacted_url = redact_text(f"https://example.test/path?public=kept&{key}={secret}")
    assert secret not in redacted_url
    assert "public=kept" in redacted_url


def test_non_secret_sign_words_are_not_redacted():
    assert redact_text("design=modern assignment=homework") == "design=modern assignment=homework"


def test_adversarial_nested_and_encoded_credentials_are_redacted():
    secret = "plaintext-hit-must-be-zero"
    value = (
        {"cookies[]": secret},
        [{"Session_Id": secret}, f"Authorization: {secret}"],
    )

    assert secret not in repr(sanitize_recursive(value))
    assert secret not in redact_text(f"ValueError('headers={{cookies[]={secret}}}')")
    assert secret not in redact_text(
        f"https://example.test/?cookies%5B%5D={secret}&accessToken={secret}%2Dencoded"
    )


# --------------------------------------------------- N09 remediation: R-N09-02

@pytest.mark.parametrize(
    "key",
    [
        "modelApiKey", "model_api_key", "model-api-key", "X-API-Key", "x-api-key",
        "apiKey", "apikey", "auth", "sig", "signature", "proxyPassword",
        "refreshToken", "secretKey",
    ],
)
def test_remediation_sensitive_key_variants_are_redacted(key):
    secret = "remediation-hit-must-be-zero"
    assert secret not in redact_text(f"{key}={secret}")
    assert secret not in redact_text(f"https://example.test/path?public=kept&{key}={secret}")
    assert "public=kept" in redact_text(f"https://example.test/path?public=kept&{key}={secret}")


def test_remediation_plain_words_containing_key_are_not_redacted():
    # "key" only matches as a whole normalized part, never as a substring.
    assert redact_text("monkey=1 keyboard=2 keyCount=3") == "monkey=1 keyboard=2 keyCount=3"
    assert sanitize_recursive({"monkey": "m", "keyboard": "k", "keyCount": 3}) == {
        "monkey": "m", "keyboard": "k", "keyCount": 3,
    }


def test_remediation_bare_key_is_sensitive():
    secret = "remediation-hit-must-be-zero"
    assert secret not in redact_text(f"key={secret}")
    assert sanitize_recursive({"key": secret}) == {"key": "***"}


def test_remediation_url_fragment_credentials_are_redacted():
    secret = "remediation-hit-must-be-zero"
    text = redact_text(f"https://x.test/path#access_token={secret}")
    assert secret not in text
    # Query-string-style fragments are redacted key by key.
    kept = redact_text("https://x.test/path#a=1&access_token=SECRET2&public=kept")
    assert "SECRET2" not in kept and "public=kept" in kept
    # Non-query fragments are dropped conservatively.
    assert redact_text("https://x.test/path#section-2") == "https://x.test/path"


def test_remediation_header_like_plain_strings_are_redacted():
    secret = "remediation-hit-must-be-zero"
    for line in (
        f"Authorization: Bearer {secret}",
        f"X-API-Key: {secret}",
        f"Cookie: session={secret}",
        f"x-auth-token: {secret}",
    ):
        assert secret not in redact_text(line)
    assert secret not in redact_text(f"headers={{'X-API-Key': '{secret}'}}")


def test_remediation_nested_dict_and_list_secrets_are_redacted():
    secret = "remediation-hit-must-be-zero"
    value = {
        "nested": {"modelApiKey": secret, "deep": [{"auth": secret}]},
        "items": [{"X-API-Key": secret}, [{"sig": secret}]],
        "url": f"https://example.test/#access_token={secret}",
    }
    assert secret not in repr(sanitize_recursive(value))
    assert secret not in repr(sanitize_recursive_bounded(value).value)
