# Task Runtime

[架构入口](ARCHITECTURE.md)

## Task and run

`CrawlerTask` is the persisted collection intent and history. `CrawlerRun` remains an in-memory process handle. Task code calls the registry-backed engine adapter and never subprocesses, shell commands, or CLI flags directly. New tasks freeze nullable-safe `engine_id`/`engine_version` provenance at selection time; old tasks remain unattributed and are never assigned a fabricated version. A task may have nullable `research_id` and `operation_fingerprint`: both are set together only when ResearchService creates it through its server-side context. Existing/manual tasks remain unowned (`research_id=null`) and are never retroactively adopted.

## States

`PENDING` means created but not requested to run. `QUEUED` means requested and eligible for FIFO scheduling. The main path is:

```text
PENDING → QUEUED → STARTING → WAITING_LOGIN|RUNNING → COMPLETED|FAILED
STARTING|WAITING_LOGIN|RUNNING → STOPPING → CANCELLED
```

`WAITING_LOGIN` remains a compatible parser state. Managed collection now reuses the platform profile and fails with `ACCOUNT_LOGIN_REQUIRED` when login is absent or expired; interactive login is an explicit Account Center operation. Terminal states cannot restart, and stopping one is an idempotent no-op.

`ProcessManager` launches product-owned argv directly, drains stdout and stderr separately, and stops only the owned PID tree; it never terminates processes by name. It waits before killing remaining descendants. Lines over 64 KiB are omitted rather than persisted as partially redacted text. A child detached before tree discovery may escape cleanup. Process runs remain in memory while TaskService persists task state and redacted logs.

## Persistence

`SQLiteTaskRepository` uses short standard-library `sqlite3` connections and atomic transactions. SQLite is authoritative and stays at the startup database path (development default: `data/app.db`). Research tables preserve run/attempt state and task ownership; an additive engine-provenance table retains selected engine identity/version without fabricating attribution for older rows. Settings resolves writable task storage to an owned `MediaCrawlerDesktop` child; trusted roots bind a registered `owner_id` to the marker root ID. `<effective-data-root>/tasks/<task-id>/task.json` is only a redacted diagnostic snapshot. Ownership and historical result boundaries are described in [Evidence](EVIDENCE.md).

For Research-created tasks, the repository preserves ownership immutably: a task cannot be reassigned to another Research or changed into/out of Research ownership. The `(research_id, operation_fingerprint)` uniqueness boundary returns the existing task on replay. Legacy Agent fingerprints retain their existing semantics. Explicit Kernel plans freeze the complete validated request, resolved defaults, time range and allowed engines before collection; their fingerprints include the Research and plan identities, and TaskService does not apply newer defaults again. ResearchService may list/stop only its owned nonterminal tasks through TaskService; TaskService/Scheduler remain authoritative for validation, task transitions, account locking and process control.

Runtime-only credentials, including cookies, stay in current service memory. SQLite and snapshots store `***` plus `requiresRuntimeSecret`; queued or restarted tasks with missing runtime secrets are rejected with `MISSING_RUNTIME_SECRET`.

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
