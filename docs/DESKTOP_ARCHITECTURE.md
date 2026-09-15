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
/#/settings          Local settings, Environment Doctor, and diagnostics report
/#/ai                One-shot natural-language Agent workspace
```

The UI is Simplified Chinese. Status labels are centralized and mirror all backend states: `pending`, `queued`, `starting`, `waiting_login`, `running`, `stopping`, `completed`, `failed`, and `cancelled`.

## Task client boundary

Components obtain `TaskApiClient` from `TaskApiProvider`. The interface covers health, platforms, accounts, tasks, results, settings, diagnostics, AI provider presets, AI connections/credentials/connection tests/Agent runs, legacy AI model profiles, logs, and event subscription. Components contain no `fetch`, `WebSocket`, Python, SQLite, or CLI knowledge.

`MockTaskApiClient` remains available for browser development and unit tests. Tauri uses `HttpTaskApiClient`, which owns fetch/WebSocket transport, authentication, error mapping, finite reconnect, and cleanup. Leaving task detail unsubscribes its listener.

The frontend domain mirrors the camelCase API responses. Persisted raw log lines are converted once inside the HTTP client.

## Security boundary

The frontend only knows projected product-domain data. It has no crawler argv, Cookie/token input, proxy credential input, shell command editor, Python process access, or direct filesystem access. AI API key input is a password field held only in the active form state and cleared on credential submit; ordinary connection settings show service/status/catalog data rather than model ID, Endpoint, protocol, timeout, or credential refs. The UI never renders a model result as HTML: Agent/report text is React-escaped preformatted text. Fetch, WebSocket, authentication, settings persistence, diagnostics, and process control remain inside the concrete task client and desktop runtime.

## Runtime integration

`DesktopRuntime` selects Mock in a normal browser and real local API in Tauri. It withholds the application routes until Rust confirms readiness from the current child process's one-time opaque marker, then provides `HttpTaskApiClient` through the existing provider. Rust never treats a health-shaped response on the fixed port as proof of ownership, and it drains child output without exposing it in diagnostics. Backend exit replaces the task UI with a diagnostic/retry screen; a successful restart remounts pages so they reload SQLite state, while a transient status-read failure continues bounded polling. App settings are loaded through the same client before applying theme/start behavior; saving refreshes the live theme without direct storage access.

AI Workspace is also remounted by this recovery path. It has no independent backend lifecycle, progress protocol, or persistence: a restarted backend or browser refresh discards the in-memory one-shot Agent result and reloads AI connections through the shared client. It selects the displayed usable default or fallback and always sends that exact `connectionId`; the backend only consults its persisted default when no ID is supplied by a compatibility caller. A response with no ToolCall is safe to retry explicitly; an unknown transport outcome or a response that already used tools instead directs the user to Task Center, preventing automatic duplicate crawler submission. Legacy Custom profiles are displayed as compatibility connections rather than normal editable endpoints.

Phase 12.4 has passed. Production uses the bundled sidecar/runtime, stores writable data in AppLocalData, and runs the real local Backend under Rust lifecycle ownership. Normal browser development and unit tests still use Mock by default.
