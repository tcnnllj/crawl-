# Optional engine lifecycle (N07)

This document is the implementation contract for optional engines.  It is
written before the lifecycle code and E2E proof so that failure handling is a
design input, not a retrofit.  It is updated for the remediated runtime under
acceptance:
the optional engine is a hash-pinned Python wheel executed by a dedicated,
product-owned Windows Embedded Python runtime, never a standalone executable.

## Candidate decision

The first optional engine is `yt-dlp` `2026.08.19`, restricted to Windows
x64.  It provides an independent, account-free Bilibili `detail` path that
overlaps with the bundled MediaCrawler engine.

| Candidate | Fit for an independent Bilibili detail engine | Runtime cost | Decision |
| --- | --- | --- | --- |
| yt-dlp (official PyPI wheel + product-owned Embedded Python) | Native Bilibili extractor and structured metadata output | One pinned Python runtime archive + one pinned wheel | Selected |
| yt-dlp (official Windows standalone executable) | Same extractor, different distribution | One hash-pinned executable, but its PyInstaller bundle carries GPLv3-or-later components | Rejected after the executable-bundle license boundary was found |
| Crawl4AI | General browser crawler, not a Bilibili semantic extractor | Python, Playwright, Chromium, and many transitive packages | Rejected for first integration |
| Scrapling | General HTTP/browser fetching, not a Bilibili semantic extractor | Python plus optional browser/download runtime | Rejected for first integration |

The catalog is a closed product-owned record, not a user-editable source:

- engine ID: `yt-dlp`
- current release: `2026.08.19`; the catalog retains `2026.07.04` solely so
  a prior verified install can be updated and rollback semantics can be proved
- wheel: `yt_dlp-2026.8.19-py3-none-any.whl` from PyPI
  (`https://files.pythonhosted.org/packages/69/b2/8cd1613f56eed7ceb64fbd4df3f1c01246bfb098e6f398228bafda22b80b/yt_dlp-2026.8.19-py3-none-any.whl`),
  SHA-256 `1d57897e94c6665a0a6f9bc54b34e584284e32c034ffab3a7df25d8f7b24eedf`
  (`2026.07.04`: `f11f2b11d5a8ac4059f9bdf29fa4407dc7c6bb00c5097e95ca22a7a9db518266`)
- wheel license: `Unlicense` (authoritative `License-Expression` in the wheel
  METADATA; the retained LICENSE copy is hash-pinned to
  `7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c`)
- runtime: official Windows x64 Embedded Python `3.13.15`
  (`python-3.13.15-embed-amd64.zip` from python.org, SHA-256
  `d1f04d990aee1253d8569e8e5104e30fa9f5fa830899f14843448872d936a2cf`),
  distributed under the Python license; the retained full `LICENSE.txt`
  includes the PSF license and Microsoft Distributable Code notice and is
  hash-pinned to `62bec384df47b0328307db41455ff6ea2559e5546b394ac69148561b21703120`
- supported target: Windows x64 only
- scope: public Bilibili `detail`, JSON metadata only; no media download,
  cookies, browser profiles, arbitrary arguments, plugins, remote components,
  configuration files, or self-update.

The installed layout is product-owned and versioned:

```text
<app-data>/engines/yt-dlp/<version>/
├── engine-manifest.json          # schema, pins, and the hash of every file
└── runtime/
    ├── python.exe                # Embedded Python interpreter
    ├── python313._pth            # product-written fixed isolation file
    ├── LICENSE.txt               # retained Python license (hash-pinned)
    ├── yt_dlp-<version>-py3-none-any.whl   # pinned wheel, used via sys.path
    └── yt-dlp-LICENSE.txt        # Unlicense copy extracted from the wheel
```

The wheel's `Requires-Dist` entries are all optional extras and none of them
is installed; the installed payload is exactly the runtime archive plus the
wheel.  No pip, package resolver, system Python, workspace interpreter, or
PATH lookup is involved.  The wheel runtime contains no GPLv3-or-later
component, unlike the rejected standalone executable bundle. The catalog
records the wheel's `Unlicense` expression and `legalReviewRequired: false`
as an engineering classification; it is not legal clearance for a commercial
release.

Primary records: <https://pypi.org/project/yt-dlp/2026.8.19/>,
<https://github.com/yt-dlp/yt-dlp/blob/master/README.md>,
<https://github.com/yt-dlp/yt-dlp/blob/master/LICENSE>,
<https://www.python.org/downloads/release/python-31315/>,
<https://www.python.org/ftp/python/3.13.15/python-3.13.15-embed-amd64.zip.spdx.json>,
and the pinned artifact hashes above (verified against the live downloads
during install and again by the E2E artifact).

## Distribution artifact inventory and engineering review

This is an engineering redistribution review for the exact N07 artifact set,
not legal advice and not commercial-release approval.

Core installer:

- bundles the product backend sidecar and audited MediaCrawler source snapshot;
- does not bundle the optional `yt-dlp` wheel;
- does not bundle the CPython Embedded runtime for `yt-dlp`;
- does not bundle FFmpeg for N07;
- does not bundle pip or extra `yt-dlp` optional dependencies for N07;
- does not bundle Chromium or a browser runtime for N07.

Optional `yt-dlp` Engine:

- downloads only the official Python.org Windows x64 Embedded CPython
  `3.13.15` archive and the official PyPI `yt-dlp` `2026.8.19` wheel;
- validates the Python archive SHA-256
  `d1f04d990aee1253d8569e8e5104e30fa9f5fa830899f14843448872d936a2cf`;
- validates the wheel SHA-256
  `1d57897e94c6665a0a6f9bc54b34e584284e32c034ffab3a7df25d8f7b24eedf`;
- retains the full Python `LICENSE.txt` as `runtime/LICENSE.txt` with SHA-256
  `62bec384df47b0328307db41455ff6ea2559e5546b394ac69148561b21703120`;
- retains the wheel license copy as `runtime/yt-dlp-LICENSE.txt` with SHA-256
  `7e12e5df4bae12cb21581ba157ced20e1986a0508dd10d0e8a4ab9a4cf94e85c`;
- records every installed file in `engine-manifest.json`.

Not distributed by current N07 optional-engine installation:

- FFmpeg: `NOT_DISTRIBUTED`;
- pip: `NOT_DISTRIBUTED`;
- Chromium/browser runtime: `NOT_DISTRIBUTED`;
- extra `yt-dlp` optional dependencies: `NOT_DISTRIBUTED`;
- old PyInstaller standalone `yt-dlp.exe`: `NOT_DISTRIBUTED` and rejected.

Authoritative checks completed on 2026-10-03:

- PyPI JSON for `yt-dlp` `2026.8.19` reports the wheel file, matching SHA-256,
  `License-Expression: Unlicense`, and `Requires-Dist` entries guarded by
  extras.  N07 does not request extras and does not install those packages.
- The local wheel `METADATA` reports `Name: yt-dlp`, `Version: 2026.8.19`,
  `License-Expression: Unlicense`, and only extra-gated `Requires-Dist`
  dependencies.
- The upstream `yt-dlp` README distinguishes the PyPI wheel from the GPLv3+
  PyInstaller executable bundle and states that the PyPI built distribution
  wheel contains only Unlicense-licensed code.
- Python.org lists the `python-3.13.15-embed-amd64.zip` Windows embeddable
  package.  Its official SPDX document records the CPython package SHA-256
  above and `licenseConcluded: PSF-2.0`.
- The retained Python `LICENSE.txt` includes the PSF license and incorporated
  license stack / notices, including bundled library notices such as OpenSSL.

Engineering redistribution conclusion:

`ENGINEERING_REDISTRIBUTION_REVIEW = PASS` for this exact N07 artifact set.
No unresolved material redistribution uncertainty remains from the reviewed
artifacts because the old GPL executable is not selected or executed, the wheel
and runtime are pinned to authoritative sources, and the required license files
are retained.  `COMMERCIAL_RELEASE_READY` remains `NO`: upstream MediaCrawler
commercial authorization, Windows code signing, SmartScreen/reputation, and
final product release acceptance are outside this N07 optional-engine review.

## Failure modes and required behavior

| Failure or attack | Required behavior |
| --- | --- |
| Unknown engine ID, user-supplied URL/version/path/command | Reject it. Lifecycle endpoints accept only a catalog engine ID and fixed action. |
| Unsupported OS or architecture | Report a safe `ENGINE_PLATFORM_UNSUPPORTED` error; never download. |
| Redirect to a non-HTTPS endpoint, HTTP failure, stalled or oversized download | Fail the operation, remove only its staging directory, retain the prior installed version. |
| Partial download, interruption, power loss, or stale staging content | Download to a unique product-owned `.staging` directory, validate before promotion, and ignore/clean only verified product-owned stale staging directories. |
| Hash mismatch, absent runtime/wheel/license, or changed installed material | Mark unhealthy/failed, do not register/select the adapter, and never execute it. |
| Runtime archive traversal: absolute path, `..`, backslash, drive letter, duplicate entry, encrypted entry, symlink entry, or oversized expansion | Reject the archive with `ENGINE_RUNTIME_ARCHIVE_INVALID`; only its unique staging directory may contain partial files, and nothing is promoted or executed. |
| Modified `python313._pth` content or any file differing from the manifest | Health/integrity verification fails and the engine is not executed. |
| Failed health check or failed update | Do not change the current persisted version. A known-good previous version remains installed and selectable. |
| Uninstall/update while a task is pending, queued, starting, waiting for login, running, or stopping on that engine | Reject with a conflict; task provenance and its executable binding must not change underneath it. |
| Migrated pending task with no engine provenance | Re-read it under the shared engine-change lock, select and persist its snapshot under that lock, then queue it. A lifecycle mutation therefore sees the pending owner before it can change the adapter. |
| Symlink/reparse point, path traversal, or replacement of an installation marker | Use product-root containment checks before every promotion, health check, and deletion. Hash-verify the live version; delete retained rollback directories only when their static catalog name is directly below the marker-owned, reparse-free engine root, so a corrupt obsolete file cannot block cleanup. |
| A pre-acceptance `yt-dlp.exe` installation is present on this machine | Recognize only the two exact legacy manifests and hashes; mark it `failed` with `ENGINE_DISTRIBUTION_LEGACY_REINSTALL_REQUIRED`, never register or execute it, and replace only that verified directory during an explicit later install. |
| Process invocation injection | Use `create_subprocess_exec` through `ProcessManager`; the interpreter and all flags are product-owned. Validate the sole Bilibili HTTPS input before it becomes a positional argument. |
| Plugin/config/environment discovery changes behavior | Invoke both yt-dlp task runs and staging health checks with the fixed isolation argv (`-I -s -E -B -m yt_dlp`) plus `--ignore-config`, `--no-plugin-dirs`, and `--no-remote-components`; do not expose a self-update command. |
| Credential leakage | Optional-engine detail is account-free. The child environment does not inherit the Backend environment; it contains only task-local `TEMP`/`TMP` and the minimum Windows process variables. Redact logs and persisted source metadata, including signed media-URL query fields such as `upsig`, using the existing sanitizer. |
| Interactive overlap QR profile or cleanup | Require a fresh, reparse-free E2E-owned temporary profile outside the evidence artifact before launch. After backend shutdown, validate every observed descendant before deletion and reject any reparse point. A missing cleanup proof makes the overlap gate fail. |
| Cancellation or process-tree survivor | Use the existing process manager's direct-process cancellation and process-tree termination. A cancelled task is `cancelled`, not completed. |
| Concurrent scheduler wait and API stop | Capture the adapter run before awaiting termination. Cleanup may remove the registry entry only after that capture; the in-flight stop still completes truthfully rather than becoming a false `TASK_STOP_FAILED`. |
| Nonzero exit after metadata was emitted | Persist safely parsed task-scoped output, mark the task failed with an engine-specific safe code, and let Result Center mark the indexed result `partial`. Never call it a successful run. |
| Nonzero exit without usable output | Mark the task failed; result is empty or discovery failed, never synthetic success. |
| Global MediaCrawler parser interprets a different engine's logs | Dispatch outcome evaluation to the selected adapter; keep the platform parser only as the bundled-engine fallback. |
| Result file outside task ownership or an unexpected result shape | Index only the generic product-owned task output directory and only the fixed `records.jsonl` path; ignore unsafe/unparseable data. |
| Restart after installation, interruption, or missing files | Rebuild optional adapters only from the persisted catalog version plus a verified manifest under the fixed product app-data root. Otherwise surface `not_installed`/`failed`, not a phantom installed engine. |
| Model/agent invokes installation, update, uninstall, enable, or disable | Do not register lifecycle tools in `ToolRegistry`; APIs remain bearer-authenticated desktop-control endpoints. |

## Lifecycle and state invariants

1. `not_installed -> installing -> installed`, `installed -> updating ->
   installed`, and `installed -> uninstalling -> not_installed` are the only
   successful state paths. A failed action ends in `failed` only when no
   verified installed version remains; otherwise the previous installed state
   is retained with a safe operation error for the caller.
2. Installation is staged under the fixed backend app-data root
   `<backend-database-parent>/engines/.staging`.  The API composition pins this
   root beside the authoritative application database at backend startup; it
   does not follow the mutable user task-storage or result-storage preferences.
   The pinned Python archive and wheel are downloaded there, hash-verified,
   safely extracted, health-checked, and atomically promoted on that same
   volume to `<backend-database-parent>/engines/<engine-id>/<version>`.
3. The persisted `engine_installations` record stores catalog ID, version,
   wheel hash, the relative interpreter path, status, root marker ID, and safe
   operational error.  The root path is derived rather than read from SQLite,
   and the stored marker ID must agree with the product-owned
   `.mediacrawler-engine-root.json` marker before a restore, health check,
   update, or deletion.  The version manifest pins schema, runtime/wheel
   provenance, license hashes, and the SHA-256 of every installed file.
4. An optional adapter is disabled by default after a first install. Enabling
   it is an explicit authenticated desktop action; selection remains generic
   and deterministic.
5. Every task snapshots engine ID, version, and selection reason before it is
   queued. Existing snapshots are immutable; lifecycle changes never rewrite
   historical task provenance.
6. Optional engines emit normalized records only to their product-owned task
   directory. Result Center discovers this adapter-neutral path; it does not
   infer success from a process exit alone.

## Desktop UI / control-plane surface (N08)

The Desktop Settings page exposes an "引擎" (Engines) pane that consumes the
Engine API above through the shared `TaskApiClient`; pages never call
`fetch` directly.  The pane renders the authoritative `/api/engines`
projection joined with `/api/engine-catalog` for the catalog release
(`currentVersion`), and polls that projection locally while visible so a
reload or an operation from another session converges on server state.

UI rules that mirror this document:

- installation, enablement, and health are three separate visible axes.
  `installed` is never rendered as `enabled`, and `enabled` is never rendered
  as `healthy`.
- lifecycle buttons are catalog-only: the client sends exactly the engine ID
  and `{}`.  There is no URL, path, version, executable, pip spec, or shell
  command input anywhere in the UI, and the UI never renders a download URL,
  filesystem install root, interpreter command, or argv.
- install is offered only for catalog optional engines in `not_installed` or
  `failed`; update only when `currentVersion != installedVersion`; uninstall
  only for an installed optional engine and only after an explicit
  confirmation that explains history is retained.  The bundled engine shows
  "内置引擎" and has no uninstall.  Enable/disable is offered only for
  installed optional engines (the lifecycle endpoint rejects other cases) and
  a first install starts disabled.
- lifecycle failures surface only stable safe error codes mapped to user
  text (`ENGINE_DOWNLOAD_*`, `ENGINE_INTEGRITY_FAILED`,
  `ENGINE_HEALTH_*`, `ENGINE_TASKS_ACTIVE`, ...); raw exceptions, staging
  paths, and command output are never shown. A failed update that retained
  the previous installation keeps rendering the old `installedVersion`;
  retained installation alone never implies current usability.
- Each refresh has a monotonic generation; only the latest response may
  update a mounted pane. Pending actions use a per-engine Set and a
  synchronous duplicate guard. Completion clears only its own engine, so
  actions for different engines can remain pending independently.
- capability rows show only the catalog/registry capability matrix (for
  `yt-dlp`: public Bilibili `detail`, account-free), never upstream
  theoretical support.

The existing AI Workspace includes a minimal persistent Research create/detail
section using the shared client. Its picker reads server Engine IDs, sends an
explicit non-empty set or omits `allowedEngineIds`, and blocks an empty
explicit selection. Omission resolves eligible registered IDs on the server
only when creating a new Research; those actual IDs are persisted. Explicit
empty and unknown IDs are rejected before persistence or replay. Explicit
trusted IDs are preserved even if currently unavailable; execution still
uses the existing Selector's installation, enablement, health and capability
checks within the frozen set. There is no fallback outside it.

Detail displays the stored creation snapshot independently of later Settings
changes. The original request fingerprint remains separate from resolution,
so the same omitted request/key returns the original Research after registry
changes. Legacy null rows remain null, display an unknown historical scope,
and cannot resume or create new collection tasks; no historical snapshot is
invented. Full N16 navigation and AI-only migration remain future work.
Lifecycle actions remain outside `ToolRegistry`, so no model/agent can
install, update, uninstall, enable, or disable an engine.

N08 is COMPLETE / PASS: its second independent review closed R-N08-01–09,
accepted the remediation, and supports V2_6_PASS=YES. [The N08 acceptance
record](N08_REMEDIATION.md) preserves R-N08-10 as a non-blocking P3 artifact
provenance-schema debt. This does not change commercial release readiness,
which remains NO.

## Network and execution boundary

The downloader accepts only catalog-owned HTTPS URLs on the fixed allowlist
(`www.python.org` for the runtime archive, `files.pythonhosted.org` for the
wheel).  It checks the initial URL, every redirect hop, and the final response
URL against that allowlist; a redirect to another host, HTTP, URL credentials,
or a non-default port fails closed.  Each artifact is capped at 16 MiB and must
match its catalog SHA-256 before it is used.

`yt-dlp` is started through the product-owned interpreter, never through a
shell, pip, or a PATH lookup.  The product owns the interpreter, work
directory, and argv:

```text
python.exe -I -s -E -B -m yt_dlp
  --ignore-config --no-plugin-dirs --no-remote-components
  --no-playlist --dump-single-json --skip-download --no-warnings <url>
```

`-I -s -E -B` suppresses environment-derived Python configuration, user site
packages, and bytecode caching; module resolution comes only from the fixed
`python313._pth` (stdlib archive, runtime directory, pinned wheel).  The child
environment does not inherit the Backend environment; it contains only
task-local `TEMP`/`TMP` and the minimum Windows process variables
(`SystemRoot`, `WINDIR`, `ComSpec`).  This keeps the API token, model
credentials, cookies, proxy settings, browser profiles, and arbitrary
config/plugin discovery out of the optional process.  The staging health
check uses the same interpreter and hardening flags with `--version` and must
print the pinned version.

## E2E proof plan and repeatable artifact

The N07 verification is an end-to-end lifecycle scenario, not a collection of
post-implementation unit tests.  It uses a fresh application data root and a
real public Bilibili detail URL, exercises the authenticated API, persists and
reopens the database, and writes a timestamped JSON artifact containing the
catalog response, lifecycle transitions, SHA/version/health observations,
installed runtime provenance, task provenance, terminal state, indexed Result
Center state, and cancellation or partial-result evidence.  The scenario also
attempts an unsafe lifecycle input and a lifecycle mutation while a pinned
task is nonterminal, both of which must be rejected without changing the
installed version.

Run the scenario from the product root with an internet-reachable public
Bilibili detail page:

```powershell
uv run python scripts/n07_e2e.py
```

It writes `data/n07-e2e/<UTC timestamp>/artifact.json`.  That JSON evidence
contains only stable identifiers, hashes, safe error codes, process-spec
summaries and relative output paths; it never includes account cookies, model
credentials, the API token, or raw metadata.  Before writing the artifact it
scans every artifact file (including SQLite bytes) and the final JSON body for
value-bearing credentials, sensitive Bilibili query values, QR payload fields,
URL credentials, and browser-profile files; it records only categories and
relative file paths, and fails the run on any hit.  On a successful run it records
proof for the real optional-engine path (Embedded Python runtime + pinned
wheel), restart/rollback, enable state, controlled cancellation with a partial
result, active-task lifecycle conflicts, uninstall retention, and that the
bundled engine remains selectable.

The base automated scenario does **not by itself** claim the overlapping
MediaCrawler Bilibili detail path. Gate F is a separate, interactive run with
an authorized local Bilibili session. The repeatable command is:

```powershell
uv run python scripts/n07_e2e.py --media-crawler-overlap
```

That opt-in mode requires the built `dist/backend/backend.exe` sidecar and
uses it to launch MediaCrawler in a fresh, E2E-owned temporary profile outside
the artifact.  It refuses to run if that root is not reparse-free and outside the artifact,
opens a visible managed browser, waits up to five minutes for QR authorization,
and never reads, copies, or records a browser credential.  It shuts down the
backend before a reparse-aware deletion which validates every observed
descendant in only that generated temporary root; the artifact records
deletion proof but never the profile path. This is not a sandbox against a
concurrently malicious process running as the same Windows user. A
missing QR login, browser failure, platform block, timeout, or cleanup failure
is recorded as `realOverlapPass: false`, preserves the lifecycle evidence, and
exits nonzero.

On a successful authorized run it requires both task provenances, available
`contents` results, the exact requested BVID from yt-dlp, and the numeric
`aid` recovered from yt-dlp metadata to equal MediaCrawler's normalized result
ID; a matching title fingerprint is recorded as an additional consistency
check.

## Historical Gate F evidence (rejected executable)

The historical authorized run on the rejected executable runtime completed on
2026-09-26 and remains recorded for provenance only at
`data/n07-e2e/20260926T100635Z/artifact.json`.  It is not evidence for the
final wheel runtime.

## Historical installed-desktop Gate L evidence (rejected executable)

The historical installed-app run on the rejected executable runtime completed
on 2026-09-26 and remains recorded for provenance only at
`data/n07-tauri-installed/20260926T083309Z/artifact.json`.  It is not evidence
for the final wheel runtime.

## Remediated technical evidence (2026-10-03)

The following new artifacts prove the isolated wheel/runtime implementation;
they do not replace the separate commercial-release approval.

- Base lifecycle: `data/n07-e2e/20260927T102957Z/artifact.json` records
  `automatedPass: true` for install, integrity rollback, trusted update,
  controlled partial cancellation, enable/disable, uninstall, and bundled-core
  isolation.
- Gate F: `data/n07-e2e/20261003T085602Z/artifact.json` records
  `automatedPass: true` and `realOverlapPass: true`.  Both yt-dlp and the
  packaged MediaCrawler sidecar completed the public `BV13x41117TL` detail;
  the normalized MediaCrawler result ID and yt-dlp `aid` were both `8903802`.
  Its ephemeral authorized browser profile was removed after backend shutdown.
- Gate L: `data/n07-tauri-installed/20261003T094443Z-d3cbdab83b474f488369456051f5a7b4/artifact.json`
  records `automatedPass: true` and `cleanShutdown: true` from a normal
  interactive Windows user context.  It proves the installed backend child,
  full runtime/wheel/license/manifest provenance, a real task, restart
  persistence, optional-engine uninstall, bundled-core isolation, product-data
  and WebView profile cleanup, released port 8765, and a passing secret scan.
