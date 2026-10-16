# Platform Support

[架构入口](ARCHITECTURE.md)

This reference describes the current upstream platform surface and the capability combinations registered by MediaCrawler Desktop. Registered support does not imply every live platform flow has been verified.

`backend/platforms.py` is the product capability authority. Its `PlatformDefinition` values drive `GET /api/platforms` and Desktop forms; `PlatformAdapter` validates requests, builds commands, identifies runtime markers, discovers result files and normalizes records. TaskService, Scheduler and ResultService retain their shared task, execution and ownership boundaries without platform-specific branches.

## Product capability matrix

`Supported` means the backend registry accepts the capability. Actual platform availability, login requirements and returned data remain subject to the live information source.
Upstream CLI modes are broader than this product contract: phone login is not exposed; Bilibili Creator is rejected because it does not honor the product limit. Browser ownership and compatibility patches are recorded in [Upstream Compatibility](UPSTREAM_PATCHES.md).

| Platform | Search | Detail | Creator | Comments | Sub-comments | QR | Cookie | Phone | Media |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 小红书 (`xhs`) | supported | supported | supported | supported | supported, real not verified | GUI | backend runtime-only | rejected | config-only |
| 哔哩哔哩 (`bili`) | supported, min/default 20 | supported | rejected | supported | supported | GUI | backend runtime-only | rejected | config-only |
| 抖音 (`dy`) | supported, min/default 10 | supported | rejected | supported | supported | GUI | backend runtime-only | rejected | config-only |
| 快手 (`ks`) | supported, min/default 20 | supported | rejected | supported | supported | GUI | backend runtime-only | rejected | config-only |
| 微博 (`wb`) | supported, min/default 10 | supported | rejected | supported | supported | GUI | backend runtime-only | rejected | config-only |
| 百度贴吧 (`tieba`) | supported, min/default 10 | supported | supported | supported | supported | GUI | backend runtime-only | rejected | config-only |
| 知乎 (`zhihu`) | supported, min/default 20 | supported | rejected | supported | supported | GUI | backend runtime-only | rejected | config-only |
| 公开网页 (`web`) | rejected | static HTTP(S) HTML, up to 10 URLs | rejected | rejected | rejected | not needed | rejected | rejected | rejected |

The seven social platforms and public web capability are returned by `GET /api/platforms`. Only the seven social platforms appear in account management. Unsupported combinations return `UNSUPPORTED_CAPABILITY`; accepted combinations are defined by the registered contract and do not guarantee unchanged remote behavior.

The public web engine is Crawl4AI 0.9.4 with bounded static HTML retrieval, no page scripts, proxy, credentials or subresource requests. URLs are newline-separated; their count must not exceed `maxItems` or 10. It outputs JSONL through the same Task/Result/Evidence pipeline. Successful pages remain available when another page fails; the task reports partial failure. Login walls and JavaScript-only bodies are outside this initial adapter's scope.

Social collection uses an existing valid app-owned session. First login and later reauthentication are explicit account operations. The shared profile survives tasks and restarts; validity remains controlled by each platform. Task-start authentication failure reports `ACCOUNT_LOGIN_REQUIRED` instead of opening a QR login flow.

## Result formats

The product UI offers JSONL, JSON, CSV, and Excel. Adapter-owned directory and dataset aliases map upstream differences to `contents`, `comments`, `creators`, or `workbook`; Excel remains metadata-only. Preview records expose the common `id/platform/dataset/author/content/timestamp/metrics/source_url/raw_sanitized` fields while retaining existing compatibility fields. Raw data is sanitized before API/UI/export use.
