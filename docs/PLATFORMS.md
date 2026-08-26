# Platform Support

This document separates what the adjacent MediaCrawler engine exposes from what MediaCrawler Desktop accepts and has verified. The audit is based on the current local upstream CLI and platform/store implementations, not on upstream documentation alone.

## Upstream audit

All seven upstream platform entry points use the shared CLI flags for crawler type, login type, maximum count, comments, sub-comments, save option, headless mode, and CDP browser mode. They also use the shared CDP browser manager, so Desktop can select managed ownership without adding a platform-specific browser launcher.

| ID | Display name | Modes present upstream | QR | Phone implementation | Search page minimum | File result root | Known constraint |
| --- | --- | --- | --- | --- | ---: | --- | --- |
| `xhs` | 小红书 | Search / Detail / Creator | yes | not product-usable | 20 upstream; product patch permits 1 | `data/xhs` | `XHS_BROWSER_001` bounds Search to the requested count. |
| `dy` | 抖音 | Search / Detail / Creator | yes | implemented, interactive | 10 | `data/dy` | Search fetches complete ten-item pages. |
| `ks` | 快手 | Search / Detail / Creator | yes | stub | 20 | `data/ks` | Search fetches complete twenty-item pages. |
| `bili` | 哔哩哔哩 | Search / Detail / Creator | yes | stub | 20 | `data/bili`; Excel `data/bilibili` | Creator crawls all creator videos and does not honor the product limit. |
| `wb` | 微博 | Search / Detail / Creator | yes | stub | 10 | `data/wb` | Search fetches complete ten-item pages. |
| `tieba` | 贴吧 | Search / Detail / Creator | yes | stub | 10 | `data/tieba` | Search fetches complete ten-item pages; `TIEBA_SEARCH_001` keeps this endpoint unsigned. |
| `zhihu` | 知乎 | Search / Detail / Creator | yes | TODO | 20 | `data/zhihu` | Search fetches complete twenty-item pages; `ZHIHU_LOG_001` logs counts instead of full responses. |

The CLI accepts QR, phone, and Cookie login values, but implementation quality differs as shown above. Cookie mode is runtime-only in Desktop and is not advertised in the GUI. File stores expose CSV, JSON, JSONL, and Excel across the audited platforms; other CLI save targets are outside the Result Center preview contract. Media download remains config-only and is not exposed by Desktop.

## Product capability matrix

`Supported` means the backend registry accepts the capability. `Real verified` is narrower and records a completed real Desktop flow.

| Platform | Search | Detail | Creator | Comments | Sub-comments | QR | Cookie | Phone | Media | Real verified |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 小红书 (`xhs`) | supported | supported | supported | supported | supported, real not verified | GUI | backend runtime-only | rejected | config-only | Search / 3 / preview + export / session reuse |
| 哔哩哔哩 (`bili`) | supported, min/default 20 | supported | rejected | supported | supported | GUI | backend runtime-only | rejected | config-only | Search / 18 / preview + export / session reuse |
| 抖音 (`dy`) | supported, min/default 10 | supported | rejected | supported | supported | GUI | backend runtime-only | rejected | config-only | Search / 13 / preview + export / session reuse |
| 快手 (`ks`) | supported, min/default 20 | supported | rejected | supported | supported | GUI | backend runtime-only | rejected | config-only | Search / 20 / preview + export / session reuse |
| 微博 (`wb`) | supported, min/default 10 | supported | rejected | supported | supported | GUI | backend runtime-only | rejected | config-only | Search / 15 / preview + export / session reuse |
| 百度贴吧 (`tieba`) | supported, min/default 10 | supported | supported | supported | supported | GUI | backend runtime-only | rejected | config-only | Search / 10 / preview + export / session reuse |
| 知乎 (`zhihu`) | supported, min/default 20 | supported | rejected | supported | supported | GUI | backend runtime-only | rejected | config-only | Search / 18 / preview + export / session reuse |

All seven platforms are returned by `GET /api/platforms` and have completed a real Search → TaskService → Result Center → preview → JSONL export flow. `Supported` still describes the registered contract, not a promise that every non-Search capability has received the same real smoke. Unsupported combinations return `UNSUPPORTED_CAPABILITY`.

## Result formats

The product UI offers JSONL, JSON, CSV, and Excel. Adapter-owned directory and dataset aliases map upstream differences to `contents`, `comments`, `creators`, or `workbook`; Excel remains metadata-only. Preview records expose the common `id/platform/dataset/author/content/timestamp/metrics/source_url/raw_sanitized` fields while retaining existing compatibility fields. Raw data is sanitized before API/UI/export use.
