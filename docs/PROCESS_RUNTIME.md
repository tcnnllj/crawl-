# Process Runtime

## Responsibilities

- `ProcessManager` launches one argv with `asyncio.create_subprocess_exec`, separately drains stdout/stderr, bounds in-memory logs, waits, terminates and kills only that PID tree.
- `CrawlerGateway` combines the Phase 1 command builder with the resolved runtime. It contains no CLI flag mapping.
- `MediaCrawlerCliEngine` exposes in-memory run IDs, status, logs, wait and stop, with one active run per engine instance. N06 exposes it through `MediaCrawlerAdapter` and a registry dispatcher; the scheduler remains one FIFO process authority.
- `RuntimeResolver` resolves `MEDIACRAWLER_ENGINE_ROOT` or the adjacent `MediaCrawler-main`, requires `main.py` and `uv`, supplies a child-only UTF-8/no-bytecode environment, and uses the same product-owned result root in development and packaged mode. The adapter reports a manifest build ID or source digest as engine version; it does not invent semver.
- N07 optional adapters use the same manager but may set `inherit_env=False`.
  The `yt-dlp` adapter receives only a task-local temporary directory and the
  minimum Windows process variables, so Backend API/model credentials and
  user proxy/browser environment do not cross into it.  It is invoked by a
  direct argv with its product-owned executable and isolation flags, never via
  a shell, user configuration file, plugin directory, remote component, or
  self-update command.

## Stop strategy

The engine requests termination for the root and recursively discovered children, waits eight seconds by default, then kills survivors. `psutil` is the sole added runtime dependency because Windows browser descendants cannot be reliably cleaned up through the parent `asyncio` handle alone. No process-name-wide termination is used.

## Logging

stdout and stderr have distinct buffers and are consumed concurrently. A combined `deque(maxlen=1000)` provides recent ordered events. Lines up to 64 KiB are redacted before entering memory; oversized lines are omitted and marked as truncated so an incomplete credential can never be persisted. TaskService persists the task-specific log.

## Limitations

- Descendants that detach before tree discovery may escape cleanup; Windows Job Objects are still not used and should only be added if a verified cleanup failure needs them.
- Process runs remain memory-only; TaskService owns persisted task state and logs.
- A process that starts and immediately exits nonzero is represented by `ProcessResult.success == False`; higher-level error classification belongs to TaskService.
