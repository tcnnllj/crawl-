# Desktop Architecture

## Stack and shell

Phase 5 uses Tauri 2, React 19, strict TypeScript, Vite, Ant Design, and `HashRouter`. The application is a desktop-oriented workbench with a collapsible sidebar, header, and scrollable content area. The Tauri window defaults to 1280×800 with a 1024×640 minimum.

Rust only starts the Tauri window. The main capability grants `core:default`; there are no shell, filesystem, HTTP, opener, sidecar, or crawler permissions. A restrictive CSP remains enabled.

## Directory structure

```text
desktop/
├── src/                         React pages, task domain, API boundary, mock client
├── src-tauri/                   Minimal Tauri 2 shell and capability policy
├── package.json                 Frontend dependencies and commands
└── vite.config.ts               Vite and Vitest configuration
```

## Routes

```text
/#/                  Dashboard metrics and recent tasks
/#/new               Mock-backed task creation
/#/tasks             Task table and controls
/#/tasks/:id         Task overview, controls, and logs
/#/results           Placeholder
/#/accounts          Placeholder
/#/settings          Read-only scaffold
```

The UI is Simplified Chinese. Status labels are centralized and mirror all backend states: `pending`, `queued`, `starting`, `waiting_login`, `running`, `stopping`, `completed`, `failed`, and `cancelled`.

## Task client boundary

Components obtain `TaskApiClient` from `TaskApiProvider`. The interface covers health, create/list/get/start/stop, logs, and event subscription. Components contain no `fetch`, `WebSocket`, Python, SQLite, or CLI knowledge.

`MockTaskApiClient` is the only Phase 5 implementation. It owns mock state, bounded demo data, lifecycle timers, failure control, logs, and subscribers. Tests can disable timers and call `advanceTask` for deterministic transitions. Leaving task detail unsubscribes its listener.

The frontend domain mirrors Phase 4 camelCase task responses. Mock logs are structured for display; the Phase 6 HTTP adapter will perform the single conversion from Phase 4 raw log lines.

## Security boundary

The frontend only knows task-domain data. It has no crawler argv, Cookie/token input, shell command editor, Python process access, direct filesystem access, `fetch`, or `WebSocket`. Phase 6 must keep authentication and transport inside the concrete task client and desktop host.

## Phase 6 integration point

Phase 6 replaces the provider value with an `HttpTaskApiClient` and adds backend process readiness, bearer-token transport, and WebSocket reconnection. No page or feature component should need to change. Results, account storage, real login handling, retries, deletion, and progress percentages remain outside Phase 5.
