# Task Runtime

## Task and run

`CrawlerTask` is the persisted collection intent and history. `CrawlerRun` remains an in-memory process handle. Task code calls the registry-backed engine adapter and never subprocesses, shell commands, or CLI flags directly. New tasks freeze nullable-safe `engine_id`/`engine_version` provenance at selection time; old tasks remain unattributed and are never assigned a fabricated version. A task may have nullable `research_id` and `operation_fingerprint`: both are set together only when ResearchService creates it through its server-side context. Existing/manual tasks remain unowned (`research_id=null`) and are never retroactively adopted.

## States

`PENDING` means created but not requested to run. `QUEUED` means requested and eligible for FIFO scheduling. The main path is:

```text
PENDING → QUEUED → STARTING → WAITING_LOGIN|RUNNING → COMPLETED|FAILED
STARTING|WAITING_LOGIN|RUNNING → STOPPING → CANCELLED
```

`WAITING_LOGIN` is active in the real QR login flow. Platform runtime parsers move tasks into it only from stable platform markers, then back to `RUNNING` when login is confirmed. Terminal states cannot restart, and stopping one is an idempotent no-op.

## Persistence

`SQLiteTaskRepository` uses short standard-library `sqlite3` connections and atomic transactions. SQLite is authoritative, uses `PRAGMA user_version=10`, and stays at the startup database path (development default: `data/app.db`). v10 adds Research tables plus nullable `research_id` / `operation_fingerprint` columns and indexes while retaining old task rows. N06 stores engine provenance in the additive `task_engine_provenance` side table so legacy positional task rows remain readable. Settings resolves writable task storage to an owned `MediaCrawlerDesktop` child; trusted roots bind a registered `owner_id` to the marker root ID. `<effective-data-root>/tasks/<task-id>/task.json` is only a redacted diagnostic snapshot. Ownership and migration rules are in [SDD](../SDD.md).

For Research-created tasks, the repository preserves ownership immutably: a task cannot be reassigned to another Research or changed into/out of Research ownership. A deterministic fingerprint is derived from the Research ID, tool name and validated explicit operation before TaskService applies mutable defaults; the `(research_id, operation_fingerprint)` uniqueness boundary returns the existing task on replay. This is collection idempotency, not a second task state machine. ResearchService may list/stop only its owned nonterminal tasks through TaskService; TaskService/Scheduler remain authoritative for validation, defaults, task transitions, account locking and process control.

Runtime-only credentials, including cookies, stay in current service memory. SQLite and snapshots store `***` plus `requiresRuntimeSecret`; queued or restarted tasks that need missing runtime secrets fail with `MISSING_RUNTIME_SECRET`.

## Scheduler and results

One event-driven worker selects the oldest queued row by `created_at, rowid`, asks `EngineSelector` for the frozen task engine, runs one crawler process through the matching adapter, and persists every state boundary. Task creation takes the same engine-change boundary used by the optional-engine lifecycle, so selection/provenance cannot race an install, update, or uninstall.  A lifecycle mutation rejects any nonterminal task already pinned to that optional engine. Duplicate start is idempotent while queued or active; retry remains unimplemented. TaskService applies defaults and account availability rules for both HTTP and AI entrypoints.

`ResultService` owns result attribution. The scheduler captures a ResultService snapshot immediately before launch and another after the task reaches a terminal state, then indexes task-owned record ranges without moving or rewriting upstream output files.  An external adapter may emit only the adapter-neutral
`<task-directory>/engine-output/records.jsonl` contract; its selected engine ID
and version remain frozen on the task.  A cancellation or nonzero exit with a
safely written record stays cancelled/failed while Result Center reports the
records as partial rather than upgrading the task to success.

Normal shutdown cancels the active task and preserves queued tasks. Startup marks stale `STARTING`, `WAITING_LOGIN`, `RUNNING`, and `STOPPING` tasks as `FAILED / APP_INTERRUPTED`. Queued tasks resume unless their runtime-only credentials are missing. Research recovery is separate: an interrupted Research/attempt becomes paused with an unknown-outcome marker and requires explicit Research resume, rather than replaying its entire Agent execution.

## Logs and events

`<effective-data-root>/tasks/<task-id>/logs/crawler.log` receives a sink installed before process launch, with UTC timestamp and `STDOUT`/`STDERR` source. The persistence boundary redacts again before append. Task directory, snapshot target and log target reuse the shared raw-root/reparse boundary; an unsafe replacement produces a bounded diagnostic rather than an external write.

State persistence and log append emit best-effort API/WebSocket events. Event delivery, task snapshot writes, task log appends, and Result Center capture diagnostics never replace SQLite as authority and never block scheduler progress. Any authoritative scheduler read or write failure enters `degraded`, prevents all further launches (including an already-woken queue), and keeps an already-started crawler under controlled stop/reap ownership. A degraded or unexpectedly completed worker is never blindly restarted.

Scheduler health is exposed through the local health API as `schedulerHealth.status` plus a safe last error code/message. A completed worker is diagnosed on start; degraded state prevents automatic relaunch that could duplicate an existing crawler run.
