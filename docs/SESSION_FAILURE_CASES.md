# Managed browser session failure cases

Defined before implementation, 2026-10-12. These are E2E acceptance conditions,
not claims that the real platforms have been tested. No unit tests are added.

The product reuses a per-platform browser profile after a successful interactive
login. It cannot promise that a website will keep a session valid indefinitely.
Cookie and LocalStorage values stay in the product-owned browser profile; SQLite,
logs, HTTP responses, diagnostics, exports and verification artifacts contain only
status, safe error codes and non-secret hashes.

| ID | Failure to exercise | Required result |
| --- | --- | --- |
| S-01 | Login reports success before the browser flushes its profile | The account remains unconfirmed until the owned browser closes successfully and the child exits successfully. No timed sleep followed by a forced kill counts as a saved login. |
| S-02 | Login, two collection tasks and backend restart use different profile roots | All three child processes receive the same product-owned platform profile; the second and post-restart task reuse the session without another login. Source checkout paths and current directory do not select credentials. |
| S-03 | An expired profile or a new platform has no valid authenticated session | Verification does not initiate QR login. Collection ends with a stable login-required error; explicit account login may request interaction. A directory or old SQLite logged-in row never proves current validity. |
| S-04 | CDP launch fails and falls back to Playwright | The fallback uses the same platform profile, or safely rejects a profile lock; it never silently starts another account or imports an external browser profile. |
| S-05 | Login confirms, but the child crashes, times out, is killed or fails during browser close | Account status is error/unknown, never logged-in merely because a success log appeared. Restart requires a fresh verification; it does not erase the profile. |
| S-06 | Logout or relogin overlaps collection, or profile path is replaced by a reparse point | Existing account/task exclusivity and contained-path validation reject unsafe deletion. Only explicitly requested logout/relogin removes the owned profile. |
| S-07 | Task output indicates login required after a previously successful account session | Account UI receives a safe expired/login-required state through the existing account projection; no credential bytes enter task logs or errors. |
| S-08 | A runtime Cookie was explicitly supplied to a task | It remains memory-only; restart does not fabricate it from SQLite, and missing runtime credentials fail with the existing safe error. |
| S-09 | CDP connects to an external user browser outside the owned profile | Product account operations never select this mode; cleanup must not close or adopt external browser resources. |
| S-10 | Secrets appear in browser state and a benign crawler error | Scan HTTP trace, SQLite, task snapshots, logs and exported artifacts for fixture canaries; the profile is excluded from artifacts and Git. |

The controlled E2E must use independent backend/child OS processes, real HTTP,
isolated SQLite and a real browser against a loopback fixture site, with two
platform identities, two sequential tasks, a backend restart, session expiry and
a forced close failure. Save the command, source hash, process IDs, API trace,
safe status assertions and a JSON verdict manifest. Do not retain raw profile
files or cookie/localStorage values. A controlled site proves profile persistence
and product behavior only; real platform QR login and installed-desktop behavior
remain separately reported acceptance scopes.
