# Task Runtime

## Task and run

`CrawlerTask` is the persisted user intent and history. Phase 2 `CrawlerRun` remains an in-memory process handle. Task code calls the engine interface and never subprocess or CLI flags.

## States

`PENDING` means created but not requested to run. `QUEUED` means requested and eligible for FIFO scheduling. The main path is `PENDING → QUEUED → STARTING → RUNNING → COMPLETED`; failures and stop paths end in `FAILED` or `CANCELLED`. Terminal states cannot restart, and stopping one is an idempotent no-op. `WAITING_LOGIN` is reserved; login detection is deferred because stdout parsing is not reliable enough.

Normal shutdown cancels the active task and preserves queued tasks. Startup marks stale `STARTING`, `WAITING_LOGIN`, `RUNNING`, and `STOPPING` tasks as `FAILED / APP_INTERRUPTED`. Queued tasks resume unless their unpersisted credentials are required, in which case they fail with `MISSING_RUNTIME_SECRET`.

## Persistence

`SQLiteTaskRepository` uses short standard-library `sqlite3` connections and atomic transactions. The default database is `data/app.db`, schema version is `PRAGMA user_version=1`, and `crawler_tasks` is indexed by status and creation time. SQLite is authoritative; `data/tasks/<task-id>/task.json` is a redacted diagnostic snapshot.

Cookies are held only in the current service's memory. SQLite and snapshots store `***` plus `requiresRuntimeSecret`; retry after restart is intentionally unavailable until secure credential storage exists.

## Scheduler and logs

One event-driven worker selects the oldest queued row by `created_at, rowid` (creation insertion order breaks equal-timestamp ties), runs one crawler, persists every state boundary, and continues after failures. Duplicate start is idempotent while queued or active.

`data/tasks/<task-id>/logs/crawler.log` receives a sink installed before process launch, with UTC timestamp and `STDOUT`/`STDERR` source. The persistence boundary redacts again before append.

State persistence and log append also emit best-effort Phase 4 events. Event delivery never replaces SQLite or the task log as authority and never blocks scheduler progress.

## Limitations

- Engine result files are not yet routed into the task output directory because the current Phase 1 contract does not expose `--save_data_path`.
- `task.json` is not a second state authority.
- Retry and robust login-state detection are deferred.
- A task-log append error does not crash the crawler; durable log sink health reporting is deferred to the control plane.
