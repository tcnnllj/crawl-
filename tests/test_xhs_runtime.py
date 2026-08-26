from backend.platforms import PlatformRuntimeParser, get_platform_adapter


def parser_with(platform: str, *lines: str) -> PlatformRuntimeParser:
    parser = get_platform_adapter(platform).runtime_parser()
    for line in lines:
        parser.feed(line)
    return parser


def test_xhs_runtime_events_and_output_evidence():
    adapter = get_platform_adapter("xhs")
    parser = adapter.runtime_parser()

    assert parser.feed("[XiaoHongShuLogin.login_by_qrcode] waiting for scan code login, remaining time is 120s") == "waiting_login"
    assert parser.feed("[XiaoHongShuLogin.check_login_state] Login status confirmed by Cookie") == "running"
    parser.feed("[store.xhs.update_xhs_note] xhs note: redacted")
    assert parser.output_seen
    assert adapter.map_failure(parser, 0) is None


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
        assert get_platform_adapter("xhs").map_failure(parser_with("xhs", line), 0).code == code

    assert get_platform_adapter("xhs").map_failure(parser_with("xhs"), 2).code == "PROCESS_CRASH"
    assert get_platform_adapter("xhs").map_failure(parser_with("xhs"), 0).code == "OUTPUT_ERROR"


def test_bilibili_runtime_events_and_output_evidence():
    adapter = get_platform_adapter("bili")
    parser = adapter.runtime_parser()

    assert parser.feed("[BilibiliLogin.login_by_qrcode] Waiting for scan code login, remaining time is 120s") == "waiting_login"
    assert parser.feed("[BilibiliLogin.login_by_qrcode] Login successful then wait 5 seconds") == "running"
    parser.feed("[store.bilibili.update_bilibili_video] bilibili video id: redacted")

    assert adapter.map_failure(parser, 0) is None
    assert adapter.map_failure(parser_with("bili", "Login bilibili failed by qrcode login method"), 0).code == "AUTH_REQUIRED"
    assert adapter.map_failure(parser_with("bili"), 0).code == "OUTPUT_ERROR"


def test_new_platform_runtime_markers_are_registry_owned():
    cases = {
        "dy": ("[DouYinLogin.begin] login finished then check login state", "[store.douyin.update_douyin_aweme] douyin aweme id:1"),
        "ks": ("[KuaishouLogin.login_by_qrcode] waiting for scan code login", "[store.kuaishou.update_kuaishou_video] Kuaishou video id:1"),
        "wb": ("[WeiboLogin.login_by_qrcode] Waiting for scan code login", "[store.weibo.update_weibo_note] weibo note id:1"),
        "tieba": ("[BaiduTieBaLogin.login_by_qrcode] waiting for scan code login", "[store.tieba.update_tieba_note] tieba note:{}"),
        "zhihu": ("[ZhiHu.login_by_qrcode] waiting for scan code login", "[store.zhihu.update_zhihu_content] zhihu content:{}"),
    }
    for platform, (waiting, output) in cases.items():
        adapter = get_platform_adapter(platform)
        parser = adapter.runtime_parser()
        assert parser.feed(waiting) == "waiting_login"
        parser.feed(output)
        assert adapter.map_failure(parser, 0) is None
