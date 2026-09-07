# Local Task Control API

## Runtime and authentication

`backend.api:create_app` is the composition root for `ProcessManager → CrawlerGateway → MediaCrawlerCliEngine → TaskService`. The standalone runner defaults to `127.0.0.1:8765`; `MEDIACRAWLER_API_HOST` accepts only loopback names/addresses and `MEDIACRAWLER_API_PORT` overrides the port. Health identifies the service as `mediacrawler-desktop` with API version `1`.

Set `MEDIACRAWLER_API_TOKEN` before starting the runner. `/api/health` is public; every other HTTP endpoint requires `Authorization: Bearer <token>`. A generated in-memory token is used when the app is embedded without an explicit token, but it is intentionally not logged.

WebSocket clients offer two `Sec-WebSocket-Protocol` values: `mediacrawler` and the token. The server selects only `mediacrawler`. Tokens are never accepted in a query string.

## Endpoints

```text
GET    /api/health
GET    /api/platforms
GET    /api/accounts
GET    /api/accounts/{platform}
POST   /api/accounts/{platform}/verify
POST   /api/accounts/{platform}/login
POST   /api/accounts/{platform}/relogin
POST   /api/accounts/{platform}/logout
GET    /api/settings
PUT    /api/settings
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

The primary status mappings are `400 INVALID_INPUT`, `401 UNAUTHORIZED`, `404 TASK_NOT_FOUND`, `409 INVALID_TASK_STATE`, `500 TASK_START_FAILED`, `500 TASK_STOP_FAILED`, and `500 INTERNAL_ERROR`. Settings routes add stable directory/settings codes including `DIRECTORY_INVALID`, `DIRECTORY_NOT_FOUND`, `DIRECTORY_NOT_WRITABLE`, `SETTINGS_READ_FAILED`, and `SETTINGS_SAVE_FAILED`. Result routes additionally use `RESULT_NOT_FOUND`, `RESULT_FILE_MISSING`, `RESULT_PARSE_ERROR`, `RESULT_EXPORT_FAILED`, and `RESULT_DISCOVERY_FAILED`; the ownership and path-safety contract is in [RESULT_CENTER.md](RESULT_CENTER.md).

Settings persist only non-sensitive values in SQLite schema v7. Historical `storage_roots` remain available for indexed reads, but recursive deletion requires `trusted=1` after current absolute/canonical/non-root/writable directory validation. Manual proxy configuration rejects credentials. Diagnostics reports are built from an explicit allowlist and omit the API token, Cookie, proxy URL/password, session credentials, browser storage, and full sensitive URLs.

## Events and consistency

Each WebSocket first receives `TASK_SNAPSHOT`, followed by `STATUS_CHANGED`, `LOG`, `COMPLETED`, or `FAILED`. Every event contains `type`, `taskId`, `timestamp`, and `data`.

SQLite is authoritative. The in-memory broker uses a bounded queue per client; a client that fills its queue is disconnected with code `1013`. Reconnecting clients must fetch `GET /api/tasks/{id}` and then subscribe again. Authentication and missing-task WebSocket failures use `4401` and `4404`.

## Lifecycle and limits

FastAPI lifespan starts task recovery/scheduling and stops the active crawler on shutdown. The authenticated shutdown route is only wired by the local host runner and requests a normal Uvicorn exit; embedded apps without a host callback receive `SHUTDOWN_UNAVAILABLE`. CORS is restricted to the Tauri application origins and local Vite development origins. The control plane does not provide remote access, task retry, durable event replay, arbitrary filesystem paths, or raw unsanitized result export.
