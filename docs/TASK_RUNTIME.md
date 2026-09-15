# Task Runtime

## Task and run

`CrawlerTask` is the persisted user intent and history. `CrawlerRun` remains an in-memory process handle. Task code calls the engine interface and never subprocesses, shell commands, or CLI flags directly.

## States

`PENDING` means created but not requested to run. `QUEUED` means requested and eligible for FIFO scheduling. The main path is:

```text
PENDING → QUEUED → STARTING → WAITING_LOGIN|RUNNING → COMPLETED|FAILED
STARTING|WAITING_LOGIN|RUNNING → STOPPING → CANCELLED
```

`WAITING_LOGIN` is active in the real QR login flow. Platform runtime parsers move tasks into it only from stable platform markers, then back to `RUNNING` when login is confirmed. Terminal states cannot restart, and stopping one is an idempotent no-op.

## Persistence

`SQLiteTaskRepository` uses short standard-library `sqlite3` connections and atomic transactions. SQLite is authoritative, uses `PRAGMA user_version=9`, and stays at the startup database path (development default: `data/app.db`). Settings resolves writable task storage to an owned `MediaCrawlerDesktop` child; trusted roots bind a registered `owner_id` to the marker root ID. `<effective-data-root>/tasks/<task-id>/task.json` is only a redacted diagnostic snapshot. Ownership and migration rules are in [SDD](../SDD.md).

Runtime-only credentials, including cookies, stay in current service memory. SQLite and snapshots store `***` plus `requiresRuntimeSecret`; queued or restarted tasks that need missing runtime secrets fail with `MISSING_RUNTIME_SECRET`.

## Scheduler and results

One event-driven worker selects the oldest queued row by `created_at, rowid`, runs one crawler process, and persists every state boundary. Duplicate start is idempotent while queued or active; retry remains unimplemented. TaskService applies defaults and account availability rules for both HTTP and AI entrypoints.

`ResultService` owns result attribution. The scheduler captures a ResultService snapshot immediately before launch and another after the task reaches a terminal state, then indexes task-owned record ranges without moving or rewriting upstream output files.

Normal shutdown cancels the active task and preserves queued tasks. Startup marks stale `STARTING`, `WAITING_LOGIN`, `RUNNING`, and `STOPPING` tasks as `FAILED / APP_INTERRUPTED`. Queued tasks resume unless their runtime-only credentials are missing.

## Logs and events

`<effective-data-root>/tasks/<task-id>/logs/crawler.log` receives a sink installed before process launch, with UTC timestamp and `STDOUT`/`STDERR` source. The persistence boundary redacts again before append. Task directory, snapshot target and log target reuse the shared raw-root/reparse boundary; an unsafe replacement produces a bounded diagnostic rather than an external write.

State persistence and log append emit best-effort API/WebSocket events. Event delivery, task snapshot writes, task log appends, and Result Center capture diagnostics never replace SQLite as authority and never block scheduler progress. Any authoritative scheduler read or write failure enters `degraded`, prevents all further launches (including an already-woken queue), and keeps an already-started crawler under controlled stop/reap ownership. A degraded or unexpectedly completed worker is never blindly restarted.

Scheduler health is exposed through the local health API as `schedulerHealth.status` plus a safe last error code/message. A completed worker is diagnosed on start; degraded state prevents automatic relaunch that could duplicate an existing crawler run.
