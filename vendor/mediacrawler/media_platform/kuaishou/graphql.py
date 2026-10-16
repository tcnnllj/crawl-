# -*- coding: utf-8 -*-
# Copyright (c) 2025 relakkes@gmail.com
#
# This file is part of MediaCrawler project.
# Repository: https://github.com/NanmiCoder/MediaCrawler/blob/main/media_platform/kuaishou/graphql.py
# GitHub: https://github.com/NanmiCoder
# Licensed under NON-COMMERCIAL LEARNING LICENSE 1.1
#

# 声明：本代码仅供学习和研究目的使用。使用者应遵守以下原则：
# 1. 不得用于任何商业用途。
# 2. 使用时应遵守目标平台的使用条款和robots.txt规则。
# 3. 不得进行大规模爬取或对平台造成运营干扰。
# 4. 应合理控制请求频率，避免给目标平台带来不必要的负担。
# 5. 不得用于任何非法或不当的用途。
#
# 详细许可条款请参阅项目根目录下的LICENSE文件。
# 使用本代码即表示您同意遵守上述原则和LICENSE中的所有条款。


# Kuaishou's data transmission is based on GraphQL
# This class is responsible for obtaining some GraphQL schemas
from pathlib import Path
from typing import Dict


class KuaiShouGraphQL:
    graphql_files = (
        "search_query.graphql",
        "video_detail.graphql",
        "comment_list.graphql",
        "vision_profile.graphql",
        "vision_profile_photo_list.graphql",
        "vision_profile_user_list.graphql",
        "vision_sub_comment_list.graphql",
    )

    def __init__(self):
        self.graphql_dir = Path(__file__).resolve().with_name("graphql")
        self.graphql_queries: Dict[str, str] = {}
        self.load_graphql_queries()

    def load_graphql_queries(self):
        for file in self.graphql_files:
            with (self.graphql_dir / file).open(encoding="utf-8") as f:
                query_name = Path(file).stem
                self.graphql_queries[query_name] = f.read()

    def get(self, query_name: str) -> str:
        return self.graphql_queries.get(query_name, "Query not found")
