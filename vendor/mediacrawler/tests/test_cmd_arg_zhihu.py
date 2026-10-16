# -*- coding: utf-8 -*-

import config
import pytest
from cmd_arg import parse_cmd


@pytest.mark.asyncio
async def test_zhihu_creator_cli_sets_creator_url_and_ignores_chinese_comma():
    await parse_cmd(
        [
            "--platform",
            "zhihu",
            "--type",
            "creator",
            "--creator_id",
            "https://www.zhihu.com/people/s1mple-70-60，",
        ]
    )

    assert config.ZHIHU_CREATOR_URL_LIST == [
        "https://www.zhihu.com/people/s1mple-70-60"
    ]
