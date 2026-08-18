# Process Runtime

## Responsibilities

- `ProcessManager` launches one argv with `asyncio.create_subprocess_exec`, separately drains stdout/stderr, bounds in-memory logs, waits, terminates and kills only that PID tree.
- `CrawlerGateway` combines the Phase 1 command builder with the resolved runtime. It contains no CLI flag mapping.
- `MediaCrawlerCliEngine` exposes in-memory run IDs, status, logs, wait and stop, with one active run per engine instance.
- `RuntimeResolver` resolves `MEDIACRAWLER_ENGINE_ROOT` or the adjacent `MediaCrawler-main`, requires `main.py` and `uv`, and supplies a child-only UTF-8/no-bytecode environment.

## Stop strategy

The engine requests termination for the root and recursively discovered children, waits eight seconds by default, then kills survivors. `psutil` is the sole added runtime dependency because Windows browser descendants cannot be reliably cleaned up through the parent `asyncio` handle alone. No process-name-wide termination is used.

## Logging

stdout and stderr have distinct buffers and are consumed concurrently. A combined `deque(maxlen=1000)` provides recent ordered events. Every line is redacted before entering memory; complete file logging is deferred.

## Limitations

- Descendants that detach before tree discovery may escape cleanup; Windows Job Objects are deferred until packaging proves they are needed.
- Runs and logs are memory-only. Task persistence belongs to Phase 3.
- A process that starts and immediately exits nonzero is represented by `ProcessResult.success == False`; higher-level error classification is deferred to TaskService.
