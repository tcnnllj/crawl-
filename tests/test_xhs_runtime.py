from backend.xhs_runtime import CrawlerErrorMapper, XhsRuntimeEventParser


def parser_with(*lines: str) -> XhsRuntimeEventParser:
    parser = XhsRuntimeEventParser()
    for line in lines:
        parser.feed(line)
    return parser


def test_xhs_runtime_events_and_output_evidence():
    parser = XhsRuntimeEventParser()

    assert parser.feed("[XiaoHongShuLogin.login_by_qrcode] waiting for scan code login, remaining time is 120s") == "waiting_login"
    assert parser.feed("[XiaoHongShuLogin.check_login_state] Login status confirmed by Cookie") == "running"
    parser.feed("[store.xhs.update_xhs_note] xhs note: redacted")
    assert parser.output_seen
    assert CrawlerErrorMapper.map_xhs(parser, 0) is None


def test_xhs_error_mapping_uses_stable_evidence():
    cases = [
        ("Login xiaohongshu failed by qrcode login method", "AUTH_REQUIRED"),
        ("XHS request blocked with HTTP 403", "AUTH_EXPIRED"),
        ("Browser failed to start within 60 seconds", "BROWSER_ERROR"),
        ("playwright._impl._errors.TargetClosedError: Page.goto", "BROWSER_ERROR"),
        ("httpx.ConnectError: network down", "NETWORK_ERROR"),
        ("XHS request blocked with HTTP 429", "PLATFORM_LIMIT"),
    ]
    for line, code in cases:
        assert CrawlerErrorMapper.map_xhs(parser_with(line), 0).code == code

    assert CrawlerErrorMapper.map_xhs(parser_with(), 2).code == "PROCESS_CRASH"
    assert CrawlerErrorMapper.map_xhs(parser_with(), 0).code == "OUTPUT_ERROR"
