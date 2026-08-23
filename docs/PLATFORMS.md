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
| `tieba` | 贴吧 | Search / Detail / Creator | yes | stub | 10 | `data/tieba` | Search fetches complete ten-item pages. |
| `zhihu` | 知乎 | Search / Detail / Creator | yes | TODO | 20 | `data/zhihu` | Search fetches complete twenty-item pages. |

The CLI accepts QR, phone, and Cookie login values, but implementation quality differs as shown above. Cookie mode is runtime-only in Desktop and is not advertised in the GUI. File stores expose CSV, JSON, JSONL, and Excel across the audited platforms; other CLI save targets are outside the Result Center preview contract. Media download remains config-only and is not exposed by Desktop.

## Product capability matrix

`Supported` means the backend registry accepts the capability. `Real verified` is narrower and records a completed real Desktop flow.

| Platform | Search | Detail | Creator | Comments | Sub-comments | QR | Cookie | Phone | Media | Real verified |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 小红书 (`xhs`) | supported | supported | supported | supported | supported, real not verified | GUI | backend runtime-only | rejected | config-only | Search / Detail / Creator / Comments |
| 哔哩哔哩 (`bili`) | supported, min/default 20 | supported | rejected | supported | supported | GUI | backend runtime-only | rejected | config-only | Search / QR / FIFO / Stop / Result Center / export |

Only these two platforms are product-supported. The remaining audited upstream platforms are not returned by `GET /api/platforms`, and task creation rejects their IDs.

## Result formats

The product UI offers JSONL, JSON, CSV, and Excel. JSONL/JSON content files use `contents`; Bilibili CSV uses `videos`, which the adapter aliases to the normalized `contents` dataset. Comment files use `comments`. Excel remains metadata-only. Bilibili's Excel store uses `data/bilibili/bilibili_<mode>_*.xlsx`; that upstream naming difference is held by the adapter rather than guessed by the generic ResultService.
