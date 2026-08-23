# Multi-Platform Architecture

Phase 9 makes the existing task and result pipeline platform-independent without adding a second command builder or task state machine.

## Registry and adapter

`backend/platforms.py` is the platform capability authority. Each `PlatformDefinition` supplies the product-visible name, crawler/login/browser modes, input labels, safe defaults and limits, comments/media capability, and result datasets/formats. `GET /api/platforms` projects those definitions to Desktop; `pages.tsx` does not maintain platform rules.

The adjacent `PlatformAdapter` owns only the differences that cannot be generic:

- validate a request against the definition;
- recognize stable login, output, and failure markers;
- map result filenames and upstream directory aliases;
- normalize content/comment fields.

The existing `CrawlerRequest` still builds one deterministic argv list for every platform. `TaskScheduler` still owns the same FIFO and state transitions, and `ResultService` still owns one snapshot/range attribution algorithm.

```text
GET /api/platforms → platform-driven Desktop form
Desktop request → CrawlerRequest → PlatformAdapter validation
                → existing build_command → CrawlerGateway → CLI
CLI logs → PlatformRuntimeParser → existing task state machine
CLI files → PlatformAdapter discovery/normalization → ResultService
```

## Capability API and request mapping

The authenticated `GET /api/platforms` response contains product IDs/names, supported modes and login methods, browser modes, dynamic input labels, capability booleans, defaults/limits, and Result Center formats. It deliberately omits upstream internal configuration.

Task creation resolves the adapter before execution. Unsupported platform IDs, crawler/login modes, counts, or comment combinations fail at the API boundary. Cookie mode remains accepted only by the existing runtime-only backend path and continues to require a non-empty secret; the GUI advertises QR only. Desktop always uses the existing managed-browser default.

Bilibili Search has a safe default and minimum of 20 because the audited upstream implementation fetches fixed twenty-item pages. Bilibili Creator is rejected because its loop crawls the creator's complete video history instead of honoring `maxItems`.

## Results and errors

Result discovery remains incremental: a start snapshot and terminal snapshot assign only new records/files to the task. The adapter maps Bilibili's CSV `videos` name to `contents` and its Excel `bilibili` directory/prefix. Record previews include `platform` plus the common content/comment projection; raw data is still sanitized before API/UI/export use.

Common browser/network failures and platform-specific authentication, rate-limit, and output evidence are evaluated in one runtime parser path. Technical logs remain bounded and redacted. Bilibili Cookie keys such as `SESSDATA` and `bili_jct` are included in the shared redaction boundary.

## Adding another platform

1. Audit the real upstream CLI, platform core/login/browser cleanup, store fields, result paths, page-size behavior, and stable log markers.
2. Add one definition and adapter entry in `backend/platforms.py`; do not add platform branches to pages, scheduler, or ResultService.
3. Route any real request constraint through the existing `CrawlerRequest` validation and command builder.
4. Define filename aliases and the minimum common content/comment normalization.
5. Add focused contract, parser, result, API, and dynamic-form checks.
6. Run all Python/frontend/Rust checks and verify existing XHS behavior.
7. Complete a visible real Desktop Search, login, result preview/export, Stop, attribution, persistence, ownership, and cleanup smoke before marking the platform real-verified.

An upstream source change is not part of this procedure. If a product-safe vertical slice requires one, stop and request explicit patch approval first.
