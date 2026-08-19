# Local Task Control API

## Runtime and authentication

`backend.api:create_app` is the composition root for `ProcessManager → CrawlerGateway → MediaCrawlerCliEngine → TaskService`. The standalone runner defaults to `127.0.0.1:8765`; `MEDIACRAWLER_API_HOST` accepts only loopback names/addresses and `MEDIACRAWLER_API_PORT` overrides the port.

Set `MEDIACRAWLER_API_TOKEN` before starting the runner. `/api/health` is public; every other HTTP endpoint requires `Authorization: Bearer <token>`. A generated in-memory token is used when the app is embedded without an explicit token, but it is intentionally not logged.

WebSocket clients offer two `Sec-WebSocket-Protocol` values: `mediacrawler` and the token. The server selects only `mediacrawler`. Tokens are never accepted in a query string.

## Endpoints

```text
GET    /api/health
POST   /api/tasks
POST   /api/tasks/{id}/start
POST   /api/tasks/{id}/stop
GET    /api/tasks
GET    /api/tasks/{id}
GET    /api/tasks/{id}/logs?limit=200
WS     /api/tasks/{id}/events
```

Task creation accepts the Phase 1 `CrawlerRequest`. Responses are explicit task projections and omit configuration and credentials. List order is newest first. Log `limit` is 1–1000; returned lines preserve `STDOUT`/`STDERR` and are redacted again at the API boundary.

HTTP errors use one envelope:

```json
{"error":{"code":"TASK_NOT_FOUND","message":"Task not found."}}
```

The primary status mappings are `400 INVALID_INPUT`, `401 UNAUTHORIZED`, `404 TASK_NOT_FOUND`, `409 INVALID_TASK_STATE`, `500 TASK_START_FAILED`, `500 TASK_STOP_FAILED`, and `500 INTERNAL_ERROR`.

## Events and consistency

Each WebSocket first receives `TASK_SNAPSHOT`, followed by `STATUS_CHANGED`, `LOG`, `COMPLETED`, or `FAILED`. Every event contains `type`, `taskId`, `timestamp`, and `data`.

SQLite is authoritative. The in-memory broker uses a bounded queue per client; a client that fills its queue is disconnected with code `1013`. Reconnecting clients must fetch `GET /api/tasks/{id}` and then subscribe again. Authentication and missing-task WebSocket failures use `4401` and `4404`.

## Lifecycle and limits

FastAPI lifespan starts task recovery/scheduling and stops the active crawler on shutdown. No CORS middleware is enabled because Phase 4 is a loopback-only control plane. Phase 4 does not provide a results API, remote access, GUI, retry, or durable event replay.
