# Phase 2 failure-first acceptance

Written before production changes. Run `.venv/Scripts/python.exe scripts/kernel_e2e.py --phase2`.
Every run creates a new timestamped `data/research-mvp-phase2-e2e` artifact, preserving the baseline.

Failure modes to expose through the real OS backend, HTTP, crawler subprocess,
SQLite repositories and controlled HTTP model provider:

- P2-PERF: selecting three versions across two same-type files projects every
  snapshot; duplicate manifest/marker/version assembly or validation inflates work.
  Two sizes (500 and 2000 records per file) must record actual SQL fetched rows,
  row conversion, snapshot decoding, snapshot projections, source locator reads,
  wall time and Python allocation peak. Kernel and bind project exactly three
  native snapshots. Full metadata/hash validation and source verification remain
  dataset-wide; SQL volume is measured, not presumed to shrink.
- P2-ISOLATION: identical task, platform, type, ordinal and external identifier
  accidentally resolve evidence from the other file.
- P2-OWNERSHIP: mixed own/foreign references partially bind before rejection.
- P2-HISTORY: source A changes to same-length/same-mtime B, disappears, or
  metadata is damaged; selected history/provenance must not silently become B.
  Damage outside the selected versions (raw hash, fallback projection shape),
  absent manifests and contradictory manifests must still be detected.
- P2-CONSISTENCY: pagination, search, export, Analysis and restarted reads
  disagree about the immutable captured version or provenance.
- P2-TRANSACTION: a reused caller connection commits early, opens another
  snapshot, or fails to roll back after an injected error; batch insertion failure
  must roll back every binding.

No unit tests or known baseline failure assertions are modified. The controlled
provider and crawler are repeatable boundary fixtures, not live-provider proof.
Performance instrumentation adds overhead; comparisons use the identical harness.
