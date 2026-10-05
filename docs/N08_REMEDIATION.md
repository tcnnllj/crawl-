# N08 REMEDIATION AND ACCEPTANCE RECORD

N07 baseline: `c0739e2b201f0d0c5250f71050a4723fb14633b2`.
N08 original: `715b2e1407364b5d4ddcca4edf34a1289e8d61d8`.
First independent review: FAIL, two P1 and seven acceptance-blocking P2.
Second independent re-review: PASS; R-N08-01–09 are CLOSED.

Date: 2026-10-05 (Asia/Shanghai). Branch: main. Remediation commit:
`8ca7938d1df9260d12b6a90bf65fdfc7a669411c`.

Implementation status: COMPLETE. Independent review status: PASS. N08_ACCEPTED=YES
and V2_6_PASS=YES. Gates A–O passed. Commercial release readiness remains NO.
This closeout records acceptance without closing R09/R14 or starting N09.

## Finding closure implementation matrix

| Finding | Root cause | Minimal fix implemented | Changed files | Verification | Final status |
| --- | --- | --- | --- | --- | --- |
| R-N08-01 | Empty list normalized into unrestricted default | Reject explicit empty before persistence or idempotency replay | backend/research.py, backend/api.py, mockTaskApi.ts | API negative: safe 4xx, no rows/tasks/model calls/key occupancy | CLOSED |
| R-N08-02 | Default remains null and uses mutable registry | Resolve eligible IDs only for a newly created Research; separate original request fingerprint from frozen snapshot | backend/research.py, mockTaskApi.ts, task.ts | Create z, enable a, reopen same SQLite, replay/resume: frozen z, provenance and budget retained | CLOSED |
| R-N08-03 | Types shipped without a visible persistent flow | Minimal Research create/detail section in existing AI surface | researchPane.tsx, pages.tsx | Default/explicit picker, empty prevention, create/detail/reload/historical snapshot UI | CLOSED |
| R-N08-04 | No trusted-ID validation at create boundary | Registry membership validation before persistence/queue | backend/research.py, backend/api.py, mockTaskApi.ts | Unknown generic ID fails safely without rows/tasks/model calls | CLOSED |
| R-N08-05 | Concurrent refreshes applied without ordering | Refresh generation and unmount protection | pages.tsx | Delayed old GET cannot replace post-update projection | CLOSED |
| R-N08-06 | Single busy ID represents multiple actions | Per-engine pending ref/state with synchronous duplicate guard | pages.tsx | Three-engine fixture; A/B pending; completing B never unlocks A; duplicate/conflicting A call blocked | CLOSED |
| R-N08-07 | Installed retained mistaken for usable | Fact-only retained-install wording | pages.tsx | Unhealthy/disabled retained install never promises usability | CLOSED |
| R-N08-08 | Happy-path mocks and weak reload assertions | Contract/component scenarios first, medium-complexity API→SQLite→Scheduler E2E and safe artifact | tests/test_research.py, enginesPane.test.tsx, researchPane.test.tsx, httpTaskApi.test.ts, mockTaskApi.test.ts, scripts/n08_e2e.py | Failure modes below; existing full regression and focused suites | CLOSED |
| R-N08-09 | Self-reported implementation treated as acceptance | Correct status/contract/docs; preserve debt and frozen N07 evidence | HANDOFF, SDD, README, Engine Lifecycle, API Control Plane, Desktop Architecture, Deep Review | Independent acceptance status freeze; R09/R14 remain OPEN | CLOSED |

## Closeout evidence-provenance debt

| Finding | Severity | Status | Scope and disposition |
| --- | --- | --- | --- |
| R-N08-10 | P3 | OPEN / NON-BLOCKING | The N08 E2E artifact schema omits commit, command, platform, and run timestamps. Independent current-HEAD reruns supplied acceptance evidence, so this does not block N08; improve the artifact schema in later evidence work without changing the N08 runtime. |

## Failure modes recorded before production changes

- Explicit empty selections execute a crawler, persist a Research, consume a
  model/tool/task budget, reserve an idempotency key, or return an existing
  omitted request. All must be rejected before side effects.
- Unknown Engine IDs persist or enter the worker. Membership must be checked
  at the service trust boundary, including direct service callers.
- An omitted request persists null, snapshots an unhealthy/disabled/uninstalled
  default, or broadens when a new Engine becomes eligible. New defaults resolve
  and freeze server-side exactly once; current eligibility still applies.
- Same omitted request/key conflicts after registry change, resets budget, or
  duplicates a previously confirmed collection operation on restart/resume.
- Explicit valid IDs are rewritten, broadened or changed by Settings; old task
  provenance is altered. Preserve normalized chosen IDs and immutable history.
- Legacy null Research is assigned a fabricated creation snapshot. Preserve
  null and explicitly describe the conservative compatibility policy.
- Default UI duplicates selector authority, explicit UI sends wrong IDs, empty
  UI submits, or safe errors render raw exception/message/secret payloads.
- Historical detail borrows current settings, disappears after remount, or
  never refreshes server state. Re-discover/load through existing Research API.
- Old poll resolves after a mutation and replaces its newer version/state;
  unmounted async callbacks change state or leak intervals.
- Starting/completing B clears A pending; same-engine repeat/conflicting
  actions are sent before React rerenders. Pending guard must be synchronous.
- Rollback copy describes retained unhealthy/disabled installation as usable.
- Remount checks pass only because bundled engine or catalog version is
  present. Assert the optional engine's exact status/version/enablement/health.
- Integration timeout, adapter failure, persistence failure or artifact secret
  hit is mislabeled PASS. Scenario fails nonzero and saves only safe evidence.

## Verification order

All new contract/component checks and the integration scenario are written
before production changes. First run them against the reviewed baseline and
record the expected failures. Then apply minimal fixes, run focused checks,
the repeatable integration proof, and the required complete regression.

The integration proof uses existing FastAPI, SQLite, ResearchService,
TaskService, Registry/Selector and Scheduler with explicit synthetic external
model/engine adapters. It does not replace frozen N07 real Gate F/L evidence,
claim a real provider/platform run, or require another dependency/framework.

## Tests-first record

Before production edits, this matrix and failure inventory were saved, then
the planned contract/component checks and initial integration assertions were
written and run against the reviewed implementation:

| Baseline run | Expected RED evidence |
| --- | --- |
| Backend Research/API cases | 12 failed, 1 existing-behavior control passed |
| Engine UI | 9 failed, 8 passed; stale/pending/copy/exact remount cases exposed defects |
| Research UI | Missing-component import failed before implementation |
| Http/Mock contracts | 3 failed, 25 passed |
| Medium-complexity integration | Nonzero; `data/n08-e2e/20261004T173612Z-6e0783ea/artifact.json` records failure |

Production changes started only after all three agents and the root completed
the RED barrier. No unit cases were added after production code. Later test
helper syntax and fixture corrections repaired prewritten checks. Crosscheck
also tightened uncertain-create retry and selection locking without adding
new test cases. Existing integration assertions now include removal of its
owned temporary DB before marking success.

## Research contract

| Input or transition | Result |
| --- | --- |
| Omitted / explicit null | Original request means server default; only a new row resolves current eligible generic IDs and persists their sorted set |
| Explicit `[]` | 400 `RESEARCH_ALLOWED_ENGINES_EMPTY`; no replay, row, worker, task/model budget use or key reservation |
| Unknown ID in explicit set | 400 `RESEARCH_ENGINE_UNKNOWN`, fixed safe text; same no-side-effect boundary |
| Explicit trusted non-empty IDs | Deduplicated sorted selected set persists; currently disabled/uninstalled/unhealthy/unsupported membership is allowed, but current execution eligibility still applies |
| New default has no eligible engines | 409 `RESEARCH_ENGINES_UNAVAILABLE`; no row/key reservation |
| Later Settings change | Frozen set remains unchanged; execution is frozen IDs intersect current Selector eligibility, with no fallback outside it |
| Restart / resume | Same SQLite preserves allowlist, original total budget/deadline, attempts and old task provenance; confirmed collection replay does not duplicate tasks |
| Same omitted request/key after registry change | Returns original Research before default re-resolution; original fingerprint is separate from the stored resolved snapshot |
| Legacy null row | Remains null (unknown historical scope). Detail `resumable=false`; resume/new collection fail closed with 409 `RESEARCH_ENGINE_SNAPSHOT_MISSING`. Confirmed existing owned-operation replay can return its original task |

The original omitted-request fingerprint encoding remains compatible with
existing keys. Empty input is rejected before lookup, so it cannot reuse the
historical empty/default marker. No schema migration invents past snapshots.
Default resolution calls the existing Registry/Selector rather than changing
its selection algorithm.

## Research UI and Engine UI

The existing AI Workspace now contains a minimal persistent Research card
alongside the unchanged compatibility Agent. It accepts a question/depth,
loads all Engine IDs from the shared backend client, omits untouched defaults,
sends explicit non-empty IDs, and blocks empty question/selection locally.
Create returns a Research ID; list discovery, ID load and manual refresh show
state/phase and the read-only creation snapshot. Later Settings changes or
remount never substitute current choices for historical IDs. Legacy null is
shown as unknown. Full history/navigation/report/AI-only migration and resume
controls are not part of this minimal card; existing resume API remains usable.

Create has a synchronous in-flight guard. Unknown outcomes retain the original
request/key and lock new-key submission. Retrying a request after an unknown
outcome preserves uncertainty even on a later 4xx (including changed-default
connection conflicts); it cannot prove the original was unpersisted. Loading
a different Research is blocked during creation. Detail responses use latest
generation/mounted guards. Errors map to fixed safe messages.

Engine refresh applies only the latest generation, including failure responses.
A ref-backed per-engine Set closes the pre-render duplicate window and keeps
A/B independently pending. Only its own completion clears an engine. Unmounted
completions neither announce actions nor start another refresh. Retained
installation text says only that the installation was retained. Existing
catalog-only lifecycle/confirmation, capability truth and health separation
remain intact. Reload checks target the optional engine's exact installation,
installed version, enabled flag and health.

## Repeatable medium-complexity integration proof

Run from repository root:

```powershell
uv run python scripts/n08_e2e.py
```

Fresh SQLite + authenticated FastAPI + existing Research/Task services,
Registry/Selector and Scheduler run with explicit synthetic model and Engine
adapters. z starts eligible; a is trusted but disabled. Omitted create freezes
[z], collection uses z, a is enabled through fixture admin state, the backend
reopens the same DB, omitted idempotent replay returns the same Research, and
resume reuses the confirmed operation while adding another operation still
using z. Detail/old-new task provenance and original budget/deadline remain
correct. Negative empty/unknown input, explicit z, current unhealthy z without
fallback to a, no-eligible default and original-key replay are also checked.

Final evidence:
`data/n08-e2e/20261004T174440Z-ad852eba/artifact.json`.
Result: **21/21 checks true; automatedPass=true; temporary_database_removed=true**.
Artifacts are under ignored `data/`; temporary DB/data are outside evidence and
removed after TestClient shutdown and collection of unused SQLite connections.
Only allowlisted IDs, states, counts, versions, safe errors and check flags are
saved. Random test credential/token values are scanned before writing. No
credentials, headers, question, raw model output, arguments, cookies or
browser profiles are recorded. A caught assertion/service/cleanup error forces
false and nonzero exit.

The earlier `20261004T173918Z-cb07101f` artifact incorrectly had success set
before temporary SQLite cleanup and also recorded PermissionError. It is
superseded and is not PASS evidence. The corrected script marks success only
after cleanup. This proof does not claim a real provider, platform, browser,
optional runtime install or installed Tauri run.

## Regression

| Check | Final result |
| --- | --- |
| `uv run pytest -q` | Initial shared pytest temporary-directory cleanup PermissionError, exit 1; no PASS claim |
| Full pytest with fresh isolated `--basetemp` | **447 passed, 4 skipped, 1 existing TestClient deprecation warning**, exit 0 |
| Focused Research/Engine/API (`tests/test_research.py tests/test_engines.py tests/test_api.py`) | **41 passed**, exit 0 |
| `uv run python -m compileall -q backend tests` | PASS |
| `uv lock --check` | PASS |
| `uv lock --project packaging --check` | PASS |
| Frontend full | **86 passed** across 6 files |
| Focused Engine/Research UI + Http/Mock | **57 passed**: 17 Engine UI, 12 Research UI, 28 Http/Mock |
| `npm --prefix desktop run build` | PASS; existing large-chunk warning, no dependency/code-split work added |
| `cargo check --manifest-path desktop/src-tauri/Cargo.toml` | PASS |
| `cargo test --manifest-path desktop/src-tauri/Cargo.toml` | **5 passed** |
| `git diff --check` | PASS; normal LF/CRLF conversion warnings only |

Logs and frontend JSON result artifacts are outside the repository in
`E:/codex/visualizations/2026/10/04/01a104be-707c-7020-83ce-24c9a1ea0e5e/n08-remediation/`.
`python-full-isolated.log`, `backend-focused-final.log`, `frontend-final.log`,
`frontend-final.json`, `frontend-focused-final.json`, `rust-full.log` and
`locks_compile-full.log` preserve the repeatable results. No framework or
browser package was installed. Scope self-review found no concrete P0/P1;
this is an implementation check, not independent acceptance.

## N07 impact and complexity

Lifecycle modified: NO. Selector algorithm modified: NO. yt-dlp/runtime
modified: NO. Installer/packaging/Tauri startup modified: NO. Gate F/L harness
modified: NO. The original N08 readonly `currentVersion` addition predates
this remediation. Gate F/L rerun required: NO; preserved evidence:

- Gate F: `data/n07-e2e/20261003T085602Z/artifact.json`.
- Gate L: `data/n07-tauri-installed/20261003T094443Z-d3cbdab83b474f488369456051f5a7b4/artifact.json`.

New dependencies/tables/workers/processes/public routes: **0**. Existing
Research fields/routes/client and runtime are reused. Four safe Research
error codes clarify boundaries. No arbitrary URL/executable/shell input or
model lifecycle tool was added. UI remains projection/action-only.

## Documentation truth and review debt

HANDOFF, SDD, Deep Review, Engine Lifecycle, API Control Plane, Desktop
Architecture and README were updated for the accepted contract, minimal UI and
final status freeze. They record N08_ACCEPTED=YES and V2_6_PASS=YES without
claiming that R09/R14, full N16 UX, or commercial release are complete. Legacy
null is not called a frozen default snapshot.

Debt remains: R01 CLOSED, R02 CLOSED, R03 CLOSED, R04 OPEN, R05 CLOSED,
R06 OPEN, R07 OPEN, R08 CLOSED, R09 OPEN, R10 OPEN, R11 OPEN, R12 OPEN,
R13 CLOSED, R14 OPEN, R15 OPEN, R16 CLOSED. In particular, this minimal card
never closes R09/R14's full N16 requirements.

## Gates confirmed by independent acceptance

| Gate | Implementation self-check | Evidence |
| --- | --- | --- |
| A — N07 Baseline Preserved | PASS | No remediation diff in lifecycle/Selector/runtime/installer/Tauri/harness; frozen F/L retained |
| B — Catalog UI | PASS | Existing server catalog/registry projections and Engine UI checks |
| C — Lifecycle UI | PASS | Existing catalog-only install/update/uninstall, confirmation and conflict checks |
| D — Enable State | PASS | Explicit server enable/disable, first install disabled, per-engine pending tests |
| E — Health Semantics | PASS | Installed/enabled/health independent; retained unhealthy/disabled wording fixed |
| F — Capability Truth | PASS | Registry projection only; frozen IDs still checked for current capability |
| G — N-Engine Genericity | PASS | Three-engine UI fixture, generic membership/IDs, no primary/secondary slots |
| H — Research Allowed Engine Set | PASS | Default/explicit/empty/unknown API + UI + client checks |
| I — Frozen Research Snapshot | PASS | z→enable a→restart→resume proof, immutable detail/provenance/budget |
| J — Security | PASS | Safe auth/error/artifact boundaries; scoped self-review P0=0/P1=0 |
| K — Thin Core | PASS | Existing shared client/services/Selector reused; no direct UI runtime/storage |
| L — Safe Error UX | PASS | Fixed code mapping; no raw secret/error rendering; retained installation factual |
| M — Refresh / Persistence | PASS | Stale/unmount generation checks, exact optional remount, Research server reload |
| N — Tests / Regression | PASS | Tests-first RED, 447 Python/86 frontend/5 Rust, 21-check integration |
| O — Documentation Truth | PASS | Closeout documents record N08 COMPLETE/PASS/ACCEPTED, R09/R14 OPEN, V2_6_PASS=YES and commercial readiness NO |

## Delivery status

```text
N08_IMPLEMENTATION: COMPLETE
N08_REVIEW: PASS
N08_ACCEPTED: YES
V2_6_PASS: YES
N08_STATUS: COMPLETE
COMMERCIAL_RELEASE_READY: NO
NEXT_ALLOWED_WORK: N09 planning / implementation may begin after N08 freeze
```

R-N08-01–09 are CLOSED. R-N08-10 remains OPEN / P3 / NON-BLOCKING. Authorized
Git delivery is a normal commit and push to origin/main; actual hash/remote/
clean-tree results are recorded in the final delivery report.

N08 is formally accepted and frozen. N09 may be planned, but is not started by
this closeout.
