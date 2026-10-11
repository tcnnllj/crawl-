# Local Task Control API

## Runtime and authentication

`backend.api:create_app` is the composition root for `ProcessManager → CrawlerGateway → MediaCrawlerCliEngine → TaskService`. The standalone runner defaults to `127.0.0.1:8765`; `MEDIACRAWLER_API_HOST` accepts only loopback names/addresses and `MEDIACRAWLER_API_PORT` overrides the port. Health identifies the service as `mediacrawler-desktop` with API version `1`.

Set `MEDIACRAWLER_API_TOKEN` before starting the runner. `/api/health` is public; every other HTTP endpoint requires `Authorization: Bearer <token>`. A generated in-memory token is used when the app is embedded without an explicit token, but it is intentionally not logged.

WebSocket clients offer two `Sec-WebSocket-Protocol` values: `mediacrawler` and the token. The server selects only `mediacrawler`. Tokens are never accepted in a query string.

## Endpoints

```text
GET    /api/health
GET    /api/platforms
GET    /api/engines
GET    /api/engine-catalog
POST   /api/engines/{engine_id}/install
POST   /api/engines/{engine_id}/update
POST   /api/engines/{engine_id}/uninstall
POST   /api/engines/{engine_id}/enable
POST   /api/engines/{engine_id}/disable
GET    /api/accounts
GET    /api/accounts/{platform}
POST   /api/accounts/{platform}/verify
POST   /api/accounts/{platform}/login
POST   /api/accounts/{platform}/relogin
POST   /api/accounts/{platform}/logout
GET    /api/settings
PUT    /api/settings
GET    /api/ai/providers
GET    /api/ai/connections
POST   /api/ai/connections
PUT    /api/ai/connections/{id}
DELETE /api/ai/connections/{id}
PUT    /api/ai/connections/{id}/credential
DELETE /api/ai/connections/{id}/credential
POST   /api/ai/connections/{id}/test
GET    /api/ai/models
GET    /api/ai/models/{id}
POST   /api/ai/models
PUT    /api/ai/models/{id}
DELETE /api/ai/models/{id}
PUT    /api/ai/models/{id}/credential
DELETE /api/ai/models/{id}/credential
POST   /api/ai/models/{id}/test
POST   /api/ai/agent/run
POST   /api/research
GET    /api/research?limit=20&offset=0
GET    /api/research/{id}
POST   /api/research/{id}/cancel
POST   /api/research/{id}/resume
POST   /api/data/clear
GET    /api/diagnostics
POST   /api/diagnostics/report
POST   /api/tasks
POST   /api/tasks/{id}/start
POST   /api/tasks/{id}/stop
GET    /api/tasks
GET    /api/tasks/{id}
GET    /api/tasks/{id}/logs?limit=200
GET    /api/results
GET    /api/tasks/{id}/results
GET    /api/tasks/{id}/results/{dataset}/records?offset=0&limit=50&q=
POST   /api/tasks/{id}/results/{dataset}/export
POST   /api/tasks/{id}/results/open-folder
POST   /api/shutdown
WS     /api/tasks/{id}/events
```

Task creation accepts the Phase 1 `CrawlerRequest`. Responses are explicit task projections and omit configuration and credentials. List order is newest first. Log `limit` is 1–1000; returned lines preserve `STDOUT`/`STDERR` and are redacted again at the API boundary.

HTTP errors use one envelope:

```json
{"error":{"code":"TASK_NOT_FOUND","message":"Task not found."}}
```

### N09-RF Evidence projection on Result routes

The result endpoints remain the only Result Center API; N09-RF adds additive read-only evidence fields, no `/api/evidence/*` CRUD and no evidence write/upload path. The API `datasetId` is the exact `ResultFile.id`: in schema v15 it is the sole instance namespace for `evidence_versions`, `evidence_datasets`, and `evidence_captures`; `task_id` and `dataset_type` are provenance/filter fields only. The mode dispatch reads `result_files.evidence_mode`: managed datasets are served by EvidenceReadService (historical payload authority = the immutable EvidenceVersion snapshot; the current source file is read only by EvidenceVerificationService to verify integrity, never as content); legacy datasets are served by LegacyResultReader with `legacy_unverifiable` state; a corrupt mode value fails closed.

- `GET /api/results` and `GET /api/tasks/{id}/results` datasets add `evidenceStatus` (`verified` / `changed` / `missing` / `unverifiable` / `parse_error` / `verification_required` / `legacy_unverifiable`), `evidenceVersions` (count), `evidenceMode` (legacy/managed) and `evidenceErrorCode` (safe code such as `EVIDENCE_UNAVAILABLE` / `EVIDENCE_METADATA_MISSING` / `EVIDENCE_METADATA_CORRUPT` / `EVIDENCE_LOCATOR_UNSAFE` / `EVIDENCE_MIGRATION_AMBIGUOUS` - never a silent raw fallback). Desktop shares this status contract, renders an unknown status or mode as a visible needs-verification warning, never as green `verified`, and enables export only for known mode/status with no evidence metadata error.
- `GET /api/tasks/{id}/results/{dataset}/records` items add `evidence` = `{evidenceId, evidenceVersionId, integrityStatus, logicalIdentity, provenance{taskId,datasetId,datasetType,recordOrdinal,engineId,engineVersion,operation,capturedAt}}`, or `null` for pre-N09 legacy records; the page adds `evidenceStatus` and `evidenceErrorCode`.
- `AnalysisResult.sources[]` may carry optional `evidenceId`, `evidenceVersionId` and `integrityStatus` anchoring the citation to an immutable version.

RF-FINAL applies the same `validate_capture_manifest()` to managed record and summary projections. It verifies the ResultFile scope, capture status/schema/ID, count, owned ordinal range, version uniqueness and snapshot provenance. Contradictions yield `unverifiable + EVIDENCE_METADATA_CORRUPT`; proven correctly owned history may be displayed conservatively, but unprovable ownership fails closed. Export/Analysis do not bypass this metadata boundary. These checks detect inconsistent metadata and do not provide cryptographic protection against a database writer replacing all related tables consistently.

The UI disables export for metadata errors. Direct exports retain only proved snapshot projections (unsafe ordinals are empty), and never read raw source as historical content. Analysis rejects corrupt metadata before sending input to a model. A complete raw snapshot must match its immutable content hash; overlarge JSONL verification spans degrade without reading beyond the 1 MiB cap.

Indexed/capture/verification source paths are persisted through `LocatorPersistencePolicy` as safe leaf names plus an opaque parent digest. Only an existing trusted candidate directory can resolve them, with unchanged containment/reparse checks. Credential-bearing filenames receive an unresolvable blocked locator and `EVIDENCE_LOCATOR_UNSAFE`; no raw filename/secret is moved into another API or durable field, and external source files are left untouched.

Dataset summaries are never stale-verified: the evidence dataset marker records the source file's size/mtime only as a freshness hint. Equal metadata never proves `verified`; every managed summary presented as `verified` has completed a BOUNDED content verification (JSONL byte spans: `seek(sourceByteStart)` + exact captured span, so appended tails are never parsed; conservative owned-range re-read for JSON/CSV; honest `verification_required` when no bounded verification exists). A managed ordinal whose EvidenceVersion is missing (or whose snapshot JSON is corrupt) projects an empty integrity record and degrades the dataset state to `unverifiable` - the raw current source is NEVER returned as historical content, and a repository fault surfaces `EVIDENCE_UNAVAILABLE` instead of degrading to the legacy read. v15 migration binds a historical row only with an exact legacy dataset ID or a single same-task/type candidate; ambiguous history remains quarantined and each live candidate is `managed + unverifiable + EVIDENCE_MIGRATION_AMBIGUOUS`. See [Evidence](EVIDENCE.md).

The primary status mappings are `400 INVALID_INPUT`, `401 UNAUTHORIZED`, `404 TASK_NOT_FOUND`, `409 INVALID_TASK_STATE`, `500 TASK_START_FAILED`, `500 TASK_STOP_FAILED`, and `500 INTERNAL_ERROR`. Settings routes add stable directory/settings codes including `DIRECTORY_INVALID`, `DIRECTORY_NOT_FOUND`, `DIRECTORY_NOT_WRITABLE`, `SETTINGS_READ_FAILED`, `SETTINGS_SAVE_FAILED`, and `SETTINGS_APPLY_FAILED` (including incomplete compensation). AI routes add `404 MODEL_PROFILE_NOT_FOUND`; `409 MODEL_PROFILE_DISABLED`, `CREDENTIAL_NOT_FOUND`, `MODEL_PROFILE_CREDENTIAL_REQUIRES_RESET`, `AI_CONNECTION_REQUIRED`, `AI_CONNECTION_UNSUPPORTED`, and `AGENT_BUSY`; `400 MODEL_PROFILE_INVALID` and `MODEL_CREDENTIAL_INVALID`; `503 CREDENTIAL_UNAVAILABLE`; and safe `500` read/write/delete failures. N04 also uses stable `MODEL_*` codes for unsupported capability requests, bounded response/SSE/media/schema/tool payloads, invalid structured output, and normalized model outcomes. Research routes add `RESEARCH_NOT_FOUND` (404), `RESEARCH_IDEMPOTENCY_CONFLICT`, `RESEARCH_INVALID_STATE`, `RESEARCH_BUDGET_REACHED` and `RESEARCH_CONNECTION_UNAVAILABLE` (409), plus `RESEARCH_WORKER_DEGRADED` (503); a safe Research projection can also report interruption, cancellation, or execution failure as an error code/state without serializing an underlying exception. A successful connection-test HTTP response can still carry a safe remote model error code; no AI route serializes a prompt, provider error body, credential, media bytes, or model output from a probe. Result routes additionally use `RESULT_NOT_FOUND`, `RESULT_FILE_MISSING`, `RESULT_PARSE_ERROR`, `RESULT_EXPORT_FAILED`, and `RESULT_DISCOVERY_FAILED`; the ownership and path-safety contract is in [RESULT_CENTER.md](RESULT_CENTER.md).

Settings persist only non-sensitive values in SQLite schema v15. v15 gives `evidence_versions` `UNIQUE(dataset_id, record_ordinal)`, gives `evidence_datasets` a `dataset_id` primary key, and gives `evidence_captures` a `dataset_id` unique key; it preserves unprovable v10-v14 history in a quarantine namespace rather than guessing a live ResultFile owner. This includes model-profile metadata, the optional default profile ID, trusted root `owner_id`, safe Research metadata, and the N09-RF evidence tables (`evidence_versions` immutable per-record capture rows with byte-span provenance, `evidence_verifications` mutable per-version current source observations, `evidence_datasets` per-dataset capture markers, `evidence_captures` capture manifests); it never includes an API key, token, authorization header, password, credential blob, Cookie, proxy password, raw provider error, hidden reasoning, or hidden model transcript. SafeSerializer and StructuredRedactor are the sole Evidence projection boundary: malformed URLs are replaced rather than persisted, escaped quoted values and folded credential headers are redacted, and ordinary exact-key lookalikes remain untouched. A settings update succeeds only after persisted SQLite settings and runtime state both apply; failure restores the prior DB/runtime state and newly created owned roots, or returns explicit `SETTINGS_APPLY_FAILED` if compensation is incomplete. Model API credentials are stored only as current-user generic credentials in Windows Credential Manager; SQLite keeps an internal product-owned reference such as `mediacrawler-desktop:model:<profile-id>`, never a secret. Historical `storage_roots` remain available for indexed reads, but recursive deletion requires a current owned `MediaCrawlerDesktop` root with a valid `.mediacrawler-owner.json`; trusted path containment alone is not deletion authority. Manual proxy configuration rejects credentials. Diagnostics reports are built from an explicit allowlist and omit the API token, Cookie, proxy URL/password, session credentials, browser storage, model secrets, Research question, and full sensitive URLs.

## AI connection settings and local Agent

All AI routes require the normal local Bearer session token. The ordinary product path is `GET /api/ai/providers` plus `/api/ai/connections`: users choose a provider preset and submit a credential. Provider responses retain legacy `knownCapabilities` and add uppercase catalog `capabilities`; both, along with catalog version and verification date, are versioned declarations rather than evidence that a particular account or routed candidate can use every capability. They do not expose model IDs, Endpoint, headers, or protocol details.

Connection responses expose non-secret status fields such as `credentialPresent`, `connectionStatus`, `textCapabilityStatus`, `catalogVersion`, the internal `actualModel` for diagnostics, and `capabilities`. Each `capabilities` entry contains `connectionId`, `provider`, `actualModel`, `catalogVersion`, `capability` (`TEXT`, `TOOL_CALLING`, `STRUCTURED_OUTPUT`, `VISION`, or `AUDIO_INPUT`), `status` (`available`, `unknown`, or `unavailable`), `catalogDeclared`, `verifiedAt`, and an optional safe `errorCode`. `available` means the connection's current actual route passed the corresponding bounded probe; it is not inferred from a provider name or a successful text call. A catalog-undeclared or disabled capability is `unavailable`; a declared but unverified/failed probe is `unknown`. Snapshots are in-memory and are invalidated when the relevant connection credential, profile, enabled state, route, or deletion changes. Neither this response nor any other settings response represents video capability.

`POST /api/ai/connections` accepts `providerPresetId`, `credential`, optional `enabled`, and optional `isDefault`. The server creates B as non-default, saves its credential only after the provider/Endpoint matches an allowed catalog target, then changes the SQLite default. A failure restores the old default and removes B; if cleanup itself fails, B remains disabled and traceable while the call returns `MODEL_PROFILE_SAVE_FAILED`. `PUT /api/ai/connections/{id}/credential` accepts `{"credential":"..."}` and returns only `{"credentialPresent":true}`. The server generates and verifies the credential target from its own random profile ID, so clients cannot read, write, or delete arbitrary Windows credentials. Built-in provider credentials are never tested against other providers or arbitrary endpoints; legacy Custom profiles remain compatibility-only.

The legacy `/api/ai/models` routes remain for compatibility and debugging. Profile requests still accept only non-secret fields: `name`, the existing Model Adapter `provider`, `model`, optional `baseUrl`, `timeoutSeconds`, `enabled`, and optional `isDefault`. `baseUrl` is the full model POST endpoint, not an API root. A profile that has a credential cannot change provider or base URL until that credential is deleted, preventing retargeting. Deleting a profile/connection deletes its credential first (a missing credential is harmless) and only then removes its SQLite profile; if the database deletion fails, the remaining profile stays traceable with no credential and can be retried.

`POST /api/ai/connections/{id}/test` and legacy `POST /api/ai/models/{id}/test` first select a text-capable `TOOL_AGENT` candidate, remember a successful same-provider fallback as the preferred route, then make at most five fixed 32-token probes for catalog-declared N04 capabilities on that one actual route. The probes use only fixed short text, a fixed JSON schema, a tool declaration that is never executed, and deterministic tiny internal image/audio artifacts. They do not read a user file, upload arbitrary media, create a task, or prove a video workflow. Agent execution uses the same router/role. The compact test response remains `provider`, `model`, `success`, `latencyMs`, and `errorCode` (the latter two can be `null`); clients refresh the connection projection to read its capability snapshots. It never includes prompt text, headers, credentials, remote error bodies, media data, or model output.

The Model Adapter applies bounded request/response handling beneath these routes: 1 MiB non-streaming responses and complete streams, 64 KiB per SSE event, at most four trusted internal media items (4 MiB each, 8 MiB total), 64 KiB structured payloads, and 32 KiB tool arguments. Media is an internal byte representation with allowed image/audio MIME types, not a public path or upload contract. Streaming text is redacted across SSE fragment boundaries before it is emitted; a failure or cancellation never flushes the unsafe tail buffer. The N04 local contract gate covers this behavior; REAL MODEL and platform Agent E2E remain NOT_RUN and are not implied by a connection-test response.

The exact sensitive-key classifier includes `my_token` as well as auth_token, authorization and other credential fields. Whole values are redacted across every SSE split and single-character chunks; ordinary authorizationStatus, signatureCount, tokenCount, keyCount, monkey and keyboard values remain visible. RF-FINAL adds no model/API endpoint.

`POST /api/ai/agent/run` accepts `prompt`, optional `connectionId` or legacy `modelProfileId`, optional `maxSteps` (1–20), and optional `timeoutSeconds` (`0 < value ≤ 600`). An explicit ID is always validated and used; only an omitted ID resolves the persisted default. The Desktop AI Workspace sends the exact displayed usable default/fallback `connectionId`. It resolves through the internal ModelRouter into a transient `ModelConfig`, creates a fresh `ModelAdapter`, `ToolRegistry`, and in-memory `AgentRuntime` for that run, and returns only `text`, `status`, `steps`, `toolCallsCount`, `errorCode`, and `modelErrorCode`. `status` is `completed`, `incomplete`, or `error`: a normalized model length cutoff returns `incomplete` with `AGENT_MODEL_TRUNCATED` / `MODEL_OUTPUT_TRUNCATED`, never `completed`. The runtime preserves only safe partial text and does not auto-continue or replay prior tool calls. This compatibility route has no durable run record, shell, direct filesystem, direct SQLite, public media-upload, or video-processing capability; crawler work still routes through the existing TaskService/Scheduler path. It shares the one server-side Agent execution gate with Research; an overlapping compatibility request receives `409 AGENT_BUSY`.

## Persistent Research API (N05 local acceptance passed)

All Research routes use the normal local Bearer token. `POST /api/research` accepts only `question` (1–10,000 characters), `depth` (`standard` or `deep`), optional `connectionId`, optional `allowedEngineIds`, and an explicit `idempotencyKey` (1–200 characters). It persists the Research before putting it on the background queue and returns HTTP `202` immediately with `researchId`, `state`, and `createdAt`; it never waits for model execution, collection, or reporting. The idempotency key is paired with the canonical request: the same key and request return the same Research, while the same key with a different request returns `RESEARCH_IDEMPOTENCY_CONFLICT`.

`GET /api/research` is newest-first discovery with bounded `limit` (default 20, maximum 100) and `offset`; it returns `items`, `limit`, `offset`, and `total`. `GET /api/research/{id}` returns a safe projection: question, depth, distinct state/phase, timestamps, fixed budget and usage, owned-task IDs/status summary, current attempt, resumable/cancellable flags, stop reason/safe error code, safe final or partial text when available, and resolved non-secret route metadata. It also exposes persisted attempt summaries (ordinal, safe checkpoint/usage/completion fields, route metadata and unknown-outcome marker), never credentials, raw tool arguments, raw provider errors, internal prompts, hidden reasoning, or transcripts.

`standard` and `deep` select server-owned bounded totals for model calls, tool calls, collection tasks and deadline. The budget is persisted; usage is reserved at the authoritative boundary, and a resume consumes only the remaining budget and original deadline. A limit produces `partial` / `budget_reached`, preserving completed work rather than claiming completion. Research does not expose model temperatures, token limits, provider timeouts or future source configuration. N06 added optional engine selection; accepted N08 behavior freezes that allowed set at creation as described below.

`POST /api/research/{id}/cancel` moves only that Research toward cancellation, cancels its active Agent work, and asks TaskService to stop its owned nonterminal tasks. Completed data and unrelated/manual/other-Research tasks remain untouched. `POST /api/research/{id}/resume` is explicit and valid only for resumable paused/partial Research; it creates a new attempt from persisted checkpoints. Startup reconciliation marks interrupted in-flight attempts as unknown outcome and pauses the Research instead of blind replay. Semantic collection fingerprints are calculated server-side before TaskService defaults; a replay returns the existing same-Research task rather than creating a duplicate. A model ToolCall cannot submit or alter `researchId`.

Research executes through a background worker and the same Agent gate used by the compatibility route. `GET /api/health` exposes `researchWorkerHealth`; repository/worker failure becomes visible degraded state and causes new submissions to return `RESEARCH_WORKER_DEGRADED`, rather than silently stranding queued Research. N06 adds optional `allowedEngineIds` to Research creation; an attempt and each created task freeze the selected engine ID/version. Accepted N08 behavior adds a minimal persistent Research create/detail section to the existing AI Workspace; the compatibility Agent and manual task flow remain. R09/R14 stay open for the full N16 migration.

### Allowed-engine contract (accepted N08)

New omitted (or explicit null, retained for compatibility) `allowedEngineIds`
resolves eligible registered IDs at creation and persists the actual sorted
IDs. The server uses the existing Selector to check installation, enabled,
health and non-account collection capability; no eligible default returns
`RESEARCH_ENGINES_UNAVAILABLE` (409). Explicit non-empty trusted IDs are
normalized and persisted as selected, even if unavailable now; execution
applies current Selector eligibility within that frozen set. There is no
fallback outside it. Explicit `[]` returns `RESEARCH_ALLOWED_ENGINES_EMPTY`
(400), and any unknown ID returns `RESEARCH_ENGINE_UNKNOWN` (400), before
idempotency replay, persistence, queueing or model/task budget use.

The idempotency fingerprint describes the original request, not the resolved
snapshot. A same-key omitted replay returns the original Research after
registry changes, including when no default is currently eligible. Restart
and explicit resume preserve the saved set, total budget/deadline and old
task provenance. Detail exposes the saved set independently of Settings.

Historical null rows stay null: scope is unknown, not a frozen default.
Their detail is `resumable=false`; resume and new collection fail with
`RESEARCH_ENGINE_SNAPSHOT_MISSING` (409). Already confirmed owned operation
replay can return its original task. No new historical snapshot is invented.
All four new codes map to fixed safe messages, never raw provider/error text.

N08_IMPLEMENTATION=COMPLETE; N08_REVIEW=PASS; N08_ACCEPTED=YES; V2_6_PASS=YES.
See [the acceptance record](N08_REMEDIATION.md). R-N08-10 remains a non-blocking
P3 artifact-provenance-schema debt; commercial release readiness remains NO.

## Engine API (N07)

All Engine API routes require the normal local Bearer token.  `GET /api/engines`
projects the registered engines and their installation, enablement, health,
adapter-version and capability state.  `GET /api/engine-catalog` is a separate
read-only projection of the closed optional-engine catalog, including release
pins and its legal-review flag.  Each catalog entry also projects
`currentVersion`, the release that `install`/`update` resolve, so a client can
derive `updateAvailable` by comparing it with an installed engine's
`installedVersion` without hardcoding versions.

The five mutation routes accept only a catalog engine ID and an empty JSON
object (`{}`).  They do not accept an executable path, URL, version, hash,
shell command, cookies, proxy configuration, or environment values.  Install
and update therefore resolve only the server-owned catalog release; uninstall
may remove only catalog-named directories directly below the marker-owned,
reparse-free engine root (and hash-verifies the live version before removal).
`yt-dlp` starts
disabled after a first install and needs the explicit authenticated `enable`
action before selection.

Lifecycle operations reject a nonterminal task already pinned to that engine,
so an update or uninstall cannot alter the executable binding beneath pending,
queued, starting, login-waiting, running, or stopping work.  Typical safe
errors are `ENGINE_UNKNOWN` (404), `ENGINE_PLATFORM_UNSUPPORTED` (400),
`ENGINE_NOT_INSTALLED` / `ENGINE_LIFECYCLE_BUSY` / active-task conflicts (409),
and bounded `ENGINE_DOWNLOAD_*`, `ENGINE_INTEGRITY_FAILED`,
`ENGINE_HEALTH_*`, or `ENGINE_ROOT_UNTRUSTED` failures.  These responses never
serialize a source URL supplied by a client, filesystem path, command, or
secret.

The first catalog entry is the optional Windows-x64 `yt-dlp` public Bilibili
detail adapter. It installs only the fixed PyPI wheel under the fixed CPython
Embedded runtime; the catalog records the wheel's `Unlicense` expression and
the retained runtime/wheel notice hashes. Neither payload is bundled with the
desktop installer. `legalReviewRequired: false` is an engineering catalog
classification, not a commercial-release approval: the exact N07 artifact set
passed engineering redistribution review in HANDOFF, while commercial release
remains separately blocked by upstream authorization, signing, reputation, and
final release acceptance. A verified legacy `yt-dlp.exe`
layout fails closed with `ENGINE_DISTRIBUTION_LEGACY_REINSTALL_REQUIRED` and
cannot be selected. MediaCrawler remains the bundled engine. Task and Research
history retain nullable-safe engine provenance so legacy rows are not assigned
a false version. Lifecycle actions are not registered in `ToolRegistry`; an
AI/model cannot install, update, uninstall, enable, or disable an engine.

RF-FINAL hardens only optional-engine metadata persistence: one SafeSerializer projection limits depth 16, nodes 4096, mapping entries 512, sequence entries 1024, strings/metadata JSON to 32 KiB and final output to 64 KiB. Budget exhaustion rejects output before a file write and follows the existing safe `ENGINE_OUTPUT_ERROR` path; no partial metadata is declared complete or verified. It changes no lifecycle, Selector, runtime or installer contract. Final blocker status remains `N09_IMPLEMENTATION=REMEDIATED_PENDING_REVIEW`, `N09_REVIEW=PENDING_REVIEW`, `V2_7_PASS=NO`, `COMMERCIAL_RELEASE_READY=NO`; [the report](N09_RF_FINAL_BLOCKER_REMEDIATION.md) records the independent-review handoff.

The Registry's `platform_*` schemas derive their supported platform IDs/names (and search minimums) from the existing Platform Registry, so the model is not asked to guess arbitrary sites. Tool inputs preserve unset semantics for defaults; TaskService is the single place that applies default max items, comments, browser mode, proxy, platform validation, and account-busy rejection. Its internal `get_task_status(taskId, waitSeconds?)` tool is the bounded bridge from an asynchronous task to Result Center: `taskId` must come from a platform-tool response or be explicitly supplied by the user, and an unknown ID is an invalid argument rather than a health check. It reads status only through `TaskService`, waits at most 120 seconds with cancellation-friendly polling, and exposes only the task projection plus sanitized dataset IDs/type/format/count. It neither reads SQLite directly nor controls crawler processes. Provider-controlled text and ToolCall data are scrubbed against the active configured credential before they can reach the Agent response, task configuration, or persistence.

## Events and consistency

Each WebSocket first receives `TASK_SNAPSHOT`, followed by `STATUS_CHANGED`, `LOG`, `COMPLETED`, or `FAILED`. Every event contains `type`, `taskId`, `timestamp`, and `data`.

SQLite is authoritative. The in-memory broker uses a bounded queue per client; a client that fills its queue is disconnected with code `1013`. Reconnecting clients must fetch `GET /api/tasks/{id}` and then subscribe again. Authentication and missing-task WebSocket failures use `4401` and `4404`.

## Lifecycle and limits

FastAPI lifespan starts task recovery/scheduling and stops the active crawler on shutdown. The authenticated shutdown route is only wired by the local host runner and requests a normal Uvicorn exit; embedded apps without a host callback receive `SHUTDOWN_UNAVAILABLE`. CORS is restricted to the Tauri application origins and local Vite development origins. The control plane does not provide remote access, task retry, durable event replay, arbitrary filesystem paths, or raw unsanitized result export.
