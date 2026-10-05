# Desktop Architecture

## Stack and shell

The Desktop uses Tauri 2, React 19, strict TypeScript, Vite, Ant Design, and `HashRouter`. The application is a desktop-oriented workbench with a collapsible sidebar, header, and scrollable content area. The Tauri window defaults to 1280×800 with a 1024×640 minimum.

Rust owns the Tauri window and local FastAPI child lifecycle. The main capability still grants only `core:default`; React receives no shell, filesystem, opener, sidecar, or crawler permissions. A restrictive CSP allows only the fixed loopback API HTTP/WebSocket endpoints.

## Directory structure

```text
desktop/
├── src/                         React pages, task clients, and Desktop runtime state
├── src-tauri/                   Tauri shell, Backend lifecycle, and capability policy
├── package.json                 Frontend dependencies and commands
└── vite.config.ts               Vite and Vitest configuration
```

## Routes

```text
/#/                  Dashboard metrics and recent tasks
/#/new               Persisted task creation
/#/tasks             Task table and controls
/#/tasks/:id         Task overview, controls, and logs
/#/results           Result Center preview, search, export, and folder access
/#/accounts          Platform session verification and managed login controls
/#/settings          Local settings, engine management, Environment Doctor, and diagnostics report
/#/ai                Persistent Research create/detail and one-shot Agent workspace
```

The UI is Simplified Chinese. Status labels are centralized and mirror all backend states: `pending`, `queued`, `starting`, `waiting_login`, `running`, `stopping`, `completed`, `failed`, and `cancelled`.

## Task client boundary

Components obtain `TaskApiClient` from `TaskApiProvider`. The interface covers health, platforms, accounts, tasks, results, settings, diagnostics, AI provider presets, AI connections/credentials/connection tests/Agent runs, persistent Research create/list/detail/cancel/resume (including `allowedEngineIds`), the engine control plane (trusted catalog list and catalog-only install/update/uninstall/enable/disable), legacy AI model profiles, logs, and event subscription. Components contain no `fetch`, `WebSocket`, Python, SQLite, or CLI knowledge. N05 supplies the typed Research client contract. Accepted N08 supplies the Settings Engines tab and a minimal persistent Research create/detail section alongside the existing one-shot Agent.

`MockTaskApiClient` remains available for browser development and unit tests. Tauri uses `HttpTaskApiClient`, which owns fetch/WebSocket transport, authentication, error mapping, finite reconnect, and cleanup. Leaving task detail unsubscribes its listener.

The frontend domain mirrors the camelCase API responses. Persisted raw log lines are converted once inside the HTTP client.

AI connection cards also mirror the non-secret N04 capability snapshot: `TEXT`, `TOOL_CALLING`, `STRUCTURED_OUTPUT`, `VISION`, and `AUDIO_INPUT`, each with `available`, `unknown`, or `unavailable`, its catalog-declared flag, verification time, and safe error code. A catalog declaration is rendered separately from a current-route verification: the UI must not turn a provider label or a text success into a visual claim that all five capabilities work. `VISION` and `AUDIO_INPUT` describe the Adapter's internal bounded image/audio foundation only. The frontend regression suite and build verify this projection, not a live provider or media workflow. No connection card, setting, or UI flow claims video upload, video analysis, subtitle extraction, frame sampling, or a completed video workflow.

## Security boundary

The frontend only knows projected product-domain data. It has no crawler argv, Cookie/token input, proxy credential input, shell command editor, Python process access, direct filesystem access, or direct media path/upload capability. AI API key input is a password field held only in the active form state and cleared on credential submit; ordinary connection settings show service/status/catalog data rather than model ID, Endpoint, protocol, timeout, or credential refs. The UI never renders a model result as HTML: Agent/report text is React-escaped preformatted text. Fetch, WebSocket, authentication, settings persistence, diagnostics, and process control remain inside the concrete task client and desktop runtime.

N08 delivers the Engine Manager UI on the same control plane: a Settings
"引擎" (Engines) tab renders the authoritative engine projection joined with
the trusted catalog, with catalog-only install/update/uninstall (confirmation
for uninstall), explicit enable/disable for installed optional engines,
separate installation/health/version/capability display, safe error-code
mapping, and a light local poll so reloads and cross-session operations
converge on server state.  The client still never submits or renders a path,
release URL, argv, shell, or secret-bearing environment; lifecycle mutations
send only the engine ID and `{}`.  The engine installation root is fixed
under the Backend's app-data root and is intentionally separate from
user-selected task and result storage.

The shared `TaskApiClient` now also carries the Research allowed-engine
contract (`allowedEngineIds` on creation and the frozen read-only projection
on the detail response, plus per-attempt engine provenance); the Research
create/detail section now uses those contracts inside the existing AI Workspace. Full N16 navigation, reports and AI-only migration remain future work.

N09 adds additive evidence fields to the same Result Center projections: task
result datasets carry `evidenceStatus` / `evidenceVersions`, and each record
page item carries an optional `evidence` anchor (evidenceId,
evidenceVersionId, integrityStatus, logicalIdentity, provenance) that is
`null` for pre-N09 legacy records. The Result Center UI behavior is
unchanged; the typed client mirrors the new optional fields, and the UI
renders no filesystem path, fingerprint, or snapshot content. Evidence
statuses refresh on record reads; see [Evidence](EVIDENCE.md).

Engine refreshes carry a monotonically increasing generation; stale success
and error responses and unmounted completions are ignored. A synchronous
per-engine pending Set blocks duplicate/conflicting actions while allowing
other engines to proceed. Retained installation text makes no usability
promise. The optional-engine remount test checks its exact installation,
version, enablement and health rather than a generic installed label.

Research submissions use a synchronous duplicate guard. Unknown outcomes
retain the original request/key and block new-key submission; retry uses that
request. An idempotency conflict preserves uncertainty (the default connection
may have changed). Loading another Research is blocked during submission.
Detail refreshes use generation/unmount guards, reload from the server on
remount, and show the saved creation snapshot independently of Settings.
N08 is COMPLETE / PASS, N08_ACCEPTED=YES and V2_6_PASS=YES; R09/R14 remain OPEN. R-N08-10 is a non-blocking P3 artifact-provenance-schema debt.

## Runtime integration

`DesktopRuntime` selects Mock in a normal browser and real local API in Tauri. It withholds the application routes until Rust confirms readiness from the current child process's one-time opaque marker, then provides `HttpTaskApiClient` through the existing provider. Rust never treats a health-shaped response on the fixed port as proof of ownership, and it drains child output without exposing it in diagnostics. Backend exit replaces the task UI with a diagnostic/retry screen; a successful restart remounts pages so they reload SQLite state, while a transient status-read failure continues bounded polling. App settings are loaded through the same client before applying theme/start behavior; saving refreshes the live theme without direct storage access.

AI Workspace is also remounted by this recovery path. Its compatibility Agent has no independent backend lifecycle, progress protocol, or persistence: a restarted backend or browser refresh discards the in-memory one-shot Agent result and reloads AI connections through the shared client. It selects the displayed usable default or fallback and always sends that exact `connectionId`; the backend only consults its persisted default when no ID is supplied by a compatibility caller. A response whose model output was cut off is rendered as `incomplete` with a partial-text warning; it is never labelled completed and has no automatic continuation or in-place retry. The client does not replay a run that used tools. A response with no ToolCall is otherwise safe to retry explicitly; an unknown transport outcome or a response that already used tools instead directs the user to Task Center, preventing automatic duplicate crawler submission. Legacy Custom profiles are displayed as compatibility connections rather than normal editable endpoints. Persistent Research is deliberately different: its server-side run and attempts survive restart and are discoverable through the typed client. N08 now exposes minimal create/list/load/refresh and the frozen allowlist in the same Workspace. The picker reads server Engine IDs and omits an untouched allowlist or submits a non-empty explicit list; it does not implement Selector authority. New defaults resolve/freeze on the server, while legacy null is displayed as unknown and is never replaced by current settings.

Phase 12.4 has passed. Production uses the bundled sidecar/runtime, stores writable data in AppLocalData, and runs the real local Backend under Rust lifecycle ownership. Normal browser development and unit tests still use Mock by default.
