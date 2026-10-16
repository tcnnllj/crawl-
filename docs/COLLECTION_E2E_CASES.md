# Collection E2E failure cases

Defined before implementation, 2026-10-12. Full controlled E2E run on 2026-10-14: **13/13 PASS**, archived on 2026-10-16. See [verdict](validation/20261016/collection/verdict.json), [failure baseline](validation/20261016/collection/red-baseline-verdict.json), and [scope/provenance](validation/20261016/collection/README.md). No unit tests were added.

The original `uv run --no-sync python scripts/collection_e2e.py --baseline` run preceded implementation. The
baseline launches a separate backend OS process, isolated SQLite, real HTTP and
a failing account child process. It records unsupported web input and the old
false-positive account state. Subsequent full runs add a real Chromium browser,
a controlled HTTP site and the actual Crawl4AI extractor. The site permission is
injected by the harness only; there is no product environment bypass for SSRF.

| ID | Failure condition defined in advance | Required result | Observed |
| --- | --- | --- | --- |
| C-01 | Web URL tasks cannot reach the engine | `web/detail` is accepted and selects Crawl4AI through the existing registry and scheduler. | `PASS` |
| C-02 | Extractor bypasses Task/Result/Evidence or fabricates content | Two static pages become task-owned files, records and exact Evidence versions through real Crawl4AI. A JS-only page is explicitly unsupported, never fabricated. Static-only engine scope was chosen before its implementation. | `PASS` |
| C-03 | URL redirects/subresources access private networks or authenticated state | Production policy rejects private targets, unsafe schemes, credentials and redirects; static extraction executes no scripts or subresources and reads no profile. The fixture has an explicit narrow injected allowlist. | `PASS` |
| C-04 | Failed page makes a multi-URL task look fully successful | Valid records remain available with an honest partial/failure result; secrets and raw error bodies are absent. | `PASS` |
| C-05 | Concurrent tasks overwrite output or skip scheduling | Two tasks have distinct output and evidence, bounded serialized execution and replay-safe persisted identity. | `PASS` |
| C-06 | Restart loses collected evidence | New backend PID, same database, identical result/evidence IDs and immutable content hashes. | `PASS` |
| C-07 | Progress marker proves saved login even when child fails | Marker followed by child exit 17 never yields `logged_in`. Successful close and `MEDIACRAWLER_SESSION_SAVED` are required. | `PASS` |
| C-08 | Sessions live in source checkout or differ across tasks | One product-owned platform profile is used by login, two collection tasks and a post-restart task. Cookie and localStorage are recovered by real Chromium without another login. | `PASS` |
| C-09 | Expired/revoked credentials silently launch another login | Verification is noninteractive; collection exposes stable login-required status; explicit relogin restores access. | `PASS` |
| C-10 | Platforms share state or logout deletes another profile | Two platform identities have separate profiles. Logout clears only the selected product-owned profile; collection/account exclusion holds. | `PASS` |
| C-11 | Forced stop/browser close failure yields a persisted success | No saved/login marker means unknown/error, including after restart. | `PASS` |
| C-12 | Credentials leak | Scan API, SQLite, logs, result snapshots and artifacts for runtime canaries. Raw profiles are outside retained artifacts and excluded from Git. | `PASS` |
| C-13 | Browser UI reports another task's result after switching | Real browser task selection, reload and backend restart preserve correct task/result identity. | `PASS` |

Every run retains command, source SHA-256, safe HTTP trace, PIDs, database identity,
per-case PASS/FAIL/NOT_RUN, result/evidence manifest and artifact SHA-256 under
`data/collection-e2e/<run-id>/`. Failed runs are retained. Unknown or unexecuted
coverage stays NOT_RUN. Controlled sessions do not establish real-platform QR
login, anti-bot reliability, public-site compatibility or installed-app behavior.
