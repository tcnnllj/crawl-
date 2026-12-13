# Phase 3 P1 startup recovery: failure-first acceptance

Written before the production change. Run
`.venv/Scripts/python.exe scripts/kernel_e2e.py --startup-recovery`.
Each run creates a fresh timestamped `data/research-mvp-e2e` directory with
the seeded and final SQLite databases, HTTP trace, provider calls, verdict,
source hashes and artifact hashes. Existing audit artifacts are not overwritten.

The existing OS/HTTP Kernel harness must expose these failures:

- Old legacy queued runs and both legacy/explicit cancelling runs are hidden
  behind 1005 newer terminal runs and never recovered.
- Filtering first but retaining a 1000-row limit still drops eligible work:
  seed 1001 cancelling runs plus two legacy queued runs.
- Recovery changes ordering: queued runs with equal creation times must retain
  the existing descending rowid order.
- Explicit queued/running runs accidentally enter the legacy worker; interrupted
  legacy running work is replayed instead of paused with an unknown outcome.
- Cancellation no longer finalizes the active legacy attempt, or terminal and
  already-paused records are changed unnecessarily.
- A second process restart duplicates model calls or attempts, or mutates
  settled records.

Seeding happens offline in an isolated application database. Recovery itself
uses real application startup, SQLite, HTTP and the controlled HTTP model
provider. No report-generation action, live provider or crawler is needed.
Existing recovery tests cover cancellation with owned tasks and error paths.
