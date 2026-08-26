# Multi-Platform Architecture

Phase 9 made the task and result pipeline platform-independent; Phase 13 completed the same registry-driven path for all seven platforms without adding a second task state machine.

## Registry and adapter

`backend/platforms.py` is the platform capability authority. Each `PlatformDefinition` supplies the product-visible name, crawler/login/browser modes, input labels, safe defaults and limits, comments/media capability, and result datasets/formats. `GET /api/platforms` projects those definitions to Desktop; `pages.tsx` does not maintain platform rules.

The adjacent `PlatformAdapter` owns only the differences that cannot be generic and exposes the required surface:

- `capabilities()` and `validate_request()`;
- `create_task()` and deterministic `build_command()`;
- recognize stable login, output, and failure markers;
- `parse_result()` for filenames/directories and `normalize_result()` for records.

`TaskScheduler` still owns the same FIFO and state transitions, and `ResultService` still owns one snapshot/range attribution algorithm. Platform command mapping is delegated by the shared `build_command()` entry point to the selected adapter; TaskService and CrawlerGateway contain no platform branches.

```text
GET /api/platforms → platform-driven Desktop form
Desktop request → CrawlerRequest → PlatformAdapter validation/create_task
                → PlatformAdapter build_command → CrawlerGateway → CLI
CLI logs → PlatformRuntimeParser → existing task state machine
CLI files → PlatformAdapter parse_result/normalize_result → ResultService
```

## Capability API and request mapping

The authenticated `GET /api/platforms` response contains product IDs/names, supported modes and login methods, browser modes, dynamic input labels, capability booleans, defaults/limits, and Result Center formats. It deliberately omits upstream internal configuration.

Task creation resolves the adapter before execution. Unsupported platform IDs, crawler/login modes, counts, or comment combinations fail at the API boundary. Cookie mode remains accepted only by the existing runtime-only backend path and continues to require a non-empty secret; the GUI advertises QR only. Desktop always uses the existing managed-browser default.

Search minimums follow the audited upstream page sizes: XHS 1, Douyin/Weibo/Tieba 10, Bilibili/Kuaishou/Zhihu 20. Creator remains registered only for XHS and Tieba; Bilibili Creator is rejected because its loop crawls the creator's complete video history instead of honoring `maxItems`. Every unsupported combination returns `UNSUPPORTED_CAPABILITY`.

## Results and errors

Result discovery remains incremental: a start snapshot and terminal snapshot assign only new records/files to the task. Adapter-owned aliases map platform filenames/directories to common datasets. Record previews include `id/platform/dataset/author/content/timestamp/metrics/source_url/raw_sanitized` plus existing compatibility fields; raw data is sanitized before API/UI/export use.

Common browser/network failures and platform-specific authentication, rate-limit, and output evidence are evaluated in one runtime parser path. Technical logs remain bounded and redacted. Shared redaction covers Cookie/auth/token/session/signature keys and URL credentials for every platform.

## Adding another platform

1. Audit the real upstream CLI, platform core/login/browser cleanup, store fields, result paths, page-size behavior, and stable log markers.
2. Add one definition and adapter entry in `backend/platforms.py`; do not add platform branches to pages, scheduler, or ResultService.
3. Route any real request constraint through the existing `CrawlerRequest` validation and command builder.
4. Define filename aliases and the minimum common content/comment normalization.
5. Add focused contract, parser, result, API, and dynamic-form checks.
6. Run all Python/frontend/Rust checks and verify existing XHS behavior.
7. Complete a visible real Desktop Search, login, result preview/export, Stop, attribution, persistence, ownership, and cleanup smoke before marking the platform real-verified.

An upstream source change remains exceptional. If a real vertical slice proves one necessary, record the exact behavior, files, reason, risk, focused regression check, and before/after hashes in `docs/UPSTREAM_PATCHES.md`; add the after hashes to the packaging gate. Never patch upstream speculatively.
