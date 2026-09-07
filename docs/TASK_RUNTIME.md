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

`SQLiteTaskRepository` uses short standard-library `sqlite3` connections and atomic transactions. The default database is `data/app.db`; the current product schema is `PRAGMA user_version=7`. SQLite is authoritative. `data/tasks/<task-id>/task.json` is only a redacted diagnostic snapshot, not a second state authority.

Runtime-only credentials, including cookies, stay in current service memory. SQLite and snapshots store `***` plus `requiresRuntimeSecret`; queued or restarted tasks that need missing runtime secrets fail with `MISSING_RUNTIME_SECRET`.

## Scheduler and results

One event-driven worker selects the oldest queued row by `created_at, rowid`, runs one crawler process, persists every state boundary, and continues after failures. Duplicate start is idempotent while queued or active. The current product still runs only one crawler process at a time.

`ResultService` owns result attribution. The scheduler captures a ResultService snapshot immediately before launch and another after the task reaches a terminal state, then indexes task-owned record ranges without moving or rewriting upstream output files.

Normal shutdown cancels the active task and preserves queued tasks. Startup marks stale `STARTING`, `WAITING_LOGIN`, `RUNNING`, and `STOPPING` tasks as `FAILED / APP_INTERRUPTED`. Queued tasks resume unless their runtime-only credentials are missing.

## Logs and events

`data/tasks/<task-id>/logs/crawler.log` receives a sink installed before process launch, with UTC timestamp and `STDOUT`/`STDERR` source. The persistence boundary redacts again before append.

State persistence and log append emit best-effort API/WebSocket events. Event delivery never replaces SQLite or the task log as authority and never blocks scheduler progress.

## Limitations

- `task.json` is diagnostic only.
- Retry remains unimplemented.
- A task-log append error does not crash the crawler; SQLite task state remains authoritative.
