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
    assert first[first.index("--get_comment") + 1] == "true"
    assert first[first.index("--get_sub_comment") + 1] == "false"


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


@pytest.mark.parametrize(
    "line",
    [
        "Cookie: secret_value",
        "Authorization: Bearer secret_value",
        "token=secret_value",
        "password: secret_value",
        "proxy=http://user:secret_value@example.com:8080",
    ],
)
def test_sensitive_log_text_is_redacted(line):
    assert "secret_value" not in redact_text(line)
