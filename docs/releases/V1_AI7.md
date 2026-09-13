# V1 AI-7 Snapshot

Date: 2026-09-13

Tag: `v1.0.0-ai7`

This snapshot archives the current AI-7 source progress and the newly added deep review / V2 implementation plan. It does not claim final AI-7 product pass.

## Included

- Model-provider echo redaction for configured API credentials.
- Safer Agent tool execution path: sanitized tool calls are executed, unsafe provider-controlled values are not replayed into tasks.
- Bounded task-status waiting and result dataset discovery through the existing TaskService / Result Center boundary.
- One Agent run at a time per API process.
- Desktop retry behavior hardened so unknown results or already-started tool calls are not silently replayed.
- Rust sidecar readiness hardened with a per-process token.
- Deep review and V2 plan in `docs/DEEP_REVIEW_2026-09-13.md`.

## Verification

- Python product tests: `uv run pytest -q`
- Desktop tests and build: `npm test -- --run`, `npm run build`
- Rust tests: `cargo test --manifest-path desktop/src-tauri/Cargo.toml`

The existing Windows installer artifact remains:

```text
MediaCrawler Desktop_1.0.0_x64-setup.exe
SHA-256: DAFB42844DEBF6A4392BE9243D73560E9B67B095F1EBF81623756412B382415E
Signature: NotSigned
```

The installer was built before this documentation snapshot, so it should be treated as the latest AI-7 installer artifact already present in the tree, not as a binary rebuilt from this exact documentation commit.

## Still Open

- Real model E2E is not yet run because no real model profile / credential is configured in this workspace.
- Real platform AI E2E is not yet run.
- Clean Windows install AI verification is not yet run.
- The deep review records P1/P2 risks that should be addressed before an external user release.
- V2 requirements are documented as an execution plan and are not implemented in product code yet.
